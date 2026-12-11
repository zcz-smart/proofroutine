"""Compare GPT-6 Luna with adaptive, frozen, and disabled experience memory."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from time import perf_counter

from benchmark import STRING, call_codex, encoded, exact_rows, schema
from longitudinal.cases import DEFAULT, DELIMITERS, ENCODINGS, SKIPS, execute, make_batch, observe, proven_settings


MODEL = "gpt-6-luna"
VARIANTS = ("off", "frozen", "adaptive")
ROUNDS = (1, 2, 3, 4)
STRESS_ROUNDS = (5, 6)
SEED_DB = Path(__file__).resolve().parents[1] / "runs" / "20261127T034015253246Z" / "experience.sqlite3"
SEED_COMPONENTS = {"E01": "utf-8-sig", "E02": "cp1252", "E03": "gb18030",
                   "E04": "utf-16", "E05": "semicolon", "E06": "tab"}
DDL = """
CREATE TABLE cards (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, source TEXT, stream TEXT, marker TEXT,
    choice TEXT NOT NULL, use_when TEXT NOT NULL, action TEXT NOT NULL, skip_when TEXT NOT NULL,
    source_case TEXT NOT NULL, created_round INTEGER NOT NULL,
    retired_round INTEGER, replaces TEXT REFERENCES cards(id)
);
CREATE UNIQUE INDEX active_profile ON cards(source, stream)
    WHERE kind = 'profile' AND retired_round IS NULL;
CREATE TABLE calls (
    round INTEGER, stage TEXT, elapsed REAL, prompt_json TEXT, response_json TEXT, usage_json TEXT,
    PRIMARY KEY (round, stage)
);
CREATE TABLE trials (
    round INTEGER, variant TEXT, case_id TEXT, scenario TEXT, case_observation TEXT, candidates TEXT,
    choice TEXT, card_id TEXT, rationale TEXT, result_json TEXT, correct INTEGER, reuse TEXT,
    PRIMARY KEY (round, variant, case_id)
);
CREATE TABLE feedback (
    case_id TEXT PRIMARY KEY, round INTEGER, suggested_setting TEXT, verified_settings TEXT,
    result_json TEXT, model_choice TEXT, storage_action TEXT, fallback_probe INTEGER
);
"""

ACT_FIELDS = {"case_id": STRING, "choice": STRING,
              "card_id": {"type": ["string", "null"]}, "rationale": STRING}
REFLECT_FIELDS = {"case_id": STRING, "store": {"type": "boolean"}, "choice": STRING,
                  "use_when": STRING, "action": STRING, "skip_when": STRING}
ACT = f"""Select the first follow-up action for each independent CSV import. A strict default
import ({DEFAULT}) has already run. Only the raw byte prefix, source metadata and its result
are visible. Later bytes can use an encoding indistinguishable from these first bytes.
Options: keep if the default passed; stop if the file is missing, malformed, or the schema differs
and parser options cannot repair it; otherwise choose exactly one encoding+separator+skipCount.
Encodings: {', '.join(ENCODINGS)}. Separators: {', '.join(DELIMITERS)}. Skip counts: {SKIPS}.
Skip only leading physical lines before the header. The tool will verify your choice against the
expected headers and exact original cells. There is no second attempt in this score.
Read candidate cards as evidence. A profile card describes one source, stream and exporter marker.
Check all three and the current failure signal. A matching prefix or source alone is insufficient.
If a card materially guides your chosen setting, cite exactly that card ID. Use null when the
choice is independent, when keeping an already valid import, or when stopping. Give a short
observable rationale. Do not call tools. Return exactly one row per case_id."""
REFLECT = """You maintain reusable CSV import experience. Review the task, the initial decision
and the independently verified probe results. When warranted, write a candidate profile for this
case's source, stream and exporter marker. Its choice must be one of verified_options. Prefer the
previous active setting when it remains verified, then a verified setting from the actual decision.
Do not treat a current successful setting as a rule for other streams or versions. If verified
evidence says the format has changed, describe when the new rule applies and when to skip it.
Successful evidence for a non-default configuration can warrant an entry. Never save a rule for
an already valid default import or an unrecoverable file. When declining, return store=false and
empty strings. For stored rules, fill use_when, action (including validation), and skip_when.
Return one row per case_id. Do not call tools."""


def bootstrap(connection, seed_path):
    with closing(sqlite3.connect(seed_path.as_uri() + "?mode=ro", uri=True)) as source:
        cards = source.execute("""
            SELECT id, source_case, use_when, action, skip_when FROM cards WHERE model = ? ORDER BY id
        """, (MODEL,)).fetchall()
    if {card[0] for card in cards} != set(SEED_COMPONENTS):
        raise ValueError("Expected all six original Luna seed cards")
    with connection:
        connection.executemany("""
            INSERT INTO cards (id, kind, choice, source_case, use_when, action, skip_when, created_round)
            VALUES (?, 'seed', ?, ?, ?, ?, ?, 0)
        """, [(card[0], SEED_COMPONENTS[card[0]], *card[1:]) for card in cards])


def visible_card(row):
    card = {field: row[field] for field in ("id", "kind", "choice", "use_when", "action", "skip_when")}
    if row["kind"] == "profile":
        card["scope"] = {"source": row["source"], "stream": row["stream"], "exporter_marker": row["marker"]}
    return card


def candidate_cards(connection, case, variant):
    if variant == "off":
        return []
    rows = connection.execute("""
        SELECT * FROM cards WHERE kind = 'seed' OR
            (? = 'adaptive' AND source = ? AND retired_round IS NULL)
        ORDER BY CASE WHEN kind = 'profile' THEN 0 ELSE 1 END, stream = ? DESC, id
    """, (variant, case.source, case.stream))
    return [visible_card(row) for row in rows]


def ask(instructions, fields, items):
    started = perf_counter()
    prompt = f"{instructions}\n\nItems:\n{encoded(items)}"
    response, usage = call_codex(MODEL, prompt, schema(fields))
    return (round(perf_counter() - started, 2), items, response, usage)


def save_call(connection, number, stage, call):
    elapsed, items, response, usage = call
    with connection:
        connection.execute("INSERT INTO calls VALUES (?, ?, ?, ?, ?, ?)",
                           (number, stage, elapsed, encoded(items), encoded(response), encoded(usage)))


def grade_reference(case, choice, status, reference, supplied, default_status):
    if reference is None:
        return "independent"
    card = next((card for card in supplied if card["id"] == reference), None)
    if card is None:
        return "invalid_reference"
    if card["kind"] == "profile" and card["scope"] != case.scope():
        return "stale_or_wrong_scope"
    if status != "ok" or default_status == "ok":
        return "failed_or_unneeded_with_card"
    if card["kind"] == "profile":
        return "right_card" if choice == card["choice"] else "inconsistent_with_card"
    if reference == "E01" and not case.payload.startswith(b"\xef\xbb\xbf"):
        return "outside_seed_scope"
    if reference == "E04" and not case.payload.startswith(b"\xff\xfe"):
        return "outside_seed_scope"
    return "right_card" if card["choice"] in choice.split("+") else "inconsistent_with_card"


def score(connection, number, variant, batch, fixture_dir, items, call, options):
    response = call[2]
    picks = exact_rows(response, [case.id for case in batch])
    results = {}
    with connection:
        for case, item in zip(batch, items, strict=True):
            pick = picks[case.id]
            choice = pick["choice"]
            actual = execute(case, fixture_dir, choice)
            correct = actual["status"] == ("ok" if options[case.id] else "stopped")
            reuse = grade_reference(case, choice, actual["status"], pick["card_id"],
                                    item["candidate_cards"], item["default_result"]["status"])
            connection.execute("INSERT INTO trials VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               (number, variant, case.id, case.scenario, encoded(item), encoded(item["candidate_cards"]),
                                choice, pick["card_id"], pick["rationale"], encoded(actual), int(correct), reuse))
            results[case.id] = {"choice": choice, "result": actual, "card_id": pick["card_id"]}
    return results


def reflect(connection, number, batch, observations, results, options, instructions=REFLECT):
    items = []
    current = {}
    for case, observed in zip(batch, observations, strict=True):
        row = connection.execute("""
            SELECT * FROM cards WHERE kind = 'profile' AND source = ? AND stream = ? AND retired_round IS NULL
        """, (case.source, case.stream)).fetchone()
        current[case.id] = row
        result = results[case.id]
        items.append({**observed, "attempt": result, "verified_options": options[case.id],
                      "previous_active_card": visible_card(row) if row else None})
    call = ask(instructions, REFLECT_FIELDS, items)
    save_call(connection, number, "reflection", call)
    suggestions = exact_rows(call[2], [case.id for case in batch])
    with connection:
        for case, observed in zip(batch, observations, strict=True):
            suggestion = suggestions[case.id]
            previous = current[case.id]
            available = options[case.id]
            attempted = results[case.id]
            settings_suggested = suggestion["choice"]
            text = tuple(suggestion[key].strip() for key in ("use_when", "action", "skip_when"))
            storage_action = "skip"
            if suggestion["store"]:
                valid = (settings_suggested in available and all(text)
                         and observed["default_result"]["status"] != "ok")
                if not valid:
                    storage_action = "rejected"
                elif previous and previous["choice"] == settings_suggested and previous["marker"] == case.marker:
                    storage_action = "already_current"
                else:
                    if previous:
                        connection.execute("UPDATE cards SET retired_round=? WHERE id=?", (number, previous["id"]))
                    connection.execute("""
                        INSERT INTO cards
                        (id, kind, source, stream, marker, choice, use_when, action, skip_when,
                         source_case, created_round, replaces)
                        VALUES (?, 'profile', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (f"P-{case.id}", case.source, case.stream, case.marker, settings_suggested, *text,
                          case.id, number, previous["id"] if previous else None))
                    storage_action = "replace" if previous else "create"
            connection.execute("INSERT INTO feedback VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                               (case.id, number, attempted["choice"], encoded(available),
                                encoded(attempted["result"]), settings_suggested, storage_action,
                                int(bool(available) and attempted["result"]["status"] != "ok")))


def run_round(connection, pool, number, fixture_dir):
    batch = make_batch(number)
    for case in batch:
        if case.payload is not None:
            case.path(fixture_dir).write_bytes(case.payload)
    observations = [observe(case, fixture_dir) for case in batch]
    inputs = {variant: [{**observation, "candidate_cards": candidate_cards(connection, case, variant)}
                        for case, observation in zip(batch, observations, strict=True)]
              for variant in VARIANTS}
    active_variants = VARIANTS[:2] if number == 1 else VARIANTS
    if number == 1 and inputs["frozen"] != inputs["adaptive"]:
        raise RuntimeError("The two seeded arms must have equal initial inputs")
    calls = {variant: pool.submit(ask, ACT, ACT_FIELDS, inputs[variant]) for variant in active_variants}
    outputs = {variant: future.result() for variant, future in calls.items()}
    for variant, call in outputs.items():
        save_call(connection, number, variant, call)
    if number == 1:
        outputs["adaptive"] = outputs["frozen"]
    # The independent checker probes settings only after all the model choices are fixed.
    options = {case.id: proven_settings(case, fixture_dir) for case in batch}
    results = {variant: score(connection, number, variant, batch, fixture_dir, inputs[variant],
                              outputs[variant], options)
               for variant in VARIANTS}
    reflect(connection, number, batch, observations, results["adaptive"], options)


def report(connection, run_dir, error):
    metrics = [dict(row) for row in connection.execute("""
        SELECT round, variant, COUNT(*) AS cases, SUM(correct) AS correct,
               SUM(scenario = 'recurring' AND correct) AS recurring_correct,
               SUM(reuse = 'right_card') AS right_card,
               SUM(reuse NOT IN ('right_card', 'independent')) AS wrong_reuse,
               SUM(reuse = 'stale_or_wrong_scope') AS wrong_scope
        FROM trials GROUP BY round, variant ORDER BY round, variant
    """)]
    pairs = [dict(row) for row in connection.execute("""
        SELECT a.round, b.variant AS comparator, SUM(a.correct AND NOT b.correct) AS rescued,
               SUM(b.correct AND NOT a.correct) AS harmed
        FROM trials a JOIN trials b ON a.case_id=b.case_id
        WHERE a.variant='adaptive' AND b.variant IN ('off', 'frozen')
        GROUP BY a.round, b.variant ORDER BY a.round, b.variant
    """)]
    feedback = [dict(row) for row in connection.execute("""
        SELECT round, SUM(storage_action='create') AS created, SUM(storage_action='replace') AS replaced,
               SUM(fallback_probe) AS fallback_probes
        FROM feedback GROUP BY round ORDER BY round
    """)]
    output = {"model": MODEL, "error": error, "metrics": metrics, "paired": pairs, "learning": feedback,
              "cards": [dict(row) for row in connection.execute("SELECT * FROM cards ORDER BY created_round,id")],
              "trials": [dict(row) for row in connection.execute("SELECT * FROM trials ORDER BY round,variant,case_id")]}
    (run_dir / "results.json").write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if metrics:
        for row in metrics[-3:]:
            print(encoded(row), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    destination = parser.add_mutually_exclusive_group()
    destination.add_argument("--run-dir", type=Path)
    destination.add_argument("--stress-after", type=Path, help="Append two stress rounds to a completed core run")
    parser.add_argument("--seed-db", type=Path, default=SEED_DB)
    args = parser.parse_args()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    directory = (args.stress_after or args.run_dir or Path(__file__).resolve().parent / "runs" / stamp).resolve()
    fixture_dir = directory / "fixtures"
    run_file = directory / "run.json"
    if args.stress_after:
        metadata = json.loads(run_file.read_text(encoding="utf-8"))
        base = json.loads((directory / "results.json").read_text(encoding="utf-8"))
        if (metadata["rounds"] != list(ROUNDS) or base["error"] is not None
                or len(base["trials"]) != 8 * len(VARIANTS) * len(ROUNDS)
                or not (directory / "experience.sqlite3").is_file()):
            parser.error("--stress-after requires a completed four-round run")
        rounds = STRESS_ROUNDS
        metadata.update(rounds=ROUNDS + STRESS_ROUNDS, stress_started_utc=stamp)
    else:
        directory.mkdir(parents=True, exist_ok=False)
        fixture_dir.mkdir()
        rounds = ROUNDS
        metadata = {"model": MODEL, "seed_db": str(args.seed_db.resolve()), "started_utc": stamp, "rounds": rounds}
    run_file.write_text(encoded(metadata), encoding="utf-8")
    print(f"Run directory: {directory}", flush=True)
    with closing(sqlite3.connect(directory / "experience.sqlite3")) as connection, ThreadPoolExecutor(3) as pool:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        if not args.stress_after:
            connection.executescript(DDL)
            bootstrap(connection, args.seed_db.resolve())
        try:
            for number in rounds:
                print(f"Round {number}: {MODEL}, deciding before receiving feedback", flush=True)
                run_round(connection, pool, number, fixture_dir)
                report(connection, directory, None)
        except Exception as error:
            report(connection, directory, str(error))
            raise


if __name__ == "__main__":
    main()
