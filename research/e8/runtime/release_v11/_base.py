"""Add verified scope to the v1 delivery ledger and reuse its terminal checks."""

import csv
from hashlib import sha256
import json
import re
from time import perf_counter_ns

from experience_core.runtime import EvidenceUnavailable
from release_v1._base import (ExperienceWorkspace, _condition, _evidence, _fingerprint,
                               _safe_node, _test_plans)


FACTS = ("edition", "intake_channel")
VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", re.ASCII)


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate trusted record field")
    return result


def trusted_record(root, namespace, business, delivery, input_hash):
    """Accept records supplied separately by the operator and bound to this input."""
    path = root / namespace / business / f"{delivery}.json"
    try:
        for node in (path.parent.parent, path.parent, path):
            _safe_node(node)
        with path.open("rb") as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            return None, {"status": "invalid_record"}
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
        proof = {"path": path.relative_to(root).as_posix(), "sha256": sha256(raw).hexdigest()}
        if not isinstance(data, dict) or data.get("input_sha256") != input_hash:
            return None, {"status": "unbound_record", **proof}
        return data, {"status": "bound_record", **proof}
    except FileNotFoundError:
        return None, {"status": "no_record"}
    except (OSError, ValueError):
        return None, {"status": "invalid_record"}


def context(root, business, delivery, input_hash):
    record, proof = trusted_record(root, "trusted-context", business, delivery, input_hash)
    if record is None:
        return {"facts": {}, "conflicts": {}, "evidence": proof}
    claims = record.get("claims")
    values = {k: set() for k in FACTS}
    sources = set()
    if not isinstance(claims, list) or not claims:
        claims = [None]
    for item in claims:
        source = item.get("source") if isinstance(item, dict) else None
        facts = item.get("facts") if source else None
        if (not isinstance(source, str) or not VALUE.fullmatch(source) or source in sources or
                not isinstance(facts, dict) or not facts or
                any(k not in FACTS or not isinstance(v, str) or not VALUE.fullmatch(v) for k, v in facts.items())):
            return {"facts": {}, "conflicts": {}, "evidence": proof | {"status": "invalid_claims"}}
        sources.add(source)
        for key, value in facts.items():
            values[key].add(value)
    return {"facts": {k: min(v) for k, v in values.items() if len(v) == 1},
            "conflicts": {k: sorted(v) for k, v in values.items() if len(v) > 1},
            "evidence": proof | {"sources": sorted(sources)}}


def local_buyer_lookup(root, business, delivery, input_hash, order_id):
    """Read the one requested row from a trusted buyer reply prepared by the host."""
    record, proof = trusted_record(root, "buyer-replies", business, delivery, input_hash)
    if record is None:
        return None, proof
    if record.get("status") == "timeout":
        return None, proof | {"status": "buyer_timeout"}
    row = record.get("row")
    if (not isinstance(row, list) or len(row) != 7 or not all(isinstance(s, str) for s in row)
            or row[0] != order_id):
        return None, proof | {"status": "buyer_reply_does_not_match_order"}
    return tuple(row), proof


class ScopedWorkspace(ExperienceWorkspace):
    def __init__(self, workspace, *, targeted=False, frozen=False, lookup=local_buyer_lookup):
        super().__init__(workspace)
        self.targeted = targeted
        self.frozen = frozen
        self.lookup = lookup

    def _cards(self, db, business, condition):
        cards, applicable = super()._cards(db, business, condition)
        family = [card for card in cards if card["condition"] == condition and "scope" in card["evidence"]]
        if not family:
            return cards, applicable
        for card in cards:
            if card["condition"] != condition or card["state"] != "active":
                continue
            scope = card["evidence"].get("scope")
            card["reason"] = "requires_verified_scope" if scope else "legacy_card_shadowed_by_scoped_family"
        return cards, []

    def _rank_cards(self, db, domain, business, delivery, task, input_hash):
        cards, applicable = self._cards(db, business, _condition(task.observation))
        scoped = [card for card in cards if card["reason"] == "requires_verified_scope"]
        if domain != "csv" or not scoped:
            return cards, applicable, {}
        current = context(self.root, business, delivery, input_hash)
        certain, pending = [], []
        for card in scoped:
            key, value = next(iter(card["evidence"]["scope"]["condition"].items()))
            if key in current["conflicts"]:
                card["reason"] = "conflicting_scope_signals"
                pending.append(card)
            elif key not in current["facts"]:
                card["reason"] = "missing_scope_signal"
                pending.append(card)
            elif current["facts"][key] == value:
                card["reason"] = "trusted_scope_matches"
                certain.append(card)
            else:
                card["reason"] = "scope_value_mismatch"
        certain_plans = {card["plan"] for card in certain}
        competing = certain_plans | {card["plan"] for card in pending}
        if len(certain_plans) == 1 and len(competing) == 1:
            return cards, certain, {"scope_selection": {"kind": "trusted_context", **current,
                                    "recommended_plan": certain[0]["plan"],
                                    "recommended_cards": [card["card_id"] for card in certain]}}

        for card in certain:
            card["reason"] = "scope_choice_unresolved"
        selection = {"kind": "fallback", "recommended_plan": None, "recommended_cards": [], **current}
        if self.targeted:
            selected, check = self._targeted_choice(task, scoped, business, delivery, input_hash)
            selection["targeted_check"] = check
            if selected:
                selection.update(kind="buyer_line", recommended_plan=selected[0]["plan"],
                                 recommended_cards=[card["card_id"] for card in selected])
                for card in selected:
                    card["reason"] = "buyer_line_supports_plan"
                return cards, selected, {"scope_selection": selection}
        return cards, [], {"scope_selection": selection}

    def _targeted_choice(self, task, cards, business, delivery, input_hash):
        started = perf_counter_ns()
        trace = {"requests": 0, "wait_ns": 0, "reason": "no_independent_terminal_evidence"}
        plans = sorted({card["plan"] for card in cards})
        if task.ready:
            trace["reason"] = "need_two_competing_plans"
            if len(plans) == 2:
                self._check_line(task, plans, business, delivery, input_hash, trace)
        trace["total_ns"] = perf_counter_ns() - started
        return [card for card in cards if card["plan"] == trace.get("selected_plan")], trace

    def _check_line(self, task, plans, business, delivery, input_hash, trace):
        try:
            distinction = task.distinguishing_row(plans)
        except (OSError, ValueError, csv.Error):
            distinction = None
        if distinction is None:
            trace["reason"] = "no_distinguishing_order"
            return
        order_id, predictions = distinction
        trace.update(requests=1, order_id=order_id, predictions=predictions)
        waiting = perf_counter_ns()
        try:
            row, proof = self.lookup(self.root, business, delivery, input_hash, order_id)
        except (TimeoutError, OSError):
            row, proof = None, {"status": "buyer_request_failed"}
        trace.update(wait_ns=perf_counter_ns() - waiting, evidence=proof)
        if row is None:
            trace["reason"] = proof["status"]
            return
        if task.buyer_row(order_id) != row:
            trace["reason"] = "buyer_reply_conflicts_with_terminal_evidence"
            return
        matches = [plan for plan, expected in predictions.items() if expected == row]
        if len(matches) == 1:
            trace.update(reason="one_plan_supported", selected_plan=matches[0], buyer_row=row)
        else:
            trace["reason"] = "no_unique_buyer_match"

    def _record_counterexamples(self, db, business, report):
        for card in report["decision"]["cards"]:
            counterexample = card.get("new_counterexample")
            if counterexample is None:
                continue
            scope = card["evidence"].get("scope")
            selection = report["decision"].get("scope_selection", {})
            if scope and selection.get("kind") == "trusted_context":
                counterexample["scope"] = scope["condition"]
                counterexample["scope_evidence"] = selection["evidence"]
            elif scope:
                card["reason"] = "counterexample_without_verified_scope"
                card["observed_counterexample"] = card.pop("new_counterexample")
            if self.frozen and "new_counterexample" in card:
                card["reason"] = "counterexample_recorded_with_frozen_cards"
                card["observed_counterexample"] = card.pop("new_counterexample")
        super()._record_counterexamples(db, business, report)

    def review(self, domain, business, candidate_id, review_delivery, contrast_delivery=None):
        if self.frozen:
            return {"status": "held", "reason": "experience_is_frozen"}
        return super().review(domain, business, candidate_id, review_delivery, contrast_delivery)

    def _verify_scope(self, domain, business, candidate, source, input_hash, contrast_delivery, report):
        if domain != "csv" or contrast_delivery in (candidate["candidate_id"], source.name):
            return None, "scope_requires_distinct_csv_contrast"
        contrast = self._source(domain, contrast_delivery)
        try:
            contrast_hash = _fingerprint(contrast)
            task = self.adapters[domain].open(contrast)
            if not task.ready or _condition(task.observation) != report["condition"]:
                return None, "contrast_incompatible_or_missing_evidence"
            verdicts = {plan: task.execute(plan).status for plan in task.observation.ordered_actions}
            alternatives = [plan for plan, status in verdicts.items() if status == "accepted"]
            if (len(alternatives) != 1 or verdicts[candidate["winner"]] != "rejected" or
                    any(status not in {"accepted", "rejected"} for status in verdicts.values())):
                return None, "contrast_does_not_independently_distinguish_methods"
            _, proofs = _test_plans(task, alternatives[0])
            contrast_source_hash = task.seal(proofs)
            if _fingerprint(contrast) != contrast_hash:
                return None, "contrast_changed_during_review"
        except (EvidenceUnavailable, OSError, ValueError, csv.Error):
            return None, "contrast_input_unavailable"
        receipt = _evidence(domain, contrast)
        facts = report["evidence"]
        if any(entry["source_sha256"] == contrast_source_hash or entry["independent_evidence"] == receipt
               for entry in facts.values()):
            return None, "contrast_is_not_independent"
        bound = [(candidate["candidate_id"], candidate["input_sha256"]), (source.name, input_hash),
                 (contrast_delivery, contrast_hash)]
        observed = [context(self.root, business, delivery, h) for delivery, h in bound]
        origin, positive, negative = (item["facts"] for item in observed)
        conditions = {key: value for key, value in origin.items()
                      if positive.get(key) == value and key in negative and negative[key] != value}
        if len(conditions) != 1:
            return None, "scope_not_uniquely_supported"
        return {"condition": conditions,
                "signals": {delivery: item for (delivery, _), item in zip(bound, observed, strict=True)},
                "contrast": {"delivery": contrast_delivery, "input_sha256": contrast_hash,
                             "source_sha256": contrast_source_hash, "independent_evidence": receipt,
                             "proofs": proofs, "alternative": alternatives[0], "verdicts": verdicts}}, None
