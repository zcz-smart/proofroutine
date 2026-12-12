"""Verified local publication, independent card admission, and persistent decision audit."""

from contextlib import ExitStack, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from experience_core import ExperienceMemory
from experience_core.receipt_log import ReceiptLog, encode
from experience_core.runtime import EvidenceUnavailable

DOMAINS = ("csv", "filing")
IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}", re.ASCII)
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
            *(f"lpt{i}" for i in range(1, 10))}

SCHEMA = """
CREATE TABLE IF NOT EXISTS v1_config(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL, domain TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS v1_deliveries(
    delivery TEXT PRIMARY KEY, business TEXT NOT NULL, input_hash TEXT NOT NULL,
    report TEXT NOT NULL, phase TEXT NOT NULL CHECK(phase IN ('prepared','finished')), output_hash TEXT
);
CREATE INDEX IF NOT EXISTS v1_delivery_inputs ON v1_deliveries(business,input_hash);
CREATE TABLE IF NOT EXISTS v1_cards(
    business TEXT NOT NULL, card_id TEXT NOT NULL, condition TEXT NOT NULL, plan TEXT NOT NULL,
    evidence TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('active','suspended')), contrary TEXT,
    PRIMARY KEY (business, card_id)
);
CREATE TABLE IF NOT EXISTS v1_reviews(
    business TEXT NOT NULL, card_id TEXT NOT NULL, delivery TEXT NOT NULL, input_hash TEXT NOT NULL,
    report TEXT NOT NULL, PRIMARY KEY (business, card_id, delivery)
);
"""


def _identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value) or value in RESERVED:
        raise ValueError("Use a lowercase ASCII name (letters, numbers, hyphen, underscore) of 1–64 characters")
    return value


def _safe_node(path):
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise ValueError(f"Links and junctions are not supported: {path.name}")
    # Python 3.11 on Windows has no Path.is_junction.
    attributes = getattr(path.lstat(), "st_file_attributes", 0) if path.exists() else 0
    if attributes & 0x400:
        raise ValueError(f"Reparse points are not supported: {path.name}")


def _directory(path):
    _safe_node(path)
    path.mkdir(exist_ok=True)
    if not path.is_dir():
        raise ValueError(f"Expected a directory: {path.name}")
    return path


def _file_hash(path):
    with path.open("rb") as source:
        return sha256_stream(source)


def sha256_stream(source):
    digest = sha256()
    for block in iter(lambda: source.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


def _fingerprint(path):
    _safe_node(path)
    if path.is_file():
        return _file_hash(path)
    if not path.is_dir():
        raise ValueError(f"Missing regular file or directory: {path.name}")
    entries = []

    def collect(folder):
        for child in sorted(folder.iterdir()):
            _safe_node(child)
            relative = child.relative_to(path).as_posix()
            if child.is_dir():
                entries.append((relative, "directory"))
                collect(child)
            elif child.is_file():
                entries.append((relative, _file_hash(child)))
            else:
                raise ValueError(f"Unsupported input or output entry: {relative}")

    collect(path)
    return sha256(encode(entries).encode()).hexdigest()


def _condition(observation):
    return {"scope": observation.scope, "note": observation.note.strip().casefold(),
            "actions": sorted(observation.ordered_actions)}


def _evidence(domain, source):
    path = source / ("buyer.json" if domain == "csv" else "manifest.json")
    return {"file": path.name, "sha256": _file_hash(path) if path.is_file() else None}


def _test_plans(task, plan):
    verdicts, proofs = {}, []
    for action in task.observation.ordered_actions:
        if action == plan:
            verdicts[action] = task.execute(action).status
        else:
            verdicts[action], proof = task.verify(action)
            if proof is not None:
                proofs.append(proof)
    return verdicts, proofs


def _adapters():
    from cross_domain.csv_domain import CsvAdapter
    from cross_domain.filing_domain import FilingAdapter
    return {"csv": CsvAdapter(), "filing": FilingAdapter()}


class ExperienceWorkspace:
    """One local writer at a time. Python and MCP open the same workspace."""

    def __init__(self, workspace):
        self.root = Path(workspace).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.inbox = _directory(self.root / "inbox")
        self.outbox = _directory(self.root / "outbox")
        self.state = _directory(self.root / "state")
        self.stage = _directory(self.outbox / ".experience-staging")
        self.adapters = _adapters()
        for domain in DOMAINS:
            for parent in (self.inbox, self.outbox, self.stage):
                _directory(parent / domain)

    @contextmanager
    def _ledger(self, domain):
        if domain not in DOMAINS:
            raise ValueError("Choose csv or filing")
        ledger_path = self.state / f"{domain}.sqlite3"
        lease_path = ledger_path.with_suffix(".lease")
        for path in (ledger_path, lease_path, Path(str(ledger_path) + "-wal"), Path(str(ledger_path) + "-shm")):
            _safe_node(path)
        with ExitStack() as stack:
            lease = sqlite3.connect(lease_path, timeout=10)
            stack.callback(lease.close)
            lease.execute("BEGIN EXCLUSIVE")
            # A previous runtime ledger needs a deliberate read-only audit. A v1
            # writer must never stamp it as new or activate its historical cards.
            if ledger_path.exists():
                with sqlite3.connect(ledger_path) as inspected:
                    stack.callback(inspected.close)
                    tables = {row[0] for row in inspected.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if tables and "v1_config" not in tables and (tables - {"receipts", "sqlite_sequence"} or
                            inspected.execute("SELECT 1 FROM receipts LIMIT 1").fetchone()):
                        raise ValueError("Existing ledger is not v1.0. Run inspect-legacy on a separate copy.")
                    if "v1_config" in tables:
                        config = inspected.execute("SELECT version,domain FROM v1_config WHERE singleton=1").fetchone()
                        if config != (1, domain):
                            raise ValueError("Unsupported or wrong-domain v1 ledger")
            log = ReceiptLog(ledger_path)
            stack.callback(log.close)
            with log.db:
                log.db.executescript(SCHEMA)
                log.db.execute("INSERT OR IGNORE INTO v1_config VALUES(1,1,?)", (domain,))
            yield log

    def _source(self, domain, delivery):
        return self.inbox / domain / _identifier(delivery)

    def _outputs(self, domain, delivery):
        name = delivery + (".csv" if domain == "csv" else "")
        return self.stage / domain / name, self.outbox / domain / name

    def _deliveries(self, db, delivery):
        return db.execute("""SELECT business,input_hash,report,phase,output_hash
                             FROM v1_deliveries WHERE delivery=?""", (delivery,)).fetchone()

    def _finish_publication(self, db, domain, delivery, output_hash):
        staging, published = self._outputs(domain, delivery)
        _safe_node(published)
        _safe_node(staging)
        if published.exists():
            if _fingerprint(published) != output_hash:
                raise ValueError("Existing output differs from the durably prepared output")
        else:
            if not staging.exists() or _fingerprint(staging) != output_hash:
                raise ValueError("The durably prepared output is missing or changed")
            staging.rename(published)
        with db:
            db.execute("UPDATE v1_deliveries SET phase='finished' WHERE delivery=?", (delivery,))

    def _cards(self, db, business, condition):
        rows = db.execute("""SELECT card_id,condition,plan,evidence,state,contrary
                             FROM v1_cards WHERE business=? ORDER BY card_id""", (business,))
        cards = []
        for card_id, encoded, plan, evidence, state, contrary in rows:
            applies = json.loads(encoded)
            reason = ("suspended_by_counterexample" if state == "suspended" else
                      "applicable" if applies == condition else "condition_mismatch")
            cards.append({"card_id": card_id, "condition": applies, "plan": plan, "state": state,
                          "evidence": json.loads(evidence), "reason": reason,
                          "counterexample": json.loads(contrary) if contrary else None})
        applicable = [card for card in cards if card["reason"] == "applicable"]
        plans = {card["plan"] for card in applicable}
        for card in applicable:
            card["reason"] = "recommendable" if len(plans) == 1 else "conflicting_verified_cards"
        return cards, applicable if len(plans) == 1 else []

    def _rank_cards(self, db, domain, business, delivery, task, input_hash):
        cards, applicable = self._cards(db, business, _condition(task.observation))
        return cards, applicable, {}

    def _record_counterexamples(self, db, business, report):
        for card in report["decision"]["cards"]:
            if "new_counterexample" in card:
                db.execute("UPDATE v1_cards SET state='suspended', contrary=? WHERE business=? AND card_id=?",
                           (encode(card["new_counterexample"]), business, card["card_id"]))

    def process(self, domain, business, delivery):
        _identifier(business)
        _identifier(delivery)
        with self._ledger(domain) as log:
            db = log.db
            source = self._source(domain, delivery)
            existing = self._deliveries(db, delivery)
            if existing and existing[0] != business:
                return {"status": "held", "reason": "delivery_owned_by_another_business"}
            if not source.is_dir():
                if existing is None:
                    return {"status": "held", "reason": "input_missing"}
                if source.exists() or source.is_symlink():
                    return {"status": "held", "reason": "input_identity_conflict"}
                input_hash = existing[1]
            else:
                input_hash = _fingerprint(source)
            if existing:
                if existing[1] != input_hash:
                    return {"status": "held", "reason": "input_identity_conflict"}
                report, phase, output_hash = json.loads(existing[2]), existing[3], existing[4]
                if phase == "prepared":
                    try:
                        self._finish_publication(db, domain, delivery, output_hash)
                    except (OSError, ValueError) as error:
                        return {"status": "held", "reason": "publication_recovery_needed", "detail": str(error)}
                    return report | {"replay": True, "recovered": True}
                if output_hash:
                    published = self._outputs(domain, delivery)[1]
                    if not published.exists() or _fingerprint(published) != output_hash:
                        return {"status": "held", "reason": "approved_output_missing_or_changed"}
                return report | {"replay": True}

            duplicate = db.execute("SELECT delivery FROM v1_deliveries WHERE business=? AND input_hash=?",
                                   (business, input_hash)).fetchone()
            if duplicate is not None:
                return {"status": "held", "reason": "duplicate_input_use_original", "delivery": duplicate[0]}
            try:
                task = self.adapters[domain].open(source)
            except (OSError, ValueError, KeyError, TypeError) as error:
                return {"status": "held", "reason": "unsupported_or_incomplete_input", "detail": str(error)}
            report, result = self._evaluate(db, domain, business, delivery, source, task, input_hash)
            staging, published = self._outputs(domain, delivery)
            _safe_node(published)
            if published.exists():
                return {"status": "held", "reason": "untracked_output_exists"}
            output_hash = None
            if result is not None:
                # A crash before the intent is committed leaves only temporary data.
                # Replace any abandoned internal staging after computing a fresh result.
                _safe_node(staging)
                if staging.exists():
                    from shutil import rmtree
                    if staging.is_dir():
                        rmtree(staging)
                    else:
                        staging.unlink()
                task.publish(staging, result)
                output_hash = _fingerprint(staging)
                report["output"] = published.relative_to(self.root).as_posix()
                report["output_sha256"] = output_hash
            if _fingerprint(source) != input_hash:
                return {"status": "held", "reason": "source_changed_during_execution"}
            with db:
                self._record_counterexamples(db, business, report)
                db.execute("INSERT INTO v1_deliveries VALUES(?,?,?,?,?,?)",
                           (delivery, business, input_hash, encode(report), "prepared" if output_hash else "finished",
                            output_hash))
            if output_hash:
                try:
                    self._finish_publication(db, domain, delivery, output_hash)
                except (OSError, ValueError) as error:
                    return {"status": "held", "reason": "publication_recovery_needed", "detail": str(error)}
            return report

    def _evaluate(self, db, domain, business, delivery, source, task, input_hash):
        observation = task.observation
        condition = _condition(observation)
        cards, applicable, selection = self._rank_cards(db, domain, business, delivery, task, input_hash)
        preferred = applicable[0]["plan"] if applicable else None
        prior = ([preferred, *(plan for plan in observation.ordered_actions if plan != preferred)]
                 if preferred else list(observation.ordered_actions))
        report = {"domain": domain, "business": business, "delivery": delivery, "input_sha256": input_hash,
                  "independent_evidence": _evidence(domain, source), "status": "held", "output": None,
                  "candidate_id": None, "decision": {"condition": condition, "cards": cards, "used_card": None,
                                                      "attempts": [], "prior": prior, "probe": [], **selection}}
        if not task.ready:
            report["reason"] = "independent_evidence_missing_or_invalid"
            for card in applicable:
                card["reason"] = "held_without_independent_evidence"
            return report, None

        order, probe = task.probe(prior)
        if len(probe) > 6 or sorted(order) != sorted(prior):
            raise ValueError("Invalid adapter probe")
        report["decision"]["probe"] = probe
        attempts = report["decision"]["attempts"]
        for plan in dict.fromkeys((*order, *task.fallback)):
            result = task.execute(plan)
            attempts.append({"plan": plan, "status": result.status, "issues": list(result.issues)})
            if result.status != "rejected":
                break
        report["status"] = result.status
        if result.status != "accepted":
            report["reason"] = "independent_validation_" + result.status
            for card in applicable:
                card["reason"] = "did_not_pass_independent_validation"
            return report, None

        try:
            digest = task.seal([])
        except (EvidenceUnavailable, OSError):
            report.update(status="held", reason="source_changed_during_execution")
            return report, None
        report["source_sha256"] = digest
        report["winner"] = plan
        report["reason"] = "accepted_by_independent_evidence"
        if plan in observation.ordered_actions:
            report["candidate_id"] = delivery
        if preferred == plan:
            report["decision"]["used_card"] = applicable[0]["card_id"]
            for card in applicable:
                card["reason"] = ("used_after_independent_validation" if card is applicable[0]
                                  else "equivalent_verified_plan")
            report["candidate_id"] = None
        elif preferred:
            contrary_status, witness = task.verify(preferred)
            if contrary_status == "rejected" and witness is not None:
                try:
                    task.seal([witness])
                except (EvidenceUnavailable, OSError, ValueError):
                    witness = None
            if contrary_status == "rejected" and witness is not None:
                counterexample = {"delivery": delivery, "input_sha256": input_hash,
                                  "independent_evidence": report["independent_evidence"],
                                  "witness": witness, "accepted_alternative": plan}
                for card in applicable:
                    card.update(reason="rejected_by_reliable_counterexample", new_counterexample=counterexample)
            else:
                for card in applicable:
                    card["reason"] = "deferred_without_confirmed_counterexample"
        return report, result

    def explain(self, domain, business, delivery):
        _identifier(business)
        _identifier(delivery)
        with self._ledger(domain) as log:
            row = self._deliveries(log.db, delivery)
            if row is None or row[0] != business:
                return {"status": "held", "reason": "unknown_delivery"}
            report = json.loads(row[2])
            condition = report["decision"]["condition"]
            current, _ = self._cards(log.db, business, condition)
            return {"status": "found", "phase": row[3], "delivery": report, "current_cards": current}

    def review(self, domain, business, candidate_id, review_delivery, contrast_delivery=None):
        for value in (business, candidate_id, review_delivery):
            _identifier(value)
        if contrast_delivery is not None:
            _identifier(contrast_delivery)
        with self._ledger(domain) as log:
            db = log.db
            record = self._deliveries(db, candidate_id)
            if record is None or record[0] != business or record[3] != "finished":
                return {"status": "held", "reason": "candidate_not_published"}
            candidate = json.loads(record[2])
            if candidate["candidate_id"] != candidate_id:
                return {"status": "held", "reason": "delivery_did_not_propose_a_candidate"}
            if candidate_id == review_delivery:
                return {"status": "held", "reason": "review_requires_a_separate_delivery"}
            source = self._source(domain, review_delivery)
            if not source.is_dir():
                return {"status": "held", "reason": "review_input_missing"}
            input_hash = _fingerprint(source)
            previous = db.execute("""SELECT input_hash,report FROM v1_reviews
                                   WHERE business=? AND card_id=? AND delivery=?""",
                                  (business, candidate_id, review_delivery)).fetchone()
            if previous:
                if previous[0] != input_hash:
                    return {"status": "held", "reason": "review_input_identity_conflict"}
                report = json.loads(previous[1])
                if report.get("contrast_delivery") != contrast_delivery:
                    return {"status": "held", "reason": "review_contrast_identity_conflict"}
                return report | {"replay": True}
            if db.execute("SELECT 1 FROM v1_cards WHERE business=? AND card_id=?",
                          (business, candidate_id)).fetchone():
                return {"status": "held", "reason": "candidate_already_reviewed"}
            report, sealed = self._verify_candidate(domain, candidate, source, input_hash)
            if contrast_delivery is not None:
                report["contrast_delivery"] = contrast_delivery
                if sealed is not None:
                    scope, reason = self._verify_scope(domain, business, candidate, source, input_hash,
                                                       contrast_delivery, report)
                    if scope is None:
                        # A later independent contrast can finish a held review.
                        return report | {"status": "held", "card_id": None, "reason": reason}
                    report["evidence"]["scope"] = scope
            with db:
                db.execute("BEGIN IMMEDIATE")
                # Store the verified receipt with the core ledger's format. Its
                # uniqueness and the release card are both protected by the lease.
                if sealed is not None:
                    observation, outcomes, proofs, digest = sealed
                    case_id = f"v1/{candidate_id}"
                    memory = log.restore(business)
                    duplicate = db.execute("SELECT case_id FROM receipts WHERE business=? AND digest=?",
                                           (business, digest)).fetchone()
                    if duplicate is not None and duplicate[0] != case_id:
                        report.update(status="held", reason="review_evidence_already_used", card_id=None)
                    else:
                        log.append(business, memory, observation, outcomes, case_id, digest, proofs, commit=False)
                        db.execute("INSERT INTO v1_cards VALUES(?,?,?,?,?,'active',NULL)",
                                   (business, candidate_id, encode(report["condition"]), candidate["winner"],
                                    encode(report["evidence"])))
                db.execute("INSERT INTO v1_reviews VALUES(?,?,?,?,?)",
                           (business, candidate_id, review_delivery, input_hash, encode(report)))
            return report

    def _verify_scope(self, domain, business, candidate, source, input_hash, contrast_delivery, report):
        return None, "scoped_review_unavailable"

    def _verify_candidate(self, domain, candidate, source, input_hash):
        condition = candidate["decision"]["condition"]
        origin = self._source(domain, candidate["candidate_id"])
        winner = candidate["winner"]
        report = {"status": "held", "card_id": None, "condition": condition, "plan": winner,
                  "candidate_id": candidate["candidate_id"], "review_delivery": source.name}
        if not origin.is_dir() or _fingerprint(origin) != candidate["input_sha256"]:
            return report | {"reason": "candidate_source_changed_or_missing"}, None
        published = self._outputs(domain, candidate["candidate_id"])[1]
        if not published.exists() or _fingerprint(published) != candidate["output_sha256"]:
            return report | {"reason": "candidate_output_changed_or_missing"}, None
        origin_task, review_task = (self.adapters[domain].open(path) for path in (origin, source))
        if not review_task.ready:
            return report | {"reason": "review_evidence_missing_or_invalid"}, None
        if _condition(review_task.observation) != condition:
            return report | {"reason": "review_condition_mismatch"}, None
        origin_outcome, origin_proofs = _test_plans(origin_task, winner)
        outcomes, proofs = _test_plans(review_task, winner)
        report["practice_verdicts"], report["review_verdicts"] = origin_outcome, outcomes
        expected = {action: ("accepted" if action == winner else "rejected") for action in condition["actions"]}
        if origin_outcome != expected or outcomes != expected:
            return report | {"reason": "unique_success_did_not_repeat"}, None
        try:
            first_digest, digest = origin_task.seal(origin_proofs), review_task.seal(proofs)
        except (EvidenceUnavailable, OSError, ValueError):
            return report | {"reason": "review_could_not_bind_evidence"}, None
        if first_digest == digest or _evidence(domain, origin) == _evidence(domain, source):
            return report | {"reason": "review_is_not_independent"}, None
        if _fingerprint(source) != input_hash or _fingerprint(origin) != candidate["input_sha256"]:
            return report | {"reason": "source_changed_during_review"}, None
        # Use the same validation rule as the persisted experience core.
        observation = review_task.observation
        if ExperienceMemory().record(observation, outcomes, candidate["candidate_id"], digest) != "receipt":
            return report | {"reason": "core_refused_experience"}, None
        evidence = {
            "practice": {"delivery": origin.name, "source_sha256": first_digest,
                         "independent_evidence": _evidence(domain, origin), "proofs": origin_proofs,
                         "output_sha256": candidate["output_sha256"]},
            "review": {"delivery": source.name, "source_sha256": digest,
                       "independent_evidence": _evidence(domain, source), "proofs": proofs},
        }
        report.update(status="verified", card_id=candidate["candidate_id"],
                      reason="same_unique_method_on_two_distinct_deliveries", evidence=evidence)
        return report, (observation, outcomes, proofs, digest)


def inspect_legacy(path):
    """Read old portable runtime receipts without activating or modifying them."""
    path = Path(path).resolve(strict=True)
    with ExitStack() as stack:
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        stack.callback(db.close)
        runtime = {row[1] for row in db.execute("PRAGMA table_info(runtime_state)")}
        receipts = {row[1] for row in db.execute("PRAGMA table_info(receipts)")}
        if not {"singleton", "domain", "budget", "unfinished", "receipts_at_checkpoint"} <= runtime or not {
                "position", "business", "case_id", "digest", "scope", "actions", "note", "outcomes", "proofs"} <= receipts:
            raise ValueError("Unsupported legacy ledger. Expected the portable runtime schema.")
        domain = db.execute("SELECT domain FROM runtime_state WHERE singleton=1").fetchone()
        if not domain or domain[0] not in DOMAINS:
            raise ValueError("Unsupported legacy domain")
        rows = db.execute("""SELECT business,case_id,digest,scope,note,actions,outcomes,proofs
                             FROM receipts ORDER BY position""").fetchall()
        return {"format": "portable-runtime", "domain": domain[0], "active_in_v1": False, "receipts": [
            {"business": business, "case_id": case, "digest": digest, "scope": scope, "note": note,
             "actions": json.loads(actions), "outcomes": json.loads(outcomes), "proofs": json.loads(proofs)}
            for business, case, digest, scope, note, actions, outcomes, proofs in rows]}
