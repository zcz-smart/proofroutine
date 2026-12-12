"""A-compatible gross authorization. Refund postings reduce net spend, never expand gross authority."""

from collections import Counter
from proofroutine.audit import Audit
from proofroutine.contracts import Conflict, key, labels, number


class Account:
    def __init__(self, j):
        self.j = j

    def limit(self, actor, unit, amount):
        self.j.require(actor, "configure")
        labels(unit)
        with self.j.write():
            self.j.put("limit", unit, dict(amount=number(amount)))

    def balance(self):
        totals = Audit._totals(
            dict(seq=seq, kind=k, id=u, data=d) for seq, k, u, d in self.j.rows("limit", "cost")
        )
        refunds = Counter()
        for _, _, _, r in self.j.rows("refund"):
            refunds[r["unit"]] += r["amount"]
        gross = {r["unit"]: r["amount"] for r in totals["totals"] if r["kind"] == "paid"}
        return totals | dict(refunds=dict(refunds), net={k: v - refunds[k] for k, v in gross.items()})

    def _cost(self, uid, kind, terms, n):
        self.j.put(
            "cost",
            key(kind, uid),
            dict(
                kind=kind,
                unit=terms["unit"],
                amount=n,
                reservation=None if kind == "reserve" else key("reserve", uid),
                shared_by=terms["shared_by"],
            ),
        )

    def reserve(self, uid, body, unit, price, ceiling, mode, shared_by):
        """Trusted coordinator only. Same transaction as the dispatch or prediction."""
        if self.j.store.workspace.startswith("shadow/"):
            raise PermissionError("shadow effects forbidden")
        if not shared_by or mode not in ("request", "valid-reply", "buyer-confirmed"):
            raise Conflict("terms")
        labels(unit, uid, *shared_by)
        if number(price) > number(ceiling):
            raise Conflict("price")
        if price and self._ambiguous_void(unit):
            raise Conflict("reconcile historical void before using budget")
        terms = dict(
            request=key("request", body),
            unit=unit,
            price=price,
            ceiling=ceiling,
            mode=mode,
            shared_by=sorted(set(shared_by)),
        )
        self.j.put("terms", uid, terms)
        if price:
            self._cost(uid, "reserve", terms, price)
        self.balance()
        return terms

    def timeout(self, actor, uid):
        self.j.require(actor, "pay")
        with self.j.write():
            if not self.j.get("terms", uid) or self.j.get("posting", uid):
                raise Conflict("not pending")
            self.j.put("timeout", uid, dict(status="reconcile"))

    def book(self, actor, slot, uid, body, price, ceiling, unit, mode, shared_by, now, expires):
        self.j.require(actor, "pay")
        if number(now) >= number(expires):
            raise Conflict("expired offer")
        with self.j.write():
            if self.j.get("prediction", uid):
                raise Conflict("query identity already in use")
            self.j.put("capacity", slot, dict(uid=uid, expires=expires))
            self.j.put("booking", uid, dict(slot=slot))
            return self.reserve(uid, body, unit, price, ceiling, mode, shared_by)

    def post(self, uid, request, trigger, amount, reference):
        """Authenticated payment adapter only. 'void' is a definitive noncharge, never a timeout."""
        if (self.j.get("prediction", uid) or {}).get("query"):
            raise Conflict("use query reconciliation")
        row = self.j.get("dispatch", uid)
        if row:
            if row.get("batch") or trigger != "void" or self.j.get("attempted", uid) or self.j.get("settled", uid):
                raise Conflict("dispatch requires receiver reconciliation")
        self._post(uid, request, trigger, amount, reference)

    def cancelled(self, uid):
        # Includes unattempted voids from older workspaces. A legacy void after
        # attempt is ambiguous and must stay pending for manual reconciliation.
        posting = self.j.get("posting", uid)
        return bool(posting and posting["trigger"] == "void" and not self.j.get("attempted", uid))

    def _ambiguous_void(self, unit):
        return self.j.store.db.execute(
            """SELECT 1 FROM events p JOIN events a ON a.business=p.business AND a.identity=p.identity
               JOIN events t ON t.business=p.business AND t.identity=p.identity
               WHERE p.business=? AND p.kind='posting' AND a.kind='attempted' AND t.kind='terms'
               AND json_extract(p.body,'$.data.trigger')='void'
               AND json_extract(t.body,'$.data.unit')=? LIMIT 1""",
            (self.j.business, unit),
        ).fetchone() is not None

    def authorized(self, uid, row):
        """Recheck the exact, still-open reservation under the dispatch write lock."""
        terms = self.j.get("terms", uid)
        if not terms or self.j.get("posting", uid):
            return False
        if (
            terms["mode"] != "buyer-confirmed"
            or terms["request"] != key("request", row)
            or terms["unit"] != row["unit"]
            or terms["price"] != row["quote"]
        ):
            return False
        return self.funded(uid, terms)

    def funded(self, uid, terms):
        if self.j.get("posting", uid):
            return False
        if not terms["price"]:
            return True
        reserve = self.j.get("cost", key("reserve", uid))
        return bool(
            reserve and reserve["kind"] == "reserve"
            and not self._ambiguous_void(terms["unit"])
            and (reserve["unit"], reserve["amount"]) == (terms["unit"], terms["price"])
            and not self.j.get("cost", key("release", uid))
            and not self.j.get("cost", key("paid", uid))
        )

    def _post(self, uid, request, trigger, amount, reference):
        if self.j.store.workspace.startswith("shadow/"):
            raise PermissionError("shadow effects forbidden")
        terms = self.j.get("terms", uid)
        labels(reference)
        number(amount)
        if not terms or terms["request"] != request or trigger not in (terms["mode"], "void"):
            raise Conflict("unbound settlement")
        if amount > terms["price"] or trigger == "void" and amount:
            raise Conflict("charge")
        self.j.put("transaction", reference, dict(uid=uid))
        self.j.put("posting", uid, dict(reference=reference, amount=amount, trigger=trigger))
        if terms["price"]:
            self._cost(uid, "paid" if amount else "release", terms, amount or terms["price"])

    def settle(self, actor, uid, body, trigger, amount, reference):
        self.j.require(actor, "pay")
        with self.j.write():
            self.post(uid, key("request", body), trigger, amount, reference)

    def settle_query(self, actor, uid, offer, trigger, amount, reference, *, occurred_at):
        """Record a verified supplier receipt, using the event time, not the callback time."""
        from dataclasses import asdict
        self.j.require(actor, "pay")
        when = number(occurred_at)
        with self.j.write(latest=True):
            query = (self.j.get("prediction", uid) or {}).get("query")
            started = self.j.get("query_started", uid)
            if not started and trigger == "void" and self.j.get("timeout", uid) and query:
                started = dict(at=self.j.get("prediction", uid)["at"], request=query["request"])
            if (not query or not started or when < started["at"]
                    or started["request"] != query["request"]
                    or key("request", asdict(offer)) != query["request"]
                    or key("terms", self.j.get("terms", uid)) != query["terms"]):
                raise Conflict("missing or changed query claim")
            if trigger != "void" and when >= min(query["deadline"], query["expires"]):
                raise Conflict("late query event requires reconciliation")
            self.j.put("query_receipt", uid, dict(reference=reference, occurred_at=when))
            self._post(uid, query["request"], trigger, amount, reference)

    def refund(self, actor, uid, reference, amount):
        self.j.require(actor, "pay")
        with self.j.write():
            row = self.j.get("posting", uid)
            if not row:
                raise Conflict("unpaid")
            self.j.put(
                "refund",
                reference,
                dict(uid=uid, unit=self.j.get("terms", uid)["unit"], amount=number(amount, 1)),
            )
            if (
                sum(r["amount"] for _, _, _, r in self.j.rows("refund") if r["uid"] == uid)
                > row["amount"]
            ):
                raise Conflict("over-refund")
