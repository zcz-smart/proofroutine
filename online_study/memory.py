"""Online cards learned only after the shared executor returns a verified result."""

from dataclasses import asdict, dataclass, field
from hashlib import sha256
import re

from hybrid_study.run import approved_review
from workflow_study.memory import Receipt, propose


ARMS = ("fixed_skill", "current_writer", "cross_program", "cross_luna")
OPERATORS = ("equals", "token")
GOOD = "accepted"
COUNTEREXAMPLE = {"rejected", "output_mismatch"}


@dataclass
class Example:
    task: object
    receipt: Receipt
    rows: tuple
    outcomes: dict = field(default_factory=dict)

    def verify(self, plan, trials):
        result = self.task.execute(plan)
        status = result.status
        if status == GOOD and result.rows != self.rows:
            status = "output_mismatch"
        self.outcomes[plan] = status
        trials.append({"case_id": self.receipt.case_id, "plan": plan, "status": status})
        return status


@dataclass(frozen=True, order=True)
class Rule:
    source: str
    plan: str
    field: str = ""
    operator: str = ""
    value: str = ""

    def matches(self, features):
        if not self.field:
            return True
        observed = features.get(self.field, "").casefold()
        if self.operator == "equals":
            return self.value == observed
        return self.value in re.findall(r"\w+", observed)

    def evidence(self, examples):
        matches = [item for item in examples if self.matches(item.task.features)]
        if len(matches) < 2 or any(item.outcomes[self.plan] != GOOD for item in matches):
            return ()
        if self.field and not any(item.outcomes[self.plan] in COUNTEREXAMPLE for item in examples
                                  if not self.matches(item.task.features)):
            return ()
        return tuple(item.receipt.case_id for item in matches)


@dataclass
class History:
    examples: list = field(default_factory=list)
    cards: dict = field(default_factory=dict)
    current_reviews: dict = field(default_factory=dict)
    condition_reviews: dict = field(default_factory=dict)
    suggestions: set = field(default_factory=set)


def select(cards, features):
    matches = [(card_id, rule.plan) for rule, card_id in cards.items() if rule.matches(features)]
    if len({plan for _, plan in matches}) == 1:
        return matches[0]
    return None, None


def replace_cards(history, supported, event):
    for rule in tuple(history.cards):
        if rule not in supported:
            event["retired"].append(history.cards.pop(rule))
    for rule, proof in sorted(supported.items()):
        if rule in history.cards:
            continue
        detail = asdict(rule)
        identity = repr((event["scope"], detail, event["receipt"]))
        card_id = f"{rule.source}-{sha256(identity.encode()).hexdigest()[:16]}"
        history.cards[rule] = card_id
        event["added"].append(card_id)
        event["cards_added"].append({"id": card_id, **detail, "evidence": list(proof)})


def supported_rules(rules, examples):
    supported = {}
    for rule in rules:
        proof = rule.evidence(examples)
        if proof:
            supported[rule] = proof
    return supported


def exact_rules(examples, plans):
    values = {(name, value.casefold()) for item in examples
              for name, value in item.task.features.items() if value}
    return supported_rules((Rule("exact", plan, name, "equals", value)
                            for name, value in values for plan in plans), examples)


class Memory:
    def __init__(self, arm, reviewer):
        if arm not in ARMS:
            raise ValueError(f"Unknown arm {arm}")
        self.arm = arm
        self.reviewer = reviewer
        self.scopes = {}
        self.ids = set()
        self.hashes = set()

    def choose(self, task):
        history = self.scopes.get(task.scope)
        return select(history.cards, task.features) if history else (None, None)

    def learn(self, task, routed):
        event = {"action": "skip", "scope": task.scope, "receipt": None, "pair": [],
                 "trials": [], "review": None, "added": [], "cards_added": [], "retired": []}
        if self.arm == "fixed_skill":
            event["action"] = "fixed"
            return event
        if not task.scope or routed.result.status != GOOD or not routed.attempts:
            return event
        origin_plan, result = routed.attempts[-1]
        if result.status != GOOD or result.rows is None or result.rows != routed.result.rows:
            return event
        digest = sha256(task.raw).hexdigest()
        if task.key in self.ids or digest in self.hashes:
            event["action"] = "duplicate"
            return event
        self.ids.add(task.key)
        self.hashes.add(digest)
        receipt = Receipt(task.key, digest, task.scope, task.normalize(origin_plan), True)
        example = Example(task, receipt, result.rows)
        history = self.scopes.setdefault(task.scope, History())
        event.update(action="receipt", receipt=task.key, observed_plan=receipt.plan)
        history.examples.append(example)
        if len(history.examples) >= 2:
            if self.arm == "current_writer":
                self._current(history, event)
            else:
                self._cross(history, event)
        return event

    def _current(self, history, event):
        left, right = history.examples[-2:]
        pair = [left.receipt, right.receipt]
        event["pair"] = [receipt.case_id for receipt in pair]
        proposal = propose(pair, lambda plan, scope: plan)
        if proposal.status == "automatic":
            chosen = proposal.plans[0]
        else:
            # The previous writer sees scope and candidate plans only. Changing opaque
            # receipt IDs supplies no new information for the same unordered conflict.
            key = tuple(sorted(proposal.plans))
            if key not in history.current_reviews:
                payload = {"case_id": right.receipt.case_id, "scope": proposal.scope,
                           "plans": list(proposal.plans), "receipts": [
                               {"case_id": row.case_id, "successful_plan": row.plan} for row in pair]}
                reply = self.reviewer("current", payload)
                chosen = approved_review(reply, proposal)
                history.current_reviews[key] = chosen
                event["review"] = "current"
            else:
                chosen = history.current_reviews[key]
        event["action"] = "current_defer"
        if chosen:
            outcomes = [item.verify(chosen, event["trials"]) for item in (left, right)]
            if all(status == GOOD for status in outcomes):
                replace_cards(history, {Rule("current", chosen): event["pair"]}, event)
                event["action"] = "current_verified"

    def _cross(self, history, event):
        examples = history.examples
        latest = examples[-1]
        plans = sorted({item.receipt.plan for item in examples})
        earlier = next((item for item in reversed(examples[:-1])
                        if item.receipt.plan != latest.receipt.plan), examples[-2])
        event["pair"] = [earlier.receipt.case_id, latest.receipt.case_id]

        # Each matrix cell is an actual, independent replay. Later updates reuse
        # completed cells for past files but always replay new files and new plans.
        for item in examples:
            for plan in plans:
                if plan not in item.outcomes:
                    item.verify(plan, event["trials"])
        event["pair_outcomes"] = {item.receipt.case_id: dict(item.outcomes) for item in (earlier, latest)}
        common = [plan for plan in plans if all(item.outcomes[plan] == GOOD for item in examples)]
        event["common"] = common
        if common:
            chosen = min(common, key=lambda plan: (plan.count("|"), plan))
            supported = {Rule("common", chosen): [item.receipt.case_id for item in examples]}
            event["action"] = "common_verified"
        else:
            supported = exact_rules(examples, plans)
            if self.arm == "cross_luna":
                self._conditions(history, plans, supported, event)
            event["action"] = "conditional_verified" if supported else "cross_defer"
        replace_cards(history, supported, event)

    def _conditions(self, history, plans, supported, event):
        examples = history.examples
        supported.update(supported_rules(history.suggestions, examples))
        competing = tuple(plan for plan in plans
                          if sum(item.outcomes[plan] == GOOD for item in examples) >= 2
                          and any(item.outcomes[plan] in COUNTEREXAMPLE for item in examples))
        fields = sorted({field for item in examples for field in item.task.features
                         if len({row.task.features.get(field) for row in examples}) > 1})
        if len(competing) < 2 or not fields:
            return
        # Exact feature rules get first chance. Distinct observations left
        # unexplained by those rules justify a first review. Retry once after
        # twice as many independent receipts with a genuinely new observation.
        unresolved = {tuple(sorted(item.task.features.items())) for item in examples
                      if item.outcomes.get(select(supported, item.task.features)[1]) != GOOD}
        if not unresolved:
            return
        previous = history.condition_reviews.get(competing, [])
        if previous:
            count, known = previous[-1]
            if len(previous) >= 2 or len(examples) < 2 * count or not unresolved.difference(known):
                return
        payload = {"case_id": event["receipt"], "scope": event["scope"], "plans": list(competing),
                   "examples": [{"features": {name: item.task.features[name] for name in fields
                                               if name in item.task.features},
                                 "outcomes": {plan: item.outcomes[plan] for plan in competing}} for item in examples],
                   "allowed_fields": fields, "operators": list(OPERATORS)}
        reply = self.reviewer("condition", payload)
        event["review"] = "condition"
        history.condition_reviews.setdefault(competing, []).append((len(examples), unresolved))
        for proposed in reply["rules"]:
            name, op = proposed["field"], proposed["operator"]
            value, plan = proposed["value"].casefold(), proposed["plan"]
            if name not in fields or op not in OPERATORS or plan not in competing or not value:
                continue
            if op == "token" and re.fullmatch(r"\w+", value) is None:
                continue
            rule = Rule("luna", plan, name, op, value)
            if any(rule.matches(item.task.features) for item in examples):
                history.suggestions.add(rule)
        supported.update(supported_rules(history.suggestions, examples))
