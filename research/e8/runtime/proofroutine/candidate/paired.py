"""Offline evaluator. The recorder owns no dispatch handle. Grade only after the pair is sealed."""

from collections import Counter
from proofroutine.contracts import key, number, labels, Conflict
from proofroutine.continuity.finance import Account

ARMS = ("baseline", "candidate")
FIELDS = {"status", "choice", "product", "elapsed_ns", "attempts", "queries", "ready_at"}
METERS = {"estimate", "simulation", "elapsed_ns"}
OBSERVATIONS = {"arrival", "pair", "grade", "sample", "policy"}


def prohibited(row):
    """Default deny unknown event types. A refund never erases an earlier effect."""
    if row["kind"] == "cost":
        data = row["data"]
        return data["kind"] not in METERS or data.get("reservation") is not None
    return row["kind"] not in OBSERVATIONS


class PairedAudit:
    def __init__(self, j, *, signers=None):
        self.j = j
        self.signers = dict(signers or {})
        if signers is not None and (set(signers) != set(ARMS) or len(set(signers.values())) != 2):
            raise Conflict("distinct arm signers required")

    def observe(self, actor, uid, source, edition, first_seen, *, baseline=False, ordinal=None):
        self.j.require(actor, "receive")
        labels(uid, source, edition)
        family = key("origin", source, edition)
        with self.j.write():
            data = dict(family=family, first_seen=number(first_seen), baseline=baseline)
            if ordinal is not None:
                data["ordinal"] = number(ordinal, 1)
            self.j.put("arrival", uid, data)
        return family

    def pair(self, actor, uid, baseline, candidate, deadline):
        """Each arm supplies its actual frozen inputs, budget and pre-decision state digest."""
        self.j.require(actor, "attempt")
        arrival = self.j.get("arrival", uid)
        if not arrival or arrival["baseline"]:
            raise Conflict("not a new arrival")
        if deadline is not None:
            number(deadline)
        required = {"context", "result", "commitment"} if self.signers else {"context", "result"}
        if not baseline or set(baseline) != required:
            raise Conflict("baseline required")
        ctx = baseline["context"]
        if set(ctx) != {"input", "budget", "cache", "approvals", "negative", "as_of"}:
            raise Conflict("weak control")
        labels(ctx["input"], ctx["cache"], ctx["approvals"], ctx["negative"])
        if number(ctx["as_of"]) < arrival["first_seen"]:
            raise Conflict("future arrival")
        arms, commitments = {}, {}
        for arm, row in zip(ARMS, (baseline, candidate)):
            if row is None:
                arms[arm] = None
                continue
            other = row["context"]
            if set(row) != required or set(other) != set(ctx):
                raise Conflict("unmatched pair")
            if self.signers:
                from experience_core.signed_packet import verifier
                signed = verifier(self.signers[arm])(row["commitment"])
                expected = dict(arm=arm, uid=uid, ordinal=arrival.get("ordinal"), context=other,
                                deadline=deadline)
                if (not arrival.get("ordinal") or signed != expected
                        or number(other["as_of"]) < arrival["first_seen"]):
                    raise Conflict("unbound decision")
                commitments[arm] = dict(issuer=self.signers[arm], packet=row["commitment"])
            if (other | {"as_of": ctx["as_of"]} if self.signers else other) != ctx:
                raise Conflict("unmatched pair")
            result = row["result"]
            number(row["context"]["budget"])
            number(row["context"]["as_of"])
            if set(result) != FIELDS or number(result["queries"]) > number(ctx["budget"]):
                raise Conflict("budget or unsupported output")
            if number(result["ready_at"]) < other["as_of"]:
                raise Conflict("result before observation")
            number(result["elapsed_ns"])
            number(result["attempts"])
            arms[arm] = result
        with self.j.write():
            self.j.put("pair", uid, dict(context=ctx, arms=arms, deadline=deadline,
                                        commitments=commitments))

    def grade(self, actor, uid, status, product, at):
        self.j.require(actor, "grade")
        pair = self.j.get("pair", uid)
        if not pair or number(at) < max(a["ready_at"] for a in pair["arms"].values() if a):
            raise Conflict("premature grade")
        with self.j.write():
            self.j.put("grade", uid, dict(status=status, product=product, at=at))

    def measure(self, actor, reference, kind, unit, amount, orders, arm):
        self.j.require(actor, "meter")
        if kind not in METERS or arm not in (*ARMS, "shared"):
            raise Conflict("invalid meter")
        if kind == "elapsed_ns" and unit != "ns":
            raise Conflict("unit")
        if amount is not None:
            number(amount)
        labels(unit, reference, *orders)
        if not orders or any(not self.j.get("arrival", u) for u in orders):
            raise Conflict("unbound cost")
        with self.j.write():
            self.j.put(
                "cost",
                key("meter", reference),
                dict(
                    kind=kind,
                    unit=unit,
                    amount=amount,
                    reservation=None,
                    shared_by=sorted(set(orders)),
                    arm=arm,
                ),
            )

    def report(self, actor, cutoff):
        self.j.require(actor, "explain")
        rows = list(self.j.store.history(self.j.business, cutoff, 2**63 - 1))
        index = {(r["kind"], r["id"]): r["data"] for r in rows}
        seen = set()
        arrivals = []
        count = Counter()
        totals = {k: Counter() for k in ARMS}
        for r in rows:
            if r["kind"] != "arrival":
                continue
            uid, d = r["id"], r["data"]
            phase = "repeat" if d["family"] in seen else "baseline" if d["baseline"] else "new"
            seen.add(d["family"])
            count[phase] += 1
            pair = index.get(("pair", uid))
            truth = index.get(("grade", uid))
            item = dict(id=uid, phase=phase, arrival=d, pair=pair, grade=truth)
            arrivals.append(item)
            if phase != "new":
                continue
            if not truth:
                count["unknown_truth"] += 1
            if not pair or not all(pair["arms"].values()):
                count["unpaired"] += 1
                continue
            a, b = pair["arms"].values()
            count["paired"] += 1
            count["changed"] += int(a["choice"] != b["choice"])
            count["opportunities"] += int(a["attempts"] > 1 or a["status"] != "accepted")
            for name, arm in pair["arms"].items():
                timed = pair["deadline"] is not None
                late = timed and arm["ready_at"] >= pair["deadline"]
                t = totals[name]
                t.update({k: arm[k] for k in ("elapsed_ns", "attempts", "queries")})
                t["late"] += int(late)
                t["untimed"] += int(not timed)
                t["timed"] += int(timed)
                if truth:
                    ok = (truth["status"], truth["product"]) == (arm["status"], arm["product"])
                    t["content_correct"] += int(ok)
                    t["correct"] += int(ok and timed and not late)
                    t["wrong"] += int(not ok)
        from proofroutine.audit import Audit

        costs = Audit._totals(rows)
        if cutoff == self.j.store.revision:
            current = Account(self.j).balance()
            if any(current[k] != v for k, v in costs.items()):
                raise Conflict("cost mismatch")
        return dict(
            cutoff=cutoff,
            counts=dict(count),
            arms={k: dict(v) for k, v in totals.items()},
            rows=arrivals,
            costs=costs,
            meters=[r for r in rows if r["kind"] in ("cost", "refund")],
            isolated=self.j.store.workspace.startswith("shadow/") and self.j.guard is None,
            prohibited=[r["seq"] for r in rows if prohibited(r)],
            external_observation=None,
        )
