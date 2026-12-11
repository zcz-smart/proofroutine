"""Replay the held-out comparison, verify model provenance, and score progression."""

import argparse
from collections import Counter
from contextlib import closing
import csv
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from guarded.checker import signature
from guarded.verify import check, same_json
from routing_study.fallback import trace
from stable_learning.fixtures import SEEDS, SIZES, materialize, schedule
from stable_learning.run import ARMS, EXECUTE, REFLECT_PROMPT, preferred_plan
from workflow_study.engine import canonical, grade, observe
from workflow_study.report import output_sha
from workflow_study.routing import route
from workflow_study.run import BASE, SKILL, input_item, resolve_pick


WRONG = {"wrong_import", "bad_passed"}


def reader(db, name, seed):
    return db.execute(f"SELECT * FROM {name} WHERE seed=?", (seed,)).fetchall()


def planned_files(db, directory, seed):
    records = {row["case_id"]: row for row in reader(db, "specimens", seed)}
    specs = schedule(seed)
    check(set(records) == {spec.key for spec in specs}, "Fixture coverage differs")
    for spec in specs:
        case = materialize(spec)
        row = records[spec.key]
        raw = case.task.path(directory / str(seed)).read_bytes()
        observation = observe(case)
        check(raw == case.task.payload and sha256(raw).hexdigest() == row["raw_sha"]
              and signature(case.truth) == row["truth_sha"] and row["observe_ns"] > 0
              and tuple(row[key] for key in ("phase", "family", "scenario", "scope", "source", "size", "buyer", "expected"))
              == (spec.phase, spec.family, spec.scenario, spec.scope, spec.source, spec.rows, case.buyer is not None, case.expected)
              and same_json(observation, json.loads(row["observation"])), f"Fixture differs: {seed}/{spec.key}")
        yield spec, case, observation, row


def successful_call(calls, phase, stage, expected_prompt, expected_items):
    group = [call for call in calls if call["phase"] == phase and call["stage"] == stage]
    check(1 <= len(group) <= 2 and group[-1]["error"] is None, f"Unusable or missing {stage} call")
    for number, call in enumerate(group, 1):
        check(call["try"] == number and call["instructions"] == expected_prompt and call["elapsed_ns"] > 0
              and same_json(json.loads(call["input"]), expected_items), f"{stage} prompt or timing differs")
    response = json.loads(group[-1]["response"])["rows"]
    picks = {pick["case_id"]: pick for pick in response}
    check(len(response) == len(picks) == len(expected_items)
          and set(picks) == {item["case_id"] for item in expected_items}, "Response IDs differ")
    return group[-1]["id"], picks


def audit_training(db, seed, training, *, include_configs=True):
    first = [item for item in training if item[0].phase == "discovery"]
    proof = [item for item in training if item[0].phase == "proof"]
    check({spec.source for spec, _, _, _ in first} == {spec.source for spec, _, _, _ in proof}, "Source proof scope")
    calls = sorted(reader(db, "calls", seed), key=lambda row: row["id"])
    expected_messages = [input_item(case, obs, [], None, []) for _, case, obs, _ in first]
    call_id, picks = successful_call(calls, "discovery", "act", BASE + "\n\n" + SKILL, expected_messages)
    logged = {row["case_id"]: row for row in reader(db, "training", seed)}
    check(set(logged) == {spec.key for spec, _, _, _ in training}, "Training coverage")
    expected_reflection = []
    for spec, case, obs, _ in training:
        row = logged[spec.key]
        pick = picks.get(spec.key)
        if pick:
            entry = input_item(case, obs, [], None, [])
            preferred = resolve_pick(entry, pick)[0]
        else:
            preferred = None
        outcome = route(case, obs, preferred, run_plan=EXECUTE)
        winner = outcome.attempts[-1][0] if outcome.result.status == "accepted" else None
        author = ("luna" if pick and outcome.reason == "preferred" else "automatic") if winner else None
        check(tuple(row[key] for key in ("call_id", "status", "grade", "setting", "plan", "author", "output_sha"))
              == (call_id if pick else None, outcome.result.status, grade(case, outcome.result), outcome.result.setting,
                  winner, author, output_sha(outcome.result))
              and same_json(json.loads(row["proposed"]), pick) and same_json(json.loads(row["trace"]), trace(outcome)),
              f"Discover/proof replay differs: {spec.key}")
        if winner and "|split|" in winner and pick:
            expected_reflection.append({"case_id": spec.key, **obs, "author": author,
                                        "history": [{"plan": visit["plan"], "result": visit["result"]}
                                                    for visit in trace(outcome)]})
    cards = reader(db, "learned", seed)
    if expected_reflection:
        reflect_call, replies = successful_call(calls, "learning", "reflect", REFLECT_PROMPT, expected_reflection)
        check(reflect_call > call_id and {row["origin"] for row in cards} == set(replies), "Reflection timeline differs")
    else:
        check(not cards and all(call["stage"] != "reflect" for call in calls), "Unexpected reflection")
        reflect_call, replies = None, {}
    expected_configs = {}
    by_id = {spec.key: (spec, case, obs) for spec, case, obs, _ in training}
    paired = {spec.family: spec.key for spec, _, _, _ in proof}
    for spec, _, _, _ in first:
        proof_key = paired[spec.family]
        left, right = logged[spec.key], logged[proof_key]
        if left["status"] == right["status"] == "accepted" and left["setting"] == right["setting"]:
            expected_configs[spec.source] = (left["setting"], [spec.key, proof_key])
    if not include_configs:
        expected_configs = {}
    configs = reader(db, "configs", seed)
    check({row["source"]: (row["setting"], json.loads(row["evidence"])) for row in configs} == expected_configs
          and all(row["arm"] == "auto_config" for row in configs), "Configuration evidence differs")
    support = {(row["card_id"], row["case_id"]): row for row in reader(db, "support", seed)}
    verified = set()
    catalog = []
    for card in cards:
        origin, key = card["origin"], card["card_id"]
        spec, _, obs = by_id[origin]
        reply = replies[origin]
        plan, when, stop = reply["plan"].strip().lower(), reply["when"], reply["stop_when"].strip()
        check((f"wf-{origin}", spec.family, plan, when, stop, reflect_call, logged[origin]["author"], paired[spec.family])
              == tuple(card[key] for key in ("card_id", "family", "plan", "observation_key", "stop_when", "call_id",
                                              "author", "independent"))
              and same_json(json.loads(card["model_reply"]), reply), "Untraceable card")
        state = "declined" if not reply["store"] else "invalid_proposal"
        receipts = []
        if reply["store"] and plan == canonical(logged[origin]["plan"]) and stop and when == obs["section_signature"]:
            for case_id in (origin, card["independent"]):
                _, case, observation = by_id[case_id]
                actual = EXECUTE(case, observation, plan)
                recorded = support[key, case_id]
                verified.add((key, case_id))
                check(recorded["elapsed_ns"] > 0 and recorded["output_sha"] == output_sha(actual)
                      and same_json(json.loads(recorded["result"]), actual.public()), "Workflow receipt differs")
                receipts.append({"case_id": case_id, "status": actual.status, "elapsed_ns": recorded["elapsed_ns"]})
            state = "active" if all(receipt["status"] == "accepted"
                                    and by_id[receipt["case_id"]][1].buyer is not None
                                    and by_id[receipt["case_id"]][2]["section_signature"] == when
                                    for receipt in receipts) else "candidate"
        check(card["status"] == state, "Card activated without two independent receipts")
        catalog.append({key: card[key] for key in ("card_id", "family", "observation_key", "plan", "author", "status",
                                                   "origin", "independent", "stop_when")} | {"receipts": receipts})
    check(set(support) == verified, "Unexpected card receipts")
    return ({row["source"]: row["setting"] for row in configs},
            {row["observation_key"]: row for row in sorted(cards, key=lambda row: row["card_id"], reverse=True)
             if row["status"] == "active"}, catalog)


def replay(db, directory, seed):
    known, rows, training = {}, [], []
    all_files = iter(planned_files(db, directory, seed))
    for _ in range(6):
        training.append(next(all_files))
    settings, active, catalog = audit_training(db, seed, training)
    stored = {(row["case_id"], row["arm"]): row for row in reader(db, "heldout", seed)}
    scopes = {spec.source for spec, _, _, _ in training}
    for index, (spec, case, obs, file) in enumerate(all_files):
        if spec.scope == "unseen":
            check(spec.source not in scopes, "Unseen supplier leaked into the learning set")
        offset = (index + SEEDS.index(seed)) % len(ARMS)
        for order, arm in enumerate((*ARMS[offset:], *ARMS[:offset])):
            key = (spec.key, arm)
            record = stored[key]
            preferred, card_id = preferred_plan(arm, spec.source, obs, settings, active)
            actual = route(case, obs, preferred, run_plan=EXECUTE)
            exact_first = bool(case.expected == "accepted" and actual.attempts
                               and actual.attempts[0][1].rows == case.truth)
            reused = bool(card_id and exact_first and actual.reason == "preferred")
            check(tuple(record[k] for k in ("position", "preferred", "card_id", "status", "grade", "output_sha",
                                             "exact_first", "reused", "attempt_count"))
                  == (order, preferred, card_id, actual.result.status, grade(case, actual.result),
                      output_sha(actual.result), exact_first, reused, len(actual.attempts))
                  and record["elapsed_ns"] > 0 and same_json(json.loads(record["decision"]),
                                                             {"reason": actual.reason, "attempts": trace(actual)}),
                  f"Heldout replay differs: {seed}/{key}")
            known[key] = record
            rows.append({"seed": seed, "case_id": spec.key, "arm": arm, "scope": spec.scope, "scenario": spec.scenario,
                         "rows": spec.rows, "source": spec.source, "format": spec.format, "position": order,
                         "grade": record["grade"], "attempts": record["attempt_count"], "first": exact_first,
                         "reused": reused, "card_id": card_id, "observed_ns": file["observe_ns"], "elapsed_ns": record["elapsed_ns"],
                         "output_sha": record["output_sha"]})
        # Avoid retaining row buffers for the larger files after each replay.
    check(set(known) == set(stored) and len(rows) == 126, "Holdout coverage")
    return rows, catalog


def metrics(rows, write_ns=0):
    elapsed = sum(row["observed_ns"] + row["elapsed_ns"] for row in rows)
    return {"files": len(rows), "grades": dict(Counter(row["grade"] for row in rows)),
            "first": sum(row["first"] for row in rows), "attempts": sum(row["attempts"] for row in rows),
            "reuse": sum(row["reused"] for row in rows), "holdout_s": elapsed / 1e9, "write_s": write_ns / 1e9,
            "total_s": (elapsed + write_ns) / 1e9}


def compare(seed, rows, cards, times):
    learned_cost = times["reflection"] + times["verify_workflows"]
    write = {"fixed_skill": 0, "auto_config": times["config_write"], "luna_workflow": times["config_write"] + learned_cost}
    arms = {arm: metrics([row for row in rows if row["arm"] == arm], write[arm]) for arm in ARMS}
    deltas = {}
    for control in ARMS[:2]:
        reference = {row["case_id"]: row for row in rows if row["arm"] == control}
        learner = [row for row in rows if row["arm"] == "luna_workflow"]
        new_wrong = [row["case_id"] for row in learner if row["grade"] in WRONG
                     and (row["grade"] != reference[row["case_id"]]["grade"]
                          or row["output_sha"] != reference[row["case_id"]]["output_sha"])]
        newly_held = [row["case_id"] for row in learner if row["grade"] == "good_held"
                      and reference[row["case_id"]]["grade"] == "correct_import"]
        deltas[control] = {"fewer_trials": arms["luna_workflow"]["attempts"] < arms[control]["attempts"],
                           "new_wrong": new_wrong, "new_hold": newly_held,
                           "execution_saved_s": arms[control]["holdout_s"] - arms["luna_workflow"]["holdout_s"],
                           "net_saved_s": arms[control]["total_s"] - arms["luna_workflow"]["total_s"]}
    reuse = {row["card_id"] for row in rows if row["scope"] == "unseen" and row["reused"]}
    groups = {scope: {arm: metrics([row for row in rows if row["scope"] == scope and row["arm"] == arm])
                      for arm in ARMS} for scope in ("unseen", "familiar", "control")}
    sizes = {str(size): {arm: metrics([row for row in rows if row["rows"] == size and row["arm"] == arm])
                         for arm in ARMS} for size in SIZES}
    return {"seed": seed, "arms": arms, "contrasts": deltas, "by_scope": groups, "by_size": sizes, "cards": cards,
            "common_preparation_s": sum(times[key] for key in ("common_discovery", "common_proof")) / 1e9,
            "portable_workflows": [card["plan"] for card in cards if card["card_id"] in reuse]}


def report(directory):
    uri = (directory / "experiment.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        check(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "Database integrity")
        check({row[0] for row in db.execute("SELECT seed FROM runs WHERE completed=1")} == set(SEEDS), "Incomplete experiment")
        all_rows, results = [], []
        for seed in SEEDS:
            rows, cards = replay(db, directory, seed)
            all_rows.extend(rows)
            times = {row["operation"]: row["elapsed_ns"] for row in reader(db, "costs", seed)}
            check(set(times) == {"common_discovery", "common_proof", "reflection", "config_write", "verify_workflows"}
                  and all(value > 0 for value in times.values()), "Accounting phase differs")
            results.append(compare(seed, rows, cards, times))
            print(f"Replayed {seed}: {len(rows)} held-out decisions", flush=True)
        summary_audit = {"files": db.execute("SELECT count(*) FROM specimens").fetchone()[0],
                         "decisions": len(all_rows), "calls": db.execute("SELECT count(*) FROM calls").fetchone()[0],
                         "errors": db.execute("SELECT count(*) FROM calls WHERE error IS NOT NULL").fetchone()[0]}
    contrasts = [value for result in results for value in result["contrasts"].values()]
    shared = sorted(set.intersection(*(set(result["portable_workflows"]) for result in results)))
    gates = {"fewer_trials_in_both": all(item["fewer_trials"] for item in contrasts),
             "no_quality_regression": all(not (item["new_wrong"] or item["new_hold"]) for item in contrasts),
             "positive_net_time_in_both": all(item["net_saved_s"] > 0 for item in contrasts),
             "same_workflow_reused_on_unseen_suppliers_in_both": bool(shared)}
    summary = {"audit": summary_audit, "seeds": results, "gates": gates, "portable_in_both": shared,
               "advance_to_documents": all(gates.values())}
    with (directory / "decisions.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, list(all_rows[0]))
        writer.writeheader()
        writer.writerows(all_rows)
    (directory / "analysis.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"audit": summary_audit, **gates, "advance_to_documents": summary["advance_to_documents"]}), flush=True)
    return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("run_dir", type=Path)
    report(cli.parse_args().run_dir)
