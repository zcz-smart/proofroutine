"""Transfer the validated writer and fallback to physical document filing."""

import argparse
from collections import Counter
from contextlib import closing
import csv
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import copyfile
import sqlite3
from time import perf_counter_ns

from benchmark import encoded
from guarded.checker import signature
from guarded.verify import check, same_json
from hybrid_study.run import approved_review
from longitudinal.run import ask
from stable_learning.report import successful_call
from workflow_study.engine import Result
from workflow_study.memory import Receipt, propose
from workflow_study.routing import Routed, try_plans
from workflow_study.run import DDL, REFLECT_FIELDS, timed_query


SEEDS = (3511, 3512)
FAMILIES = ("released", "copies", "conflict")
ARMS = ("fixed_skill", "hybrid_writer")
BASE = "scan|file"
SAFE = re.compile(r"[a-z][a-z0-9_-]{0,40}", re.ASCII)
REVIEW = """Review these two independently verified document-filing receipts. A file can
be filed only if its full destination-and-content manifest matches. The evidence scope
is the same but the successful plans differ. Choose store=true only if a single one of
the supplied plans is justified for both and return the exact scope as when, the plan
verbatim, and a short stop_when. Otherwise choose store=false and empty strings. No tools."""
DOC_DDL = """
CREATE TABLE doc_cards(seed INTEGER, card_id TEXT, scope TEXT, origin TEXT, independent TEXT, route TEXT,
 candidates TEXT, chosen TEXT, status TEXT, review_call INTEGER, proofs TEXT, PRIMARY KEY(seed,card_id));
"""


@dataclass(frozen=True)
class Spec:
    seed: int
    index: int
    phase: str
    family: str
    category: str

    @property
    def key(self):
        return f"D{self.index:02d}"


def schedule(seed):
    stages = [("discover", family, family) for family in FAMILIES]
    stages += [("proof", family, family) for family in FAMILIES]
    stages += [("holdout", family, family) for family in ("released", "copies") for _ in range(4)]
    stages += [("holdout", "conflict", "conflict"), ("holdout", "released", "flipped"),
               ("holdout", "released", "corrupt"), ("holdout", "copies", "no_manifest")]
    return [Spec(seed, index, *parts) for index, parts in enumerate(stages, 1)]


def prepare(spec):
    """Independent expected mapping and synthetic source tree."""
    count = (3 + spec.index % 3) if spec.phase != "holdout" else (8 + 8*(spec.index % 3))
    canonical = {}
    files = {}
    for number in range(1, count + 1):
        namespace = ("finance", "research", "operations")[(spec.seed + spec.index + number) % 3]
        file = f"doc-{spec.key.lower()}-{number:03d}.txt"
        contents = f"Folder: {namespace}\nDocument: {file}\nTeam notes {spec.seed}/{spec.key}/{number}\n".encode("utf-8")
        canonical[f"{namespace}/{file}"] = sha256(contents).hexdigest()
        accepted = contents + b"unapproved edit\n" if spec.category == "corrupt" else contents
        draft = contents + b"draft alternate\n"
        if spec.family == "conflict":
            valid = "amber" if spec.phase == "discover" else "blue"
            other = "blue" if valid == "amber" else "amber"
        else:
            valid = "packages" if spec.family == "copies" else "live"
            other = "review"
            if spec.category == "flipped":
                valid, other = other, valid
        files[f"{valid}/incoming-{number:03d}.txt"] = accepted
        files[f"{other}/side-{number:03d}.txt"] = draft
        if spec.family == "copies" and number % 2 == 0:
            files[f"{valid}/mirror-{number:03d}.txt"] = accepted
    expected = "rejected" if spec.category == "corrupt" else "held" if spec.category == "no_manifest" else "accepted"
    return files, tuple(sorted(canonical.items())), expected


def make_source(folder, files):
    folder.mkdir(parents=True, exist_ok=False)
    for relative, content in files.items():
        destination = folder / relative
        destination.parent.mkdir(exist_ok=True)
        destination.write_bytes(content)


def catalog_source(folder):
    return tuple(sorted(path.relative_to(folder).as_posix() for path in folder.glob("*/*.txt")))


def scope_key(paths):
    return ",".join(sorted({path.split("/")[0] for path in paths}))


def content_hash(folder, paths):
    return signature(tuple((path, sha256((folder / path).read_bytes()).hexdigest()) for path in paths))


def normalize(plan, scope):
    words = tuple(plan.split("|"))
    if not 2 <= len(words) <= 4 or words[0] != "scan" or words[-1] != "file":
        raise ValueError("invalid_filing_plan")
    middle = list(words[1:-1])
    if middle and middle[0].startswith("select:"):
        if middle.pop(0)[7:] not in scope.split(","):
            raise ValueError("invalid_source_group")
    if middle not in ([], ["dedupe"]):
        raise ValueError("invalid_filing_steps")
    return plan


@dataclass(frozen=True)
class FilingResult(Result):
    sources: tuple = ()


def execute(folder, paths, scope, manifest, plan):
    try:
        words = normalize(plan, scope).split("|")
    except ValueError as error:
        return FilingResult("rejected", (str(error),))
    if manifest is None:
        return FilingResult("held", ("manifest_unavailable",))
    source_group = next((word[7:] for word in words if word.startswith("select:")), None)
    copied = {}
    for relative in paths:
        if source_group and relative.split("/")[0] != source_group:
            continue
        source = folder / relative
        try:
            raw = source.read_bytes()
            parts = raw.decode("utf-8").splitlines()
        except (OSError, UnicodeError):
            return FilingResult("rejected", ("unreadable_source",))
        if len(parts) < 2 or not parts[0].startswith("Folder: ") or not parts[1].startswith("Document: "):
            return FilingResult("rejected", ("bad_metadata",))
        namespace, filename = parts[0][8:], parts[1][10:]
        if not SAFE.fullmatch(namespace) or not filename.endswith(".txt") or not SAFE.fullmatch(filename[:-4]):
            return FilingResult("rejected", ("bad_destination",))
        digest, target = sha256(raw).hexdigest(), f"{namespace}/{filename}"
        if target in copied:
            if "dedupe" not in words or copied[target][0] != digest:
                return FilingResult("rejected", ("duplicate_destination",))
        else:
            copied[target] = (digest, source)
    output = tuple(sorted((key, value[0]) for key, value in copied.items()))
    if output != manifest:
        return FilingResult("rejected", ("manifest_mismatch",))
    chosen_sources = tuple((key, value[1]) for key, value in copied.items())
    return FilingResult("accepted", rows=output, operations=tuple(words), sources=chosen_sources)


def solve(folder, paths, scope, manifest, preferred=None):
    if manifest is None:
        return Routed(FilingResult("held", ("manifest_unavailable",)), (), "manifest_unavailable")
    chosen = [f"scan|select:{group}" for group in scope.split(",")]
    candidates = (BASE, *(f"{start}|file" for start in chosen),
                  *(f"{start}|dedupe|file" for start in ("scan", *chosen)))
    return try_plans(candidates, lambda plan: execute(folder, paths, scope, manifest, plan), preferred)


def publish(output, result):
    if result.status != "accepted":
        return
    output.mkdir(parents=True, exist_ok=False)
    for relative, source in result.sources:
        target = output / relative
        target.parent.mkdir(exist_ok=True)
        copyfile(source, target)


def filing_trace(outcome):
    return [{"plan": plan, "result": result.public(), "sha": signature(result.rows) if result.rows else None}
            for plan, result in outcome.attempts]


def evidence_plan(entry):
    folder, paths, manifest, spec = entry
    scope = scope_key(paths)
    routed = solve(folder, paths, scope, manifest)
    status = routed.result.status
    return Receipt(spec.key, content_hash(folder, paths), scope,
                   routed.attempts[-1][0] if status == "accepted" else None, status == "accepted")


def write_cards(db, seed, entries, query):
    proofs = []
    questions = []
    for index in range(len(FAMILIES)):
        items = entries[index], entries[index + len(FAMILIES)]
        receipts = tuple(evidence_plan(entry) for entry in items)
        decision = propose(receipts, normalize)
        if decision.status == "review":
            questions.append(make_question(receipts, decision))
        proofs.append((items, decision))
    call, replies = None, {}
    if questions:
        call, replies = timed_query(db, seed, "hybrid_writer", "documents", "review", REVIEW,
                                    REFLECT_FIELDS, questions, query)
    with db:
        for items, decision in proofs:
            origin, proof = (entry[3].key for entry in items)
            chosen = (decision.plans[0] if decision.status == "automatic"
                      else approved_review(replies.get(origin), decision))
            outcomes = verify_plan(items, chosen, decision.scope)
            status = "active" if outcomes and all(item["status"] == "accepted" for item in outcomes) else "held"
            db.execute("INSERT INTO doc_cards VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (seed, f"doc-{origin}", decision.scope, origin, proof, decision.status, encoded(decision.plans),
                        chosen, status, call if origin in replies else None, encoded(outcomes)))


def make_question(receipts, decision):
    return {"case_id": receipts[0].case_id, "scope": decision.scope, "plans": decision.plans,
            "verified_receipts": [{"case_id": proof.case_id, "successful_plan": proof.plan} for proof in receipts]}


def verify_plan(items, chosen, scope):
    return [execute(folder, paths, scope, manifest, chosen).public() for folder, paths, manifest, _ in items] if chosen else []


def audit_cards(db, seed, entries):
    questions, items_by_key = [], {}
    for index, _ in enumerate(FAMILIES):
        items = entries[index], entries[index + len(FAMILIES)]
        receipts = tuple(evidence_plan(entry) for entry in items)
        decision = propose(receipts, normalize)
        items_by_key[receipts[0].case_id] = (receipts, items, decision)
        if decision.status == "review":
            questions.append(make_question(receipts, decision))
    rows = db.execute("SELECT * FROM calls WHERE seed=? ORDER BY id", (seed,)).fetchall()
    call, response = successful_call(rows, "documents", "review", REVIEW, questions) if questions else (None, {})
    check(bool(rows) == bool(questions), "Unexpected document review")
    verified = {}
    for row in db.execute("SELECT * FROM doc_cards WHERE seed=?", (seed,)):
        origin = row["origin"]
        receipts, items, decision = items_by_key.pop(origin)
        chosen = (decision.plans[0] if decision.status == "automatic"
                  else approved_review(response.get(origin), decision))
        outcome = verify_plan(items, chosen, decision.scope)
        status = "active" if outcome and all(item["status"] == "accepted" for item in outcome) else "held"
        check(tuple(row[key] for key in ("card_id", "scope", "independent", "route", "chosen", "status", "review_call"))
              == (f"doc-{origin}", decision.scope, receipts[1].case_id, decision.status, chosen, status,
                  call if origin in response else None) and same_json(json.loads(row["candidates"]), decision.plans)
              and same_json(json.loads(row["proofs"]), outcome), "Document proof or publishing differs")
        if status == "active":
            verified[decision.scope] = (row["card_id"], chosen)
    check(not items_by_key, "Document card coverage differs")
    return verified


def route_record(arm, spec, outcome, key, elapsed, expected):
    return {"seed": spec.seed, "case_id": spec.key, "arm": arm, "category": spec.category, "expected": expected,
            "status": outcome.result.status, "correct": outcome.result.status == expected,
            "attempts": len(outcome.attempts), "reuse": bool(key and outcome.reason == "preferred"
                                                         and outcome.result.status == "accepted"),
            "card_id": key, "reason": outcome.reason, "elapsed_ns": elapsed, "trace": filing_trace(outcome)}


def inputs(directory, spec, *, create):
    folder = directory / "inputs" / str(spec.seed) / spec.key
    files, truth, expected = prepare(spec)
    if create:
        make_source(folder, files)
    paths = catalog_source(folder)
    if not create:
        check(set(paths) == set(files) and all((folder / key).read_bytes() == value for key, value in files.items()),
              "Document fixture changed")
    return (folder, paths, None if expected == "held" else truth, spec), truth, expected


def run(directory, csv_results, query=ask):
    source_report = (csv_results / "analysis.json").read_bytes()
    check(json.loads(source_report)["advance_to_documents"], "CSV gate must pass first")
    directory.mkdir(parents=True, exist_ok=False)
    db_path = directory / "experiment.sqlite3"
    records, costs = [], {}
    with closing(sqlite3.connect(db_path)) as db:
        db.row_factory = sqlite3.Row
        db.executescript(DDL + DOC_DDL)
        for seed in SEEDS:
            specs = schedule(seed)
            evidence = [inputs(directory, spec, create=True)[0] for spec in specs if spec.phase != "holdout"]
            started = perf_counter_ns()
            write_cards(db, seed, evidence, query)
            costs[str(seed)] = perf_counter_ns() - started
            active = audit_cards(db, seed, evidence)
            for index, spec in enumerate(row for row in specs if row.phase == "holdout"):
                entry, _, expected = inputs(directory, spec, create=True)
                folder, paths, manifest, _ = entry
                scope = scope_key(paths)
                for arm in ARMS[index % 2:] + ARMS[:index % 2]:
                    started = perf_counter_ns()
                    key, pref = active.get(scope, (None, None)) if arm == "hybrid_writer" else (None, None)
                    outcome = solve(folder, paths, scope, manifest, pref)
                    publish(directory / "archives" / str(seed) / arm / spec.key, outcome.result)
                    records.append(route_record(arm, spec, outcome, key, perf_counter_ns()-started, expected))
            print(f"Filed document cohort {seed}", flush=True)
    report = {"csv_gate_sha256": sha256(source_report).hexdigest(), "write_ns": costs, "records": records}
    (directory / "recorded.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return audit(directory)


def audit(directory):
    saved = json.loads((directory / "recorded.json").read_text(encoding="utf-8"))
    reported = {(row["seed"], row["case_id"], row["arm"]): row for row in saved["records"]}
    uri = (directory / "experiment.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        check(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "Document database integrity")
        for seed in SEEDS:
            specs = schedule(seed)
            evidence = [inputs(directory, spec, create=False)[0] for spec in specs if spec.phase != "holdout"]
            active = audit_cards(db, seed, evidence)
            for spec in (row for row in specs if row.phase == "holdout"):
                entry, truth, expected = inputs(directory, spec, create=False)
                folder, paths, manifest, _ = entry
                scope = scope_key(paths)
                for arm in ARMS:
                    key, pref = active.get(scope, (None, None)) if arm == "hybrid_writer" else (None, None)
                    outcome = solve(folder, paths, scope, manifest, pref)
                    row = reported.pop((seed, spec.key, arm))
                    check(row["elapsed_ns"] > 0 and same_json(route_record(arm, spec, outcome, key, row["elapsed_ns"],
                                                                        expected), row), "Filing replay differs")
                    target = directory / "archives" / str(seed) / arm / spec.key
                    actual = tuple(sorted((file.relative_to(target).as_posix(), sha256(file.read_bytes()).hexdigest())
                                          for file in target.rglob("*") if file.is_file()))
                    check(actual == (truth if expected == "accepted" else ()) and row["correct"]
                          and (expected == "accepted" or not target.exists()),
                          "Archive lost a file, changed it, or used a wrong destination")
        calls = db.execute("SELECT count(*) FROM calls").fetchone()[0]
        states = dict(db.execute("SELECT route,count(*) FROM doc_cards GROUP BY route"))
        active_count = db.execute("SELECT count(*) FROM doc_cards WHERE status='active'").fetchone()[0]
    check(not reported, "Extra document decisions")
    results = {}
    for arm in ARMS:
        rows = [row for row in saved["records"] if row["arm"] == arm]
        processing = sum(row["elapsed_ns"] for row in rows) / 1e9
        writing = sum(saved["write_ns"].values()) / 1e9 if arm == "hybrid_writer" else 0
        results[arm] = {"files": len(rows), "outcomes": dict(Counter(row["status"] for row in rows)),
                        "attempts": sum(row["attempts"] for row in rows), "reuse": sum(row["reuse"] for row in rows),
                        "processing_s": processing, "write_s": writing, "total_s": processing+writing}
    summary = {"arms": results, "card_routes": states, "active_cards": active_count, "model_calls": calls,
               "replay": len(saved["records"]), "csv_gate_sha256": saved["csv_gate_sha256"]}
    fields = [key for key in saved["records"][0] if key != "trace"]
    with (directory / "decisions.csv").open("w", newline="", encoding="utf-8-sig") as target:
        writer = csv.DictWriter(target, fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(saved["records"])
    (directory / "analysis.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    modes = cli.add_mutually_exclusive_group(required=True)
    modes.add_argument("--run-dir", type=Path)
    modes.add_argument("--replay", type=Path)
    cli.add_argument("--csv-run", type=Path)
    args = cli.parse_args()
    if args.replay:
        audit(args.replay)
    else:
        if args.csv_run is None:
            cli.error("--csv-run is required")
        run(args.run_dir, args.csv_run)
