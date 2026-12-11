"""Host-callable, domain-independent online execution and verified experience learning."""

import json
from pathlib import Path
import sqlite3
from time import perf_counter_ns
from typing import Protocol

from experience_core import ExperienceMemory, Observation
from experience_core.evidence import trace_choice
from experience_core.learning_budget import LearningBudget
from experience_core.metered_budget import MeteredBudget, amount
from experience_core.receipt_log import ReceiptLog


class Execution(Protocol):
    status: str


class DomainTask(Protocol):
    observation: Observation
    ready: bool
    fallback: tuple

    def probe(self, prior): ...
    def execute(self, plan: str) -> Execution: ...
    def publish(self, destination: Path, result: Execution): ...
    def verify(self, plan: str): ...
    def seal(self, proofs) -> str: ...


class Adapter(Protocol):
    name: str

    def open(self, source: Path) -> DomainTask: ...


class EvidenceUnavailable(Exception):
    """An adapter could not bind verification to the input that was processed."""


MODES = ("fixed", "always", "adaptive", "reuse", "metered")
STATUSES = {"accepted", "rejected", "held"}


class ExperienceAgent:
    """One writer per ledger. Each business owns independent receipts and cost history.

    The host passes a single immutable delivery and a fresh publication destination.
    A clean close saves the adaptive budget. After an unclean close, verified receipts
    survive and the next writer explicitly reports that it restarted cost observation.
    """

    def __init__(self, adapter: Adapter, mode, ledger_path, *, cost_objective="time", charge_unit="host-unit"):
        if mode not in MODES or not adapter.name:
            raise ValueError("Expected a named adapter and a supported mode")
        self.adapter = adapter
        self.mode = mode
        self.cost_objective, self.charge_unit = cost_objective, charge_unit
        if mode != "metered" and (cost_objective != "time" or charge_unit != "host-unit"):
            raise ValueError("A host cost objective requires metered mode")
        self.path = Path(ledger_path)
        self.memories = {}
        self.previous_businesses = set()
        self.log = None
        self.lease = None
        self.closed = False
        self.gate = LearningBudget() if mode == "adaptive" else None
        self.resume_status = "fresh"
        # The fixed host does no storage work. Existing cards load once per active business.
        if mode in ("adaptive","metered") or (mode != "fixed" and self.path.exists()):
            self._open_store()

    def _open_store(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # A separate SQLite lock survives for the host session. Its OS lock is
        # released automatically if the host dies, independently of receipt commits.
        lease = sqlite3.connect(str(self.path) + ".lease", timeout=0)
        store = None
        try:
            lease.execute("BEGIN EXCLUSIVE")
            store = ReceiptLog(self.path)
            with store.db:
                store.db.execute("""CREATE TABLE IF NOT EXISTS runtime_state(
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), domain TEXT NOT NULL,
                    budget TEXT NOT NULL, unfinished INTEGER NOT NULL, receipts_at_checkpoint INTEGER NOT NULL)""")
                saved = store.db.execute("SELECT domain,budget,unfinished,receipts_at_checkpoint FROM runtime_state").fetchone()
                if saved is None:
                    if store.db.execute("SELECT 1 FROM receipts LIMIT 1").fetchone():
                        raise ValueError("This historical receipt log has no bound domain; choose a runtime ledger")
                    store.db.execute("INSERT INTO runtime_state VALUES(1,?,'{}',0,0)", (self.adapter.name,))
                elif saved[0] != self.adapter.name:
                    raise ValueError("The experience ledger belongs to another domain")
                elif self.gate is not None:
                    last_receipt = store.db.execute("SELECT COALESCE(MAX(position),0) FROM receipts").fetchone()[0]
                    if saved[2]:
                        self.resume_status = "unclean_budget_reset"
                    elif last_receipt != saved[3]:
                        self.resume_status = "cards_changed_budget_reset"
                    else:
                        self.resume_status = "checkpoint"
                        self.gate = LearningBudget.from_snapshot(json.loads(saved[1]))
                if self.gate is not None:
                    store.db.execute("UPDATE runtime_state SET unfinished=1 WHERE singleton=1")
            if self.mode == "metered":
                existing = store.db.execute("SELECT 1 FROM sqlite_master WHERE name='metered_config'").fetchone()
                self.gate = MeteredBudget(store.db, self.cost_objective, self.charge_unit)
                if existing:
                    if self.gate.changed_businesses:
                        self.resume_status = "cards_changed_budget_reset"
                    elif self.gate.recovered_businesses:
                        self.resume_status = "interrupted_budget_preserved"
                    else:
                        self.resume_status = "checkpoint"
            self.previous_businesses = {row[0] for row in store.db.execute("SELECT DISTINCT business FROM receipts")}
        except BaseException:
            if store is not None:
                store.close()
            lease.close()
            raise
        self.log = store
        self.lease = lease

    def close(self):
        if self.closed:
            return
        if self.log is not None:
            try:
                if self.mode == "adaptive":
                    with self.log.db:
                        self.log.db.execute("""UPDATE runtime_state SET budget=?,unfinished=0,
                            receipts_at_checkpoint=(SELECT COALESCE(MAX(position),0) FROM receipts) WHERE singleton=1""",
                                            (json.dumps(self.gate.snapshot()),))
            finally:
                self.log.close()
                self.lease.close()
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _memory(self, business):
        if business in self.previous_businesses:
            self.memories[business] = self.log.restore(business)
            self.previous_businesses.remove(business)
        return self.memories.get(business)

    def explain(self, business, source):
        """Inspect the current recommendation together with its successes and contrary receipts."""
        if self.closed:
            raise RuntimeError("Agent is closed")
        task = self.adapter.open(Path(source))
        return trace_choice(self._memory(business) or ExperienceMemory(), task.observation)

    def _existing_receipt(self, error, business, case_id, digest, observation, outcomes):
        # Only the two named receipt identity constraints represent normal redelivery.
        identities = {"UNIQUE constraint failed: receipts.business, receipts.case_id",
                      "UNIQUE constraint failed: receipts.business, receipts.digest"}
        if (getattr(error, "sqlite_errorname", "SQLITE_CONSTRAINT_UNIQUE") != "SQLITE_CONSTRAINT_UNIQUE"
                or str(error) not in identities):
            raise error
        previous = self.log.db.execute("SELECT digest FROM receipts WHERE business=? AND case_id=?",
                                       (business, case_id)).fetchone()
        if previous is not None and previous[0] != digest:
            return "case_id_conflict"
        saved = self.log.db.execute("SELECT scope,actions,note,outcomes FROM receipts WHERE business=? AND digest=?",
                                    (business, digest)).fetchone()
        if saved is None:
            raise error
        scope, actions, note, verdicts = saved
        if (scope != observation.scope or json.loads(actions) != list(observation.ordered_actions)
                or note != observation.note or json.loads(verdicts) != outcomes):
            return "evidence_conflict"
        # Same physical input and verdicts can have different valid negative witnesses
        # after learning changes which actions run during routing versus supplemental checks.
        return "duplicate_input"

    def settle(self, business, delivery_id, **measured):
        """Add the host's marginal retry and learning costs after processing this delivery.

        Nanoseconds are additional non-overlapping overhead. Charges use integer units
        chosen when opening the ledger; None means unknown, zero means measured zero.
        Sending the same settlement twice returns the first bill without changing history.
        """
        if self.closed or self.mode != "metered":
            raise ValueError("Settlement requires an open metered agent")
        return self.gate.settle(business, delivery_id, **measured)

    def complete_charge(self, business, delivery_id, *, retry_units=None, learning_units=None):
        """Fill a previously unknown charge for future decisions when its bill arrives."""
        if self.closed or self.mode != "metered":
            raise ValueError("Charge reconciliation requires an open metered agent")
        return self.gate.complete_charge(business, delivery_id, retry_units=retry_units, learning_units=learning_units)

    def pending_settlements(self):
        """Identify completed work awaiting host metering, in delivery order."""
        if self.closed or self.mode != "metered":
            raise ValueError("Pending settlements require an open metered agent")
        return self.log.db.execute("""SELECT business,delivery FROM metered_deliveries
                                   WHERE local IS NOT NULL AND bill IS NULL ORDER BY rowid""").fetchall()

    def handle(self, business, source, destination, *, replay_feedback=None, delivery_id=None):
        if self.mode != "metered":
            if delivery_id is not None:
                raise ValueError("Explicit billing identities require metered mode")
            return self._handle(business, source, destination, replay_feedback, None)
        if self.closed or not isinstance(business, str) or not business:
            raise ValueError("An open agent and a business identifier are required")
        started = perf_counter_ns()
        identity = Path(source).name if delivery_id is None else delivery_id
        if not isinstance(identity, str) or not identity:
            raise ValueError("A nonempty delivery identity is required")
        self.gate.begin(business, identity)
        try:
            facts, times = self._handle(business, source, destination, replay_feedback, identity)
        except BaseException:
            self.gate.interrupt(business, identity)
            raise
        times["total"] = perf_counter_ns() - started
        return facts, times

    def _handle(self, business, source, destination, replay_feedback, delivery_id):
        start = perf_counter_ns()
        if self.closed or not isinstance(business, str) or not business:
            raise ValueError("An open agent and a business identifier are required")
        cost_decision = self.gate.decide(business) if self.gate is not None else None
        request = cost_decision.learn if cost_decision is not None else self.mode == "always"
        decided = perf_counter_ns()
        source = Path(source)
        task = self.adapter.open(source)
        obs = task.observation
        opened = perf_counter_ns()
        memory = self._memory(business)
        prior, support = memory.choose(obs) if memory is not None else (obs.ordered_actions, None)
        index = memory.scopes.get(obs.key) if memory is not None else None
        receipt_count = len(index.receipts) if index else 0
        ranked = perf_counter_ns()
        order, probe = task.probe(prior)
        if len(probe) > 6 or len(order) != len(prior) or set(order) != set(prior):
            raise ValueError("An adapter must preserve every candidate and the six-observation sample limit")
        probed = perf_counter_ns()
        attempts, attempt_ns = [], []
        result = None
        if task.ready:
            for plan in dict.fromkeys((*order, *task.fallback)):
                before = perf_counter_ns()
                result = task.execute(plan)
                attempt_ns.append(perf_counter_ns() - before)
                if result.status not in STATUSES:
                    raise ValueError("Unknown verification status")
                attempts.append([plan, result.status])
                if result.status != "rejected":
                    break
        status = result.status if result is not None else "held"
        routed = perf_counter_ns()
        if status == "accepted":
            task.publish(Path(destination), result)
        published = perf_counter_ns()

        extras, proofs = {}, []
        learn_ns = write_ns = 0
        source_hash = None
        admission = "not_requested" if not request else "not_accepted"
        checked = dict(attempts)
        if request and status == "accepted":
            begin = perf_counter_ns()
            try:
                for plan in obs.ordered_actions:
                    if plan not in checked:
                        verdict, proof = task.verify(plan)
                        if verdict not in STATUSES:
                            raise ValueError("Unknown verification status during counterexample check")
                        extras[plan] = verdict
                        if proof is not None:
                            if proof["plan"] != plan or verdict != "rejected":
                                raise ValueError("Counterexample does not identify the rejected plan")
                            proofs.append(proof)
                checked.update(extras)
                outcomes = {plan: checked[plan] for plan in obs.ordered_actions}
                admission = "unresolved"
                if list(outcomes.values()).count("accepted") == 1 and "held" not in outcomes.values():
                    source_hash = task.seal(proofs)
            except (EvidenceUnavailable, OSError):
                admission = "unverified_source"
            verified = perf_counter_ns()
            learn_ns = verified - begin
            if source_hash is not None:
                if self.log is None:
                    self._open_store()
                if memory is None:
                    memory = self.memories[business] = ExperienceMemory()
                receipt_id = delivery_id if delivery_id is not None else source.name
                try:
                    admission = self.log.append(business, memory, obs, outcomes, receipt_id, source_hash, proofs)
                except sqlite3.IntegrityError as error:
                    admission = self._existing_receipt(error, business, receipt_id, source_hash, obs, outcomes)
                if admission == "duplicate":
                    admission = "duplicate_input"
                write_ns = perf_counter_ns() - verified

        feedback_start = perf_counter_ns()
        wrote = admission == "receipt"
        retry_ns = sum(t for t, (_, s) in zip(attempt_ns, attempts) if s == "rejected") if status == "accepted" else 0
        feedback = dict(retry_ns=retry_ns, learning_ns=learn_ns + write_ns, wrote=wrote)
        if self.gate is not None:
            if replay_feedback is not None and replay_feedback["wrote"] != wrote:
                raise ValueError("Replay purchase differs from the original ledger")
            observed = feedback if replay_feedback is None else replay_feedback
            if self.mode == "metered":
                retried = status == "accepted" and any(s == "rejected" for _,s in attempts)
                purchased = request and status == "accepted"
                amount(observed["retry_ns"])
                amount(observed["learning_ns"])
                if type(observed["wrote"]) is not bool or (observed["retry_ns"] and not retried) or (observed["learning_ns"] and not purchased):
                    raise ValueError("Replay costs incompatible with this delivery")
                self.gate.stage(business, delivery_id, observed, retried, purchased)
            else:
                self.gate.observe(business, **observed)
        support_rejected = support is not None and checked.get(support) == "rejected"
        fallback_from_support = bool(support and len(attempts) > 1 and attempts[0] == [support, "rejected"])
        facts = dict(request=request, gate=cost_decision.as_dict() if cost_decision is not None else None,
                     prior=list(prior), support=support, prior_receipts=receipt_count, order=list(order), probe=probe,
                     attempts=attempts, attempt_ns=attempt_ns, status=status, extras=extras, proofs=proofs,
                     receipt_digest=source_hash, written=wrote, admission=admission, feedback=feedback,
                     support_rejected=support_rejected, fallback_from_support=fallback_from_support,
                     support_displaced_by_probe=bool(support and prior[0] == support and order[0] != support))
        done = perf_counter_ns()
        times = dict(init=0, decide=decided-start, preflight=opened-decided, rank=ranked-opened,
                     probe=probed-ranked, route=routed-probed, publish=published-routed, learn=learn_ns,
                     write=write_ns, feedback=done-feedback_start, shutdown=0, total=done-start)
        return facts, times
