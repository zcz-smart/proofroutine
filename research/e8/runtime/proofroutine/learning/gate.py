"""Offline subset of release_gate_runtime and public_release_timing, without acquisition or study imports."""

from base64 import b64decode
from datetime import datetime
from hashlib import sha256
import json
from time import perf_counter_ns
from experience_core.signed_packet import verifier
from experience_core.guarded_branches import CardIndex, card


def digest(data):
    return sha256(data).hexdigest()


def load_book(snapshot):
    if snapshot["protocol"] != 1 or snapshot["digest"] != fingerprint(snapshot["data"]):
        raise ValueError("wrong frozen manifest")
    data = snapshot["data"]
    if any(c != card(c["guard"], c["steps"]) for c in data["cards"]):
        raise ValueError("card changed")
    return CardIndex(data["cards"], data["edges"])


def fingerprint(data):
    return digest(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())


def freeze(data):
    return {"protocol": 1, "data": data, "digest": fingerprint(data)}


def verify_log_signature(found):
    from rfc8785 import dumps
    from sigstore._internal.trust import KeyringPurpose, TrustedRoot
    from sigstore._utils import KeyID
    from sigstore.errors import VerificationError

    ring = TrustedRoot.production(offline=True).rekor_keyring(KeyringPurpose.VERIFY)
    data = dumps({k: found[k] for k in ("body", "integratedTime", "logID", "logIndex")})
    try:
        ring.verify(
            key_id=KeyID(bytes.fromhex(found["logID"])),
            signature=b64decode(found["verification"]["signedEntryTimestamp"]),
            data=data,
        )
    except (VerificationError, KeyError, ValueError):
        return False
    return True


def match_log(entry, archive):
    index = int(entry["logIndex"])
    found = log_record(archive, index)
    if found is None:
        return "mismatch", None
    identity = b64decode(entry["logId"]["keyId"]).hex()
    expected = (b64decode(entry["canonicalizedBody"]), int(entry["integratedTime"]), identity)
    actual = (b64decode(found["body"]), found["integratedTime"], found["logID"])
    if expected != actual:
        return "mismatch", None
    changed = (
        entry["inclusionPromise"]["signedEntryTimestamp"] != found["verification"]["signedEntryTimestamp"]
    )
    return ("matched" if verify_log_signature(found) else "invalid_signature"), changed


def log_record(archive, index):
    if not isinstance(archive, dict):
        return None
    matched = [row for row in archive.values() if isinstance(row, dict) and row.get("logIndex") == index]
    return matched[0] if len(matched) == 1 else None


def verify_pypi_bundle(bundle, name, observed, repository, workflow):
    from pypi_attestations import Distribution, Provenance

    packages = Provenance.model_validate_json(bundle).attestation_bundles
    found = [
        p
        for p in packages
        if (
            p.publisher.repository.casefold() == repository.casefold()
            and p.publisher.workflow == workflow
        )
    ]
    if len(found) != 1:
        return "unexpected_publisher", None
    (current,) = found
    artifact = Distribution(name=name, digest=observed)
    for attestation in current.attestations:
        predicate, _ = attestation.verify(current.publisher, artifact, offline=True)
        if predicate == "https://docs.pypi.org/attestations/publish/v1":
            body = attestation.model_dump(mode="json")
            (entry,) = body["verification_material"]["transparency_entries"]
            return "verified", entry
    return "no_publish_attestation", None


REGISTRY = {"clock": "registry", "file": "anchor"}
LOG = {"clock": "log", "file": "anchor"}


def validate(formula, *, depth=0, bound=False):
    if depth > 4 or not isinstance(formula, dict):
        return False
    keys = set(formula)
    if keys == {"clock", "file"}:
        return formula["clock"] in ("registry", "log") and (
            formula["file"] == "anchor" or bound and formula["file"] == "member"
        )
    if keys == {"combine", "terms"}:
        terms = formula["terms"]
        return (
            formula["combine"] in ("all", "any")
            and isinstance(terms, list)
            and 2 <= len(terms) <= 4
            and all(validate(term, depth=depth + 1, bound=bound) for term in terms)
        )
    if keys == {"over", "reduce", "body"}:
        return (
            not bound
            and formula["over"] in ("manifest", "anchor")
            and formula["reduce"] in ("all", "any")
            and validate(formula["body"], depth=depth + 1, bound=True)
        )
    return False


def combine(kind, values):
    decisive = False if kind == "all" else True
    unknown = False
    for value in values:
        if value is decisive:
            return decisive
        unknown |= value is None
    return None if unknown else not decisive


def execute(formula, ticket, manifest, lookup, *, member=None):
    if "clock" in formula:
        target = ticket["anchor"] if formula["file"] == "anchor" else member
        observed = lookup(formula["clock"], target)
        return None if observed is None else observed <= ticket["cutoff_us"]
    if "combine" in formula:
        return combine(
            formula["combine"],
            (execute(term, ticket, manifest, lookup, member=member) for term in formula["terms"]),
        )
    files = manifest if formula["over"] == "manifest" else (ticket["anchor"],)
    return combine(
        formula["reduce"],
        (execute(formula["body"], ticket, manifest, lookup, member=filename) for filename in files),
    )


def state(value):
    return "by_cutoff" if value is True else "after_cutoff" if value is False else "unknown"


class ApprovedRelease:
    def __init__(self, root, record):
        self.record = record
        self.directory = root / record["group"] / f'{record["package"]}-{record["version"]}'
        declared = self._read(self.directory / "manifest.json", record["manifest"])
        files = json.loads(declared)["urls"]
        self.artifacts = {a["name"]: a for a in record["artifacts"]}
        self.members = tuple(file["filename"] for file in files)
        if len(self.members) != 2 or set(self.members) != self.artifacts.keys():
            raise ValueError("The approved manifest and file inventory disagree")
        self.registry = {}
        for file in files:
            name = file["filename"]
            clock = round(datetime.fromisoformat(file["upload_time_iso_8601"]).timestamp() * 1e6)
            if (file["digests"]["sha256"], clock) != (
                self.artifacts[name]["sha256"],
                self.artifacts[name]["registered_us"],
            ):
                raise ValueError("Approved registry metadata did not match the exact file")
            self.registry[name] = clock
        self.verified = {}

    @staticmethod
    def _read(path, receipt):
        raw = path.read_bytes()
        if digest(raw) != receipt["sha256"]:
            raise ValueError("Captured evidence changed after approval")
        return raw

    def lookup(self, event, name):
        if name not in self.artifacts:
            return None, False
        if event == "registry":
            return self.registry[name], False
        if name in self.verified:
            return self.verified[name], False
        artifact = self.artifacts[name]
        network = artifact["network"]
        if network["provenance"]["status"] == 404:
            return None, False
        home = self.directory / name
        try:
            raw = self._read(home / "artifact.bin", network["artifact"])
            provenance = self._read(home / "provenance.json", network["provenance"])
            archive = self._read(home / "log.json", network["public_log"])
            if digest(raw) != artifact["sha256"]:
                return None, True
            outcome, entry = verify_pypi_bundle(
                provenance, name, artifact["sha256"], self.record["repository"], self.record["workflow"]
            )
            if outcome != "verified" or match_log(entry, json.loads(archive))[0] != "matched":
                return None, True
            clock = int(entry["integratedTime"]) * 1_000_000
        except (OSError, KeyError, TypeError, ValueError):
            return None, True
        except Exception as exc:
            if not type(exc).__module__.startswith(("pypi_attestations", "sigstore", "tuf")):
                raise
            return None, True
        self.verified[name] = clock
        return clock, True


class FrozenGate:
    def __init__(self, catalog, catalog_sha, owner, *, book=None, direct=False):
        raw = (catalog / "capture.json").read_bytes()
        if digest(raw) != catalog_sha:
            raise ValueError("The catalog is different from the approved capture")
        self.sources = {(r["package"], r["version"]): r for r in json.loads(raw)["releases"]}
        self.catalog = catalog
        self.check = verifier(owner)
        self.book = load_book(book) if book is not None else None
        self.direct = direct
        self.loaded = {}
        if self.book and any(not validate(card["steps"]["audit"]) for card in self.book.cards.values()):
            raise ValueError("The card book contains an unsupported audit expression")

    def audit(self, packet, _scope):
        start = perf_counter_ns()
        ticket = self.check(packet)
        if not isinstance(ticket, dict):
            return {"result": "unknown", "reason": "untrusted_ticket"}
        fields = {
            "id",
            "package",
            "version",
            "anchor",
            "anchor_digest",
            "manifest",
            "facts",
            "cutoff_us",
            "withheld",
        }
        names = ("id", "package", "version", "anchor", "anchor_digest", "manifest")
        if (
            set(ticket) != fields
            or any(not isinstance(ticket[k], str) or not ticket[k] for k in names)
            or type(ticket["cutoff_us"]) is not int
            or not isinstance(ticket["withheld"], list)
            or len(ticket["withheld"]) > 4
            or any(
                not isinstance(hidden, list)
                or len(hidden) != 2
                or hidden[0] not in ("registry", "log")
                or not isinstance(hidden[1], str)
                for hidden in ticket["withheld"]
            )
        ):
            return {"result": "unknown", "reason": "invalid_ticket"}
        source = self.sources.get((ticket["package"], ticket["version"]))
        if source is None or ticket["manifest"] != source["manifest"]["sha256"]:
            return {"result": "unknown", "reason": "different_manifest"}
        facts = ticket["facts"]
        required = {"claim", "operation", "obligations"}
        if (
            not isinstance(facts, dict)
            or set(facts) not in (required, required | {"scope"})
            or facts["operation"] != "audit-public-artifact"
            or facts["claim"] not in ("log", "registry")
            or facts["obligations"] not in ("single", "joint")
            or facts.get("scope", "file") not in ("file", "manifest")
            or (facts.get("scope") == "manifest" and facts["obligations"] != "joint")
            or (facts["obligations"] == "joint" and facts["claim"] != "log")
        ):
            return {"result": "unknown", "reason": "unsupported_request"}
        key = ticket["package"], ticket["version"]
        if key not in self.loaded:
            try:
                self.loaded[key] = ApprovedRelease(self.catalog, source)
            except (OSError, KeyError, ValueError):
                return {"result": "unknown", "reason": "unverified_manifest"}
        release = self.loaded[key]
        artifact = release.artifacts.get(ticket["anchor"])
        if artifact is None or ticket["anchor_digest"] != artifact["sha256"]:
            return {"result": "unknown", "reason": "wrong_file"}
        reads = []

        def lookup(event, name):
            stamp = perf_counter_ns()
            result, full = (
                (None, False) if [event, name] in ticket["withheld"] else release.lookup(event, name)
            )
            reads.append(
                {
                    "clock": event,
                    "file": name,
                    "known": result is not None,
                    "reverified": full,
                    "wall_ns": perf_counter_ns() - stamp,
                }
            )
            return result

        if self.direct:
            chosen = None
            targets = release.members if facts.get("scope") == "manifest" else (ticket["anchor"],)
            clocks = ("registry", "log") if facts["obligations"] == "joint" else (facts["claim"],)

            def comparisons():
                for target in targets:
                    for time_source in clocks:
                        value = lookup(time_source, target)
                        yield None if value is None else value <= ticket["cutoff_us"]

            verdict = combine("all", comparisons())
        else:
            options = self.book.select(facts) if self.book else []
            if len(options) != 1:
                return {"result": "unknown", "reason": "conflicting_cards"}
            (chosen,) = options
            verdict = execute(self.book.cards[chosen]["steps"]["audit"], ticket, release.members, lookup)
        return {
            "result": state(verdict),
            "card": chosen,
            "reads": reads,
            "wall_ns": perf_counter_ns() - start,
        }
