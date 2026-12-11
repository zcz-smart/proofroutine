"""Replay the paired experiment and audit the no-answer model boundary."""

import argparse
from collections import defaultdict, Counter
from contextlib import closing
from dataclasses import asdict, replace
import json
from pathlib import Path
import sqlite3

from guarded.checker import MAX_FOLLOWUPS, defend, observation, original, parse, validate
from guarded.fixtures import batch
from guarded.run import ROUNDS, VARIANTS, evaluation
from longitudinal.cases import DEFAULT


def same_json(left, right):
    return json.dumps(left, ensure_ascii=False, sort_keys=True) == json.dumps(right, ensure_ascii=False, sort_keys=True)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def verify(directory, output):
    report = json.loads((directory / "results.json").read_text(encoding="utf-8"))
    check(report["error"] is None, report["error"])
    path = (directory / "experience.sqlite3").resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as database:
        database.row_factory = sqlite3.Row
        check(database.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "SQLite integrity")
        check(not database.execute("PRAGMA foreign_key_check").fetchall(), "SQLite foreign keys")
        trials = {(row["case_id"], row["variant"]): row for row in database.execute("SELECT * FROM trials")}
        calls = {(row["round"], row["stage"]): row for row in database.execute("SELECT * FROM calls")}
        imports = {(row["case_id"], row["variant"]): json.loads(row["rows_json"])
                   for row in database.execute("SELECT * FROM accepted_imports")}
        cards = {row["id"]: row for row in database.execute("SELECT * FROM cards")}
        expected_cases = {task.id: (task, truth) for number in ROUNDS for task, truth in batch(number)}
        check(len(trials) == len(expected_cases) * len(VARIANTS), "Incomplete trial log")
        check(len(calls) == len(ROUNDS) * 3, "Incomplete call log")
        for task, _ in expected_cases.values():
            if task.manifest:
                check(all(task.manifest.signature not in row["prompt_json"] for row in calls.values()),
                      f"Manifest leaked into a model call: {task.id}")
        stats = defaultdict(Counter)
        first_problems = []
        safe_holds = []
        completed = set()
        verified_for_write = {}
        matched_correct = defaultdict(Counter)
        for number in ROUNDS:
            reflection = {item["case_id"]: item for item in json.loads(calls[(number, "reflection")]["prompt_json"])}
            for task, truth in batch(number):
                fixture = task.path(directory / "fixtures")
                actual = fixture.read_bytes() if fixture.is_file() else None
                check(actual == task.payload, f"Input bytes differ: {task.id}")
                manifest_file = fixture.with_suffix(".manifest.json")
                manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
                check(same_json(manifest, {"id": task.id, **task.scope(), "headers": task.headers,
                                           "manifest": asdict(task.manifest) if task.manifest else None}),
                      f"Upstream manifest differs: {task.id}")
                offline = json.loads((directory / "offline" / f"{task.id}.json").read_text(encoding="utf-8"))
                check(same_json(offline, asdict(truth)), f"Offline answer differs: {task.id}")
                task = replace(task, payload=actual)
                default = parse(task, DEFAULT)
                payload = observation(task, default)
                outcomes = {}
                outcomes_correct = {}
                for variant, arm, policy in (("current", "memory", original), ("guarded_memory", "memory", defend),
                                             ("guarded_off", "off", defend)):
                    row = trials[(task.id, variant)]
                    raw_call = calls[(number, arm)]
                    observed = next(item for item in json.loads(raw_call["prompt_json"]) if item["case_id"] == task.id)
                    pick = next(item for item in json.loads(raw_call["response_json"])["rows"]
                                if item["case_id"] == task.id)
                    candidates = observed["candidate_cards"]
                    check(same_json(observed, {**payload, "candidate_cards": candidates}),
                          f"Unapproved model observation: {task.id}/{arm}")
                    check(same_json(observed, json.loads(row["case_observation"])), "Call and trial inputs differ")
                    check(pick["choice"] == row["choice"] and pick["card_id"] == row["card_id"],
                          "Call and trial predictions differ")
                    check(arm != "off" or not candidates, "Memory-off received cards")
                    for candidate in candidates:
                        stored = cards[candidate["id"]]
                        check(stored["created_round"] < number and (
                            stored["retired_round"] is None or stored["retired_round"] >= number),
                            "The model saw a future or already retired card")
                    result = policy(task, default, row["choice"])
                    check(same_json(result.public(), json.loads(row["result_json"])), "Replay output differs")
                    correct, reuse = evaluation(truth, result, row["choice"], row["card_id"], candidates)
                    check((row["correct"], row["reuse"]) == (correct, reuse), "Replay grade differs")
                    if variant != "current":
                        check(len(result.attempts) <= MAX_FOLLOWUPS, "Exceeded follow-up budget")
                    if result.status == "verified":
                        check((task.id, variant) in imports and
                              same_json(imports[(task.id, variant)], result.parsed.rows), "Commit differs from verification")
                        completed.add((task.id, variant))
                    outcomes[variant] = result
                    outcomes_correct[variant] = correct
                    bucket = stats[(number, variant)]
                    bucket["n"] += 1
                    bucket["correct"] += correct
                    bucket["first_verified"] += result.initial_check["status"] == "verified"
                    bucket["followups"] += len(result.attempts)
                    bucket["verified_imports"] += result.status == "verified"
                    bucket["wrong_verified"] += result.status == "verified" and not correct
                    bucket["stale_first"] += reuse in ("stale_resolved", "stale_unresolved")
                    bucket["stale_unresolved"] += reuse == "stale_unresolved"
                    bucket["wrong_structural_pass"] += result.status == "single_parse" and not correct
                    if truth.should_import and task.manifest is not None:
                        bucket["verifiable_n"] += 1
                        bucket["verifiable_followups"] += len(result.attempts)
                    if variant == "guarded_memory" and reuse.startswith("stale_"):
                        first_problems.append({"case_id": task.id, "card": row["card_id"],
                                               "first": row["choice"], "result": result.public(), "correct": correct})
                    if variant == "guarded_memory" and result.status == "verification_unavailable":
                        safe_holds.append(task.id)
                for comparator in ("current", "guarded_off"):
                    counter = matched_correct[comparator]
                    counter["rescued"] += outcomes_correct["guarded_memory"] and not outcomes_correct[comparator]
                    counter["harmed"] += outcomes_correct[comparator] and not outcomes_correct["guarded_memory"]
                final = outcomes["guarded_memory"]
                gate = validate(task, default)
                if gate["status"] == "verified":
                    gate = {"status": "ok"}
                expected_options = [final.choice] if final.status == "verified" else []
                ref = reflection[task.id]
                check(set(ref) == (set(payload) | {"attempt", "verified_options", "previous_active_card"}),
                      "Unexpected reflection data")
                check(ref["verified_options"] == expected_options and ref["default_result"] == gate,
                      "The model received an answer that the measured pipeline did not verify")
                check(same_json(ref["attempt"]["result"]["guarded_outcome"], final.public()),
                      "Reflection did not get the measured operational outcome")
                verified_for_write[task.id] = expected_options
        check(completed == set(imports), "An unverified row set was committed")
        for card in cards.values():
            if card["created_round"] > 0:
                check(card["choice"] in verified_for_write[card["source_case"]],
                      f"Unverified memory write: {card['id']}")
        summary = {"by_round": [{"round": number, "variant": variant, **c}
                                for (number, variant), c in sorted(stats.items())],
                   "compared_to": dict(matched_correct), "stale_card_traces": first_problems,
                   "safe_holds": safe_holds, "verified_new_cards": sum(c["created_round"] > 0 for c in cards.values())}
        if output:
            output.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Replayed {len(trials)} decisions; no manifest signature or offline answer in the model input.")
        print(json.dumps({variant: dict(sum((stats[(number, variant)] for number in ROUNDS), Counter()))
                          for variant in VARIANTS}, sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    verify(args.run_dir, args.output)
