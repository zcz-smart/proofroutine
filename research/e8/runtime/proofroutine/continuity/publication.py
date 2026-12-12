"""Review one stable item against current buyer terms; allow explicit replacement only before publication."""

from hashlib import sha256
from proofroutine.contracts import Conflict, number, labels, key


class Publication:
    def __init__(self, recovery):
        self.recovery = recovery
        self.j = recovery.j

    def revise(self, actor, task, revision, edition, contract):
        self.j.require(actor, "review")
        labels(task, edition, contract)
        with self.j.write():
            current = self.latest(task)
            if current and current["revision"] > number(revision, 1):
                raise Conflict("old contract")
            self.j.put(
                "buyer",
                key("buyer", task, revision),
                dict(task=task, revision=number(revision, 1), edition=edition, contract=contract),
            )

    def latest(self, task):
        return next((r for _, _, _, r in reversed(list(self.j.rows("buyer"))) if r["task"] == task), None)

    def renew(self, actor, effect, approval, now):
        self.j.require(actor, "review")
        with self.j.write():
            row = self.j.get("dispatch", effect)
            if not row or self.j.get("attempted", effect) or self.j.get("settled", effect) or self.j.get("posting", effect):
                raise Conflict("reconcile first")
            terms = self.latest(row["task"])
            if not terms or not self.recovery.current(
                approval, effect, row["digest"], terms["edition"], terms["contract"], now
            ):
                raise Conflict("new approval required")
            self.j.put(
                "renewed",
                key("renewed", effect, approval),
                dict(effect=effect, approval=approval, **terms),
            )

    def validate(self, effect, row, raw, now):
        terms = self.latest(row["task"])
        if not terms or row["digest"] != sha256(raw).hexdigest():
            return False
        latest = next(
            (r for _, _, _, r in reversed(list(self.j.rows("renewed"))) if r["effect"] == effect), row
        )
        if any(latest[k] != v for k, v in terms.items()):
            return False
        return self.recovery.current(
            latest["approval"], effect, row["digest"], terms["edition"], terms["contract"], now
        )
