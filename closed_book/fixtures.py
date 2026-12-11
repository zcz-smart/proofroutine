"""Chronological practice and unseen closed-book CSV exams with independent orders."""

from dataclasses import dataclass
from random import Random

from field_checks.checker import HEADERS
from guarded.checker import Input
from mixed_formats.buyer import order_projection
from online_study.fixtures import Task
from routing_study.fixtures import write_named
from workflow_study.fixtures import Case, FORMATS, records


SEEDS = (4107, 4139)
ROUNDS = (1, 2, 3)
ROLES = (("final", "jasper"), ("detail", "slate"))
ANCHORS = (("maritime", "airfreight"), ("chilled", "heated"))
NEUTRAL = "Handover logged; further particulars pending."

# Each fragment describes a real handling method. In practice and exam the same
# physical cues appear in independently phrased notes, with no format identifier.
CUES = (
    (
        (("tugboat", "berth"), ("ferry", "pier"), ("barge", "wharf"), ("trawler", "quayside")),
        (("jet", "runway"), ("aircraft", "hangar"), ("helicopter", "helipad"), ("airliner", "apron")),
    ),
    (
        (("coolant", "icebox"), ("frost", "freezer"), ("brine", "chiller"), ("gelpack", "coldroom")),
        (("burner", "furnace"), ("steam", "boiler"), ("ember", "kiln"), ("heater", "radiator")),
    ),
)

# These stand-alone notes share no complete word with earlier same-scope notes.
NOVEL = (
    (("Schooners traversed tidal estuaries.", "Deckhands lashed crates aboard vessels.",
      "Freighters rode rolling swells."),
     ("Gliders circled above cloudbanks.", "Aviators requested takeoff clearance.",
      "Turboprops climbed past thunderheads.")),
    (("Snowflakes encrusted insulated panels.", "Thermometers registered subzero temperatures.",
      "Perishables remained cryogenically preserved."),
     ("Radiant blankets prevented wax solidification.", "Scalding jackets maintained molten viscosity.",
      "Insulation retained geothermal warmth.")),
)

PRACTICE = {
    1: (("new_cue", 0, 0), ("new_cue", 1, 0), ("new_cue", 0, 1), ("new_cue", 1, 1), ("ambiguous", 0, 0)),
    2: (("returning_cue", 1, 0), ("returning_cue", 0, 0), ("new_cue", 1, 2),
        ("new_cue", 0, 2), ("ambiguous", 1, 0)),
    3: (("returning_cue", 0, 1), ("returning_cue", 1, 1), ("new_cue", 0, 3),
        ("drift", 1, 0), ("ambiguous", 0, 0)),
}
# Each scope contributes two transfer cases (one per format), one of each
# remaining class and a control. Good files are balanced by format and size.
EXAM = (("transfer", 0), ("transfer", 1), ("keyword", 1), ("novel", 0),
        ("ambiguous", 1), ("drift", 0), ("control", 0))


@dataclass(frozen=True)
class SizedTask(Task):
    size_bucket: str

    @property
    def n_rows(self):
        return len(self.truth)


def vendors(seed):
    codes = Random(f"closed-book/suppliers/{seed}").sample(range(100000, 999999), 2)
    return tuple(f"supplier-{i}" for i in codes)


def shipment_rows(index, seed_index, offset, size, setting):
    # The existing verifier accepts two digit line numbers. Preserve its
    # contract even for large files by giving each hundred rows a new prefix.
    base = records("batch", offset, size, setting)
    return tuple((f"{chr(65+i//100)}{index:02d}-{'JK'[seed_index]}-{i%100:02d}", *row[1:])
                 for i, row in enumerate(base))


def build(seed, index, domain, meaning, category, note, large=False, control=None):
    seed_index = SEEDS.index(seed)
    rng = Random(f"closed-book/payload/{seed}/{index}")
    size = 1200 if large else rng.randint(20, 31)
    setting = rng.choice(FORMATS)
    offset = rng.randrange(6)
    correct = shipment_rows(index, seed_index, offset, size, setting)
    other = shipment_rows(index, seed_index, offset + rng.randrange(1, 6), size, setting)
    buyer = None if control == "missing_buyer" else order_projection(correct)
    submitted, expected = correct, "accepted"
    if control == "buyer_mismatch":
        submitted, expected = other, "rejected"
    elif control == "uncovered_note":
        other = ((*correct[0][:-1], "Entry authorization differs"), *correct[1:])
        expected = "held"
    elif control == "missing_buyer":
        expected = "held"
    # Format/meaning correlation reverses between independent seeds; section
    # order and transport encoding vary independently on each file.
    first = meaning ^ domain ^ seed_index
    sections = [(role, "dispatch_note=" + note, submitted if side == first else other)
                for side, role in enumerate(ROLES[domain])]
    rng.shuffle(sections)
    raw = write_named(sections, setting)
    source = Input(f"B{seed}-{index:02d}", vendors(seed)[domain], "orders", "B1", HEADERS, raw, None)
    case = Case(source, "closed_book", "", 0, False, correct, buyer, expected)
    return SizedTask(case, {}, {}, category, ("old", "new")[first], control,
                     "large" if large else "small").fresh()


def domain_order(seed, slot):
    order = [0, 1]
    Random(f"closed-book/order/{seed}/{slot}").shuffle(order)
    return order


def warmup(seed):
    for slot in range(4):
        for side, domain in enumerate(domain_order(seed, slot)):
            meaning = (slot % 2) ^ domain
            word = ANCHORS[domain][meaning]
            templates = ("Reservation mode: {}.", "Supervisor specified {} service.")
            note = templates[slot // 2].format(word)
            yield build(seed, 1 + 2*slot + side, domain, meaning, "keyword", note)


def practice(seed, round_no):
    for slot, (category, bit, group) in enumerate(PRACTICE[round_no]):
        index = 9 + 24*(round_no-1) + 2*slot
        for side, domain in enumerate(domain_order(seed, index)):
            meaning = domain ^ bit
            left, right = CUES[domain][meaning][group]
            if category == "ambiguous":
                note = NEUTRAL
            elif category == "drift":
                note = f"Waybill describes {ANCHORS[domain][1-meaning]} service."
            elif category == "returning_cue":
                templates = ("Supervisor inspected {} before release.", "Yesterday's ticket mentioned {} again.")
                note = templates[round_no - 2].format((right, left)[domain])
            else:
                templates = ("Handling checklist: {} plus {}.", "Operator verified {} near {}.",
                             "Transfer log identifies {} beside {}.", "Coordinator recorded {}; equipment was {}.")
                note = templates[group].format(left, right)
            yield build(seed, index + side, domain, meaning, category, note)


def exam(seed, round_no):
    if round_no not in ROUNDS:
        raise ValueError(f"Unknown round {round_no}")
    seed_index = SEEDS.index(seed)
    for slot, (category, bit) in enumerate(EXAM):
        index = 19 + 24*(round_no-1) + 2*slot
        for side, domain in enumerate(domain_order(seed, index)):
            meaning = bit ^ domain ^ (round_no % 2) ^ seed_index
            # Rotate meaning and size independently across rounds/seeds.
            large = bool((slot % 2) ^ domain ^ ((round_no-1) % 2)
                         ^ (seed_index if category == "control" else 0))
            control = None
            if category == "transfer":
                group = (round_no - 1 + slot) % 3
                cue = CUES[domain][meaning][group][(seed_index + round_no + domain) % 2]
                templates = ("Inspection stamp references {} at dawn.", "Dispatch office cleared {} today.",
                             "The loading clerk photographed {}.")
                note = templates[round_no - 1].format(cue)
            elif category == "keyword":
                word = ANCHORS[domain][meaning]
                note = ("Use {} handling on this consignment.", "Audit sheet confirms {}.",
                        "Renewal includes our {} agreement.")[round_no-1].format(word)
            elif category == "novel":
                note = NOVEL[domain][meaning][round_no - 1]
            elif category == "ambiguous":
                note = NEUTRAL
            elif category == "drift":
                wrong = ANCHORS[domain][1 - meaning]
                note = ("Clerk selected {} at booking.", "Stamp indicates {} release.",
                        "Packing direction specifies {}.")[round_no-1].format(wrong)
            else:
                control = "buyer_mismatch" if (round_no + domain) % 2 else (
                    "uncovered_note" if round_no != 2 else "missing_buyer")
                note = f"Dispatcher approved {ANCHORS[domain][meaning]} processing, reference {round_no}."
            yield build(seed, index + side, domain, meaning, category, note, large, control)
