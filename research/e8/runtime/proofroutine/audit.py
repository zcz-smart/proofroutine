"""Time-sliced decision replay. Money in integer minor units, elapsed time in ns."""

from collections import Counter
from .contracts import Conflict, key, labels, number, Failure

KINDS = {"paid", "elapsed_ns", "estimate", "simulation", "reserve", "release"}
REASONS = {e.value for e in Failure} | {"baseline", "verified", "fallback", "insufficient"}


class Audit:
    def __init__(self, work):
        self.work = work

    def limit(self, actor, business, unit, amount, received, expected):
        self.work.require(actor, business, "configure")
        labels(unit)
        with self.work._store.write(expected) as tx:
            return tx.append(business, "limit", unit, received, {"amount": number(amount)})

    def charge(
        self,
        actor,
        business,
        event,
        kind,
        unit,
        amount,
        received,
        expected,
        *,
        shared_by=(),
        reservation=None
    ):
        self.work.require(actor, business, "pay")
        labels(event, unit, *shared_by)
        if kind not in KINDS or (kind == "elapsed_ns" and unit != "ns"):
            raise ValueError("invalid measurement")
        if amount is not None:
            number(amount)
        if kind in {"reserve", "release"} and not amount:
            raise ValueError("positive reservation required")
        if reservation is not None:
            labels(reservation)
            if kind not in {"release", "paid"}:
                raise ValueError("unexpected settlement")
        if kind == "release" and not reservation:
            raise ValueError("missing reservation")
        with self.work._store.write(expected) as tx:
            seq = tx.append(
                business,
                "cost",
                event,
                received,
                dict(
                    kind=kind,
                    unit=unit,
                    amount=amount,
                    reservation=reservation,
                    shared_by=sorted(set(shared_by)),
                ),
            )
            # A duplicate event is a no-op. Recompute from the same transaction before committing.
            self._totals(tx.history(business, tx.revision, 2**63 - 1))
            return seq

    @staticmethod
    def _totals(rows):
        limits, pending, unknown = {}, {}, []
        sums = Counter()
        for e in rows:
            d = e["data"]
            if e["kind"] == "limit":
                limits[e["id"]] = d["amount"]
            if e["kind"] != "cost":
                continue
            k, u, n = d["kind"], d["unit"], d["amount"]
            if n is None:
                unknown.append({"kind": k, "unit": u, "seq": e["seq"]})
                continue
            if k == "reserve":
                pending[e["id"]] = (u, n)
            elif d["reservation"]:
                item = pending.pop(d["reservation"], None)
                if not item or item[0] != u or n > item[1] or k == "release" and n != item[1]:
                    raise Conflict("reservation missing or changed")
            if k not in ("reserve", "release"):
                sums[k, u] += n
        reserved = Counter()
        for u, amount in pending.values():
            reserved[u] += amount
        remaining = {u: n - sums["paid", u] - reserved[u] for u, n in limits.items()}
        charged = {u for (k, u), value in sums.items() if k == "paid" and value}
        if any(n < 0 for n in remaining.values()) or (charged | set(reserved)) - limits.keys():
            raise Conflict("outside authorized budget")
        return {
            "totals": [dict(kind=k, unit=u, amount=v) for (k, u), v in sorted(sums.items())],
            "unknown": unknown,
            "reserved": dict(reserved),
            "available": remaining,
        }

    def record(self, actor, task, attempt, arm, method, reason, basis, cutoff, at, expected):
        if task.workspace != self.work.name:
            raise PermissionError("foreign task")
        self.work.require(actor, task.business, "attempt")
        if arm not in ("baseline", "candidate") or reason not in REASONS:
            raise ValueError("unrecognized decision")
        labels(method)
        number(at)
        identity = key("decision", task.attempt(attempt), arm)
        with self.work._store.write(expected) as tx:
            visible = {r["seq"]: r for r in tx.history(task.business, cutoff, at)}
            refs = [number(x, 1) for x in basis]
            if not any(
                r["kind"] == "task"
                and r["id"] == task.id
                and r["data"]["task"]["input_hash"] == task.input_hash
                for r in visible.values()
            ) or any(
                x not in visible or visible[x]["kind"] not in {"task", "proof", "version"} for x in refs
            ):
                raise Conflict("invalid prior evidence")
            for ref in refs:
                r = visible[ref]
                if r["kind"] == "task" and r["id"] != task.id:
                    raise Conflict("attempt references a different task")
            return tx.append(
                task.business,
                "attempt",
                identity,
                at,
                dict(
                    task=task.id,
                    attempt=attempt,
                    arm=arm,
                    method=method,
                    reason=reason,
                    basis=refs,
                    cutoff=cutoff,
                ),
            )

    def replay(self, actor, business, cutoff, until):
        self.work.require(actor, business, "explain")
        rows = list(self.work._store.history(business, cutoff, until))
        # Export only controlled metadata. In particular no raw signatures, input hashes or answers.
        decisions = []
        for row in rows:
            if row["kind"] != "attempt":
                continue
            d = row["data"]
            decisions.append(
                dict(
                    seq=row["seq"],
                    at=row["received"],
                    arm=d["arm"],
                    attempt=d["attempt"],
                    reason=d["reason"],
                    basis=d["basis"],
                    cutoff=d["cutoff"],
                    method_ref=key("method", d["method"]),
                )
            )
        return dict(decisions=decisions, costs=self._totals(rows))
