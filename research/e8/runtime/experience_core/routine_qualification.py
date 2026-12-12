"""Admit routine evidence only when it proves the exact current qualification obligation."""

from dataclasses import dataclass

from .recipe_qualification import fingerprint
from .signed_packet import verifier


@dataclass(frozen=True)
class Obligation:
    name: str
    facts: dict
    expected_plan: str
    delivered: bool


class RoutineQualification:
    def __init__(self, *, buyer_key, operator_key, contract, now, excluded=()):
        if bytes.fromhex(buyer_key) == bytes.fromhex(operator_key):
            raise ValueError("Operator and verifier must have independent authority")
        self.buyer = verifier(buyer_key)
        self.operator = verifier(operator_key)
        self.contract = contract
        self.now = now
        self.excluded = frozenset(excluded)

    def inspect(self, packet, need):
        proof = self.buyer(packet)
        if not proof or proof.get("kind") != "routine-qualification/v1" or proof.get("contract") != self.contract:
            return "unconfirmed", None
        origin = self.operator(proof.get("operation"))
        if (not origin or origin.get("kind") != "ordinary-operation/v1" or origin.get("contract") != self.contract or
                origin.get("facts") != need.facts or proof.get("operation_sha256") != fingerprint(proof["operation"])):
            return "wrong-operation", None
        if (type(proof.get("verified_at")) is not int or type(proof.get("expires")) is not int or
                not proof["verified_at"] <= self.now < proof["expires"]):
            return "expired", None
        if any(not isinstance(origin.get(field), str) or not origin[field] for field in ("source", "order", "material")):
            return "unbound-material", None
        if origin["material"] in self.excluded:
            return "used-to-author", None
        if proof.get("order") != origin["order"] or proof.get("material") != origin["material"] or proof.get("output") != origin.get("output"):
            return "wrong-output", None
        finish = origin.get("finished")
        deadline = origin.get("deadline")
        if type(finish) is not int or type(deadline) is not int or not 0 <= finish <= deadline:
            return "invalid-clock", None
        if type(proof.get("delivered")) is not bool:
            return "unconfirmed", None
        if proof["delivered"] and (not isinstance(origin.get("output"), str) or not origin["output"]):
            return "missing-output", None
        if origin.get("plan") != need.expected_plan:
            if origin.get("evidence_context") == "ordinary":
                return "different-plan", None
            return "contradiction", origin
        if proof["delivered"] != need.delivered:
            return "contradiction", origin
        return "matched", origin

    def select(self, needs, candidates, *, fresh=None, fresh_limit=None, reuse=True):
        needs = tuple(needs)
        names = [need.name for need in needs]
        if not names or len(names) != len(set(names)):
            raise ValueError("Qualification needs a nonempty set of distinct obligations")
        if fresh_limit is not None and (type(fresh_limit) is not int or fresh_limit < 0):
            raise ValueError("Fresh qualification budget must be a nonnegative integer")
        inspected = {need.name: [(packet, *self.inspect(packet, need)) for packet in candidates.get(need.name, ())] for need in needs}
        conflicting = {name: ["contradiction"] for name, entries in inspected.items() if any(state == "contradiction" for _, state, _ in entries)}
        if conflicting:
            return {"certified": False, "accepted": {}, "unconfirmed": conflicting, "fresh": []}
        if not reuse:
            inspected = {name: [] for name in names}
        accepted, used_sources, used_materials, used_orders = {}, set(), set(), set()
        rejected, purchased = {}, []
        for need in needs:
            choices = [choice for choice in inspected[need.name] if choice[1] != "matched" or
                       (choice[2]["source"] not in used_sources and choice[2]["material"] not in used_materials and
                        choice[2]["order"] not in used_orders)]
            match = next((choice for choice in choices if choice[1] == "matched"), None)
            if match is None and fresh is not None and (fresh_limit is None or len(purchased) < fresh_limit):
                packet = fresh(need)
                purchased.append(need.name)
                state, origin = self.inspect(packet, need)
                if state == "contradiction":
                    rejected[need.name] = ["contradiction"]
                    break
                if state == "matched" and (origin["source"] in used_sources or origin["material"] in used_materials or origin["order"] in used_orders):
                    state = "duplicate-origin"
                choices.append((packet, state, origin))
                if state == "matched":
                    match = choices[-1]
            if match is None:
                rejected[need.name] = [state for _, state, _ in choices] or ["missing-or-duplicate"]
                continue
            packet, _, origin = match
            used_sources.add(origin["source"])
            used_materials.add(origin["material"])
            used_orders.add(origin["order"])
            accepted[need.name] = {"id": fingerprint(packet), "material": origin["material"], "order": origin["order"], "packet": packet}
        return {"certified": len(accepted) == len(needs), "accepted": accepted, "unconfirmed": rejected, "fresh": purchased}
