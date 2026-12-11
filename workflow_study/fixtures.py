"""Independent evidence files, unseen exports, and deliberately misleading controls."""

import csv
from dataclasses import dataclass
from io import StringIO
import random

from field_checks.checker import HEADERS
from guarded.checker import Input
from learning_study.fixtures import fake_quantity
from longitudinal.cases import DELIMITERS
from mixed_formats.buyer import order_projection


SEEDS = (2811, 2812)
FAMILIES = ("repeated", "official", "details")
CONTROLS = ("old", "quoted_marker", "ambiguous", "tail", "changed_buyer", "changed_no_buyer")
FORMATS = ("utf-8+comma+0", "big5+pipe+0", "gb18030+tab+0")


@dataclass(frozen=True)
class Case:
    task: Input
    phase: str
    family: str
    stage: int
    cross_supplier: bool
    truth: tuple
    buyer: tuple | None
    expected: str


def records(case_id, seed, count, setting):
    name = "宜蘭站" if setting.startswith("big5") else "宜兰站"
    return tuple((f"{case_id}-{index:02d}", "M17", name, "TW", "BX12",
                  str(qty), "4.50", f"{qty * 4.5:.2f}", "TWD", f"Load {index}")
                 for index in range(1, count + 1) for qty in ((seed + index) % 6 + 2,))


def layout(family, rows):
    split_at = len(rows) // 2
    if family == "repeated":
        return ((None, rows[:split_at]), (None, rows[split_at:]))
    if family == "official":
        return (("preview", fake_quantity(rows)), ("final", rows))
    if family == "details":
        return (("detail", rows[:split_at]), ("summary", fake_quantity(rows)), ("detail", rows[split_at:]))
    if family == "ambiguous":
        alternate = ((*(rows[0][:-1]), "Different note"), *rows[1:])
        return (("final", rows), ("final", alternate))
    return ((None, rows),)


def serialize(sections, setting):
    encoding, delimiter, _ = setting.split("+")
    stream = StringIO(newline="")
    writer = csv.writer(stream, delimiter=DELIMITERS[delimiter], lineterminator="\r\n")
    for label, rows in sections:
        if label:
            writer.writerow((f"@section:{label}",))
        writer.writerow(HEADERS)
        writer.writerows(rows)
    return stream.getvalue().encode(encoding)


def build(seed, index, phase, family, stage, cross_supplier, fmt_index):
    case_id = f"W{index:02d}-A"
    setting = FORMATS[(fmt_index + seed - SEEDS[0]) % len(FORMATS)]
    supplier = ("alder", "cedar", "elm", "hazel", "maple", "spruce")[fmt_index + 3 * cross_supplier]
    size_rng = random.Random(f"{seed}/{index}")
    truth = records(case_id, seed, size_rng.randint(8, 19), setting)
    if family == "quoted_marker":
        truth = ((*truth[0][:-1], "First line\n@section:preview\nFinal line"), *truth[1:])
    covered = family != "changed_no_buyer"
    buyer = order_projection(truth) if covered else None
    raw_rows = truth
    expected = "accepted"
    if family == "tail":
        raw_rows = (*truth[:-1], (*truth[-1][:2], "Unknown depot", *truth[-1][3:]))
        expected = "rejected"
    elif family.startswith("changed_"):
        raw_rows = fake_quantity(truth, len(truth) - 1)
        expected = "rejected" if covered else "held"
    elif family == "ambiguous":
        expected = "held"
    view_family = {"tail": "repeated", "changed_buyer": "official",
                   "changed_no_buyer": "details"}.get(family, family)
    raw = serialize(layout(view_family, raw_rows), setting)
    return Case(Input(case_id, supplier, "orders", "W1", HEADERS, raw, None),
                phase, family, stage, cross_supplier, truth, buyer, expected)


def schedule(seed):
    cases = []
    for stage in (1, 2):
        for offset, family in enumerate(FAMILIES):
            cases.append(build(seed, len(cases)+1, "evidence", family, stage, False, offset))
    for crossed in (False, True):
        for offset, family in enumerate(FAMILIES):
            cases.append(build(seed, len(cases)+1, "holdout", family, 0, crossed, offset))
    for family, offset in zip(CONTROLS, (0, 1, 1, 0, 1, 2), strict=True):
        cases.append(build(seed, len(cases)+1, "holdout", family, 0, False, offset))
    return tuple(cases)
