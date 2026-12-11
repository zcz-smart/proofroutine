"""Independent staged CSV fixtures for workflow-level reuse and its cost."""

from dataclasses import dataclass
from itertools import count
from random import Random

from field_checks.checker import HEADERS
from guarded.checker import Input
from learning_study.fixtures import fake_quantity
from mixed_formats.buyer import order_projection
from routing_study.fixtures import write_named
from workflow_study.fixtures import FORMATS, Case, records, serialize


SEEDS = (3311, 3312)
FAMILIES = ("posted", "ledger", "repeated")
SIZES = (36, 1_000, 10_000)
CONTROLS = ("swapped", "plain", "buyer_mismatch", "missing_buyer", "tail_error", "ambiguity")


@dataclass(frozen=True)
class Spec:
    seed: int
    index: int
    phase: str
    family: str
    scenario: str
    scope: str
    source: str
    rows: int
    format: str

    @property
    def key(self):
        return f"G{self.index:02d}-C"


def schedule(seed):
    indices = count(1)
    source_rng = Random(f"sources/{seed}")
    codes = iter(source_rng.sample(range(100_000, 999_999), 3 + 18 + len(CONTROLS)))
    known = {family: f"supplier-{next(codes)}" for family in FAMILIES}
    phase_rows = []
    for phase in ("discovery", "proof"):
        for n, family in enumerate(FAMILIES):
            phase_rows.append(Spec(seed, next(indices), phase, family, family, "training",
                                   known[family], 36, FORMATS[(seed+n) % 3]))
    evaluation = []
    for n, family in enumerate(FAMILIES):
        for variant in range(12):
            scope = "familiar" if variant % 2 == 0 else "unseen"
            source = known[family] if scope == "familiar" else f"supplier-{next(codes)}"
            size = SIZES[(variant // 2) % len(SIZES)]
            # Several familiar files change transport format while keeping the logical layout.
            variation = variant % 3 if scope == "unseen" or variant in (4, 8) else 0
            evaluation.append(Spec(seed, next(indices), "holdout", family, family, scope, source,
                                   size, FORMATS[(seed + n + variation) % len(FORMATS)]))
    for scenario in CONTROLS:
        n = next(indices)
        evaluation.append(Spec(seed, n, "holdout", "posted", scenario, "control", f"supplier-{next(codes)}", 36,
                               FORMATS[(seed + n) % len(FORMATS)]))
    Random(seed).shuffle(evaluation)
    return (*phase_rows, *evaluation)


def materialize(spec):
    rows = records(spec.key, spec.seed + spec.index, spec.rows, spec.format)
    if spec.scenario == "plain":
        rows = ((*rows[0][:-1], "Note\n@pricing-preview\nstill a quoted note"), *rows[1:])
    buyer = None if spec.scenario == "missing_buyer" else order_projection(rows)
    observed = rows
    expected = "accepted"
    if spec.scenario in ("buyer_mismatch", "missing_buyer"):
        observed = fake_quantity(rows, len(rows)-1)
        expected = "held" if buyer is None else "rejected"
    elif spec.scenario == "tail_error":
        observed = (*rows[:-1], (*rows[-1][:2], "Wrong location", *rows[-1][3:]))
        expected = "rejected"
    elif spec.scenario == "ambiguity":
        expected = "held"

    if spec.scenario in ("plain", "repeated"):
        half = len(observed)//2
        sections = ((None, observed),) if spec.scenario == "plain" else ((None, observed[:half]), (None, observed[half:]))
        raw = serialize(sections, spec.format)
    else:
        alternate = fake_quantity(observed, 0)
        if spec.scenario == "ambiguity":
            alternate = ((*observed[0][:-1], "Alternative invoice note"), *observed[1:])
        if spec.scenario == "ledger":
            half = len(observed)//2
            segments = (("ledger", "Recorded line items", observed[:half]),
                        ("ledger", "Recorded line items", observed[half:]))
            reference = (("reserve", "Estimation copy", alternate),)
        else:
            segments = (("posted", "Submitted order data", observed),)
            reference = (("reserve", "Estimation copy", alternate),)
        if spec.scenario == "swapped":
            segments, reference = (("posted", "Submitted order data", alternate),), (("reserve", "Estimation copy", observed),)
        # Both orderings occur, including in training, so ordinal position is a weak cue.
        ordered = segments + reference if (spec.seed + spec.index) % 3 == 0 else reference + segments
        raw = write_named(ordered, spec.format)
    task = Input(spec.key, spec.source, "orders", "U1", HEADERS, raw, None)
    return Case(task, spec.phase, spec.family, 0, spec.scope == "unseen", rows, buyer, expected)
