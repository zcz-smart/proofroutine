"""Recompute decisions from saved CSV files, audit evidence, and score the research gates."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import csv
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from benchmark import exact_rows
from guarded.checker import signature
from guarded.verify import check, same_json
from workflow_study.engine import Result, canonical, execute, grade, observe
from workflow_study.fixtures import SEEDS, schedule
from workflow_study.run import ARMS, BASE, MAX_ATTEMPTS, REFLECT, SKILL, input_item, resolve_pick, saved_cards, take_action


BAD_IMPORT = {"wrong_import", "bad_passed"}


def keyed(connection, table, seed):
    return [dict(row) for row in connection.execute(f"SELECT * FROM {table} WHERE seed=?", (seed,))]


def output_sha(result):
    return signature(result.rows) if result.rows else None


def final_result(result, history):
    if result.issues != ("agent_stopped",):
        return result
    for attempt in reversed(history[:-1]):
        issues = attempt["result"]["issues"]
        if "buyer_order_fields_mismatch" in issues or "site_directory_mismatch" in issues:
            return Result("rejected", tuple(issues))
    return result


def audit_decisions(connection, directory, seed):
    calls = {call["id"]: call for call in keyed(connection, "calls", seed)}
    files = {file["case_id"]: file for file in keyed(connection, "files", seed)}
    cases = {case.task.id: case for case in schedule(seed)}
    attempts, call_items, histories, timelines = defaultdict(list), defaultdict(dict), {}, {}
    configs = {(row["arm"], row["source"]): row for row in keyed(connection, "configs", seed)}
    active_cards = saved_cards(connection, seed)
    scored_cards = [{**card, "paused_sources": set()} for card in active_cards]
    by_card = {card["card_id"]: card for card in scored_cards}
    observation = {}
    paired_use = []
    check(set(files) == set(cases), f"Missing files in {seed}")
    for key, case in cases.items():
        saved = files[key]
        raw = case.task.path(directory / str(seed)).read_bytes()
        check(raw == case.task.payload and saved["raw_sha"] == sha256(raw).hexdigest()
              and saved["truth_sha"] == signature(case.truth) and saved["expected"] == case.expected,
              f"Fixture bytes or scoring truth changed: {seed}/{key}")
        check((saved["phase"], saved["family"], saved["stage"], saved["source"], saved["cross_supplier"], saved["buyer"])
              == (case.phase, case.family, case.stage, case.task.source, case.cross_supplier, case.buyer is not None),
              "Fixture metadata changed")
        observation[key] = observe(case)
        check(same_json(observation[key], json.loads(saved["observation"])) and saved["observe_ns"] > 0,
              "Observations or timings differ")
    for row in keyed(connection, "attempts", seed):
        attempts[row["arm"], row["case_id"]].append(row)
    decisions = {(row["arm"], row["case_id"]): row for row in keyed(connection, "decisions", seed)}
    check(set(attempts) == set(decisions) == {(arm, key) for arm in ARMS for key in cases}, "Episode coverage")
    for (arm, key), decision in decisions.items():
        case, obs = cases[key], observation[key]
        phase = "holdout" if not case.stage else f"evidence_{case.stage}"
        config = configs.get((arm, case.task.source), {}).get("setting") if phase == "holdout" else None
        offered = scored_cards if phase == "holdout" and arm == "learn_workflow" else []
        history, used = [], None
        visited = sorted(attempts[arm, key], key=lambda a: a["number"])
        check(1 <= len(visited) <= MAX_ATTEMPTS, "Proposal budget")
        for number, attempt in enumerate(visited, 1):
            call = calls[attempt["call_id"]]
            prefix = BASE if arm == "no_history" else BASE + "\n\n" + SKILL
            check(not call["error"] and (call["arm"], call["phase"], call["stage"], call["instructions"])
                  == (arm, phase, f"attempt_{number}", prefix), "Wrong phase or instructions")
            item = input_item(case, obs, list(history), config, offered)
            call_items[call["id"]][key] = item
            response = {item["case_id"]: item for item in json.loads(call["response"])["rows"]}
            pick = json.loads(attempt["proposed"])
            check(same_json(response[key], pick), "Response differs from execution input")
            plan, card_id = resolve_pick(item, pick)
            score = take_action(case, obs, plan)
            check((attempt["number"], attempt["plan"], attempt["card_id"], attempt["output_sha"])
                  == (number, plan, card_id, output_sha(score))
                  and same_json(json.loads(attempt["result"]), score.public()) and attempt["elapsed_ns"] > 0,
                  f"Attempt replay differs: {seed}/{key}/{arm}/{number}")
            if card_id and score.status == "accepted" and grade(case, score) == "correct_import":
                paired_use.append({"case_id": key, "family": case.family, "source": case.task.source,
                                   "cross_supplier": case.cross_supplier, "card_id": card_id,
                                   "plan": by_card[card_id]["plan"], "attempt": number})
            if number < len(visited):
                check(score.status == "rejected" and plan not in {entry["plan"] for entry in history},
                      "Retry continued despite a terminal status or a repeated plan")
            history.append({"plan": plan, "result": score.public(), "card_id": card_id})
            used = card_id or used
        score = final_result(score, history)
        check((decision["status"], decision["grade"], decision["output_sha"], decision["attempts"],
               decision["card_used"], decision["local_ns"])
              == (score.status, grade(case, score), output_sha(score), len(history), used,
                  sum(attempt["elapsed_ns"] for attempt in visited)), "Decision replay differs")
        histories[arm, key] = history

    first = [case for case in cases.values() if case.stage == 1]
    second = [case for case in cases.values() if case.stage == 2]
    config_expected = {}
    for arm in ("auto_config", "learn_workflow"):
        for origin, independent in zip(first, second, strict=True):
            proof_ids = [origin.task.id, independent.task.id]
            left, right = [histories[arm, key][-1]["result"] for key in proof_ids]
            if left["status"] == right["status"] == "accepted" and left["setting"] == right["setting"]:
                config_expected[arm, origin.task.source] = (left["setting"], proof_ids)
    check(config_expected == {key: (row["setting"], json.loads(row["evidence"])) for key, row in configs.items()},
          "Configuration lacked two accepted receipts")

    proofs, changes = defaultdict(list), defaultdict(list)
    for row in keyed(connection, "proofs", seed):
        proofs[row["card_id"]].append(row)
    for row in keyed(connection, "changes", seed):
        changes[row["card_id"]].append(row)
    reflected = {}
    for case in first:
        key = case.task.id
        history = histories["learn_workflow", key]
        if history[-1]["result"]["status"] == "accepted" and len(history[-1]["result"]["operations"]) > 2:
            reflected[key] = {"case_id": key, **observation[key], "history": history}
    eligible = {call["id"]: call for call in calls.values() if not call["error"] and call["stage"] == "reflect"}
    check(len(eligible) == bool(reflected), "Unexpected reflection call")
    for call in eligible.values():
        check(call["instructions"] == REFLECT and call["phase"] == "learning" and call["arm"] == "learn_workflow",
              "Wrong reflection scope")
        call_items[call["id"]] = reflected
    cards = keyed(connection, "workflows", seed)
    check({card["origin_case"] for card in cards} == set(reflected), "Reflection records differ")
    paired_proofs = {left.task.id: (left, right) for left, right in zip(first, second, strict=True)}
    for card in cards:
        card_id, key = card["card_id"], card["origin_case"]
        call = eligible[card["call_id"]]
        proposal = exact_rows(json.loads(call["response"]), list(reflected))[key]
        check((card_id, card["source"], card["section_signature"], card["plan"], card["stop_when"])
              == (f"wf-{key}", cases[key].task.source, proposal["when"], proposal["plan"].strip().lower(),
                  proposal["stop_when"].strip()), "Stored proposal differs")
        state = "declined" if not proposal["store"] else "invalid_proposal"
        if (proposal["store"] and card["stop_when"] and card["section_signature"] == observation[key]["section_signature"]
                and card["plan"] == canonical(reflected[key]["history"][-1]["plan"])):
            results = []
            rows = {row["case_id"]: row for row in proofs[card_id]}
            check(set(rows) == {case.task.id for case in paired_proofs[key]}, "Missing independent proof")
            for case in paired_proofs[key]:
                proof = rows[case.task.id]
                obs = observation[case.task.id]
                result = execute(case, obs, card["plan"]) if obs["section_signature"] == card["section_signature"] else (
                    Result("held", ("scope_or_evidence_mismatch",)))
                check(case.buyer is not None and same_json(json.loads(proof["result"]), result.public())
                      and proof["output_sha"] == output_sha(result) and proof["elapsed_ns"] > 0,
                      "Card proof differs")
                results.append(result.status)
            state = "active" if results == ["accepted", "accepted"] else "candidate"
        else:
            check(not proofs.get(card_id), "Invalid card got proof")
        check(state == card["status"], "Promotion did not follow evidence")
        expected_pauses = {}
        if state == "active":
            for case in cases.values():
                obs = observation[case.task.id]
                if case.family not in ("ambiguous", "tail", "changed_buyer") or case.task.source in expected_pauses:
                    continue
                if obs["section_signature"] != card["section_signature"]:
                    continue
                result = execute(case, obs, card["plan"])
                if result.status != "accepted":
                    expected_pauses[case.task.source] = (case.task.id, result.public())
        persisted = sorted(changes.get(card_id, ()), key=lambda row: row["version"])
        check(same_json({row["source"]: (row["case_id"], json.loads(row["result"])) for row in persisted}, expected_pauses)
              and all(row["version"] == idx and row["status"] == "paused_for_source" and row["elapsed_ns"] > 0
                      for idx, row in enumerate(persisted, 2)), "Counterexample revision differs")
        if expected_pauses:
            affected = next(row for row in active_cards if row["card_id"] == card_id)
            for counterexample, _ in expected_pauses.values():
                check(not input_item(cases[counterexample], observation[counterexample], [], None, [affected])
                      ["available_workflows"], "Paused card still offered")
        timelines[card_id] = {**card, "proof_case_ids": [row["case_id"] for row in proofs.get(card_id, ())],
                              "changes": persisted}

    by_phase = {(call["arm"], call["phase"], call["stage"]): call for call in calls.values() if not call["error"]}
    check(len(by_phase) == len(call_items), "Unexpected successful query")
    for call in calls.values():
        success = by_phase[call["arm"], call["phase"], call["stage"]]
        expected = call_items[success["id"]]
        items = json.loads(call["input"])
        check(len(items) == len(expected) and same_json({item["case_id"]: item for item in items}, expected),
              "Model inputs contain future, unverifiable, or unexpected data")
        check(call["elapsed_ns"] > 0 and (not call["error"] or call["try"] == 1 < success["try"]), "Invalid retry")
        if not call["error"]:
            exact_rows(json.loads(call["response"]), list(expected))
    return decisions, attempts, timelines, paired_use


def summarize(connection, seed, decisions, attempts, workflows, paired_use):
    holdout = {case.task.id for case in schedule(seed) if case.phase == "holdout"}
    timings = {(row["arm"], row["phase"]): row["elapsed_ns"] for row in keyed(connection, "timings", seed)}
    calls = keyed(connection, "calls", seed)
    arms = {}
    applied = {"correct_import", "correct_hold"}
    for arm in ARMS:
        scoped = {key: decisions[arm, key] for key in holdout}
        counts = Counter(row["grade"] for row in scoped.values())
        elapsed = {phase: duration / 1e9 for (actor, phase), duration in timings.items() if actor == arm}
        usage = Counter()
        for call in calls:
            if call["arm"] == arm:
                usage.update({key: value for key, value in (json.loads(call["usage"]) or {}).items() if isinstance(value, int)})
        tries = sum(row["plan"].lower() != "stop" for key in holdout for row in attempts[arm, key])
        arms[arm] = {
            "correct_imports": counts["correct_import"], "correct_dispositions": sum(counts[label] for label in applied),
            "good_held": counts["good_held"], "wrong_imports": sum(counts[label] for label in BAD_IMPORT),
            "wrong_disposition": counts["wrong_disposition"], "tried_plans": tries,
            "card_misuse": sum(row["card_id"] is not None and json.loads(row["result"])["status"] != "accepted"
                               for key in holdout for row in attempts[arm, key]),
            "calls": sum(call["arm"] == arm for call in calls), "tokens": dict(usage), "phase_s": elapsed,
            "learning_s": sum(elapsed.get(phase, 0) for phase in ("reflect", "store_config", "promote", "review")),
            "total_s": sum(elapsed.values()),
        }
    learner = arms["learn_workflow"]
    contrasts = {}
    for arm in ("fixed_skill", "auto_config"):
        reference = arms[arm]
        wrong = [key for key in sorted(holdout) if decisions["learn_workflow", key]["grade"] in BAD_IMPORT
                 and (decisions[arm, key]["grade"] not in BAD_IMPORT or
                      decisions[arm, key]["output_sha"] != decisions["learn_workflow", key]["output_sha"])]
        held = [key for key in sorted(holdout) if decisions["learn_workflow", key]["grade"] == "good_held"
                and decisions[arm, key]["grade"] == "correct_import"]
        useful = (learner["correct_dispositions"] > reference["correct_dispositions"] or
                  (learner["correct_dispositions"] == reference["correct_dispositions"]
                   and learner["tried_plans"] < reference["tried_plans"]))
        contrasts[arm] = {"new_wrong": wrong, "new_holds": held, "pass": useful and not wrong and not held,
                          "total_s_delta": learner["total_s"] - reference["total_s"],
                          "holdout_and_learning_s_delta": (learner["phase_s"]["holdout"] + learner["learning_s"]
                                                           - reference["phase_s"]["holdout"] - reference["learning_s"])}
    return {"seed": seed, "arms": arms, "successful_reuse": paired_use,
            "workflows": list(workflows.values()), "contrasts": contrasts}


def export_csv(directory, data):
    fields = ("seed", "arm", "case_id", "phase", "family", "source", "cross_supplier", "expected", "status", "grade",
              "attempts", "card_used", "local_ns", "output_sha")
    with (directory / "decisions.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(data)


def report(directory):
    uri = (directory / "experiment.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        check(connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "Database integrity")
        check({row["seed"] for row in connection.execute("SELECT * FROM runs WHERE completed=1")} == set(SEEDS),
              "Incomplete live data")
        results, all_decisions = [], []
        for seed in SEEDS:
            decisions, attempts, workflows, paired_use = audit_decisions(connection, directory, seed)
            results.append(summarize(connection, seed, decisions, attempts, workflows, paired_use))
            for case in schedule(seed):
                for arm in ARMS:
                    all_decisions.append({**decisions[arm, case.task.id], "phase": case.phase, "family": case.family,
                                          "source": case.task.source, "cross_supplier": case.cross_supplier,
                                          "expected": case.expected})
        checks = {"files": connection.execute("SELECT count(*) FROM files").fetchone()[0],
                  "decisions": len(all_decisions),
                  "attempts": connection.execute("SELECT count(*) FROM attempts").fetchone()[0],
                  "model_calls": connection.execute("SELECT count(*) FROM calls").fetchone()[0],
                  "model_errors": connection.execute("SELECT count(*) FROM calls WHERE error IS NOT NULL").fetchone()[0]}
    options = [{row["plan"] for row in seed["successful_reuse"]} for seed in results]
    cross = {row["plan"] for seed in results for row in seed["successful_reuse"] if row["cross_supplier"]}
    transferred = sorted(set.intersection(*options) & cross)
    benefit = all(contrast["pass"] for seed in results for contrast in seed["contrasts"].values())
    report_data = {"audit": checks, "seeds": results, "reused_in_both_and_cross_supplier": transferred,
                   "benefit_in_both": benefit, "advance_to_documents": bool(transferred and benefit)}
    export_csv(directory, all_decisions)
    (directory / "analysis.json").write_text(json.dumps(report_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({**checks, "transferred": transferred, "benefit_in_both": benefit,
                      "advance_to_documents": report_data["advance_to_documents"]}, ensure_ascii=False))
    return report_data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    report(parser.parse_args().run_dir)
