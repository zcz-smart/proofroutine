"""Fresh alternating CSV sequences with ordinary preflight observations and separate scoring truth."""

from dataclasses import dataclass, replace
from random import Random

from field_checks.checker import HEADERS
from guarded.checker import Input
from mixed_formats.buyer import order_projection
from routing_study.fixtures import write_named
from workflow_study.engine import canonical, execute, observe
from workflow_study.fixtures import Case, FORMATS, records
from workflow_study.routing import route


SEEDS = (3671, 3697)
TRACKS = ("lane_code", "dispatch_prose", "unobservable", "shared_plan")
ROLE_PAIRS = (("birch", "larch"), ("maple", "aspen"), ("poplar", "spruce"), ("final", "annex"))
CONTROL = ("buyer_mismatch", "uncovered_note", "missing_buyer", "buyer_mismatch")


def public_features(observation):
    """Read the dispatch metadata actually written on both CSV section markers."""
    labels = {section.get("label", "") for section in observation["sections"]}
    if len(labels) != 1:
        return {}
    field, separator, value = labels.pop().partition("=")
    if separator and field in ("dispatch_lane", "dispatch_note"):
        return {field: value}
    return {}


@dataclass(frozen=True)
class Task:
    _case: Case
    _observation: dict
    features: dict
    category: str
    variant: str
    control: str | None

    @property
    def key(self):
        return self._case.task.id

    @property
    def raw(self):
        return self._case.task.payload

    @property
    def scope(self):
        return self._observation["section_signature"]

    @property
    def vendor(self):
        return self._case.task.source

    @property
    def buyer(self):
        return self._case.buyer

    @property
    def truth(self):
        return self._case.truth

    @property
    def expected(self):
        return self._case.expected

    def fresh(self):
        observation = observe(self._case)
        return replace(self, _observation=observation, features=public_features(observation))

    def route(self, preferred=None):
        return route(self._case, self._observation, preferred)

    def execute(self, plan):
        return execute(self._case, self._observation, plan)

    def normalize(self, plan):
        return canonical(plan)

    def correct(self, result):
        return (result.status == self.expected and
                (self.expected != "accepted" or result.rows == self.truth))


def variants(seed, track):
    # Two independent old files permit initial confirmation, then several direct
    # reversions; balance the tail privately so arrival parity is unreliable.
    first = [0, 0, 1, 0, 1, 0, 1, 0]
    tail = [0, 1, 1, 1]
    Random(f"tail/{seed}/{track}").shuffle(tail)
    return first + tail


def dispatch_label(track, lane, turn, signature):
    if track == "lane_code":
        # One silent reversal per stream, followed by ordinary labelled exports.
        visible = 1 - lane if turn == 8 else lane
        return "dispatch_lane=" + ("quay", "rail")[visible]
    if track == "dispatch_prose":
        templates = ("{name} logged arrival at {place}", "handover at {place} signed by {name}",
                     "{place} receipt checked by {name}", "outbound via {place} per {name}")
        return "dispatch_note=" + templates[turn % len(templates)].format(
            place=("quay", "rail")[lane], name=signature)
    return "dispatch_note=handover recorded"


def build(seed, index, track_no, turn, variant, control, vendor, signature):
    track, roles = TRACKS[track_no], ROLE_PAIRS[track_no]
    rng = Random(f"payload/{seed}/{index}")
    setting = rng.choice(FORMATS)
    size = rng.randrange(12, 26)
    key = f"V{seed}-{index:02d}"
    order_prefix = f"Y{index:02d}-E"
    baseline = rng.randrange(6)
    # Two individually plausible extracts, neither consistently larger than the
    # other. Buyer records are created before the CSV is serialized or corrupted.
    truth = records(order_prefix, baseline, size, setting)
    alternate = records(order_prefix, baseline + rng.randrange(1, 6), size, setting)
    buyer = None if control == "missing_buyer" else order_projection(truth)
    expected = "accepted"
    submitted = truth
    if control == "buyer_mismatch":
        submitted = alternate
        expected = "rejected"
    elif control == "uncovered_note":
        alternate = ((*truth[0][:-1], "Different delivery instructions"), *truth[1:])
        expected = "held"
    elif control == "missing_buyer":
        expected = "held"

    label = dispatch_label(track, variant, turn, signature)
    if track == "shared_plan":
        # Selecting 'final' works on old exports only, merging works on both.
        cutoff = len(submitted) if variant == 0 else len(submitted) // 2
        sections = [(roles[0], label, submitted[:cutoff]), (roles[1], label, submitted[cutoff:])]
    else:
        permutation = Random(f"roles/{seed}/{track}").randrange(2)
        selected = variant ^ permutation
        sections = [(role, label, submitted if number == selected else alternate)
                    for number, role in enumerate(roles)]
        rng.shuffle(sections)
    raw = write_named(sections, setting)
    source = Input(key, vendor, "orders", "V1", HEADERS, raw, None)
    case = Case(source, "online", "", 0, False, truth, buyer, expected)
    return Task(case, {}, {}, track, ("old", "new")[variant], control).fresh()


def stream(seed):
    """Interleave four vendors. Rows, public marker labels and order files are newly generated."""
    vendor_rng = Random(f"vendors/{seed}")
    vendors = [f"supplier-{code}" for code in vendor_rng.sample(range(100_000, 999_999), len(TRACKS))]
    names = ("arden", "blair", "casey", "dale", "eden", "finley", "gray", "hayden", "indigo",
             "jules", "kit", "lee", "morgan", "noel", "parker", "reese")
    signatures = vendor_rng.sample(names, 13)
    sequences = [variants(seed, track) for track in TRACKS]
    index = 0
    for position in range(13):
        order = list(range(len(TRACKS)))
        Random(f"order/{seed}/{position}").shuffle(order)
        for track_no in order:
            index += 1
            # Interleave one control per vendor. It supplies no learning receipt.
            control_at = 6 + track_no
            is_control = position == control_at
            turn = position if position < control_at else position - 1
            variant = sequences[track_no][turn]
            yield build(seed, index, track_no, turn, variant, CONTROL[track_no] if is_control else None,
                        vendors[track_no], signatures[position])
