"""Authoritative events survive method rollback. Slots are AND, independent sources within a slot are OR."""

from collections import defaultdict
from experience_core.signed_packet import verifier
from proofroutine.learning.gate import load_book
from proofroutine.learning.bridges import eligible, live_binding
from proofroutine.contracts import key, number, labels, Conflict


def frozen_cards(owner, manifest):
    body = verifier(owner)(manifest)
    if not body or body.get("interpreter") != "audit/1":
        raise Conflict("bad generation")
    book = body["books"]["linked"]
    load_book(book)
    parents = {e["child"]: e["parent"] for e in book["data"]["edges"]}
    for c in book["data"]["cards"]:
        yield dict(
            id=c["id"],
            parent=parents.get(c["id"]),
            anchor=c["id"],
            frozen=live_binding(owner, body),
            proof={name: key("method", name, spec) for name, spec in c["steps"].items()},
        )


def options(v):
    sources = [v] if isinstance(v, str) else v
    if not isinstance(sources, list) or not sources:
        raise ValueError("empty proof slot")
    labels(*sources)
    return sources


class Dependencies:
    def __init__(self, j, inbox=None, *, registry=None, actor=None):
        self.j = j
        self.inbox = inbox
        self.registry, self.actor = registry, actor
        self.frozen = {}
        self.bundles = {}
        self.bundle_sources = set()
        self.parents = {}
        self.local = {}
        self.full = {}
        self.index = defaultdict(set)
        self.anchor = {}
        self.heads = {}
        self.proven = set()
        self.revoked = set()
        self.orders = {}
        self.edits = {}
        self.active = {}
        self.rechecks = 0
        self.rebuilds = 0
        self.rev = -1
        self.sync()

    def sync(self):
        # Keep a cursor in the same database snapshot as the rows it covers.
        end = self.j.store.revision
        if end == self.rev:
            return
        import json

        for seq, kind, uid, raw in self.j.store.db.execute(
            "SELECT seq,kind,identity,body FROM events WHERE business=? AND seq>? AND seq<=? AND kind IN ('graph','binding','signal','used','bundle') ORDER BY seq",
            (self.j.business, self.rev, end),
        ):
            d = json.loads(raw)["data"]
            if kind == "graph":
                self.layout = d["layout"]
                for c in d["cards"]:
                    i = c["id"]
                    self.parents[i] = c["parent"]
                    self.anchor[i] = c["anchor"]
                    if "frozen" in c:
                        self.frozen[i] = c["frozen"]
                    elif ("audit" in c["slots"] and i == c["anchor"] and len(i) == 64
                          and all(ch in "0123456789abcdef" for ch in i)):
                        # Unbound legacy release cards can be inspected, never used to publish.
                        self.frozen[i] = None
                    self.local[i] = {s: c["proof"][s] for s in c["slots"]}
                for s, e in d["initial"].items():
                    self.heads[s] = max(self.heads.get(s, 0), e)
                    self.proven.add((s, e))
                self._index()
            elif kind == "binding":
                self.local[d["card"]][d["slot"]] = d["source"]
                self.edits[d["card"], d["slot"]] = seq
                self._index()
            elif kind == "signal":
                self._apply(d)
            elif kind == "bundle":
                self.bundle_sources.add(d["source"])
                self.bundles[d["source"], d["epoch"]] = d["scope"]
            else:
                self.orders[uid] = d
        self.rev = end

    def seed(self, actor, cards, initial, layout="linked"):
        self.j.require(actor, "activate")
        if layout not in ("flat", "linked"):
            raise ValueError(layout)
        expanded = {}
        rows = []
        for c in cards:
            i, p = c["id"], c["parent"]
            labels(i, c["anchor"], *c["proof"])
            if i in expanded or p is not None and p not in expanded:
                raise Conflict("ordering or cycle")
            for v in c["proof"].values():
                options(v)
            expanded[i] = expanded.get(p, {}) | c["proof"]
            if not expanded[i]:
                raise Conflict("empty dependencies")
            rows.append(
                c | dict(slots=list(c["proof"]), proof=expanded[i] if layout == "flat" else c["proof"])
            )
        for source, e in initial.items():
            labels(source)
            number(e, 1)
        with self.j.write():
            self.j.put("graph", "base", dict(layout=layout, cards=rows, initial=initial))
        self.sync()

    def _index(self):
        self.index.clear()
        self.full.clear()
        for i, p in self.parents.items():
            proof = self._proof(p) | self.local[i] if p else self.local[i]
            if self.layout == "flat":
                self.full[i] = proof
            for v in proof.values():
                for s in options(v):
                    self.index[s].add(i)
            self.active[i] = bool(self._select(i))
            self.rebuilds += 1

    def _proof(self, i):
        if i in self.full:
            return self.full[i]
        p = self.parents[i]
        return self._proof(p) | self.local[i] if p else self.local[i]

    def _select(self, i, heads=None, *, check_scope=False, now=None, delivery=None):
        result = {}
        for slot, v in self._proof(i).items():
            for s in options(v):
                e = self.heads.get(s)
                if heads is not None and (type(heads.get(s)) is not int or heads[s] != e):
                    continue
                if (s, e) in self.proven and (s, e) not in self.revoked:
                    scope = self.bundles.get((s, e))
                    if check_scope and (s in self.bundle_sources or s.startswith("bundle-v2/")):
                        if not scope or not scope.get("rule") or not self.inbox or now is None:
                            continue
                        if delivery and (
                            scope["purpose"] != "deliver"
                            or (scope["rule"]["contract"], scope["version"]) != delivery
                        ):
                            continue
                        if not self.inbox.decide(**scope, now=now)[0]:
                            continue
                    origin = i
                    while slot not in self.local[origin]:
                        origin = self.parents[origin]
                    if delivery and origin in self.frozen:
                        if (self.registry is None or self.registry.store is not self.j.store
                                or self.registry.business != self.j.business
                                or not eligible(self.registry, self.actor, self.frozen[origin])):
                            continue
                    result[slot] = [s, e, self.edits.get((origin, slot), 0)]
                    break
            else:
                return {}
        return result

    def select(self, i, heads=None, *, now=None, delivery=None):
        self.sync()
        return self._select(i, heads, check_scope=True, now=now, delivery=delivery) if self.active.get(i) else {}

    def _apply(self, d):
        s, e, op = d["source"], d["epoch"], d["op"]
        if op == "head":
            self.heads[s] = max(e, self.heads.get(s, 0))
        elif op == "attest":
            self.proven.add((s, e))
        else:
            self.revoked.add((s, e))
        for i in self.index[s]:
            self.active[i] = bool(self._select(i))
            self.rechecks += 1

    def observe(self, actor, op, source, epoch):
        self.j.require(actor, "review" if op == "revoke" else "receive")
        if op not in ("head", "attest", "revoke"):
            raise ValueError(op)
        labels(source)
        number(epoch, 1)
        with self.j.write():
            self.sync()
            targets = self.index[source]
            before = {i for i in targets if self.active[i]}
            uid = key("signal", op, source, epoch)
            self.j.put("signal", uid, dict(op=op, source=source, epoch=epoch))
            # Compute the impact from the committed predecessor. Do not mutate the cache on rollback.
            if not self.j.get("impact", uid):
                orders = {
                    order: r
                    for order, r in self.orders.items()
                    if any(
                        s == source and ((op == "revoke" and e == epoch) or (op == "head" and e < epoch))
                        for s, e, _ in r["path"].values()
                    )
                }
                self.j.put("impact", uid, dict(orders=orders, affected=len(targets)))
        self.sync()
        return dict(
            held=sorted(i for i in before if not self.active[i]),
            orders=self.j.get("impact", uid)["orders"],
        )

    def bind(self, actor, change, card, slot, source):
        self.j.require(actor, "review")
        options(source)
        labels(slot)
        with self.j.write():
            self.sync()
            if card not in self.parents:
                raise Conflict("unknown card")
            self.j.put("binding", change, dict(card=card, slot=slot, source=source))
        self.sync()

    def record(self, actor, order, card, artifact, path):
        self.j.require(actor, "receive")
        with self.j.write():
            if not path or self.select(card) != path:
                raise Conflict("unverified use")
            self.j.put("used", order, dict(card=card, artifact=artifact, path=path))
