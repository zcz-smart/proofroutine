"""Frozen schedule and deterministic, independently checkable files."""

from dataclasses import asdict, dataclass
import hashlib
import json
import random
import re
import string

from field_checks.checker import HEADERS
from guarded.checker import Input
from learning_study.fixtures import CSV_ALT, CSV_NEW, CSV_OLD, JSON_NEW, JSON_OLD, dump_csv, dump_json, fake_quantity
from mixed_formats.buyer import order_projection


KINDS = ("csv", "json")
SEEDS = (2711, 2712, 2713)
SIZES = (36, 1_000, 10_000)
ROUNDS = tuple(range(1, 13))
CADENCES = ("rare", "frequent")
ORDER_ID = re.compile(r"[A-Z][0-9]{2}-[A-Z]-[0-9]{2,5}", re.ASCII)
CLASS_CONTROLS = {
    2: (1_000, "ambiguous", True),
    6: (36, "unlisted_site", True),
    7: (1_000, "coherent", True),
    9: (10_000, "late_error", True),
    10: (1_000, "coherent", False),
}


@dataclass(frozen=True)
class Spec:
    kind: str
    seed: int
    round: int
    case: str
    size: int
    cadence: str
    phase: str
    choice: str
    buyer: bool

    @property
    def scope(self):
        return f"daily-{self.size}-{self.cadence}"


def schedule(kind, seed):
    old, alt, new = (CSV_OLD, CSV_ALT, CSV_NEW) if kind == "csv" else (JSON_OLD, JSON_OLD, JSON_NEW)
    events = {number: [] for number in ROUNDS}
    for index, size in enumerate(SIZES):
        shifted = index + 2
        for cadence in CADENCES:
            def add(number, phase, setting, buyer=True):
                events[number].append((size, cadence, phase, setting, buyer))
            add(1, "old", old)
            add(shifted, "evidence", new)
            add(shifted + 1, "evidence", new)
            add(8, "old_return", alt)
            if cadence == "rare":
                add(10, "reuse", new)
            else:
                for number in range(shifted + 2, 13):
                    if number != 8:
                        add(number, "reuse", new)
                        add(number, "reuse", new)
                add(11, "mixed_old", old)
    for number, (size, phase, buyer) in CLASS_CONTROLS.items():
        events[number].append((size, "control", phase, old, buyer))
    grouped = {}
    for number, group in events.items():
        specs = [Spec(kind, seed, number, f"{'C' if kind == 'csv' else 'J'}{number:02d}-{code}", *event)
                 for code, event in zip(string.ascii_uppercase, group)]
        if len(specs) != len(group):
            raise ValueError("Case namespace exhausted")
        random.Random(seed + number * 97).shuffle(specs)
        grouped[number] = specs
    return grouped


def payload(spec):
    # Buyer records are generated apart from the potentially damaged supplier export.
    traditional = spec.choice.startswith("big5")
    site = "宜蘭站" if traditional else "宜兰站"
    expected = []
    for index in range(1, spec.size + 1):
        qty = (index + spec.seed + spec.round) % 5 + 2
        loc, name, country, currency = ("M17", site, "TW", "TWD")
        note = f"s{spec.seed%100}-{index%163} pack"
        if spec.phase == "unlisted_site":
            name = "宜蘭新站" if traditional else "宜兰新站"
        if spec.phase == "ambiguous":
            loc, name, country, currency = ("TEMP", "Side depot", "US", "USD")
            if index == 16:
                note += " 中文"
        cents = qty * 450
        expected.append((f"{spec.case}-{index:02d}", loc, name, country, "BX12",
                         str(qty), "4.50", f"{cents // 100}.{cents % 100:02d}", currency, note))
    truth = tuple(expected)
    buyer = order_projection(truth) if spec.buyer else None
    rows = truth
    if spec.phase == "coherent":
        rows = fake_quantity(rows, len(rows) - 1)
    elif spec.phase == "late_error":
        last = rows[-1]
        rows = (*rows[:-1], (*last[:2], "Wrong depot", *last[3:]))
    if spec.kind == "csv":
        raw = dump_csv(rows, spec.choice)
    else:
        raw = dump_json(rows, spec.choice, spec.phase)
    task = Input(spec.case, "meridian", spec.scope, "M1" if spec.kind == "csv" else "J1", HEADERS, raw, None)
    return task, truth, spec.phase not in ("coherent", "late_error"), buyer


def fingerprint(spec, raw):
    return {**asdict(spec), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def row_digest(rows):
    if rows is None:
        return None
    data = json.dumps(rows, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()
