"""Conditional transfer to a filesystem inbox with an independent destination/hash manifest."""

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from random import Random
import sqlite3
from tempfile import TemporaryDirectory
from time import perf_counter

from experience_core import CardStore, ExperienceMemory, Observation
from hybrid_study.documents import BASE, FilingResult, catalog_source, execute, make_source, publish, scope_key
from online_study.run import packed, require
from search_study.policy import StudyTutor
from workflow_study.routing import try_plans


PANELS = (7219, 7297)
MENUS = (2, 4, 8)
GROUPS = ("signed", "office", "pending", "board", "review", "cleared", "copy", "working")
CUES = ("royalty", "census", "patent", "pension", "rental", "customs", "payroll", "tuition")


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def file_hash(data):
    return sha256(data).hexdigest()


def archive_manifest(folder):
    return tuple(sorted((path.relative_to(folder).as_posix(), file_hash(path.read_bytes()))
                        for path in folder.rglob("*") if path.is_file()))


def panel(seed, n):
    """Three new practice shipments per meaning, followed by untouched chronological episodes."""
    rng = Random(f"document-filing-v1/{seed}/{n}")
    mapping = list(GROUPS[:n])
    rng.shuffle(mapping)
    cases = []
    for batch in range(3):
        meanings = list(range(n))
        rng.shuffle(meanings)
        for meaning in meanings:
            note = ("Clerk requested {} clearance.", "Records contain {} amendments.",
                    "Sign-off addresses {} terms.")[batch].format(CUES[meaning])
            cases.append(("practice", meaning, note, batch % 3 == meaning % 3, None, 4))
    meanings = list(range(n)) * (8 // n)
    rng.shuffle(meanings)
    for turn, stage in enumerate(("stable", "stable", "stable", "flipped", "returned")):
        episodes = list(range(8))
        rng.shuffle(episodes)
        for episode in episodes:
            meaning = meanings[episode]
            note = (f"Filing concerns {CUES[meaning]} records." if episode < 6 else "Filing requested by the office.")
            cases.append((stage, meaning, note, episode in (1, 4, 7), None, (4, 10)[(episode + turn) % 2]))
    for control in ("missing", "corrupt"):
        cases.append(("control", 0, "Dispatch requires a review.", False, control, 4))
    for index, (stage, meaning, note, marked, control, count) in enumerate(cases):
        groups = list(GROUPS[:n])
        rng.shuffle(groups)
        original = mapping[meaning]
        gold = mapping[(meaning + int(stage == "flipped")) % n]
        identity = f"D{seed}-{n}-{index:03}"
        public = {"note": note, "order": groups, "preferred": original if marked else None}
        contents, truth = {}, {}
        for doc in range(count):
            namespace = ("records", "legal", "accounts")[doc % 3]
            target = f"case-{identity.lower()}-{doc:02}.txt"
            content = f"Folder: {namespace}\nDocument: {target}\nIndependent filing text {identity} {doc}\n".encode()
            truth[f"{namespace}/{target}"] = file_hash(content)
            for g in groups:
                # Every source looks plausible. Sparse changes can escape the three-document probe.
                changed = (g != gold and (index % 4 != 0 or doc == (index + 1) % count)
                           or control == "corrupt" and g == gold and doc == count - 1)
                data = content + (f"Amended working version from {g}\n".encode() if changed else b"")
                contents[f"{g}/leaf-{doc:02}.txt"] = data
        yield identity, stage, control, gold, public, contents, truth


def plan(group):
    return f"scan|select:{group}|file"


def observation(folder):
    paths = catalog_source(folder)
    scope = scope_key(paths)
    public = load(folder / "intake.json")
    require(set(public["order"]) == set(scope.split(",")), "Document intake and actual folders differ")
    marked = frozenset({plan(public["preferred"])}) if public["preferred"] else frozenset()
    base = tuple(sorted((plan(g) for g in public["order"]),
                        key=lambda p: (p not in marked, p != plan("signed"))))
    return paths, Observation(scope, public["note"], base, marked)


def probe(folder, paths, prior, manifest):
    lookups, verdicts = [], []
    if manifest is not None:
        for candidate in prior[:2]:
            group = candidate.split("|")[1][7:]
            subset = [rel for rel in paths if rel.split("/")[0] == group]
            picks = sorted({0, len(subset)//2, len(subset)-1}) if subset else []
            matches = []
            for i in picks:
                rel = subset[i]
                destination, match = None, None
                try:
                    data = (folder / rel).read_bytes()
                    lines = data.decode("utf-8").splitlines()
                    if len(lines) >= 2 and lines[0].startswith("Folder: ") and lines[1].startswith("Document: "):
                        destination = lines[0][8:] + "/" + lines[1][10:]
                        match = manifest.get(destination) == file_hash(data)
                except (OSError, UnicodeError):
                    pass
                matches.append(match)
                lookups.append((rel, destination, match))
            verdicts.append("pass" if len(matches) == 3 and all(matches) else
                            "mismatch" if False in matches else "unknown")
    require(len(lookups) <= 6, "Exceeded document probe budget")
    chosen = [prior[1], prior[0], *prior[2:]] if verdicts == ["mismatch", "pass"] else list(prior)
    return chosen, lookups


def commit(folder, result, expected):
    if result.status != "accepted":
        return
    folder.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=folder.parent) as scratch:
        stage = Path(scratch, "stage")
        publish(stage, result)
        require(archive_manifest(stage) == expected, "Staged archive failed its path/content manifest")
        stage.rename(folder)


def process(source, destination, arm, memory, training, *, replay=False):
    start = perf_counter()
    paths, obs = observation(source)
    manifest = load(source / "manifest.json")
    expected = tuple(sorted(manifest.items())) if manifest is not None else None
    prior, support = (obs.ordered_actions, None) if arm == "fixed" else memory.choose(obs)
    ranked, lookups = (list(prior), []) if training else probe(source, paths, prior, manifest)
    attempts = []
    result = FilingResult("held", ("manifest_unavailable",))
    if manifest is not None:
        routed = try_plans((*ranked, BASE), lambda p: execute(source, paths, obs.scope, expected, p))
        result = routed.result
        attempts = [[p, trial.status] for p, trial in routed.attempts]
    if not replay:
        commit(destination, result, expected)
    decision_time = perf_counter() - start
    learning_start = perf_counter()
    extras = []
    if training and arm != "fixed" and result.status == "accepted":
        checked = dict(attempts)
        for p in obs.ordered_actions:
            if p not in checked:
                checked[p] = execute(source, paths, obs.scope, expected, p).status
                extras.append(p)
        digest = file_hash(packed(archive_manifest(source)).encode())
        receipt = memory.record(obs, {p: checked[p] for p in obs.ordered_actions}, source.name, digest)
        require(receipt == "receipt", "Document practice did not produce a verified unique receipt")
    facts = {"prior": list(prior), "support": support, "probe": lookups, "attempts": attempts,
             "extras": extras, "status": result.status, "manifest": result.rows}
    return facts, decision_time, perf_counter() - learning_start


def eligibility(csv_summary):
    summary = load(csv_summary)
    gate = summary["gate"]
    if (summary.get("metadata", {}).get("dataset") != "fresh" or gate.get("passed") is not True
            or gate.get("authorizes_document_test") is not True):
        raise ValueError("The preregistered independent CSV gate has not authorized document filing")
    for arm in ("program", "luna"):
        if arm in gate["passing_arms"]:
            return arm
    raise ValueError("No eligible learning policy in the CSV gate")


def run(folder, csv_summary, replay=False):
    if csv_summary is None:
        if not replay:
            raise ValueError("Choose a completed fresh CSV summary for the document study")
        csv_summary = folder / "csv-admission.json"
    chosen = eligibility(csv_summary)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
        (folder / "csv-admission.json").write_bytes(csv_summary.read_bytes())
    old = load(folder / "journal.json") if replay else {}
    journal, counts, timings, breakdown = {}, {}, {}, {}
    gate_hash = file_hash(csv_summary.read_bytes())
    if replay:
        require(old["csv_gate_sha256"] == gate_hash, "Changed CSV gate")
    with closing(sqlite3.connect(":memory:" if replay else folder / "cards.sqlite3")) as db:
        for seed in PANELS:
            for n in MENUS:
                memory = ExperienceMemory()
                store = CardStore(db, f"documents/{seed}/{n}")
                admitted = False
                for num, (key, stage, control, gold, public, files, truth) in enumerate(panel(seed, n)):
                    practice = stage == "practice"
                    if not practice and not admitted:
                        t0 = perf_counter()
                        if chosen == "luna":
                            info = StudyTutor(seed, n, folder, replay=replay).finish(memory)
                            require(info["calls"] == info["successful_calls"], "Document tutor failed")
                            journal[f"tutor/{seed}/{n}"] = info
                        store.write(memory)
                        memory = store.load()
                        frozen = packed(memory.to_dict())
                        if replay:
                            uri = (folder / "cards.sqlite3").resolve().as_uri() + "?mode=ro"
                            with closing(sqlite3.connect(uri, uri=True)) as archived:
                                saved_card = archived.execute("SELECT snapshot FROM experience_cards WHERE namespace=?",
                                                              (f"documents/{seed}/{n}",)).fetchone()
                                require(saved_card and packed(json.loads(saved_card[0])) == frozen,
                                        "Stored document receipts differ from independent replay")
                        timings[f"freeze/{seed}/{n}"] = perf_counter() - t0
                        admitted = True
                    source = folder / "inputs" / key
                    manifest = None if control == "missing" else truth
                    if not replay:
                        make_source(source, files)
                        dump(source / "intake.json", public)
                        dump(source / "manifest.json", manifest)
                    else:
                        require(load(source / "intake.json") == public and load(source / "manifest.json") == manifest
                                and {p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()}
                                == set(files) | {"intake.json", "manifest.json"}
                                and all((source / k).read_bytes() == v for k, v in files.items()),
                                f"Source or independent manifest changed in {key}")
                    arms = ("fixed", chosen) if (num + seed + n) % 2 else (chosen, "fixed")
                    for arm in arms:
                        destination = folder / "archives" / arm / key
                        facts, elapsed, learn = process(source, destination, arm, memory, practice, replay=replay)
                        if practice and arm != "fixed":
                            t0 = perf_counter()
                            store.write(memory)
                            learn += perf_counter() - t0
                        # Scorer independently inspects every final destination and byte hash.
                        actual = dict(archive_manifest(destination))
                        good = control is None
                        correct = ((actual == truth and facts["status"] == "accepted") if good else
                                   (not destination.exists() and
                                    facts["status"] == ("held" if control == "missing" else "rejected")))
                        facts.update(stage=stage, n=n, seed=seed, control=control, good=good, correct=correct)
                        lookup = f"{key}/{arm}"
                        journal[lookup] = facts
                        if replay:
                            require(packed(facts) == packed(old["decisions"][lookup]), f"Decision mismatch {lookup}")
                        totals = counts.setdefault(arm, Counter())
                        if practice:
                            totals["practice"] += 1
                        else:
                            first = facts["attempts"][0] if facts["attempts"] else (None, None)
                            scores = dict(files=1, good=good, top2=good and plan(gold) in facts["prior"][:2],
                                          first=good and first[1] == "accepted" and correct,
                                          attempts=len(facts["attempts"]), probe_checks=len(facts["probe"]),
                                          wrong_old=good and bool(facts["support"]) and first[0]==facts["support"]
                                          and first[1]!="accepted",
                                          false_accept=not correct and facts["status"] == "accepted",
                                          false_block=good and facts["status"] != "accepted",
                                          wrong_disposition=not good and not correct, filed_documents=len(actual),
                                          accepted=facts["status"]=="accepted", rejected=facts["status"]=="rejected",
                                          held=facts["status"]=="held")
                            totals.update(scores)
                            for axis, value in (("stage", stage), ("seed", seed), ("n", n),
                                                ("seed_n_stage", f"{seed}/{n}/{stage}"), ("control", control)):
                                if value is not None:
                                    breakdown.setdefault(axis, {}).setdefault(str(value), {}).setdefault(
                                        arm, Counter()).update(scores)
                        timings[lookup] = {"arm": arm, "stage": stage, "seconds": elapsed,
                                           "learning_seconds": learn if practice and arm != "fixed" else 0.}
                require(frozen == packed(memory.to_dict()), "Document exam changed frozen memory")
                print(f"{'Replayed' if replay else 'Filed'} document panel {seed}/{n}", flush=True)
    if replay:
        require(packed(journal) == packed(old["decisions"]), "Unexpected historical document decisions")
        timings = old["timings"]
    else:
        dump(folder / "journal.json", {"csv_gate_sha256": gate_hash, "decisions": journal, "timings": timings})
    for arm, totals in counts.items():
        rows = [v for v in timings.values() if isinstance(v, dict) and v["arm"] == arm]
        totals["practice_seconds"] = sum(v["seconds"]+v["learning_seconds"] for v in rows if v["stage"]=="practice")
        if arm == chosen:
            totals["practice_seconds"] += sum(v for k,v in timings.items() if k.startswith("freeze/"))
        totals["exam_seconds"] = sum(v["seconds"] for v in rows if v["stage"]!="practice")
        totals["total_seconds"] = totals["practice_seconds"] + totals["exam_seconds"]
    result = {"eligible": chosen, "arms": counts, "breakdown": breakdown, "csv_gate_sha256": gate_hash}
    if replay:
        require(packed(load(folder / "summary.json")) == packed(result), "Published document totals changed")
    else:
        dump(folder / "summary.json", result)
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--csv-summary", type=Path, help="Fresh CSV report. Replay defaults to the saved admission report.")
    cli.add_argument("--replay", action="store_true")
    args = cli.parse_args()
    print(json.dumps(run(args.directory, args.csv_summary, args.replay), ensure_ascii=False))
