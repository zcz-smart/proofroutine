"""Shared application service for Python, CLI and MCP."""

import csv
from contextlib import contextmanager
import json
from time import perf_counter_ns
from uuid import uuid4

from experience_core.receipt_log import encode
from experience_core.runtime import EvidenceUnavailable
from proofroutine.access import Grant, Policy
from proofroutine.contracts import Task, key, Failure
from .domains import Selection, public, terminal
from .effects import Outbox, cost
from .ledger import ledger, event
from .legacy import v1, v11
from .publication import finish, identity, intact

ROLES = {
    "submit": "operator",
    "attempt": "operator",
    "explain": "operator",
    "review": "reviewer",
    "verify": "reviewer",
    "activate": "publisher",
    "publish": "publisher",
    "pay": "cashier",
    "receive": "witness",
    "configure": "administrator",
}


def held(reason, **extra):
    return {"status": "held", "reason": reason, **extra}


def diagnosis(report):
    if report["status"] == "accepted":
        return "verified"
    if report["reason"] == "independent_evidence_missing_or_invalid":
        return Failure.MISSING.value
    if report["status"] == "rejected":
        return Failure.REJECTED.value
    return Failure.CONFLICT.value


class Trials:
    """Keep a prefix even when a transient read fails mid-fallback."""

    def __init__(self, task):
        self.task = task
        self.steps = []

    def __getattr__(self, name):
        return getattr(self.task, name)

    def execute(self, plan):
        step = {"plan": plan, "status": "temporary_failure"}
        self.steps.append(step)
        result = self.task.execute(plan)
        step.update(status=result.status, issues=list(result.issues))
        return result


class Coordinator:
    _ledger = ledger

    def __init__(self, workspace, *, policy=None, proof_current=None, hook=lambda point: None, **options):
        super().__init__(workspace, **options)
        self.policy = policy
        self.proof_current = proof_current
        self.hook = hook
        self.stage = v1._directory(self.state / "staging")
        for domain in v1.DOMAINS:
            v1._directory(self.stage / domain)

    def require(self, store, business, action):
        # An isolated, trusted local host can bind a stricter policy. No client role flag.
        role = ROLES[action]
        policy = (
            self.policy
            if self.policy is not None
            else Policy({role: Grant(store.workspace, business, role, "normal")})
        )
        return policy.require(role, store.workspace, business, action)

    @contextmanager
    def effects(self, domain, business):
        v1._identifier(business)
        with self._ledger(domain) as log:
            yield Outbox(log, business)

    def _cards(self, db, business, condition):
        cards, applicable = super()._cards(db, business, condition)
        holds = dict(db.execute("SELECT card_id,evidence FROM b_holds WHERE business=?", (business,)))
        for card in cards:
            if card["card_id"] in holds:
                card.update(
                    state="suspended",
                    reason="suspended_by_counterexample",
                    counterexample=json.loads(holds[card["card_id"]]),
                )
        return cards, [c for c in applicable if c["state"] == "active"]

    def _rank_cards(self, db, domain, business, delivery, task, input_hash):
        # The selector never gets a task, its payload, buyer database or manifest.
        asked = False

        def check(cards):
            nonlocal asked
            if asked:
                raise PermissionError("at most one distinguishing question")
            asked = True
            selected, trace = v11.ScopedWorkspace._targeted_choice(
                self, task, cards, business, delivery, input_hash
            )
            return selected, public(trace)

        view = Selection(
            task.observation, task.ready, check if getattr(self, "targeted", False) else None
        )
        return super()._rank_cards(db, domain, business, delivery, view, input_hash)

    def _targeted_choice(self, view, cards, business, delivery, input_hash):
        if view.check is None:
            raise PermissionError("lookup not enabled")
        return view.check(cards)

    def _record_counterexamples(self, db, business, report):
        decision = report["decision"]
        trusted = decision.get("scope_selection", {}).get("kind") == "trusted_context"
        eligible = [
            (c["card_id"], c["new_counterexample"])
            for c in decision["cards"]
            if "new_counterexample" in c and (trusted or "scope" not in c["evidence"])
        ]
        super()._record_counterexamples(db, business, report)
        db.executemany(
            "INSERT OR IGNORE INTO b_holds VALUES(?,?,?)",
            [(business, c, encode(proof)) for c, proof in eligible],
        )

    def review(self, domain, business, candidate_id, review_delivery, contrast_delivery=None):
        for name in (business, candidate_id, review_delivery):
            v1._identifier(name)
        if contrast_delivery is not None and self.profile == "1.0":
            return held("scoped_review_unavailable")
        try:
            with self._ledger(domain) as log:
                log.authorize(business, "review")
                log.authorize(business, "verify")
                task_id = key("legacy", log.store.workspace, domain, candidate_id)
            answer = super().review(domain, business, candidate_id, review_delivery, contrast_delivery)
            return public(answer | {"task_id": task_id})
        except PermissionError:
            return held("not_authorized")
        except (OSError, EvidenceUnavailable):
            return held("temporary_failure")

    def explain(self, domain, business, delivery):
        v1._identifier(business)
        v1._identifier(delivery)
        with self._ledger(domain) as log:
            try:
                log.authorize(business, "explain")
            except PermissionError:
                return held("not_authorized")
            row = self._deliveries(log.db, delivery)
            if not row or row[0] != business:
                return held("unknown_delivery")
            report = json.loads(row[2])
            current, _ = self._cards(log.db, business, report["decision"]["condition"])
            box = Outbox(log, business)
            state = "reconcile" if row[3] == "prepared" else "confirmed" if row[4] else "held"
            reason = report["reason"]
            if state == "confirmed" and not intact(self._outputs(domain, delivery)[1], row[4]):
                reason, state = "approved_output_missing_or_changed", "reconcile"
            return public(
                dict(
                    status="found",
                    phase=row[3],
                    delivery=report,
                    current_cards=current,
                    task_id=report["task_id"],
                    reason=reason,
                    publication=state,
                    business_costs=box.balance(),
                    pending=[x["effect"] for x in box.pending() if x["task"] == report["task_id"]],
                )
            )

    def process(self, domain, business, delivery):
        v1._identifier(business)
        v1._identifier(delivery)
        with self._ledger(domain) as log:
            try:
                log.authorize(business, "submit")
                result = self._process(log, domain, business, delivery)
                if result.get("reason") != "delivery_owned_by_another_business":
                    result.setdefault("task_id", key("legacy", log.store.workspace, domain, delivery))
                return public(result)
            except PermissionError:
                return held("not_authorized")
            except (OSError, EvidenceUnavailable):
                return held("temporary_failure")
            except (ValueError, csv.Error):
                return held("invalid_input_or_proof")

    def _process(self, log, domain, business, delivery):
        store, db = log.store, log.db
        source = self._source(domain, delivery)
        target = self._outputs(domain, delivery)[1]
        for path in (
            self.inbox,
            source.parent,
            source,
            self.outbox,
            target.parent,
            target,
            self.stage,
            self.stage / domain,
        ):
            v1._safe_node(path)
        existing = self._deliveries(db, delivery)
        if existing and existing[0] != business:
            return held("delivery_owned_by_another_business")
        if not source.is_dir():
            if not existing:
                return held("input_missing")
            if source.exists():
                return held("input_identity_conflict")
            digest = existing[1]
        else:
            digest = v1._fingerprint(source)
        task = Task(store.workspace, business, domain, delivery, 1, digest, digest, True)
        if existing:
            if existing[1] != digest:
                return held("input_identity_conflict", task_id=task.id)
            report = json.loads(existing[2])
            if existing[3] == "prepared":
                reason = finish(self, log, report)
                if reason:
                    return held(reason, task_id=task.id, publication="reconcile")
                return report | dict(recovered=True, replay=True)
            if existing[4] and not intact(target, existing[4]):
                return held(
                    "approved_output_missing_or_changed", task_id=task.id, publication="reconcile"
                )
            return report | {"replay": True}
        duplicate = db.execute(
            "SELECT delivery FROM v1_deliveries WHERE business=? AND input_hash=?", (business, digest)
        ).fetchone()
        if duplicate:
            return held(
                "duplicate_input_use_original",
                delivery=duplicate[0],
                task_id=key("legacy", store.workspace, domain, duplicate[0]),
            )
        if target.exists():
            return held("untracked_output_exists", task_id=task.id)
        log.authorize(business, "attempt")
        log.authorize(business, "verify")
        start = perf_counter_ns()
        try:
            trials = Trials(self.adapters[domain].open(source))
        except (KeyError, TypeError, ValueError, FileNotFoundError, csv.Error):
            return held("unsupported_or_incomplete_input", task_id=task.id)
        try:
            report, result = self._evaluate(db, domain, business, delivery, source, trials, digest)
        except (OSError, EvidenceUnavailable):
            with store.write(store.revision):
                event(
                    store,
                    business,
                    "interruption",
                    key("interruption", task.id, store.revision),
                    {"task": task.id, "reason": "temporary_failure", "attempts": trials.steps},
                )
            return held("temporary_failure", task_id=task.id, attempts=trials.steps)
        report = public(report)
        report.update(task_id=task.id, diagnosis=diagnosis(report))
        output = None
        if result is not None:
            temp = self.stage / domain / uuid4().hex
            trials.publish(temp, result)
            output = v1._fingerprint(temp)
            self.hook("staged")
            if not intact(temp, output) or not terminal(
                domain, source, temp, validated=result.rows if domain == "csv" else None
            ):
                return held("terminal_validation_failed", task_id=task.id)
            report.update(
                output=target.relative_to(self.root).as_posix(),
                output_sha256=output,
                effect_id=task.effect("publish", "whole"),
            )
        if v1._fingerprint(source) != digest:
            return held("source_changed_during_execution", task_id=task.id)
        if target.exists():
            return held("untracked_output_exists", task_id=task.id)
        report["elapsed_ns"] = perf_counter_ns() - start
        with store.write(store.revision):
            self._record_counterexamples(db, business, report)
            for i, step in enumerate(report["decision"]["attempts"], 1):
                event(store, business, "trial", task.attempt(i), {"task": task.id, **step})
            cost(
                store,
                business,
                key("duration", task.id),
                task.id,
                "elapsed_ns",
                "ns",
                report["elapsed_ns"],
            )
            if output:
                node = identity(temp)
                db.execute("INSERT INTO b_intents VALUES(?,?,?,?)", (delivery, temp.name, *node))
                event(
                    store,
                    business,
                    "intent",
                    report["effect_id"],
                    dict(report=report, temp=temp.name, file=list(node)),
                )
            else:
                event(store, business, "held", task.id, report)
            db.execute(
                "INSERT INTO v1_deliveries VALUES(?,?,?,?,?,?)",
                (
                    delivery,
                    business,
                    digest,
                    encode(report),
                    "prepared" if output else "finished",
                    output,
                ),
            )
        if output:
            self.hook("intent")
            reason = finish(self, log, report)
            if reason:
                return held(reason, task_id=task.id, publication="reconcile")
        return report


class ExperienceWorkspace(Coordinator, v1.ExperienceWorkspace):
    profile = "1.0"


class ScopedWorkspace(Coordinator, v11.ScopedWorkspace):
    profile = "1.1"
