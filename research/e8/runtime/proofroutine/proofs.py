"""Signed, time-bounded, exact-scope evidence. No union of partial attestations."""

from dataclasses import dataclass
from types import MappingProxyType

from experience_core.signed_packet import verifier
from .access import TRUSTED_FIELDS
from .contracts import labels, number, key, Conflict


@dataclass(frozen=True)
class Issuer:
    public_key: str
    root: str
    business: str
    purpose: str


@dataclass(frozen=True)
class Scope:
    subject: str
    version: str
    epoch: int
    purpose: str

    def __post_init__(self):
        labels(self.subject, self.version, self.purpose)
        number(self.epoch, 1)


@dataclass(frozen=True)
class Need:
    fields: tuple[tuple[str, str], ...]
    independent: int = 1

    def __post_init__(self):
        number(self.independent, 1)
        if not self.fields or len(dict(self.fields)) != len(self.fields):
            raise ValueError("missing or duplicate field")
        for name, value in self.fields:
            labels(name, value)


class Evidence:
    def __init__(self, workspace, issuers):
        self.work = workspace
        self.issuers = MappingProxyType(dict(issuers))
        self._verify = {}
        roots = {}
        for name, entry in issuers.items():
            labels(name, entry.root, entry.business, entry.purpose)
            raw = bytes.fromhex(entry.public_key)
            if roots.setdefault(raw, entry.root) != entry.root:
                raise ValueError("one key cannot create independent roots")
            self._verify[name] = verifier(entry.public_key)

    def _check(self, packet, business, received):
        candidate = packet.get("body") if isinstance(packet, dict) else None
        signer = candidate.get("issuer") if isinstance(candidate, dict) else None
        if type(signer) is not str or signer not in self.issuers:
            raise PermissionError("unknown signer")
        issuer = self.issuers[signer]
        b = self._verify[signer](packet)
        if (
            not b
            or (b.get("workspace"), b.get("business"), b.get("purpose"))
            != (self.work.name, business, issuer.purpose)
            or issuer.business != business
        ):
            raise PermissionError("untrusted packet")
        if set(b) != {
            "issuer",
            "workspace",
            "business",
            "purpose",
            "subject",
            "version",
            "epoch",
            "event",
            "occurred",
            "until",
            "facts",
            "revokes",
        }:
            raise ValueError("invalid proof fields")
        labels(b["event"])
        Scope(b["subject"], b["version"], b["epoch"], b["purpose"])
        if number(b["occurred"]) > number(received) or number(b["until"]) <= b["occurred"]:
            raise ValueError("invalid proof clock")
        if type(b["facts"]) is not dict:
            raise ValueError("invalid facts")
        if b["revokes"] is None:
            if not b["facts"]:
                raise ValueError("empty proof")
            for pair in b["facts"].items():
                labels(*pair)
        else:
            labels(b["revokes"])
            if b["facts"] or b["revokes"] == b["event"]:
                raise ValueError("invalid revocation")
        return b, issuer.root

    def receive(self, actor, business, packet, received, expected):
        self.work.require(actor, business, "receive")
        b, root = self._check(packet, business, received)
        with self.work._store.write(expected) as tx:
            return tx.append(
                business,
                "proof",
                key("proof", b["issuer"], b["event"]),
                received,
                {"packet": packet, "root": root},
            )

    def trusted_context(self, actor, task, epoch, *, cutoff, at):
        """A signed counterpart to legacy trusted-context, independent of card selection."""
        grant = self.work.require(actor, task.business, "observe")
        if task.workspace != self.work.name:
            raise PermissionError("cross-workspace context")
        number(epoch, 1)
        claims = []
        found = False
        for row in self.work._store.history(task.business, cutoff, at):
            if row["kind"] == "task" and row["id"] == task.id:
                found = row["data"]["task"]["input_hash"] == task.input_hash
            if row["kind"] != "proof":
                continue
            packet = row["data"]["packet"]
            if packet["body"]["purpose"] != "selection":
                continue
            body, root = self._check(packet, task.business, row["received"])
            if root != row["data"]["root"]:
                raise Conflict("changed trust root")
            if body["subject"] == task.id:
                claims.append(body)
        if not found:
            raise Conflict("no matching sealed task")
        current = [b for b in claims if b["epoch"] == epoch]
        if (
            not current
            or max(b["epoch"] for b in claims) != epoch
            or any(b["version"] != task.input_hash for b in current)
        ):
            return {"facts": {}, "conflicts": []}
        revoked = {(b["issuer"], b["revokes"]) for b in current if b["revokes"]}
        values = {field: set() for field in grant.fields & TRUSTED_FIELDS}
        for b in current:
            if (b["issuer"], b["event"]) not in revoked and b["until"] > at:
                for field in values.keys() & b["facts"].keys():
                    values[field].add(b["facts"][field])
        return {
            "facts": {k: min(v) for k, v in values.items() if len(v) == 1},
            "conflicts": sorted(k for k, v in values.items() if len(v) > 1),
        }

    def decide(self, actor, business, scope, paths, *, cutoff, at, forbidden=()):
        self.work.require(actor, business, "verify")
        if not paths or not all(paths):
            raise ValueError("a nonempty path is required")
        matches = []
        for e in self.work._store.history(business, cutoff, at):
            if e["kind"] != "proof":
                continue
            b, root = self._check(e["data"]["packet"], business, e["received"])
            if root != e["data"]["root"]:
                raise Conflict("trust root changed; use the original trust profile")
            if (b["subject"], b["purpose"]) == (scope.subject, scope.purpose):
                matches.append((e["seq"], b, root))

        def result(status, refs=(), **extra):
            return dict(status=status, used=sorted(set(refs)), cutoff=cutoff, decided_at=at, **extra)

        if not matches:
            return result("missing")
        epoch = max(b["epoch"] for _, b, _ in matches)
        if epoch != scope.epoch:
            return result("stale" if epoch > scope.epoch else "missing")
        current = [(n, b, root) for n, b, root in matches if b["epoch"] == epoch]
        versions = {b["version"] for _, b, _ in current}
        if len(versions) > 1:
            return result("conflict")
        if scope.version not in versions:
            return result("foreign-version")
        revoked = {(b["issuer"], b["revokes"]) for _, b, _ in current if b["revokes"]}
        active = [
            (n, b["facts"], r)
            for n, b, r in current
            if not b["revokes"] and (b["issuer"], b["event"]) not in revoked and at < b["until"]
        ]
        if not active:
            return result("revoked" if revoked else "expired")
        known, conflict = {}, set()
        for _, facts, _ in active:
            for k, v in facts.items():
                if known.setdefault(k, v) != v:
                    conflict.add(k)
        if any(name in conflict or known.get(name) == value for name, value in forbidden):
            return result("forbidden")
        gaps = []
        for j, path in enumerate(paths):
            missing, used = [], []
            for need in path:
                required = dict(need.fields)
                if conflict.intersection(required):
                    missing.append("conflict")
                    continue
                # Each supporting root must have signed the whole requested bundle.
                roots = {}
                for seq, facts, root in active:
                    if facts == required:
                        roots.setdefault(root, seq)
                if len(roots) < need.independent:
                    missing.append("missing")
                else:
                    used.extend(list(roots.values())[: need.independent])
            if not missing:
                return result("sufficient", used, path=j)
            gaps.append(missing)
        return result("conflict" if any("conflict" in g for g in gaps) else "missing", gaps=gaps)
