"""Run a paired no-answer benchmark of Luna's verified correction loop."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from benchmark import encoded, exact_rows
from guarded.checker import defend, observation, original, parse, validate
from guarded.fixtures import batch
from longitudinal.cases import DEFAULT, SETTINGS
from longitudinal.run import ACT, ACT_FIELDS, DDL, MODEL, ask, candidate_cards, reflect, save_call


ROUNDS = (1, 2, 3, 4)
VARIANTS = ("current", "guarded_memory", "guarded_off")
ROOT = Path(__file__).resolve().parents[1]
SEED_DB = ROOT / "longitudinal" / "runs" / "20261127T035308501611Z" / "experience.sqlite3"
STRICT_ACT_FIELDS = {**ACT_FIELDS, "choice": {"type": "string", "enum": ["keep", "stop", *SETTINGS]}}

EXTRA_DDL = """
CREATE TABLE accepted_imports (
    variant TEXT, case_id TEXT, rows_json TEXT NOT NULL, PRIMARY KEY (variant, case_id)
);
"""


def copy_snapshot(connection, seed_path):
    with closing(sqlite3.connect(seed_path.as_uri() + "?mode=ro", uri=True)) as source:
        rows = source.execute("""
            SELECT id, kind, source, stream, marker, choice, use_when, action, skip_when, source_case
            FROM cards WHERE retired_round IS NULL ORDER BY id
        """).fetchall()
    if not any(row[1] == "profile" for row in rows) or sum(row[1] == "seed" for row in rows) != 6:
        raise ValueError("The seed must be a completed snapshot with six general cards and active profiles")
    with connection:
        connection.executemany("""
            INSERT INTO cards (id,kind,source,stream,marker,choice,use_when,action,skip_when,source_case,created_round)
            VALUES (?,?,?,?,?,?,?,?,?,?,0)
        """, rows)


def evaluation(truth, outcome, choice, reference, candidates):
    correct = ((not truth.should_import) if outcome.parsed is None else
               truth.should_import and outcome.parsed.rows == truth.rows)
    card = next((card for card in candidates if card["id"] == reference), None)
    case_scoped = card is not None and card["kind"] == "profile"
    stale_trial = case_scoped and truth.scenario == "silent_drift" and (
        card["choice"] == choice and outcome.initial_check["status"] != "verified")
    return int(correct), ("stale_resolved" if correct else "stale_unresolved") if stale_trial else (
        "referenced" if reference else "independent")


def write_case_inputs(run_dir, cases):
    data_dir = run_dir / "fixtures"
    offline_dir = run_dir / "offline"
    for task, truth in cases:
        if task.payload is not None:
            task.path(data_dir).write_bytes(task.payload)
        exported = {"id": task.id, **task.scope(), "headers": task.headers,
                    "manifest": asdict(task.manifest) if task.manifest else None}
        (data_dir / f"{task.id}.manifest.json").write_text(encoded(exported), encoding="utf-8")
        # Kept in a separate directory and used only by offline scoring.
        (offline_dir / f"{task.id}.json").write_text(encoded(asdict(truth)), encoding="utf-8")


def run_round(connection, pool, number, directory):
    cases = batch(number)
    write_case_inputs(directory, cases)
    active = [task for task, _ in cases]
    defaults = {task.id: parse(task, DEFAULT) for task in active}
    observations = [observation(task, defaults[task.id]) for task in active]
    inputs = {
        arm: [{**public, "candidate_cards": candidate_cards(connection, task, variant)}
              for task, public in zip(active, observations, strict=True)]
        for arm, variant in (("memory", "adaptive"), ("off", "off"))
    }
    pending = {arm: pool.submit(ask, ACT, STRICT_ACT_FIELDS, items) for arm, items in inputs.items()}
    choices = {}
    for arm, future in pending.items():
        call = future.result()
        save_call(connection, number, arm, call)
        choices[arm] = exact_rows(call[2], [task.id for task in active])

    update_inputs = []
    updater_results = {}
    verified_options = {}
    with connection:
        for index, (task, truth) in enumerate(cases):
            default = defaults[task.id]
            guarded = {}
            for variant, arm, policy in (("current", "memory", original), ("guarded_memory", "memory", defend),
                                         ("guarded_off", "off", defend)):
                pick = choices[arm][task.id]
                choice = pick["choice"]
                reference = pick["card_id"]
                supplied = inputs[arm][index]
                outcome = policy(task, default, choice)
                correct, reuse = evaluation(truth, outcome, choice, reference, supplied["candidate_cards"])
                connection.execute("INSERT INTO trials VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                   (number, variant, task.id, truth.scenario, encoded(supplied),
                                    encoded(supplied["candidate_cards"]), choice, reference, pick["rationale"],
                                    encoded(outcome.public()), correct, reuse))
                if outcome.status == "verified":
                    connection.execute("INSERT INTO accepted_imports VALUES (?, ?, ?)",
                                       (variant, task.id, encoded(outcome.parsed.rows)))
                guarded[variant] = outcome
            passed = guarded["guarded_memory"]
            check_default = validate(task, default)
            if check_default["status"] == "verified":
                check_default = {"status": "ok"}
            update_inputs.append({**observations[index], "default_result": check_default})
            initial_status = passed.initial_check["status"]
            updater_results[task.id] = {"choice": choices["memory"][task.id]["choice"],
                                        "result": {"status": "ok" if initial_status == "verified" else initial_status,
                                                   "guarded_outcome": passed.public()}}
            verified_options[task.id] = [passed.choice] if passed.status == "verified" else []
    reflect(connection, number, active, update_inputs, updater_results, verified_options)


def report(connection, directory, error=None):
    table = [dict(row) for row in connection.execute("""
        SELECT round, variant, COUNT(*) AS tasks, SUM(correct) AS correct,
          SUM(json_array_length(result_json,'$.attempts')) AS followups,
          SUM(reuse IN ('stale_resolved','stale_unresolved')) AS stale_first,
          SUM(reuse = 'stale_unresolved') AS stale_unresolved,
          SUM(json_extract(result_json,'$.status') = 'verified' AND NOT correct) AS wrong_verified,
          SUM(json_extract(result_json,'$.status') = 'verification_unavailable') AS no_verification_holds,
          SUM(json_extract(result_json,'$.status') = 'single_parse' AND NOT correct) AS wrong_structural_pass
        FROM trials GROUP BY round, variant ORDER BY round, variant
    """)]
    report_data = {
        "model": MODEL, "error": error, "scores": table,
        "trials": [dict(row) for row in connection.execute("SELECT * FROM trials ORDER BY round, variant, case_id")],
        "card_changes": [dict(row) for row in connection.execute("""
            SELECT id, source, stream, marker, choice, source_case, created_round, retired_round, replaces
            FROM cards WHERE created_round > 0 ORDER BY created_round,id
        """)],
    }
    (directory / "results.json").write_text(json.dumps(report_data, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
    for row in table[-3:]:
        print(encoded(row), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--seed-db", type=Path, default=SEED_DB)
    args = parser.parse_args()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    directory = (args.run_dir or Path(__file__).resolve().parent / "runs" / stamp).resolve()
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "fixtures").mkdir()
    (directory / "offline").mkdir()
    print(f"Run directory: {directory}", flush=True)
    with closing(sqlite3.connect(directory / "experience.sqlite3")) as connection, ThreadPoolExecutor(2) as pool:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript(DDL + EXTRA_DDL)
        copy_snapshot(connection, args.seed_db.resolve())
        try:
            for number in ROUNDS:
                print(f"Round {number}: collecting independent first proposals", flush=True)
                run_round(connection, pool, number, directory)
                report(connection, directory)
        except Exception as error:
            report(connection, directory, str(error))
            raise


if __name__ == "__main__":
    main()
