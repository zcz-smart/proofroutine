"""Protocol 1. Host-owned seal, pure operation, independent reviewer and controlled publication."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import sqlite3
from experience_core.signed_packet import signed, verifier
from proofroutine.contracts import Task, Conflict, Incompatible, labels, number, key


@dataclass(frozen=True)
class Adapter:
    domain: str
    version: int = 1
    current: bool = False
    confirmation: bool = False
    asynchronous: bool = False
    paid: bool = False

    def __post_init__(self):
        labels(self.domain)
        if type(self.version) != int or self.version != 1:
            raise Incompatible("adapter protocol")
        if any(type(x) != bool for x in (self.current, self.confirmation, self.asynchronous, self.paid)):
            raise ValueError("explicit capabilities required")

    def describe(self):
        return dict(
            **asdict(self),
            level="controlled" if self.current and self.confirmation else "read-only",
            unavailable=[
                k for k in ("current", "confirmation", "asynchronous", "paid") if not getattr(self, k)
            ]
        )


def seal(secret, task, operation, contract, deadline):
    if task.legacy:
        raise Incompatible("legacy input")
    labels(operation, contract)
    return signed(
        secret,
        dict(
            protocol=1,
            task=asdict(task),
            operation=operation,
            contract=contract,
            deadline=number(deadline, 1),
        ),
    )


class Service:
    def __init__(self, adapter, journal, issuer, reviewer, operations, verify, current=None):
        if issuer == reviewer.public_key().public_bytes_raw().hex():
            raise PermissionError("separate reviewer")
        self.spec, self.j, self.authenticate, self.reviewer = adapter, journal, verifier(issuer), reviewer
        self.operations, self.verify, self.current = dict(operations), verify, current
        if adapter.current and not callable(current):
            raise ValueError("missing proof provider")

    def _request(self, operator, assessor, ticket, raw):
        self.j.require(operator, "attempt")
        self.j.require(assessor, "review")
        m = self.authenticate(ticket)
        if (
            not m
            or type(m.get("protocol")) != int
            or m["protocol"] != 1
            or m["operation"] not in self.operations
        ):
            raise Incompatible("unknown or untrusted operation")
        t = Task(**m["task"])
        if (
            not isinstance(raw, bytes)
            or t.legacy
            or (t.workspace, t.business, t.domain, t.input_hash)
            != (self.j.store.workspace, self.j.business, self.spec.domain, sha256(raw).hexdigest())
        ):
            raise Conflict("task binding")
        return t, m

    def _saved(self, task, message, raw):
        """Return a terminal result or the last durable step. Never expose unreviewed bytes."""
        uid = task.id
        store, business = self.j.store, self.j.business
        rows = store.db.execute(
            """SELECT kind,seq,body FROM events WHERE business=? AND identity=?
               AND kind IN ('sealed','adapter_computed','adapter_held','reviewed')""",
            (business, uid),
        )
        saved = {kind: (seq, json.loads(body)["data"]) for kind, seq, body in rows}
        if not saved:
            return {"status": "missing"}, None
        if "sealed" not in saved:
            raise Conflict("missing task seal")
        seq, seal_body = saved["sealed"]
        seal_hash = key("seal", message)
        if key("seal", seal_body) != seal_hash or store.original(business, seq) != raw:
            raise Conflict("task seal changed")
        if "reviewed" in saved:
            seq, receipt = saved["reviewed"]
            out = store.original(business, seq)
            expected = dict(task=uid, seal=seal_hash, digest=sha256(out).hexdigest(),
                            contract=message["contract"])
            if ("adapter_held" in saved or not out
                    or verifier(self.reviewer.public_key().public_bytes_raw().hex())(receipt) != expected):
                raise Conflict("invalid saved review")
            return dict(status="verified", receipt=receipt, output=out), None
        if "adapter_held" in saved:
            _, decision = saved["adapter_held"]
            if decision != dict(seal=seal_hash, reason="independent_check"):
                raise Conflict("invalid saved hold")
            return dict(status="held", reason=decision["reason"]), None
        if "adapter_computed" in saved:
            seq, result = saved["adapter_computed"]
            out = store.original(business, seq)
            if not out or result != dict(seal=seal_hash, digest=sha256(out).hexdigest()):
                raise Conflict("invalid saved output")
            return {"status": "pending_review"}, out
        return {"status": "sealed"}, None

    def lookup(self, operator, assessor, ticket, raw, now):
        """Read-only history, also after expiry. This grants no publication rights."""
        task, message = self._request(operator, assessor, ticket, raw)
        result, _ = self._saved(task, message, raw)
        return result | {"expired": number(now) >= number(message["deadline"])}

    def process(self, operator, assessor, ticket, raw, now):
        t, m = self._request(operator, assessor, ticket, raw)
        if number(now) >= number(m["deadline"]):
            raise Conflict("expired task")
        result, _ = self._saved(t, m, raw)
        if result["status"] in ("verified", "held"):
            return result
        try:
            return self._resume(t, m, raw, result["status"])
        except sqlite3.OperationalError as error:
            # A concurrent writer can outlive the connection's busy timeout.
            # Report only the committed state of this exact request.
            if getattr(error, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY:
                raise
            progress, _ = self._saved(t, m, raw)
            if progress["status"] == "missing":
                raise
            return progress

    def _resume(self, t, m, raw, status):
        if status == "missing":
            with self.j.write(latest=True):
                self.j.put("sealed", t.id, m, blob=raw)
        # Each stage re-reads under SQLite's writer lock. Exceptions roll back
        # only that stage, so an interrupted review never reruns a saved operation.
        seal_hash = key("seal", m)
        hold = dict(status="held", reason="independent_check")
        with self.j.write(latest=True):
            result, _ = self._saved(t, m, raw)
            if result["status"] == "sealed":
                out = self.operations[m["operation"]](raw)
                if not isinstance(out, bytes) or not out:
                    self.j.put("adapter_held", t.id, dict(seal=seal_hash, reason=hold["reason"]))
                    return hold
                self.j.put("adapter_computed", t.id,
                           dict(seal=seal_hash, digest=sha256(out).hexdigest()), blob=out)
            elif result["status"] != "pending_review":
                return result
        with self.j.write(latest=True):
            result, out = self._saved(t, m, raw)
            if result["status"] != "pending_review":
                return result
            if self.verify(t, m["contract"], out) is not True:
                self.j.put("adapter_held", t.id, dict(seal=seal_hash, reason=hold["reason"]))
                return hold
            receipt = signed(
                self.reviewer,
                dict(task=t.id, seal=seal_hash, digest=sha256(out).hexdigest(), contract=m["contract"]),
            )
            self.j.put("reviewed", t.id, receipt, blob=out)
        return dict(status="verified", receipt=receipt, output=out)

    def stage(self, desk, receipt, out, now):
        if desk.j is not self.j or self.spec.describe()["level"] != "controlled":
            raise PermissionError("read-only")
        uid = receipt["body"]["task"]
        m = self.j.get("sealed", uid)
        if (
            not m
            or m["task"]["domain"] != self.spec.domain
            or receipt != self.j.get("reviewed", uid)
            or not verifier(self.reviewer.public_key().public_bytes_raw().hex())(receipt)
            or sha256(out).hexdigest() != receipt["body"]["digest"]
        ):
            raise Conflict("unverified output")
        if number(now) >= m["deadline"] or not self.current(m, now):
            raise Conflict("evidence not current")
        return desk.stage(
            uid,
            "whole",
            out,
            0,
            0,
            "free",
            m["contract"],
            str(m["task"]["revision"]),
            key("approval", receipt),
            m["deadline"],
        )

    def validate(self, effect, row, raw, now):
        m = self.j.get("sealed", row["task"])
        r = self.j.get("reviewed", row["task"])
        return bool(
            self.spec.confirmation
            and self.spec.current
            and m
            and r
            and row["approval"] == key("approval", r)
            and m["task"]["domain"] == self.spec.domain
            and m["operation"] in self.operations
            and verifier(self.reviewer.public_key().public_bytes_raw().hex())(r)
            and row["contract"] == m["contract"]
            and m["deadline"] > number(now)
            and effect == Task(**m["task"]).effect("send", "whole")
            and r["body"]["digest"] == sha256(raw).hexdigest()
            and self.verify(Task(**m["task"]), m["contract"], raw) is True
            and self.current(m, now)
        )
