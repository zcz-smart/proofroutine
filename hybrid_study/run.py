"""Compare direct extraction and immediate Luna writing with matched CSV inputs."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from time import perf_counter_ns

from benchmark import encoded
from longitudinal.run import ask
from routing_study.fallback import trace
from stable_learning.fixtures import materialize, schedule
from stable_learning.run import (EXECUTE, STUDY_DDL, activate, measured, persist_file, reflect,
                                run_training, training_row)
from workflow_study.engine import canonical, grade
from workflow_study.memory import Receipt, propose
from workflow_study.report import output_sha
from workflow_study.routing import route
from workflow_study.run import DDL, REFLECT_FIELDS, timed_query


SEEDS = (3411, 3412)
ARMS = ("fixed_skill", "luna_writer", "hybrid_writer")
REVIEW = """Two independently checked CSV files have the same structural scope but successful
steps differ. Decide whether a single recorded plan can be reused for both. Return identical
case_id, store=true, the exact scope as when, one supplied plan, and a short stop_when.
Choose store=false if the evidence does not support a common plan. The program will independently
replay both files. No tools, invented operations, labels, or data."""
HYBRID_DDL = """
CREATE TABLE hybrid_cards(seed INTEGER, card_id TEXT, scope TEXT, origin TEXT, independent TEXT,
 route TEXT, candidates TEXT, chosen TEXT, status TEXT, review_call INTEGER, PRIMARY KEY(seed,card_id));
CREATE TABLE hybrid_support(seed INTEGER, card_id TEXT, case_id TEXT, result TEXT, output_sha TEXT,
 elapsed_ns INTEGER, PRIMARY KEY(seed,card_id,case_id));
"""


def normalize_csv(plan, scope):
    value = canonical(plan)
    if "," not in scope:
        role = scope.partition("=")[0]
        value = value.replace(f"|select:{role}|", "|")
    return value


def receipts(db, seed, left, right):
    items = (left, right)
    proofs = []
    for spec, case, observation in items:
        recorded = training_row(db, seed, spec.key)
        proofs.append(Receipt(spec.key, sha256(case.task.payload).hexdigest(), observation["section_signature"],
                              recorded["plan"], case.buyer is not None and recorded["status"] == "accepted"))
    return proofs


def review_item(origin, decision, pair):
    return {"case_id": origin.key, "scope": decision.scope, "plans": decision.plans,
            "receipts": [{"case_id": receipt.case_id, "successful_plan": receipt.plan} for receipt in pair]}


def approved_review(reply, decision):
    if reply is None or not reply["store"]:
        return None
    plan = reply["plan"].strip().lower()
    if plan in decision.plans and reply["when"] == decision.scope and reply["stop_when"].strip():
        return plan
    return None


def hybrid_write(db, seed, first, proofs, query):
    proposals, questions = [], []
    for left, right in zip(first, proofs, strict=True):
        pair = receipts(db, seed, left, right)
        decision = propose(pair, normalize_csv)
        if decision.status == "review":
            questions.append(review_item(left[0], decision, pair))
        proposals.append((left, right, decision))
    call, replies = None, {}
    if questions:
        call, replies = timed_query(db, seed, "hybrid_writer", "learning", "review", REVIEW, REFLECT_FIELDS, questions, query)
    with db:
        for left, right, decision in proposals:
            origin, independent = left[0].key, right[0].key
            key = f"wf-{origin}"
            chosen = (decision.plans[0] if decision.status == "automatic"
                      else approved_review(replies.get(origin), decision))
            state = "held"
            if chosen:
                accepted = []
                for spec, case, obs in (left, right):
                    start = perf_counter_ns()
                    result = EXECUTE(case, obs, chosen)
                    elapsed = perf_counter_ns() - start
                    db.execute("INSERT INTO hybrid_support VALUES (?,?,?,?,?,?)",
                               (seed, key, spec.key, encoded(result.public()), output_sha(result), elapsed))
                    accepted.append(result.status == "accepted")
                state = "active" if all(accepted) else "failed_verification"
            db.execute("INSERT INTO hybrid_cards VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (seed, key, decision.scope, origin, independent, decision.status, encoded(decision.plans),
                        chosen, state, call if origin in replies else None))


def catalogs(db, seed):
    return {"fixed_skill": {}, "luna_writer": {
        row["observation_key"]: (row["card_id"], row["plan"]) for row in db.execute(
            "SELECT * FROM learned WHERE seed=? AND status='active' ORDER BY card_id DESC", (seed,))},
        "hybrid_writer": {row["scope"]: (row["card_id"], row["chosen"]) for row in db.execute(
            "SELECT * FROM hybrid_cards WHERE seed=? AND status='active' ORDER BY card_id DESC", (seed,))}}


def score(case, obs, catalog):
    card, preferred = catalog.get(obs["section_signature"], (None, None))
    result = route(case, obs, preferred, run_plan=EXECUTE)
    return card, preferred, result


def scored_first(case, key, result):
    first = bool(case.expected == "accepted" and result.attempts and result.attempts[0][1].rows == case.truth)
    return first, bool(key and first and result.reason == "preferred")


def score_cohort(db, folder, seed, specs):
    known = catalogs(db, seed)
    for index, spec in enumerate(specs):
        case = materialize(spec)
        obs = persist_file(db, folder, spec, case)
        pivot = (index + SEEDS.index(seed)) % len(ARMS)
        for position, arm in enumerate((*ARMS[pivot:], *ARMS[:pivot])):
            start = perf_counter_ns()
            key, preferred, result = score(case, obs, known[arm])
            elapsed = perf_counter_ns() - start
            first, reused = scored_first(case, key, result)
            db.execute("INSERT INTO heldout VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (seed, spec.key, arm, position, preferred, key, result.result.status, grade(case, result.result),
                        output_sha(result.result), first, reused, len(result.attempts),
                        encoded({"reason": result.reason, "attempts": trace(result)}), elapsed))
        db.commit()


def prepare(db, folder, specs):
    items = []
    for spec in specs:
        case = materialize(spec)
        items.append((spec, case, persist_file(db, folder, spec, case)))
    return items


def run(directory, query=ask):
    directory.mkdir(parents=True, exist_ok=False)
    with closing(sqlite3.connect(directory / "experiment.sqlite3")) as db:
        db.row_factory = sqlite3.Row
        db.executescript(DDL + STUDY_DDL + HYBRID_DDL)
        for seed in SEEDS:
            print(f"Starting {seed}", flush=True)
            folder = directory / str(seed)
            folder.mkdir()
            specs = schedule(seed)
            db.execute("INSERT INTO runs(seed) VALUES (?)", (seed,))
            first = prepare(db, folder, (spec for spec in specs if spec.phase == "discovery"))
            proof_specs = [spec for spec in specs if spec.phase == "proof"]
            measured(db, seed, "common_discovery", run_training, db, seed, first, query, discover=True)
            measured(db, seed, "reflection", reflect, db, seed, first, proof_specs, query)
            proof = prepare(db, folder, proof_specs)
            measured(db, seed, "common_proof", run_training, db, seed, proof, query, discover=False)
            measured(db, seed, "verify_workflows", activate, db, seed, first + proof)
            measured(db, seed, "hybrid_write", hybrid_write, db, seed, first, proof, query)
            score_cohort(db, folder, seed, [spec for spec in specs if spec.phase == "holdout"])
            with db:
                db.execute("UPDATE runs SET completed=1 WHERE seed=?", (seed,))
            print(f"Completed {seed}", flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--run-dir", type=Path)
    args = cli.parse_args()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run(args.run_dir or Path(__file__).resolve().parent / "runs" / stamp)
