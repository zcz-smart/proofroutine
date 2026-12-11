"""Paired supplier CSV streams for the 2/4/8-way search experiment."""

from dataclasses import dataclass, replace
from random import Random

from closed_book.fixtures import SizedTask
from drift_probe.fixtures import alternative
from field_checks.checker import HEADERS
from guarded.checker import Input
from mixed_formats.buyer import order_projection
from routing_study.fixtures import write_named
from workflow_study.engine import observe
from workflow_study.fixtures import Case, FORMATS, records
from workflow_study.routing import section_plan


SEEDS = (4703, 4729)
COUNTS = (2, 4, 8)
ROLES = ("release", "orders", "dispatch", "invoice", "detail", "ledger", "summary", "manifest")
STAGES = ("stable", "stable", "stable", "flipped", "returned")
# A shipping context (e.g. cold-chain) can map to different extracts on different
# export platforms. Neither the platform convention nor this lexicon goes to the ranker.
CONTEXTS = (
    ("harbor", "vessel", "A tugboat guided the freighter past the breakwater."),
    ("airfreight", "aircraft", "The jet cleared the runway just before dusk."),
    ("refrigerated", "coolant", "The icebox kept perishables below freezing."),
    ("heated", "boiler", "A thermostat maintained the molten wax above melting point."),
    ("railway", "locomotive", "The freight train hauled wagons to the siding."),
    ("hazardous", "containment", "Flammable drums require special safety placards."),
    ("insured", "underwriter", "The broker obtained a policy covering transit loss."),
    ("customs", "tariff", "Import duties were paid at the border checkpoint."),
)
NOTE_KINDS = ("anchor", "anchor", "anchor", "anchor", "bridge", "bridge", "novel", "neutral")
PRACTICE_REPORTS = (
    "The harbor pilot confirmed vessel clearance.",
    "Ground staff inspected the aircraft hold before loading.",
    "The refrigerated trailer passed its coolant inspection.",
    "The boiler kept the tank warm during unloading.",
    "The railway inspector cleared the locomotive for departure.",
    "The safety officer checked the containment seals on the drums.",
    "The insured goods required underwriter approval before release.",
    "The agent supplied a tariff classification at the frontier.",
)
CONTROLS = ("buyer_mismatch", "missing_buyer", "uncovered_note", "buyer_mismatch")


def rng_for(*parts):
    return Random("search-menu-20261127/" + "/".join(map(str, parts)))


def menu(count):
    if count not in COUNTS:
        raise ValueError(f"Unsupported candidate count {count}")
    return ROLES[:count]


def suppliers(seed, count):
    """Three practice suppliers and two additional suppliers first seen at exam."""
    panel = SEEDS.index(seed) * len(COUNTS) + COUNTS.index(count)
    # Disjoint panel-specific ranges preclude cross-panel supplier collisions.
    codes = rng_for(seed, count, "suppliers").sample(range(100000 * (panel + 1), 100000 * (panel + 2)), 5)
    return tuple(f"freight-{code}" for code in codes)


def context_roles(seed, count):
    roles = list(menu(count))
    rng_for(seed, count, "platform convention").shuffle(roles)
    return roles


def public_observation(case):
    # Reconstruct all metadata from the actual file and buyer availability. The
    # legacy observer reads the whole file to recover headers/section lengths.
    observation = observe(case)
    notes, sections = set(), []
    for section in observation["sections"]:
        label = section.get("label", "")
        declaration = label.endswith(" ~ current_export")
        note_field = label.removesuffix(" ~ current_export")
        if note_field.startswith("dispatch_note="):
            notes.add(note_field.removeprefix("dispatch_note="))
        sections.append({"role": section["role"], "records": section["records"],
                         **({"label": "current_export"} if declaration else {})})
    return {**observation, "sections": sections, "dispatch_note": next(iter(notes)) if len(notes) == 1 else ""}


@dataclass(frozen=True)
class SearchTask(SizedTask):
    gold_plan: str | None
    held_out_vendor: bool
    note_kind: str
    divergence: str

    def fresh(self):
        observation = public_observation(self._case)
        return replace(self, _observation=observation, features=observation.copy())


def shipment(number, seed, count, row_count, setting, rng):
    records_in_order = records("lot", rng.randrange(6), row_count, setting)
    panel = SEEDS.index(seed) * len(COUNTS) + COUNTS.index(count)
    region = "DFGHQT"[panel]
    return tuple((f"{chr(65 + i // 100)}{number:02d}-{region}-{i % 100:02d}", *row[1:])
                 for i, row in enumerate(records_in_order))


def build(seed, count, number, vendor_index, meaning, phase, note, note_kind, declared,
          large, divergence, control=None):
    rng = rng_for(seed, count, number, "payload")
    roles = menu(count)
    convention = context_roles(seed, count)
    old = convention[meaning]
    # A derangement keeps every contract meaning wrong after the silent switch.
    current = convention[(meaning + (phase == "flipped")) % count]
    setting = rng.choice(FORMATS)
    row_count = rng.randint(312, 428) if large else rng.randint(20, 36)
    truth = shipment(number, seed, count, row_count, setting, rng)
    buyer = order_projection(truth)
    expected = "accepted"
    if control == "missing_buyer":
        buyer, expected = None, "held"
    elif control == "buyer_mismatch":
        expected = "rejected"
    elif control == "uncovered_note":
        expected = "held"

    other_roles = [role for role in roles if role != current]
    # Difference positions vary independently of shipping cue, correct role,
    # encoding and size. All wrong extracts still satisfy internal field checks.
    changes = {"broad": range(row_count), "tail": (row_count - 2, row_count - 1),
               "sparse": (rng.randrange(1, row_count - 2),)}[divergence]
    sections = []
    for index, role in enumerate(roles):
        if role == current:
            rows = alternative(truth, (row_count - 1,), 13) if control == "buyer_mismatch" else truth
        elif control == "uncovered_note" and role == other_roles[0]:
            rows = (*truth[:-1], (*truth[-1][:-1], "Receiver requested manual release."))
        else:
            rows = alternative(truth, changes, index + 1)
        # The declaration is a fallible supplier-side preference, which the fixed
        # and learning policies both see. It can stay unchanged across a reversal.
        marker = "dispatch_note=" + note + (" ~ current_export" if declared and role == old else "")
        sections.append((role, marker, rows))
    rng.shuffle(sections)
    key = f"M{seed}-{count}-{number:02d}"
    source = Input(key, suppliers(seed, count)[vendor_index], "orders", "M1", HEADERS, write_named(sections, setting), None)
    case = Case(source, "search_menu", "", 0, False, truth, buyer, expected)
    return SearchTask(case, {}, {}, phase, "switched" if phase == "flipped" else "original", control,
                      "large" if large else "small", section_plan(current) if not control else None,
                      vendor_index >= 3, note_kind, divergence).fresh()


def training(seed, count):
    """Three distinct practice shipments per meaning; no exam purchases or files reused."""
    menu(count)
    for round_no in range(3):
        meanings = list(range(count))
        rng_for(seed, count, "practice order", round_no).shuffle(meanings)
        for index, meaning in enumerate(meanings):
            anchor = CONTEXTS[meaning][0]
            notes = (f"Booking requests {anchor} service.", f"Dispatcher selected {anchor} handling.",
                     PRACTICE_REPORTS[meaning])
            note = notes[round_no]
            number = 1 + count * round_no + index
            yield build(seed, count, number, round_no, meaning, "practice", note,
                        "bridge" if round_no == 2 else "anchor", (meaning + round_no) % 3 == 0,
                        False, "broad")


def exam(seed, count):
    """Eight supplier/context episodes observed across stable, changed and restored exports."""
    menu(count)
    episodes = list(range(8))
    rng_for(seed, count, "cue order").shuffle(episodes)
    # Each role wins equally often. Vendor assignment alternates between known
    # and completely unseen suppliers, independently of file size and switch.
    meanings = list(range(count)) * (8 // count)
    rng_for(seed, count, "exam meanings").shuffle(meanings)
    kinds = list(NOTE_KINDS)
    rng_for(seed, count, "exam wording").shuffle(kinds)
    # For each size bucket the same drift stage has four good files per panel.
    panel_offset = (SEEDS.index(seed) + COUNTS.index(count)) % 2
    for stage_index, phase in enumerate(STAGES):
        arrival = episodes.copy()
        rng_for(seed, count, "arrivals", stage_index).shuffle(arrival)
        for index, episode in enumerate(arrival):
            meaning, kind = meanings[episode], kinds[episode]
            anchor, bridge, novel = CONTEXTS[meaning]
            note = {"anchor": f"Waybill recorded {anchor} handling.", "bridge": f"Inspection cleared the {bridge}.",
                    "novel": novel, "neutral": "Handover signed at the warehouse gate."}[kind]
            vendor_index = episode // 2 % 3 if episode % 2 == 0 else 3 + (episode // 2 % 2)
            large = bool((episode // 2 ^ episode // 4 ^ stage_index ^ panel_offset) & 1)
            divergence = ("broad", "broad", "tail", "sparse")[(episode + stage_index) % 4]
            yield build(seed, count, 31 + 8 * stage_index + index, vendor_index, meaning, phase,
                        note, kind, episode in (1, 4, 6), large, divergence)
    for index, control in enumerate(CONTROLS):
        meaning = meanings[index]
        note = f"Waybill recorded {CONTEXTS[meaning][0]} handling."
        yield build(seed, count, 71 + index, (0, 3, 1, 4)[index], meaning, "control", note, "anchor",
                    index % 2 == 0, bool((index + panel_offset) % 2), "sparse", control)

