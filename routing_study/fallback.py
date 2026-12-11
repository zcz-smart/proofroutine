"""Compare mandatory fallback to the old executor on matched live Luna decisions."""

import argparse
from collections import Counter
from contextlib import closing
import csv
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from time import perf_counter_ns

from benchmark import encoded
from guarded.checker import signature
from guarded.verify import check, same_json
from longitudinal.run import ask
from routing_study.fixtures import FALLBACK_SEEDS, fallback_cases
from workflow_study.engine import grade, observe
from workflow_study.report import final_result, output_sha
from workflow_study.routing import route
from workflow_study.run import DDL, input_item, resolve_pick, run_cases, saved_cards, take_action


PROJECT = Path(__file__).resolve().parents[1]
PRIMARY = PROJECT / "workflow_study" / "runs" / "20261127-luna-workflow-v1" / "experiment.sqlite3"
HISTORIC_SEED = 2811
OLD_ARM = "learn_workflow"
PAIRED_DDL = """
CREATE TABLE paired(seed INTEGER, case_id TEXT, preferred TEXT, start_reason TEXT, reason TEXT,
 result TEXT, grade TEXT, output_sha TEXT, attempts TEXT, elapsed_ns INTEGER, PRIMARY KEY(seed,case_id));
"""


def archived_cards():
    with closing(sqlite3.connect(PRIMARY.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        cards = saved_cards(db, HISTORIC_SEED)
        return [{**card, "paused_sources": sorted(card["paused_sources"]),
                 "evidence_files": [row[0] for row in db.execute(
                     "SELECT case_id FROM proofs WHERE seed=? AND card_id=? ORDER BY case_id",
                     (HISTORIC_SEED, card["card_id"]))]} for card in cards]


def routed_choice(case, observation, cards, first):
    offered = input_item(case, observation, [], None, cards).get("available_workflows")
    preferred = first["plan"] if offered else None
    reason = "no_card" if not offered else "model_stopped" if not preferred or preferred == "stop" else "base"
    return preferred, reason


def save_inputs(db, directory, seed, cases, observations, cards):
    folder = directory / str(seed)
    folder.mkdir()
    with db:
        db.execute("INSERT INTO runs(seed) VALUES (?)", (seed,))
        for card in cards:
            db.execute("INSERT INTO workflows VALUES (?,?,?,?,?,?,?,?,?)",
                       (seed, *(card[key] for key in ("card_id", "source", "section_signature", "plan", "stop_when",
                                                     "origin_case", "call_id", "status"))))
            for version, source in enumerate(card["paused_sources"], 2):
                db.execute("INSERT INTO changes VALUES (?,?,?,?,?,?,?,0)",
                           (seed, card["card_id"], version, source, card["origin_case"], "paused_for_source", "null"))
        for case in cases:
            task = case.task
            start = perf_counter_ns()
            observation = observe(case)
            elapsed = perf_counter_ns() - start
            observations[task.id] = observation
            task.path(folder).write_bytes(task.payload)
            db.execute("INSERT INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (seed, task.id, case.phase, case.family, case.stage, task.source, case.cross_supplier,
                        sha256(task.payload).hexdigest(), signature(case.truth), case.buyer is not None,
                        case.expected, encoded(observation), elapsed))


def trace(routed):
    return [{"plan": plan, "result": outcome.public(), "output_sha": output_sha(outcome)}
            for plan, outcome in routed.attempts]


def run(directory, query=ask):
    directory.mkdir(parents=True, exist_ok=False)
    cards = archived_cards()
    (directory / "card-snapshot.json").write_text(encoded(cards), encoding="utf-8")
    with closing(sqlite3.connect(directory / "experiment.sqlite3")) as db:
        db.row_factory = sqlite3.Row
        db.executescript(DDL + PAIRED_DDL)
        for seed in FALLBACK_SEEDS:
            cases, observations = tuple(fallback_cases(seed)), {}
            save_inputs(db, directory, seed, cases, observations, cards)
            histories = run_cases(db, seed, OLD_ARM, "holdout", cases, observations, query)
            with db:
                for case in cases:
                    key = case.task.id
                    preferred, why = routed_choice(case, observations[key], cards, histories[key][0])
                    start = perf_counter_ns()
                    outcome = route(case, observations[key], preferred, fallback_reason=why)
                    elapsed = perf_counter_ns() - start
                    db.execute("INSERT INTO paired VALUES (?,?,?,?,?,?,?,?,?,?)",
                               (seed, key, preferred, why, outcome.reason, encoded(outcome.result.public()),
                                grade(case, outcome.result), output_sha(outcome.result), encoded(trace(outcome)), elapsed))
                db.execute("UPDATE runs SET completed=1 WHERE seed=?", (seed,))
    return audit(directory)


def replay_old(db, case, seed, obs, cards):
    visits = db.execute("SELECT * FROM attempts WHERE seed=? AND case_id=? ORDER BY number",
                        (seed, case.task.id)).fetchall()
    history, rank_calls = [], {}
    check(1 <= len(visits) <= 3, "Old attempt budget changed")
    for row in visits:
        if row["call_id"] not in rank_calls:
            call = db.execute("SELECT input,response,error FROM calls WHERE id=?", (row["call_id"],)).fetchone()
            check(call["error"] is None, "Old decision references a failed call")
            rank_calls[row["call_id"]] = (json.loads(call["input"]), json.loads(call["response"])["rows"])
        inputs, responses = rank_calls[row["call_id"]]
        key = case.task.id
        offered = input_item(case, obs, history, None, cards)
        stored = next(item for item in inputs if item["case_id"] == key)
        pick = next(answer for answer in responses if answer["case_id"] == key)
        check(same_json(stored, offered) and same_json(pick, json.loads(row["proposed"])), "Old model inputs differ")
        plan, card_id = resolve_pick(offered, pick)
        result = take_action(case, obs, plan)
        check((plan, card_id, output_sha(result)) == (row["plan"], row["card_id"], row["output_sha"])
              and same_json(result.public(), json.loads(row["result"])), "Old attempt replay differs")
        history.append({"plan": plan, "result": result.public(), "card_id": card_id})
    return final_result(result, history), history


def write_results(directory, data):
    results = data["decisions"]
    columns = [key for key in results[0] if key not in {"old_trace", "automatic_trace"}]
    with (directory / "decisions.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(results)
    (directory / "analysis.json").write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def audit(directory):
    cards = json.loads((directory / "card-snapshot.json").read_text(encoding="utf-8"))
    uri = (directory / "experiment.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        check(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "SQLite integrity")
        check({row[0] for row in db.execute("SELECT seed FROM runs WHERE completed=1")} == set(FALLBACK_SEEDS), "Incomplete runs")
        rows = []
        for seed in FALLBACK_SEEDS:
            for case in fallback_cases(seed):
                task, key = case.task, case.task.id
                stamp = db.execute("SELECT * FROM files WHERE seed=? AND case_id=?", (seed, key)).fetchone()
                old = db.execute("SELECT * FROM decisions WHERE seed=? AND case_id=?", (seed, key)).fetchone()
                auto = db.execute("SELECT * FROM paired WHERE seed=? AND case_id=?", (seed, key)).fetchone()
                raw = task.path(directory / str(seed)).read_bytes()
                obs = observe(case)
                check(raw == task.payload and stamp["raw_sha"] == sha256(raw).hexdigest()
                      and stamp["truth_sha"] == signature(case.truth) and same_json(obs, json.loads(stamp["observation"])),
                      "Fixture or observation changed")
                result, history = replay_old(db, case, seed, obs, cards)
                check(grade(case, result) == old["grade"] and output_sha(result) == old["output_sha"], "Old decision differs")
                preferred, why = routed_choice(case, obs, cards, history[0])
                outcome = route(case, obs, preferred, fallback_reason=why)
                check((preferred, why, outcome.reason, grade(case, outcome.result), output_sha(outcome.result)) ==
                      tuple(auto[key] for key in ("preferred", "start_reason", "reason", "grade", "output_sha"))
                      and same_json(outcome.result.public(), json.loads(auto["result"]))
                      and same_json(trace(outcome), json.loads(auto["attempts"])), "Automatic decision differs")
                rows.append({"seed": seed, "case_id": key, "scenario": case.family, "expected": case.expected,
                             "buyer": case.buyer is not None, "old": old["grade"], "automatic": auto["grade"],
                             "old_plans": sum(action["plan"] != "stop" for action in history),
                             "automatic_plans": len(outcome.attempts), "old_local_ns": old["local_ns"],
                             "automatic_local_ns": auto["elapsed_ns"], "reason": outcome.reason,
                             "old_trace": history, "automatic_trace": trace(outcome)})
        counts = {arm: dict(Counter(row[arm] for row in rows)) for arm in ("old", "automatic")}
        bad = {"wrong_import", "bad_passed"}
        new_bad = [f"{row['seed']}/{row['case_id']}" for row in rows
                   if row["automatic"] in bad and row["old"] not in bad]
        new_held = [f"{row['seed']}/{row['case_id']}" for row in rows
                    if row["automatic"] == "good_held" and row["old"] == "correct_import"]
        rescued = [f"{row['seed']}/{row['case_id']}" for row in rows
                   if row["automatic"] == "correct_import" and row["old"] == "good_held"]
        model_calls = db.execute("SELECT count(*), coalesce(sum(elapsed_ns),0) FROM calls").fetchone()
        data = {"files": len(rows), "arms": counts, "rescued_good": rescued, "new_wrong": new_bad, "new_hold": new_held,
                "pass": bool(rescued and not new_bad and not new_held), "shared_live_calls": model_calls[0],
                "shared_inference_s": model_calls[1] / 1e9, "decisions": rows}
    write_results(directory, data)
    print(json.dumps({key: value for key, value in data.items() if key != "decisions"}, ensure_ascii=False), flush=True)
    return data


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    actions = cli.add_mutually_exclusive_group(required=True)
    actions.add_argument("--run-dir", type=Path)
    actions.add_argument("--replay", type=Path)
    args = cli.parse_args()
    audit(args.replay) if args.replay else run(args.run_dir)
