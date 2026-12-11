"""Paired, predict-before-update comparison on chronological vendor CSV streams."""

import argparse
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from time import perf_counter_ns

from online_study.fixtures import SEEDS, stream
from online_study.memory import Memory
from online_study.reviewer import LunaReviewer, RecordedReviewer


ARMS = ("fixed_skill", "current_writer", "cross_program", "cross_luna")


@dataclass(frozen=True)
class Study:
    seeds: tuple
    arms: tuple
    stream: object
    memory: object
    live_reviewer: object
    replay_reviewer: object
    record_choice: bool = False
    require_successful_calls: bool = True


ALTERNATING = Study(SEEDS, ARMS, stream, Memory, LunaReviewer, RecordedReviewer)
DDL = """
CREATE TABLE inputs(seed INTEGER, step INTEGER, case_id TEXT, digest TEXT, reference TEXT,
 PRIMARY KEY(seed,step), UNIQUE(seed,case_id));
CREATE TABLE decisions(seed INTEGER, step INTEGER, arm TEXT, position INTEGER, decision TEXT,
 read_ns INTEGER, PRIMARY KEY(seed,step,arm));
CREATE TABLE updates(seed INTEGER, step INTEGER, arm TEXT, event TEXT, learn_ns INTEGER,
 store_ns INTEGER, PRIMARY KEY(seed,step,arm));
CREATE TABLE calls(seed INTEGER, step INTEGER, arm TEXT, seq INTEGER, record TEXT,
 PRIMARY KEY(seed,arm,seq));
"""


def packed(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value):
    return sha256(value).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


@dataclass(frozen=True)
class Evidence:
    """The memory policy gets only visible inputs and a business-verified plan executor."""
    key: str
    raw: bytes
    scope: str
    features: dict
    normalize: object
    execute: object


def observed(task, ledger):
    def execute(plan):
        result = task.execute(plan)
        ledger.append({"case_id": task.key, "plan": plan, "status": result.status})
        return result

    return Evidence(task.key, task.raw, task.scope, task.features.copy(), task.normalize, execute)


def scored(task, card, preferred, routed):
    good = task.expected == "accepted"
    first = routed.attempts[0][1] if routed.attempts else None
    first_ok = bool(good and first and first.status == "accepted" and first.rows == task.truth)
    used = bool(card and routed.attempts and routed.attempts[0][0] == preferred)
    final = routed.result
    correct = task.correct(final)
    require(correct == (final.status == task.expected and
                        (final.status != "accepted" or final.rows == task.truth)), "Evaluator mismatch")
    return {
        "card": card, "preferred": preferred, "reason": routed.reason,
        "attempts": [{"plan": plan, **result.public()} for plan, result in routed.attempts],
        "status": final.status, "correct": correct,
        "rows_sha256": digest(packed(final.rows).encode()) if final.rows is not None else None,
        "good": good, "first_correct": first_ok, "card_on_good": used and good,
        "wrong_old_card": used and good and not first_ok,
        "false_accept": final.status == "accepted" and not correct,
        "false_block": good and final.status != "accepted",
    }


def check_row(db, table, column, seed, step, arm, expected):
    row = db.execute(f"SELECT {column} FROM {table} WHERE seed=? AND step=? AND arm=?",
                     (seed, step, arm)).fetchone()
    require(row and row[0] == packed(expected), f"Replay mismatch in {table}: {seed}/{step}/{arm}")


def run(directory, *, replay=False, study=ALTERNATING):
    database = directory / "experiment.sqlite3"
    if replay:
        db_path = database.resolve().as_uri() + "?mode=ro"
    else:
        directory.mkdir(parents=True, exist_ok=False)
        db_path = str(database)
    with closing(sqlite3.connect(db_path, uri=replay)) as db:
        if not replay:
            db.executescript(DDL)
        counts = {"inputs": 0, "decisions": 0, "updates": 0, "calls": 0}
        for seed_index, seed in enumerate(study.seeds):
            reviewers = {}
            for arm in study.arms:
                if replay:
                    records = [json.loads(row[0]) for row in db.execute(
                        "SELECT record FROM calls WHERE seed=? AND arm=? ORDER BY seq", (seed, arm))]
                    reviewers[arm] = study.replay_reviewer(records)
                else:
                    reviewers[arm] = study.live_reviewer()
            memories = {arm: study.memory(arm, reviewers[arm]) for arm in study.arms}
            ledgers = {arm: [] for arm in study.arms}
            call_positions = {arm: 0 for arm in study.arms}
            known_ids, hashes = set(), set()
            folder = directory / "inputs" / str(seed)
            if not replay:
                folder.mkdir(parents=True)
            for step, original in enumerate(study.stream(seed), start=1):
                path = folder / f"{step:03}.csv"
                file_hash = digest(original.raw)
                require(original.key not in known_ids and file_hash not in hashes, "Duplicate stream receipt")
                known_ids.add(original.key)
                hashes.add(file_hash)
                reference = packed({"vendor": original.vendor, "scope": original.scope,
                                    "features": original.features, "category": original.category,
                                    "variant": original.variant, "control": original.control, "expected": original.expected,
                                    "truth": original.truth, "buyer": original.buyer})
                row = (seed, step, original.key, file_hash, reference)
                if replay:
                    saved = db.execute("SELECT * FROM inputs WHERE seed=? AND step=?", (seed, step)).fetchone()
                    require(row == saved and path.read_bytes() == original.raw, "Input/reference mismatch")
                else:
                    path.write_bytes(original.raw)
                    db.execute("INSERT INTO inputs VALUES (?,?,?,?,?)", row)
                counts["inputs"] += 1
                pivot = (seed_index + step - 1) % len(study.arms)
                order = study.arms[pivot:] + study.arms[:pivot]
                done = {}
                # Seal every choice and score before sharing this file's receipt.
                for position, arm in enumerate(order):
                    start = perf_counter_ns()
                    task = original.fresh()
                    public = observed(task, ledgers[arm])
                    old_proofs = len(ledgers[arm])
                    card, preferred = memories[arm].choose(public)
                    require(len(ledgers[arm]) == old_proofs, "Current choice used an uncounted verifier trial")
                    routed = task.route(preferred)
                    read_ns = perf_counter_ns() - start
                    decision = scored(task, card, preferred, routed)
                    if study.record_choice:
                        decision["choice"] = memories[arm].last_choice.copy()
                    done[arm] = public, routed
                    if replay:
                        check_row(db, "decisions", "decision", seed, step, arm, decision)
                    else:
                        db.execute("INSERT INTO decisions VALUES (?,?,?,?,?,?)",
                                   (seed, step, arm, position, packed(decision), read_ns))
                    counts["decisions"] += 1
                if not replay:
                    db.commit()
                for arm in order:
                    reviewer = reviewers[arm]
                    public, routed = done[arm]
                    ledgers[arm].clear()
                    start = perf_counter_ns()
                    update = memories[arm].learn(public, routed)
                    learn_ns = perf_counter_ns() - start
                    event = {"learning": update, "executed_proofs": ledgers[arm].copy()}
                    require(all(trial["case_id"] in known_ids for trial in ledgers[arm]),
                            "Learning proof used future file")
                    if replay:
                        check_row(db, "updates", "event", seed, step, arm, event)
                    else:
                        start = perf_counter_ns()
                        # Durable per-file decision about memory, including decisions to abstain.
                        db.execute("INSERT INTO updates VALUES (?,?,?,?,?,?)",
                                   (seed, step, arm, packed(event), learn_ns, 0))
                        db.commit()
                        storage_ns = perf_counter_ns() - start
                        db.execute("UPDATE updates SET store_ns=? WHERE seed=? AND step=? AND arm=?",
                                   (storage_ns, seed, step, arm))
                        for seq in range(call_positions[arm], len(reviewer.calls)):
                            record = reviewer.calls[seq]
                            db.execute("INSERT INTO calls VALUES (?,?,?,?,?)",
                                       (seed, step, arm, seq, packed(record)))
                            print(f"{seed}/{step} {arm}: {record['kind']} "
                                  f"{record['elapsed_seconds']:.2f}s", flush=True)
                        call_positions[arm] = len(reviewer.calls)
                        db.commit()
                    counts["updates"] += 1
            for arm, reviewer in reviewers.items():
                if replay:
                    reviewer.assert_consumed()
                elif study.require_successful_calls:
                    require(all(r["ok"] for r in reviewer.calls), f"Model call failed in {arm}/{seed}")
            counts["calls"] += sum(db.execute("SELECT COUNT(*) FROM calls WHERE seed=?", (seed,)).fetchone())
            print(f"{'Replayed' if replay else 'Completed'} {seed}: {step} tasks", flush=True)
        for table, count in counts.items():
            require(count == db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], f"Extra rows: {table}")
        return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    print(run(args.directory, replay=args.replay))
