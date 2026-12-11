"""Read-only primitives shared by all four CSV workflow policies."""

import csv
from collections import Counter
from dataclasses import dataclass, replace
from io import StringIO
import re

from field_checks.checker import HEADERS, ID
from guarded.checker import Probe, parse, signature
from longitudinal.cases import DELIMITERS, SETTINGS
from mixed_formats.buyer import SITE_DIRECTORY, inspect_rows
from workflow_study.fixtures import FORMATS


ROLE = re.compile(r"[a-z][a-z0-9_-]{0,23}", re.ASCII)
MARKER = "@section:"
PLAIN = "read:$format|submit"


@dataclass(frozen=True)
class Section:
    role: str
    rows: tuple
    label: str | None = None


@dataclass(frozen=True)
class Result:
    status: str
    issues: tuple = ()
    rows: tuple | None = None
    setting: str | None = None
    operations: tuple = ()

    def public(self):
        return {"status": self.status, "issues": self.issues, "setting": self.setting, "operations": self.operations,
                "accepted_rows": len(self.rows or ())}


def read_records(task, setting):
    encoding, sep, skip = setting.split("+")
    decoded = task.payload.decode(encoding)
    with StringIO(decoded, newline="") as stream:
        for _ in range(int(skip)):
            next(stream, None)
        return tuple(tuple(row) for row in csv.reader(stream, delimiter=DELIMITERS[sep], strict=True))


def iter_sections(records):
    rows, role, label = None, "unlabeled", None
    found = False
    for row in records:
        if 1 <= len(row) <= 2 and row[0].startswith(MARKER) and ROLE.fullmatch(row[0][len(MARKER):]):
            if rows is not None:
                yield Section(role, tuple(rows), label)
                found = True
            role, rows = row[0][len(MARKER):], None
            label = row[1] if len(row) == 2 else None
        elif row == HEADERS:
            if rows is not None:
                yield Section(role, tuple(rows), label)
                found = True
                role, label = "unlabeled", None
            rows = []
        elif rows is not None:
            rows.append(row)
        elif row:
            raise ValueError("records_before_header")
    if rows is not None:
        yield Section(role, tuple(rows), label)
        found = True
    if not found:
        raise ValueError("missing_header")


def partition(records):
    return tuple(iter_sections(records))


def profile(sections):
    counts = Counter(section.role for section in sections)
    return ",".join(f"{role}={counts[role]}" for role in sorted(counts))


def observe(case):
    candidates = []
    for setting in FORMATS:
        try:
            sections = partition(read_records(case.task, setting))
        except (ValueError, csv.Error):
            continue
        matches = sum(len(row) == len(HEADERS) and row[1] in SITE_DIRECTORY
                      and row[2] in SITE_DIRECTORY[row[1]][1]
                      for section in sections for row in section.rows[:3])
        candidates.append((matches, setting, sections))
    ranked = sorted(candidates, key=lambda entry: (-entry[0], entry[1]))
    if not ranked:
        return {"format_hint": FORMATS[0], "section_signature": "", "sections": [],
                "buyer_available": case.buyer is not None}
    _, setting, sections = ranked[0]
    return {"format_hint": setting, "section_signature": profile(sections),
            "sections": [{"role": section.role, "records": len(section.rows),
                          **({"label": section.label} if section.label is not None else {})} for section in sections],
            "buyer_available": case.buyer is not None}


def tokens(plan):
    words = tuple(part.strip().lower() for part in plan.split("|"))
    if not 2 <= len(words) <= 5 or not words[0].startswith("read:") or words[-1] != "submit":
        raise ValueError("invalid_plan_envelope")
    operations = words[1:-1]
    if not operations:
        return words
    if (operations[0] != "split" or operations[-1] != "merge" or len(operations) not in (2, 3)
            or (len(operations) == 3 and
                (not operations[1].startswith("select:") or not ROLE.fullmatch(operations[1][7:])))):
        raise ValueError("invalid_operation_sequence")
    return words


def canonical(plan):
    words = tokens(plan)
    return "|".join(("read:$format", *words[1:]))


def checked(rows, buyer, *, order_id_pattern=ID):
    status = "ok" if all(len(row) == len(HEADERS) for row in rows) else "row_width_mismatch"
    return inspect_rows(Probe(status, rows), buyer, order_id_pattern=order_id_pattern)


def ambiguity(sections, buyer, *, order_id_pattern=ID):
    # The buyer projection excludes notes. Conflicting individually supported sections
    # are held even if a procedure tries to prefer a label or merge the sections.
    groups = {}
    for section in sections:
        groups.setdefault(section.role, []).extend(section.rows)
    views = {section.rows for section in sections} | {tuple(rows) for rows in groups.values()}
    return len({signature(rows) for rows in views if checked(rows, buyer, order_id_pattern=order_id_pattern).ok}) > 1


def execute(case, observation, plan, *, order_id_pattern=ID):
    try:
        words = tokens(plan)
        setting = words[0][5:]
        setting = observation["format_hint"] if setting == "$format" else setting
        if setting not in SETTINGS:
            raise ValueError("invalid_setting")
    except ValueError as error:
        return Result("rejected", (str(error),))
    operations = tuple(word.split(":")[0] for word in words)
    if case.buyer is None:
        return Result("held", ("buyer_unavailable",), setting=setting, operations=operations)
    try:
        if len(words) == 2:
            result = parse(case.task, setting)
            rows = result.rows
            if result.status != "ok":
                return Result("rejected", (result.status,), setting=setting, operations=operations)
        else:
            sections = partition(read_records(case.task, setting))
            if ambiguity(sections, case.buyer, order_id_pattern=order_id_pattern):
                return Result("held", ("conflicting_supported_sections",), setting=setting, operations=operations)
            selected = sections
            if len(words) == 5:
                role = words[2][7:]
                selected = tuple(section for section in sections if section.role == role)
            rows = tuple(row for section in selected for row in section.rows)
    except (UnicodeError, csv.Error, ValueError) as error:
        return Result("rejected", (type(error).__name__,), setting=setting, operations=operations)
    verified = checked(rows, case.buyer, order_id_pattern=order_id_pattern)
    if not verified.ok:
        return Result("rejected", verified.issues, setting=setting, operations=operations)
    if verified.registered != len(rows):
        return Result("held", ("incomplete_site_evidence",), setting=setting, operations=operations)
    return Result("accepted", rows=rows, setting=setting, operations=operations)


def grade(case, result):
    if result.status == "accepted":
        if case.expected != "accepted":
            return "bad_passed"
        return "correct_import" if result.rows == case.truth else "wrong_import"
    if case.expected == "accepted":
        return "good_held"
    return "correct_hold" if result.status == case.expected else "wrong_disposition"
