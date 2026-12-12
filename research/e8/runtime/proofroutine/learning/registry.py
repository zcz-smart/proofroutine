"""Host-owned learning journal. Only assessed, version-bound proposals can become active."""

from collections import Counter
import json
from time import time_ns

from experience_core.signed_packet import verifier
from proofroutine.compat.ledger import event
from proofroutine.contracts import Conflict, key, labels, number

TYPES = {
    "ranking": {"positive": 2, "negative": 1},
    "condition": {"positive": 2, "negative": 1, "old": 1},
    "workflow": {"failure": 2, "confirm": 2, "outside": 1, "ambiguous": 1},
    "branch": {"positive": 2, "near": 1, "old": 1},
    "evidence": {"positive": 2, "missing": 1, "conflict": 1, "old": 1},
}


def coverage(kind, rows, excluded=()):
    if kind not in TYPES or not isinstance(rows, list):
        return "rejected", "unsupported_review"
    if kind == "workflow" and len(rows) > 32:
        return "rejected", "example_limit"
    seen, assets, origins = set(), set(), set(excluded)
    counts = Counter()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"case", "origin", "asset", "label", "passed"}:
            return "rejected", "unbound_example"
        if not all(isinstance(row[f], str) and row[f] for f in ("case", "origin", "asset", "label")):
            return "rejected", "unbound_example"
        if (
            row["case"] in seen
            or row["asset"] in assets
            or row["asset"] in excluded
            or row["origin"] in origins
        ):
            return "rejected", "duplicate_or_derived"
        if row["passed"] is not True or row["label"] not in TYPES[kind]:
            return "rejected", "independent_check_failed"
        seen.add(row["case"])
        assets.add(row["asset"])
        origins.add(row["origin"])
        counts[row["label"]] += 1
    if any(counts[k] < n for k, n in TYPES[kind].items()):
        return "pending", "insufficient_coverage"
    return "passed", "independent_verification"


class _Eligibility:
    """Read approval history from the caller's transaction, including CSV projections."""
    def __init__(self, db, business, clock):
        self.db, self.business, self.clock = db, business, clock

    def _get(self, kind, identity):
        row = self.db.execute(
            "SELECT body FROM events WHERE business=? AND kind=? AND identity=?",
            (self.business, kind, identity),
        ).fetchone()
        return json.loads(row[0])["data"] if row else None

    def _latest(self, track):
        row = self.db.execute(
            """SELECT body FROM events WHERE business=? AND kind='activation'
               AND json_extract(body,'$.data.track')=? ORDER BY seq DESC LIMIT 1""",
            (self.business, track),
        ).fetchone()
        return json.loads(row[0])["data"]["version"] if row else None

    def _valid(self, version):
        now = number(self.clock())
        seen = set()
        while version:
            if version in seen or self._get("withdrawn", version):
                return False
            seen.add(version)
            record = self._get("version", version)
            if not record or self._get("invalidated", record["proposal"]):
                return False
            gate = self._get("qualification", record["review"])
            if (not gate or gate["status"] != "passed" or gate["proposal"] != record["proposal"]
                    or now >= gate["expires"] or key("qualification", gate) != record["review"]):
                return False
            if record["track"] == "release-gate" and gate.get("release_controls") != 2:
                return False
            version = record["depends"]
        return True

    def _active(self, track):
        version = self._latest(track)
        return version if version and self._valid(version) else None


class Registry(_Eligibility):
    """Bound by a trusted host to one business, policy, independent verifier and clock."""

    def __init__(self, store, business, policy, authority, *, frozen=False, clock=time_ns, preview=None):
        labels(business)
        super().__init__(store.db, business, clock)
        self.store, self.policy = store, policy
        self.verify = verifier(authority)
        self.frozen = frozen
        self._preview = preview
        self.scope = key("learning-v1", store.workspace, business)
        with store.write(store.revision):
            event(store, business, "learning_authority", self.scope, {"key": authority})

    def require(self, actor, right):
        self.policy.require(actor, self.store.workspace, self.business, right)
        if self.frozen and right in {"propose", "review", "activate"}:
            raise PermissionError("frozen learning journal")

    def _put(self, kind, identity, data):
        return event(self.store, self.business, kind, identity, data)

    def current(self, actor, track):
        self.require(actor, "observe")
        version = self._active(track)
        if not version:
            return None
        return self._get("version", version) | {"version": version}

    def history(self, actor, version):
        self.require(actor, "observe")
        return self._get("version", version)

    def intake(self, actor, delivery):
        """Recover a committed B result only. No caller-supplied result or buyer answer."""
        self.require(actor, "observe")
        if self.frozen:
            return None
        self.require(actor, "propose")
        raw = self.store.db.execute(
            """SELECT report FROM v1_deliveries
                WHERE delivery=? AND business=? AND phase='finished'""",
            (delivery, self.business),
        ).fetchone()
        if not raw:
            raise ValueError("no committed delivery")
        report = json.loads(raw[0])
        task = report["task_id"]
        if report["status"] == "accepted":
            confirm = self._get("confirmed", task)
            intent = self._get("intent", report["effect_id"])
            if (
                not confirm
                or confirm["sha256"] != report["output_sha256"]
                or not intent
                or intent["report"] != report
            ):
                raise Conflict("unconfirmed receipt")
        elif self._get("held", task) != report:
            raise Conflict("missing verification")
        decision = report["decision"]
        attempts = decision["attempts"]
        record = dict(
            actor=actor,
            task=task,
            delivery=delivery,
            domain=report["domain"],
            origin=report.get("source_sha256", report["input_sha256"]),
            asset=report["input_sha256"],
            method=report.get("winner"),
            condition=decision["condition"],
            steps=attempts,
            first_failure=next((a for a in attempts if a["status"] == "rejected"), None),
            first_success=next((a for a in attempts if a["status"] == "accepted"), None),
            negatives=[
                c["card_id"]
                for c in decision["cards"]
                if "new_counterexample" in c or "observed_counterexample" in c
            ],
            evidence=report["independent_evidence"],
            reason=report["reason"],
        )
        with self.store.write(self.store.revision):
            if not self._get("learning_input", task):
                self._put("learning_input", task, record)
        return self._get("learning_input", task)

    def _propose(self, actor, kind, track, method, origins, provenance):
        self.require(actor, "propose")
        labels(track, *origins)
        if kind not in TYPES or not method or not origins or len(origins) != len(set(origins)):
            raise ValueError("invalid proposal sources")
        base = self._latest(track)
        record = dict(
            scope=self.scope,
            actor=actor,
            kind=kind,
            track=track,
            base=base,
            depends=base if provenance.get("inherits") else None,
            method=method,
            origins=sorted(origins),
            provenance=provenance,
        )
        proposal = key("proposal", record)
        with self.store.write(self.store.revision):
            self._put("proposal", proposal, record)
        return proposal

    def _review(self, actor, proposal, rows, expires, proof, *, error=None):
        self.require(actor, "review")
        item = self._get("proposal", proposal)
        if not item or actor == item["actor"]:
            raise PermissionError("independent reviewer required")
        status, reason = coverage(item["kind"], rows, item["origins"])
        if self._get("invalidated", proposal):
            status, reason = "rejected", "unresolved_counterexample"
        if error:
            status, reason = "rejected", error
        if number(expires) <= self.clock():
            status, reason = "rejected", "expired"
        record = dict(
            actor=actor,
            proposal=proposal,
            status=status,
            reason=reason,
            expires=expires,
            proof=proof,
            rows=rows,
            base=item["base"],
            method_hash=key("method", item["method"]),
        )
        if item["track"] == "release-gate" and status == "passed":
            if not any(p.get("corrected") for p in proof):
                raise Conflict("missing independently verified correction")
            record["release_controls"] = 2
        stamp = key("qualification", record)
        with self.store.write(self.store.revision):
            self._put("qualification", stamp, record)
            if status == "rejected" and reason in (
                "contradiction",
                "failed_control",
                "independent_check_failed",
            ):
                self._put("invalidated", proposal, {"proposal": proposal})
            if status == "passed":
                self._put("staged", stamp, {"proposal": proposal, "proof": key("evidence", proof)})
        return dict(status=status, reason=reason, review=stamp, proposal=proposal)

    def activate(self, actor, stamp):
        return self._activate(actor, stamp)

    def _activate(self, actor, stamp, project=None):
        self.require(actor, "activate")
        with self.store.write(self.store.revision):
            gate = self._get("qualification", stamp)
            stage = self._get("staged", stamp)
            if not gate or not stage or key("qualification", gate) != stamp or gate["status"] != "passed":
                raise Conflict("not staged")
            proposal = stage["proposal"]
            item = self._get("proposal", proposal)
            if (
                not item
                or proposal != gate["proposal"]
                or key("proposal", item) != proposal
                or key("method", item["method"]) != gate["method_hash"]
                or stage["proof"] != key("evidence", gate["proof"])
            ):
                raise Conflict("proposal or evidence changed")
            if actor in (item["actor"], gate["actor"]):
                raise PermissionError("activation requires a separate principal")
            if item["track"] == "release-gate" and gate.get("release_controls") != 2:
                raise Conflict("release branch requires requalification")
            if self._get("activation", stamp):
                version = self._get("activation", stamp)["version"]
                if version != self._active(item["track"]):
                    raise Conflict("approval no longer active")
                return version
            if item["track"] == "csv-conditions" and project is None:
                raise Conflict("condition projection required")
            if (
                self.clock() >= gate["expires"]
                or self._get("invalidated", proposal)
                or item["base"] != self._latest(item["track"])
                or not self._valid(item["depends"])
            ):
                raise Conflict("expired or stale predecessor")
            method = item["method"]
            if project:
                method = project(method)
                if not method:
                    raise Conflict("empty activation projection")
            version = key("version", self.scope, stamp)
            self._put(
                "version",
                version,
                dict(
                    track=item["track"],
                    base=item["base"],
                    depends=item["depends"],
                    method=method,
                    kind=item["kind"],
                    review=stamp,
                    proposal=proposal,
                ),
            )
            self._put("activation", stamp, dict(actor=actor, track=item["track"], version=version))
            return version

    def withdraw(self, actor, version, reason):
        self.policy.require(actor, self.store.workspace, self.business, "review")
        labels(reason)
        with self.store.write(self.store.revision):
            if not self._get("version", version):
                raise Conflict("unknown version")
            self._put("withdrawn", version, dict(actor=actor, reason=reason))

    def _trial_allowed(self, proposal):
        item = self._get("proposal", proposal)
        if (not item or self._get("invalidated", proposal)
                or item["base"] != self._latest(item["track"]) or not self._valid(item["depends"])):
            return False
        # Unassessed proposals can be previewed. Never reuse a token to evade a later denial.
        row = self.db.execute(
            """SELECT body FROM events WHERE business=? AND kind='qualification'
               AND json_extract(body,'$.data.proposal')=? ORDER BY seq DESC LIMIT 1""",
            (self.business, proposal),
        ).fetchone()
        if not row:
            return True
        decision = json.loads(row[0])["data"]
        return decision["status"] != "rejected" and self.clock() < decision["expires"]

    def permit(self, actor, proposal, task, expires):
        self.require(actor, "review")
        labels(task)
        token = key("single_trial", self.scope, proposal, task)
        with self.store.write(self.store.revision):
            if number(expires) <= self.clock() or not self._trial_allowed(proposal):
                raise Conflict("invalid trial")
            self._put(
                "trial_permission",
                token,
                dict(actor=actor, proposal=proposal, task=task, expires=expires),
            )
        return token

    def trial(self, actor, token, task):
        self.require(actor, "attempt")
        with self.store.write(self.store.revision):
            grant = self._get("trial_permission", token)
            if (
                self.frozen
                or self._preview is None
                or not grant
                or grant["task"] != task
                or self.clock() >= grant["expires"]
                or not self._trial_allowed(grant["proposal"])
                or self._get("spent", token)
            ):
                raise Conflict("invalid or spent permission")
            self._put("spent", token, dict(task=task, actor=actor))
        # The bound host supplies a pure evaluator. There is no publication token here.
        product = self._preview(task, self._get("proposal", grant["proposal"])["method"])
        with self.store.write(self.store.revision):
            if self.clock() >= grant["expires"] or not self._trial_allowed(grant["proposal"]):
                raise Conflict("trial no longer valid")
            self._put("preview", token, dict(task=task, digest=key("preview", product)))
        return dict(status="pending_verification", product=product)
