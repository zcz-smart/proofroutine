"""Store learned conditions next to their independently admitted parent cards."""

from contextlib import contextmanager
import csv
from hashlib import sha256
import json
from time import perf_counter_ns

from experience_core.receipt_log import encode
from experience_core.runtime import EvidenceUnavailable
from release_discovery.rules import enumerate_rules, matches, observe, parse_rule
from release_v1.engine import _condition, _evidence, _fingerprint, _identifier, _test_plans
from release_v11._base import ScopedWorkspace


SCHEMA = """CREATE TABLE IF NOT EXISTS discovered_conditions(
    business TEXT NOT NULL, id TEXT NOT NULL, parent_id TEXT NOT NULL,
    rule TEXT NOT NULL, evidence TEXT NOT NULL, suspended TEXT,
    PRIMARY KEY (business, id)
)"""


class DiscoveryWorkspace(ScopedWorkspace):
    @contextmanager
    def _ledger(self, domain):
        with super()._ledger(domain) as log:
            if domain == "csv":
                with log.db:
                    log.db.execute(SCHEMA)
            yield log

    def _rank_cards(self, db, domain, business, delivery, task, input_hash):
        cards, selected, info = super()._rank_cards(db, domain, business, delivery, task, input_hash)
        if domain != "csv":
            return cards, selected, info
        stored = db.execute("SELECT id,parent_id,rule,suspended FROM discovered_conditions WHERE business=? ORDER BY id",
                            (business,)).fetchall()
        if not stored:
            return cards, selected, info
        visible = observe(task, self._source(domain, delivery))
        parents = {card["card_id"]: card for card in cards if card["state"] == "active"
                   and card["condition"] == _condition(task.observation)}
        active = [(rule_id, parent, json.loads(raw)) for rule_id, parent, raw, stopped in stored
                  if stopped is None and parent in parents]
        hits = [(rule_id, parent, rule) for rule_id, parent, rule in active if matches(rule, visible)]
        learned = {rule["plan"] for _, _, rule in hits}
        known = {card["plan"] for card in selected}
        trace = {"visible": visible, "matched": [{"id": i, "parent": p, "rule": r} for i, p, r in hits],
                 "active_rules": len(active), "considered_rules": len(stored)}
        info["discovery"] = trace
        if not hits:
            trace["reason"] = "no_verified_rule_matches_visible_evidence"
            return cards, selected, info
        if len(known | learned) != 1:
            trace["reason"] = "conflicting_available_conditions"
            for card in selected:
                card["reason"] = "learned_rule_conflicts_with_trusted_context"
            info["scope_selection"] = info.get("scope_selection", {}) | {"kind": "fallback", "recommended_plan": None}
            return cards, [], info
        if selected:
            trace["reason"] = "agrees_with_trusted_context"
            return cards, selected, info
        trace["reason"] = "unique_verified_rule_plan"
        selected = [parents[parent] for parent in dict.fromkeys(parent for _, parent, _ in hits)]
        for card in selected:
            card["reason"] = "independently_verified_learned_condition"
        info["scope_selection"] = info.get("scope_selection", {}) | {
            "kind": "learned_condition", "recommended_plan": next(iter(learned)),
            "recommended_cards": [card["card_id"] for card in selected]}
        return cards, selected, info

    def _record_counterexamples(self, db, business, report):
        decision = report["decision"]
        if decision.get("scope_selection", {}).get("kind") == "learned_condition":
            trace = decision["discovery"]
            parents = {card["card_id"]: card["new_counterexample"] for card in decision["cards"]
                       if "new_counterexample" in card}
            if parents and not self.frozen:
                stopped = [hit["id"] for hit in trace["matched"] if hit["parent"] in parents]
                for hit in trace["matched"]:
                    if hit["id"] in stopped:
                        db.execute("UPDATE discovered_conditions SET suspended=? WHERE business=? AND id=?",
                                   (encode(parents[hit["parent"]]), business, hit["id"]))
                trace["suspended_learned_conditions"] = stopped
        super()._record_counterexamples(db, business, report)

    def _receipt(self, delivery, condition, origin_plan):
        folder = self._source("csv", _identifier(delivery))
        identity = _fingerprint(folder)
        task = self.adapters["csv"].open(folder)
        receipt = {"delivery": delivery, "input_sha256": identity, "visible": observe(task, folder),
                   "buyer": _evidence("csv", folder), "winner": None}
        if not task.ready or _condition(task.observation) != condition:
            return receipt | {"status": "insufficient_or_outside_parent_scope"}
        verdicts, proofs = _test_plans(task, origin_plan)
        wins = [p for p, status in verdicts.items() if status == "accepted"]
        try:
            source_hash = task.seal(proofs)
            if _fingerprint(folder) != identity:
                raise EvidenceUnavailable("source changed")
        except (EvidenceUnavailable, OSError, ValueError, csv.Error):
            return receipt | {"status": "unbound_evidence", "verdicts": verdicts}
        certain = len(wins) == 1 and set(verdicts.values()) <= {"accepted", "rejected"}
        return receipt | {"status": "independently_verified" if certain else "no_unique_verified_route",
                          "winner": wins[0] if certain else None, "verdicts": verdicts,
                          "source_sha256": source_hash, "proofs": proofs}

    def discover(self, business, train, review, old, *, candidates=None):
        """Verify a proposal against independent receipts before committing it."""
        if self.frozen:
            return {"status": "held", "reason": "experience_is_frozen"}
        if not train or not review or not old or len(set(train + review + old)) != len(train + review + old):
            raise ValueError("Practice, independent review and old-task files must be distinct")
        for name in (business, *train, *review, *old):
            _identifier(name)
        started = perf_counter_ns()
        with self._ledger("csv") as log:
            db = log.db
            rows = db.execute("SELECT card_id,condition,plan,evidence FROM v1_cards WHERE business=? AND state='active'",
                              (business,)).fetchall()
            if len(rows) != 2 or len({row[2] for row in rows}) != 2 or len({row[1] for row in rows}) != 1:
                raise ValueError("Discovery requires two independently admitted active methods in a common scope")
            by_plan = {plan: card for card, _, plan, evidence in rows if "scope" in json.loads(evidence)}
            if len(by_plan) != 2:
                raise ValueError("Both parent cards must have established independent scope and evidence")
            condition = json.loads(rows[0][1])
            all_receipts = [self._receipt(name, condition, rows[0][2]) for name in (*train, *review, *old)]
            practice, rest = all_receipts[:len(train)], all_receipts[len(train):]
            review_rows, old_rows = rest[:len(review)], rest[len(review):]
            fingerprints = [row["input_sha256"] for row in all_receipts]
            # Identical public inputs with conflicting evidence can be legitimate
            # controls within a stage; complete inputs and stage sources are separate.
            if len(set(fingerprints)) != len(fingerprints):
                raise ValueError("Discovery confused reused complete inputs with independent cases")
            stages = [{row.get("source_sha256") for row in records} - {None} for records in (practice, review_rows, old_rows)]
            if any(a & b for i, a in enumerate(stages) for b in stages[i+1:]):
                raise ValueError("Practice, validation and old-task supplier files overlap")
            collected = perf_counter_ns()
            generated = enumerate_rules(practice) if candidates is None else candidates
            proposed = perf_counter_ns()
            results, inserts = [], []
            for raw in generated:
                try:
                    rule = parse_rule(raw, by_plan)
                except (TypeError, ValueError) as exc:
                    results.append({"input": raw, "admitted": False, "why": str(exc)})
                    continue
                plan = rule["plan"]
                parent = by_plan[plan]
                applied = {key: [row["delivery"] for row in records if matches(rule, row["visible"])]
                           for key, records in (("practice", practice), ("review", review_rows), ("old", old_rows))}
                supported = [row for row in review_rows if row["delivery"] in applied["review"] and row["winner"] == plan]
                contrasts = [row for row in review_rows if row["winner"] not in (None, plan) and
                             row["delivery"] not in applied["review"]]
                bad = [row["delivery"] for row in all_receipts if row["winner"] != plan and
                       matches(rule, row["visible"])]
                training_hits = [row for row in practice if row["delivery"] in applied["practice"] and row["winner"] == plan]
                receipt_hashes = {row["buyer"]["sha256"] for row in supported}
                alternative_support = [[row["delivery"] for row in supported
                                        if matches({"plan": plan, "any": [test]}, row["visible"])]
                                       for test in rule["any"]]
                old_preserved = bool(old_rows) and all(row["winner"] in by_plan for row in old_rows)
                passed = (bool(training_hits) and len(receipt_hashes - {None}) >= 2 and bool(contrasts)
                          and all(alternative_support) and old_preserved and not bad)
                why = "independent_review_passed" if passed else "positive_negative_or_old_task_gate_failed"
                result = {"rule": rule, "parent": parent, "admitted": passed, "why": why, "matched": applied,
                          "wrong_matches": bad, "review_positives": [r["delivery"] for r in supported],
                          "near_negatives_skipped": [r["delivery"] for r in contrasts], "old_preserved": old_preserved,
                          "independent_support_by_alternative": alternative_support}
                if passed:
                    rule_id = sha256(encode([business, parent, rule]).encode()).hexdigest()[:24]
                    result["id"] = rule_id
                    failure_rows = [row for row in practice if row["delivery"] in applied["practice"]]
                    inserts.append((business, rule_id, parent, encode(rule), encode({
                        "practice": failure_rows, "independent_positive": supported,
                        "independent_negative": contrasts, "old_tasks": old_rows,
                        "proposal_origin": "program" if candidates is None else "luna"})))
                results.append(result)
            checked = perf_counter_ns()
            prior_writes = db.total_changes
            with db:
                db.executemany("INSERT OR IGNORE INTO discovered_conditions VALUES(?,?,?,?,?,NULL)", inserts)
            written = perf_counter_ns()
            new_conditions = db.total_changes - prior_writes
        return {"status": "complete", "receipts": practice, "independent_review": review_rows, "old_tasks": old_rows,
                "results": results, "admitted": sum(r["admitted"] for r in results), "new_conditions": new_conditions,
                "parents": by_plan, "cost_ns": {"tool_attempts": collected - started,
                "condition_search": proposed - collected, "independent_gate": checked - proposed,
                "sqlite_write": written - checked}}
