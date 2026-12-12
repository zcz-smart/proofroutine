"""Policy suggestions cannot certify evidence. Inputs must be received within this arm and cutoff."""

from dataclasses import replace, asdict
from proofroutine.contracts import labels, number, key, Conflict
from .planning import plan

FEATURES = ("risk", "health", "reservation", "delay")


class Strategies:
    def __init__(self, j, arm, modes):
        labels(arm)
        if set(modes) != set(FEATURES) or not set(modes.values()) <= {"off", "shadow", "limited"}:
            raise ValueError("modes")
        self.j, self.arm, self.modes = j, arm, dict(modes)

    def observe(self, actor, uid, source, received, success, latency, queue, risk):
        self.j.require(actor, "receive")
        if type(success) != bool or number(risk) > 100:
            raise ValueError("observation")
        with self.j.write():
            self.j.put(
                "sample",
                key("sample", self.arm, uid),
                dict(
                    arm=self.arm,
                    source=source,
                    at=number(received),
                    success=success,
                    latency=number(latency),
                    queue=number(queue),
                    risk=risk,
                ),
            )

    def decide(self, actor, uid, paths, facts, offers, budget, now, deadline, cutoff, *, audit_budget=0):
        self.j.require(actor, "observe")
        if number(cutoff) > self.j.store.revision:
            raise Conflict("future cutoff")
        rows = [
            r
            for seq, _, _, r in self.j.rows("sample")
            if seq <= cutoff and r["arm"] == self.arm and r["at"] <= now
        ]

        def run(enabled):
            choices = []
            audit = None
            for o in offers:
                history = [r for r in rows if r["source"] == o.name][-4:]
                if history:
                    last = history[-1]
                    if "risk" in enabled and last["risk"] >= 75 and o.fee <= number(audit_budget):
                        audit = o.name
                    if (
                        "health" in enabled
                        and len(history) >= 2
                        and not any(r["success"] for r in history[-2:])
                    ):
                        continue
                    if "delay" in enabled:
                        o = replace(o, delay=max(o.delay, last["latency"]))
                    if "reservation" in enabled:
                        o = replace(o, delay=o.delay + last["queue"])
                choices.append(o)
            result = plan(paths, facts, choices, budget, now, deadline)
            if not result["route"] and enabled:
                result = plan(paths, facts, offers, budget, now, deadline) | {"fallback": True}
            if audit and result["route"] and audit == result["route"][0]:
                result["audit"] = audit
            return result

        active = {k for k in FEATURES if self.modes[k] == "limited"}
        shadow = {k for k in FEATURES if self.modes[k] == "shadow"}
        result = dict(
            simple=run(set()),
            active=run(active),
            shadow=run(active | shadow) if shadow else None,
            modes=self.modes,
            cutoff=cutoff,
            samples=len(rows),
            at=now,
            deadline=deadline,
            offers={o.name: key("offer", asdict(o)) for o in offers},
        )
        with self.j.write():
            self.j.put("policy", key("policy", self.arm, uid), result)
        return result

    def reserve_audit(self, account, actor, uid, offer, now):
        self.j.require(actor, "pay")
        if self.modes["risk"] != "limited" or account.j is not self.j:
            raise PermissionError("audit disabled")
        token = key("policy", self.arm, uid)
        with self.j.write():
            row = self.j.get("policy", token)
            if (
                not row
                or row["active"].get("audit") != offer.name
                or row["offers"].get(offer.name) != key("offer", asdict(offer))
                or number(now) < row["at"]
                or now + offer.delay >= min(offer.expires, row["deadline"])
            ):
                raise Conflict("missing authorization")
            account.reserve(
                token,
                dict(source=offer.name, at=now),
                "audit",
                offer.fee,
                offer.fee,
                "valid-reply",
                [uid],
            )
