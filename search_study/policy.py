"""Rank a complete public reading menu before inspecting buyer records.

Only post-execution, independently cross-checked practice receipts enter memory.
The frozen ranking path requires neither a model nor access to files or scoring data.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
import json
from pathlib import Path
import re

from online_study.memory import COUNTEREXAMPLE, GOOD
from online_study.reviewer import LunaReviewer, RecordedReviewer
from workflow_study.routing import PREFERRED, section_plan


def _menu(plans):
    items = tuple(plans)
    if not items or any(not isinstance(p, str) or not p for p in items) or len(set(items)) != len(items):
        raise ValueError("A complete, nonempty menu of distinct plan IDs is required")
    return items


def _declared(features):
    return {section_plan(s["role"]) for s in features.get("sections", ()) if s.get("label") == "current_export"}


def fixed_rank(menu, features):
    """Honor an explicit mark, then the existing Skill, then physical/menu order."""
    plans = _menu(menu)
    declared = _declared(features)
    physical = list(dict.fromkeys(section_plan(s["role"]) for s in features.get("sections", ())))
    priority = dict.fromkeys([*(section_plan(r) for r in PREFERRED), *physical, *plans])
    position = {p: i for i, p in enumerate(priority)}
    return sorted(plans, key=lambda p: (p not in declared, position[p]))


def _note(features):
    return features.get("dispatch_note", "").strip().casefold()


def _predicates(note):
    if not note:
        return ()
    return (("equals", note), *(("token", t) for t in sorted(set(re.findall(r"\w+", note)))))


def _scope(menu, features):
    return features.get("section_signature", ""), tuple(sorted(menu))


@dataclass
class Scope:
    receipts: list = field(default_factory=list)
    frequencies: Counter = field(default_factory=Counter)
    matches: dict = field(default_factory=lambda: defaultdict(Counter))
    families: list = field(default_factory=list)

    def add(self, receipt):
        self.receipts.append(receipt)
        plan = receipt["successful_plan"]
        self.frequencies[plan] += 1
        for predicate in _predicates(receipt["note"]):
            self.matches[predicate][plan] += 1

    def support(self, note):
        """Pure reusable rules and weaker candidate shortlists are scored separately."""
        pure = set()
        partial = {}
        size = len(self.receipts)
        if size >= 2 and len(self.frequencies) == 1:
            pure.update(self.frequencies)
        for predicate in _predicates(note):
            counts = self.matches.get(predicate)
            if not counts:
                continue
            n = sum(counts.values())
            if n == size or n < 2:
                continue
            if len(counts) == 1:
                # A different verified winner elsewhere is a real counterexample.
                if len(self.frequencies) > 1:
                    pure.update(counts)
                continue
            for plan, count in counts.items():
                # A repeated cue may narrow the menu without safely certifying one plan.
                if count >= 2 and count * size > self.frequencies[plan] * n:
                    partial[plan] = max(partial.get(plan, 0), count / n)
        tokens = set(re.findall(r"\w+", note))
        for family in self.families:
            if tokens.intersection(family["terms"]):
                pure.add(family["plan"])
        known = self.matches.get(("equals", note), {})
        if len(known) > 1:
            # Preserve ambiguity for a note that has already produced opposing receipts.
            pure.clear()
        return pure, partial


class SearchMemory:
    def __init__(self):
        self.scopes = {}
        self.ids = set()
        self.hashes = set()

    def learn(self, features, outcomes, receipt_id, digest=None):
        """Teach only a unique verified output with a completed negative check for every rival."""
        menu = _menu(outcomes)
        if not receipt_id:
            raise ValueError("Practice evidence requires a receipt ID")
        if receipt_id in self.ids or (digest is not None and digest in self.hashes):
            return "duplicate"
        checked = {p: (GOOD if s else "rejected") if isinstance(s, bool) else s for p, s in outcomes.items()}
        winners = [p for p, status in checked.items() if status == GOOD]
        if len(winners) != 1 or any(s not in COUNTEREXAMPLE and s != GOOD for s in checked.values()):
            return "unresolved"
        key = _scope(menu, features)
        scope = self.scopes.setdefault(key, Scope())
        item = {"id": receipt_id, "digest": digest, "note": _note(features), "successful_plan": winners[0],
                "outcomes": dict(sorted(checked.items()))}
        self.ids.add(receipt_id)
        if digest is not None:
            self.hashes.add(digest)
        scope.add(item)
        # Additional practice after compilation can contradict a family. A new receipt
        # must invalidate it immediately, even if the earlier proof was independent.
        tokens = set(re.findall(r"\w+", item["note"]))
        scope.families = [family for family in scope.families if family["plan"] == winners[0]
                          or not tokens.intersection(family["terms"])]
        return "receipt"

    def frequency_rank(self, menu, features):
        base = fixed_rank(menu, features)
        scope = self.scopes.get(_scope(base, features))
        if not scope or len(scope.receipts) < 2:
            return base
        return sorted(base, key=lambda p: -scope.frequencies[p])

    def rank_with_support(self, menu, features):
        base = fixed_rank(menu, features)
        scope = self.scopes.get(_scope(base, features))
        if not scope or len(scope.receipts) < 2:
            return base, None
        pure, partial = scope.support(_note(features))
        declared = _declared(features)
        # Retain the physical Skill order for every tie. A source declaration can
        # outrank an unconditional frequency prior, but is still checked on import.
        ranked = sorted(base, key=lambda p: (p not in pure, -partial.get(p, 0),
                                             p not in declared, -scope.frequencies[p]))
        return ranked, (ranked[0] if len(pure) == 1 else None)

    def rank(self, menu, features):
        return self.rank_with_support(menu, features)[0]

    def supported_plan(self, menu, features):
        return self.rank_with_support(menu, features)[1]

    def to_dict(self):
        return {"scopes": [{"scope": name, "menu": list(menu), "receipts": json.loads(json.dumps(scope.receipts)),
                            "families": json.loads(json.dumps(scope.families))}
                           for (name, menu), scope in sorted(self.scopes.items())]}

    @classmethod
    def from_dict(cls, snapshot):
        obj = cls()
        for entry in snapshot["scopes"]:
            for item in entry["receipts"]:
                features = {"section_signature": entry["scope"], "dispatch_note": item["note"]}
                if tuple(sorted(item["outcomes"])) != tuple(entry["menu"]):
                    raise ValueError("Stored receipts disagree on the public menu")
                if obj.learn(features, item["outcomes"], item["id"], item["digest"]) != "receipt":
                    raise ValueError("Invalid or duplicated stored receipt")
            scope = obj.scopes[entry["scope"], tuple(entry["menu"])]
            scope.families = json.loads(json.dumps(entry["families"]))
        return obj


def _draft_evidence(scope):
    """Use one unshown shipment per plan to test a written word family."""
    by_plan = defaultdict(list)
    for item in scope.receipts:
        by_plan[item["successful_plan"]].append(item)
    if len(by_plan) < 2 or min(map(len, by_plan.values())) < 3:
        return None
    # Keep the second independent positive of every plan out of the model prompt.
    reserved = {items[1]["id"] for items in by_plan.values()}
    shown = [item for item in scope.receipts if item["id"] not in reserved]
    unresolved = []
    for item in shown:
        note = item["note"]
        if not note or len(scope.matches[("equals", note)]) > 1:
            continue
        if scope.support(note)[0] == {item["successful_plan"]}:
            continue
        rehearsal = Scope()
        for past in scope.receipts:
            if past["id"] != item["id"]:
                rehearsal.add(past)
        if rehearsal.support(note)[0] != {item["successful_plan"]}:
            unresolved.append(item["id"])
    if not unresolved or len({x["note"] for x in shown}) < 2:
        return None
    return shown, reserved, unresolved


def _admit(scope, shown, reserved, reply):
    """Only observed, pure words are executable. Withheld evidence must confirm the family."""
    words = {x["id"]: set(re.findall(r"\w+", x["note"])) for x in scope.receipts}
    families = defaultdict(set)
    for rule in reply["rules"]:
        word = rule["value"].strip().casefold()
        if rule["field"] != "dispatch_note" or rule["operator"] != "token" or not re.fullmatch(r"\w+", word):
            continue
        matched = [x for x in shown if word in words[x["id"]]]
        if matched and all(x["successful_plan"] == rule["plan"] for x in matched):
            families[rule["plan"]].add(word)
    for plan, terms in sorted(families.items()):
        matches = [x for x in scope.receipts if terms.intersection(words[x["id"]])]
        after = [x["id"] for x in matches if x["id"] in reserved]
        if (not after or len({x["note"] for x in matches}) < 2
                or not any(x["successful_plan"] != plan for x in shown)
                or any(x["successful_plan"] != plan for x in matches)):
            continue
        scope.families.append({"plan": plan, "terms": sorted(terms), "evidence": [x["id"] for x in matches],
                               "independent": after})


class StudyTutor:
    """One optional real model-assisted writing pass per frozen practice panel."""

    def __init__(self, seed, n, folder, replay=False):
        self.path = Path(folder) / f"luna-{seed}-{n}.json"
        self.replay = replay
        self.finished = False
        if replay:
            self.reviewer = RecordedReviewer(json.loads(self.path.read_text(encoding="utf-8")))
        else:
            self.reviewer = LunaReviewer()

    def finish(self, memory):
        if self.finished:
            raise ValueError("Practice for this tutor is already closed")
        self.finished = True
        gate = "no_unresolved_verified_wording"
        shown_ids, withheld_ids, unresolved_ids = [], [], []
        admitted = []
        if len(memory.scopes) > 1:
            raise ValueError("A tutor must receive a single public-menu practice panel")
        for (name, menu), scope in memory.scopes.items():
            evidence = _draft_evidence(scope)
            if evidence is None:
                continue
            shown, reserved, unresolved_ids = evidence
            shown_ids = [item["id"] for item in shown]
            withheld_ids = sorted(reserved)
            payload = {"case_id": "practice-freeze", "scope": name, "plans": list(menu),
                       "examples": [{"features": {"dispatch_note": item["note"]}, "outcomes": item["outcomes"]}
                                    for item in sorted(shown, key=lambda x: (x["note"], x["successful_plan"]))],
                       "allowed_fields": ["dispatch_note"], "operators": ["token"]}
            reply = self.reviewer("condition", payload)
            _admit(scope, shown, reserved, reply)
            admitted.extend(scope.families)
            gate = "reviewed_unresolved_verified_wording"
        if self.replay:
            self.reviewer.assert_consumed()
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("x", encoding="utf-8") as handle:
                json.dump(self.reviewer.calls, handle, ensure_ascii=False, indent=2)
        return {"gate": gate, "calls": len(self.reviewer.calls),
                "elapsed_seconds": sum(call["elapsed_seconds"] for call in self.reviewer.calls),
                "successful_calls": sum(call["ok"] for call in self.reviewer.calls),
                "admitted": admitted, "presented": shown_ids, "withheld": withheld_ids,
                "unresolved": unresolved_ids}
