"""Measure learned workflows against equal-fallback controls on new supplier CSVs."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from time import perf_counter_ns

from benchmark import encoded
from guarded.checker import signature
from longitudinal.run import ask
from routing_study.fallback import trace
from stable_learning.fixtures import SEEDS, materialize, schedule
from workflow_study.engine import canonical, execute, grade, observe
from workflow_study.report import output_sha
from workflow_study.routing import base_plans, route
from workflow_study.run import (ACTION_FIELDS, BASE, DDL, REFLECT, REFLECT_FIELDS, SKILL, input_item, resolve_pick,
                                timed_query)
from write_cost_study.fixtures import ORDER_ID


ARMS = ("fixed_skill", "auto_config", "luna_workflow")
EXECUTE = partial(execute, order_id_pattern=ORDER_ID)
REFLECT_PROMPT = REFLECT + """
The successful final plan may have been found by the automatic fallback. Summarize it if
it is reusable. Preserve its actual operation sequence and selector; only replace the
first read's concrete format with $format so it can recognize a different encoding."""
STUDY_DDL = """
CREATE TABLE specimens(seed INTEGER, case_id TEXT, phase TEXT, family TEXT, scenario TEXT, scope TEXT, source TEXT,
 size INTEGER, raw_sha TEXT, truth_sha TEXT, buyer INTEGER, expected TEXT, observation TEXT, observe_ns INTEGER,
 PRIMARY KEY(seed,case_id));
CREATE TABLE training(seed INTEGER, case_id TEXT, call_id INTEGER, proposed TEXT, status TEXT,
 grade TEXT, setting TEXT, plan TEXT, author TEXT, output_sha TEXT, trace TEXT, PRIMARY KEY(seed,case_id));
CREATE TABLE learned(seed INTEGER, card_id TEXT, family TEXT, observation_key TEXT, plan TEXT, stop_when TEXT,
 origin TEXT, independent TEXT, author TEXT, status TEXT, call_id INTEGER, model_reply TEXT,
 PRIMARY KEY(seed,card_id));
CREATE TABLE support(seed INTEGER, card_id TEXT, case_id TEXT, result TEXT, output_sha TEXT, elapsed_ns INTEGER,
 PRIMARY KEY(seed,card_id,case_id));
CREATE TABLE costs(seed INTEGER, operation TEXT, elapsed_ns INTEGER, PRIMARY KEY(seed,operation));
CREATE TABLE heldout(seed INTEGER, case_id TEXT, arm TEXT, position INTEGER, preferred TEXT, card_id TEXT,
 status TEXT, grade TEXT, output_sha TEXT, exact_first INTEGER, reused INTEGER, attempt_count INTEGER,
 decision TEXT, elapsed_ns INTEGER, PRIMARY KEY(seed,case_id,arm));
"""


def persist_file(db, folder, spec, case):
    task = case.task
    task.path(folder).write_bytes(task.payload)
    start = perf_counter_ns()
    observation = observe(case)
    duration = perf_counter_ns() - start
    db.execute("INSERT INTO specimens VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (spec.seed, task.id, spec.phase, spec.family, spec.scenario, spec.scope, task.source, spec.rows,
                sha256(task.payload).hexdigest(), signature(case.truth), case.buyer is not None, case.expected,
                encoded(observation), duration))
    return observation


def run_training(db, seed, items, query, *, discover):
    phase, call, answers = ("discovery" if discover else "proof"), None, {}
    messages = [input_item(case, observation, [], None, []) for _, case, observation in items]
    if discover:
        call, answers = timed_query(db, seed, "shared", phase, "act", BASE + "\n\n" + SKILL,
                                    ACTION_FIELDS, messages, query)
    with db:
        for message, (_, case, observation) in zip(messages, items, strict=True):
            key = case.task.id
            pick = answers.get(key)
            plan = resolve_pick(message, pick)[0] if pick else None
            routed = route(case, observation, plan, run_plan=EXECUTE)
            winner = routed.attempts[-1][0] if routed.result.status == "accepted" else None
            author = ("luna" if discover and routed.reason == "preferred" else "automatic") if winner else None
            db.execute("INSERT INTO training VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (seed, key, call, encoded(pick), routed.result.status, grade(case, routed.result),
                        routed.result.setting, winner, author, output_sha(routed.result), encoded(trace(routed))))


def training_row(db, seed, case_id):
    return db.execute("SELECT * FROM training WHERE seed=? AND case_id=?", (seed, case_id)).fetchone()


def reflect(db, seed, first, proofs, query):
    eligible = {}
    for spec, case, obs in first:
        record = training_row(db, seed, case.task.id)
        if record["plan"] and "|split|" in record["plan"]:
            eligible[case.task.id] = (spec, obs, record)
    if not eligible:
        return
    prompts = [{"case_id": key, **obs, "author": record["author"],
                "history": [{"plan": visit["plan"], "result": visit["result"]}
                            for visit in json.loads(record["trace"])]}
               for key, (_, obs, record) in eligible.items()]
    call, proposals = timed_query(db, seed, "luna_workflow", "learning", "reflect",
                                  REFLECT_PROMPT, REFLECT_FIELDS, prompts, query)
    paired = {spec.family: spec.key for spec in proofs}
    with db:
        for key, (spec, observation, record) in eligible.items():
            proposal = proposals[key]
            plan, when, stop = proposal["plan"].strip().lower(), proposal["when"], proposal["stop_when"].strip()
            status = "declined"
            if proposal["store"]:
                status = ("candidate" if plan == canonical(record["plan"]) and stop
                          and when == observation["section_signature"] else "invalid_proposal")
            db.execute("INSERT INTO learned VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       (seed, f"wf-{key}", spec.family, when, plan, stop, key, paired[spec.family], record["author"],
                        status, call, encoded(proposal)))


def write_configs(db, seed, first, proofs):
    with db:
        for (origin, _, _), (proof, _, _) in zip(first, proofs, strict=True):
            records = [training_row(db, seed, case_id) for case_id in (origin.key, proof.key)]
            left, right = records
            if left["status"] == right["status"] == "accepted" and left["setting"] == right["setting"]:
                db.execute("INSERT INTO configs VALUES (?,?,?,?,?)",
                           (seed, "auto_config", origin.source, left["setting"], encoded([origin.key, proof.key])))


def activate(db, seed, items):
    by_key = {spec.key: (case, obs) for spec, case, obs in items}
    candidates = db.execute("SELECT * FROM learned WHERE seed=? AND status='candidate'", (seed,)).fetchall()
    with db:
        for card in candidates:
            passed = True
            for case_id in (card["origin"], card["independent"]):
                case, obs = by_key[case_id]
                start = perf_counter_ns()
                verify = EXECUTE(case, obs, card["plan"])
                elapsed = perf_counter_ns() - start
                passed &= (case.buyer is not None and obs["section_signature"] == card["observation_key"]
                           and verify.status == "accepted")
                db.execute("INSERT INTO support VALUES (?,?,?,?,?,?)",
                           (seed, card["card_id"], case_id, encoded(verify.public()), output_sha(verify), elapsed))
            if passed:
                db.execute("UPDATE learned SET status='active' WHERE seed=? AND card_id=?", (seed, card["card_id"]))


def measured(db, seed, operation, function, *args, **kwargs):
    start = perf_counter_ns()
    result = function(*args, **kwargs)
    with db:
        db.execute("INSERT INTO costs VALUES (?,?,?)", (seed, operation, perf_counter_ns()-start))
    return result


def preferred_plan(arm, source, observation, settings, active):
    if arm == "luna_workflow":
        card = active.get(observation["section_signature"])
        if card is not None:
            return card["plan"], card["card_id"]
    if arm != "fixed_skill" and source in settings:
        setting = settings[source]
        # The shared preview supplies current format evidence. Do not give a stale
        # configuration priority over a conflicting observation.
        if observation["format_hint"] == setting:
            return base_plans(observation)[0].replace("read:$format", f"read:{setting}", 1), None
    return None, None


def score_holdout(db, folder, seed, specs):
    settings = dict(db.execute("SELECT source,setting FROM configs WHERE seed=?", (seed,)))
    active = {row["observation_key"]: row for row in db.execute(
        "SELECT * FROM learned WHERE seed=? AND status='active' ORDER BY card_id DESC", (seed,))}
    for index, spec in enumerate(specs):
        case = materialize(spec)
        obs = persist_file(db, folder, spec, case)
        sequence = (index + SEEDS.index(seed)) % len(ARMS)
        for position, arm in enumerate((*ARMS[sequence:], *ARMS[:sequence])):
            start = perf_counter_ns()
            preferred, card_id = preferred_plan(arm, case.task.source, obs, settings, active)
            result = route(case, obs, preferred, run_plan=EXECUTE)
            elapsed = perf_counter_ns() - start
            exact_first = bool(case.expected == "accepted" and result.attempts and result.attempts[0][1].rows == case.truth)
            reused = bool(card_id and exact_first and result.reason == "preferred")
            db.execute("INSERT INTO heldout VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (seed, spec.key, arm, position, preferred, card_id, result.result.status, grade(case, result.result),
                        output_sha(result.result), exact_first, reused, len(result.attempts),
                        encoded({"reason": result.reason, "attempts": trace(result)}), elapsed))
        db.commit()


def run(directory, query=ask):
    directory.mkdir(parents=True, exist_ok=False)
    with closing(sqlite3.connect(directory / "experiment.sqlite3")) as db:
        db.row_factory = sqlite3.Row
        db.executescript(DDL + STUDY_DDL)
        for seed in SEEDS:
            folder = directory / str(seed)
            folder.mkdir()
            print(f"{seed} starting", flush=True)
            specs = schedule(seed)
            first, proof, holdout = ([spec for spec in specs if spec.phase == phase]
                                     for phase in ("discovery", "proof", "holdout"))
            db.execute("INSERT INTO runs(seed) VALUES (?)", (seed,))
            starting = [(spec, case, persist_file(db, folder, spec, case)) for spec in first for case in (materialize(spec),)]
            measured(db, seed, "common_discovery", run_training, db, seed, starting, query, discover=True)
            measured(db, seed, "reflection", reflect, db, seed, starting, proof, query)
            confirmation = [(spec, case, persist_file(db, folder, spec, case)) for spec in proof
                            for case in (materialize(spec),)]
            measured(db, seed, "common_proof", run_training, db, seed, confirmation, query, discover=False)
            measured(db, seed, "config_write", write_configs, db, seed, starting, confirmation)
            measured(db, seed, "verify_workflows", activate, db, seed, starting + confirmation)
            score_holdout(db, folder, seed, holdout)
            with db:
                db.execute("UPDATE runs SET completed=1 WHERE seed=?", (seed,))
            print(f"{seed} finished {len(holdout)} held-out files, three matched arms", flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--run-dir", type=Path)
    args = cli.parse_args()
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    location = args.run_dir or Path(__file__).resolve().parent / "runs" / timestamp
    print(location, flush=True)
    run(location)
