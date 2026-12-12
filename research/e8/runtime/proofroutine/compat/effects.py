"""Host-only controlled receiver protocol. No network transport or credentials."""

from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Protocol

from proofroutine.audit import Audit
from proofroutine.contracts import Conflict, Operation, key, labels, number
from .ledger import event

SEND = Operation("send", 1, ("confirmed_task", "body", "reservation"), "receipt", "external", "reconcile")


@dataclass(frozen=True)
class Capabilities:
    name: str
    query: bool
    idempotent: bool

    def __post_init__(self):
        labels(self.name)
        if type(self.query) is not bool or type(self.idempotent) is not bool:
            raise ValueError("explicit receiver guarantees required")


@dataclass(frozen=True)
class Receipt:
    effect: str
    digest: str
    amount: int
    reference: str


class Receiver(Protocol):
    capabilities: Capabilities

    def query(self, effect: str) -> Receipt | None: ...
    def send(self, effect: str, body: bytes) -> Receipt: ...


def cost(store, business, identity, task, kind, unit, amount, reservation=None):
    event(
        store,
        business,
        "cost",
        identity,
        dict(kind=kind, unit=unit, amount=amount, reservation=reservation, shared_by=[task]),
    )


class Outbox:
    """Use inside the workspace lease. One immutable request per confirmed task."""

    def __init__(self, log, business):
        self.store, self.business = log.store, business
        self.require = lambda action: log.authorize(business, action)

    def limit(self, unit, amount):
        self.require("configure")
        labels(unit)
        with self.store.write(self.store.revision):
            event(self.store, self.business, "limit", unit, {"amount": number(amount)})

    def balance(self):
        self.require("explain")
        return Audit._totals(self.store.history(self.business, self.store.revision, 2**63 - 1))

    def _read(self, kind, identity):
        row = self.store.db.execute(
            "SELECT body FROM events WHERE business=? AND kind=? AND identity=?",
            (self.business, kind, identity),
        ).fetchone()
        return json.loads(row[0])["data"] if row else None

    def pending(self):
        self.require("explain")
        rows = self.store.db.execute(
            """SELECT identity FROM events WHERE kind='dispatch' AND business=?
                EXCEPT SELECT identity FROM events WHERE kind='settled' AND business=?""",
            (self.business, self.business),
        )
        return [{"effect": i, **self._read("dispatch", i)} for i, in rows]

    def submit(self, task, body, receiver, unit, quote):
        self.require("publish")
        self.require("pay")
        labels(unit, task)
        number(quote, 1)
        if not isinstance(body, bytes) or not body or not self._read("confirmed", task):
            raise Conflict("confirmed task and immutable body required")
        cap = receiver.capabilities
        if not isinstance(cap, Capabilities):
            raise ValueError("missing receiver capabilities")
        effect = key("effect", task, "send", "whole")
        reserve = key("reserve", effect)
        digest = sha256(body).hexdigest()
        request = dict(
            task=task,
            digest=digest,
            receiver=cap.name,
            idempotent=cap.idempotent,
            query=cap.query,
            unit=unit,
            quote=quote,
        )
        previous = self._read("dispatch", effect)
        unknown = dict(status="reconcile", reason="unknown_effect", effect=effect)
        if previous:
            if previous != request:
                raise Conflict("changed dispatch")
            settled = self._read("settled", effect)
            if settled:
                return settled | {"replay": True}
        else:
            with self.store.write(self.store.revision):
                if self.balance()["available"].get(unit, 0) < quote:
                    return dict(status="held", reason="budget_exhausted")
                cost(self.store, self.business, reserve, task, "reserve", unit, quote)
                event(self.store, self.business, "dispatch", effect, request, blob=body)
        try:
            receipt = None
            if previous:
                if not cap.query:
                    return unknown
                receipt = receiver.query(effect)
                if receipt is None and not cap.idempotent:
                    return unknown
            if receipt is None:
                self.require("publish")
                self.require("pay")
                receipt = receiver.send(effect, body)
        except OSError:
            return unknown
        if not (
            isinstance(receipt, Receipt)
            and receipt.effect == effect
            and receipt.digest == digest
            and type(receipt.amount) is int
            and 0 <= receipt.amount <= quote
            and isinstance(receipt.reference, str)
            and receipt.reference.strip()
        ):
            return unknown | {"reason": "unbound_receipt"}
        self.require("receive")
        answer = dict(
            status="confirmed",
            effect=effect,
            reference=receipt.reference,
            amount=receipt.amount,
            unit=unit,
        )
        with self.store.write(self.store.revision):
            event(self.store, self.business, "settled", effect, answer)
            cost(
                self.store,
                self.business,
                key("paid", effect),
                task,
                "paid",
                unit,
                receipt.amount,
                reserve,
            )
            self.balance()
        return answer
