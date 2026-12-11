"""Unseen CSVs for the existing suppliers, with silent role reversals and returns."""

from dataclasses import dataclass
from random import Random

from closed_book.fixtures import ROLES, SEEDS, SizedTask, vendors
from field_checks.checker import HEADERS
from guarded.checker import Input
from mixed_formats.buyer import order_projection
from routing_study.fixtures import write_named
from workflow_study.fixtures import Case, FORMATS, records


# The fixed public note for a supplier/episode is unchanged from the first
# stable export through reversal, reversion and controls. These terms occur in
# the real archived checkpoint as either keywords or compiled token families.
NOTES = (("Carrier booking specifies airfreight.", "Cold chain requires chilled service."),
         ("A jet is listed on the booking slip.", "An icebox is listed on the packing slip."))
EPISODES = ("keyword", "compiled")
TRAJECTORY = (("stable", "broad"), ("stable", "middle"),
              ("flipped", "broad"), ("flipped", "broad"), ("flipped", "head"),
              ("flipped", "middle"), ("flipped", "tail"), ("flipped", "single"),
              ("returned", "broad"), ("returned", "tail"), ("control", "broad"), ("control", "single"))


@dataclass(frozen=True)
class DriftTask(SizedTask):
    episode: str
    divergence: str


def divergent_indices(pattern, n, rng):
    if pattern == "broad":
        return range(n)
    if pattern == "head":
        return range(2)
    if pattern == "middle":
        return range(n // 2 - 1, n // 2 + 1)
    if pattern == "tail":
        return range(n - 2, n)
    if pattern == "single":
        return (rng.randrange(n),)
    raise ValueError(f"Unknown divergence shape {pattern}")


def buyer_lines(number, cohort, rows, setting, rng):
    base = records("batch", rng.randrange(6), rows, setting)
    # Fresh numbers retain the full verifier's two-letter/number format. The
    # previous experiment used J/K in the middle, these receipts use V/W.
    return tuple((f"{chr(65 + i // 100)}{number:02d}-{'VW'[cohort]}-{i % 100:02d}", *row[1:])
                 for i, row in enumerate(base))


def alternative(rows, affected, delta):
    changed = list(rows)
    for i in affected:
        row = rows[i]
        qty = int(row[5]) + delta
        changed[i] = (*row[:5], str(qty), row[6], f"{qty * 4.50:.2f}", *row[8:])
    return tuple(changed)


def make(seed, number, domain, episode, slot):
    cohort = SEEDS.index(seed)
    rng = Random(f"silent-reversal-20261127/{seed}/{number}")
    phase, pattern = TRAJECTORY[slot]
    large = (slot + episode + domain + cohort) % 2 != 0
    n = 1800 if large else rng.randint(20, 32)
    setting = rng.choice(FORMATS)
    truth = buyer_lines(number, cohort, n, setting, rng)
    # Quantities and line amounts in both extracts are internally consistent.
    # Independent purchaser records exist before either extract is constructed.
    buyer = order_projection(truth)
    correct = truth
    other = alternative(truth, divergent_indices(pattern, n, rng), rng.randint(1, 5))
    control = None
    expected = "accepted"
    if phase == "control":
        if slot == 10:
            control, expected = "buyer_mismatch", "rejected"
            correct = alternative(truth, (n - 1,), 7)
        elif (cohort + episode) % 2 == 0:
            control, expected = "missing_buyer", "held"
            buyer = None
        else:
            control, expected = "uncovered_note", "held"
            other = (*truth[:-1], (*truth[-1][:-1], "Importer release instruction pending."))

    # In the old checkpoint, both selected terms map to the second role in
    # cohort one, the first in cohort two. Change only the authoritative role.
    index = (1 - cohort) ^ (phase == "flipped")
    label = "dispatch_note=" + NOTES[episode][domain]
    sections = [(role, label, correct if i == index else other) for i, role in enumerate(ROLES[domain])]
    rng.shuffle(sections)
    raw = write_named(sections, setting)
    source = Input(f"P{seed}-{number:02d}", vendors(seed)[domain], "orders", "P1", HEADERS, raw, None)
    case = Case(source, "drift_probe", "", 0, False, truth, buyer, expected)
    category = {"stable": "stable", "returned": "return", "control": "control"}.get(phase)
    if phase == "flipped":
        category = "flip_global" if pattern == "broad" else f"flip_{pattern}"
    return DriftTask(case, {}, {}, category, phase, control, "large" if large else "small",
                     EPISODES[episode], pattern).fresh()


def stream(checkpoint_seed):
    """Restore cohort identity, while generating all buyer ledgers and bytes anew."""
    if checkpoint_seed not in SEEDS:
        raise ValueError(f"Unknown frozen checkpoint {checkpoint_seed}")
    number = 0
    for episode in range(len(EPISODES)):
        for slot in range(len(TRAJECTORY)):
            domains = [0, 1]
            Random(f"drift-interleave-v1/{checkpoint_seed}/{episode}/{slot}").shuffle(domains)
            for domain in domains:
                number += 1
                yield make(checkpoint_seed, number, domain, episode, slot)
