"""An executable vocabulary over pre-decision CSV facts and delivery instructions."""

from collections import defaultdict
from itertools import combinations
from pathlib import Path
import re

from release_v1.engine import _safe_node


CONCEPTS = {"carton": ("carton", "cartons", "shipping box", "shipping boxes", "case pack", "case packs"),
            "pallet": ("pallet", "pallets", "skid", "skids", "load platform", "load platforms")}
FIELDS = ("delimiter", "encoding")
NEGATIVE = {"no", "not", "never", "neither", "without", "ignore", "disregard", "skip", "reject", "omit",
            "exclude", "except", "only-not"}
CLAUSE = re.compile(r"[.!?;:\n]|\b(?:but|instead|rather than)\b", re.IGNORECASE)
WORDS = re.compile(r"[a-z]+", re.ASCII)


def observe(task, folder):
    path = Path(folder) / "dispatch.txt"
    try:
        _safe_node(path)
        with path.open("rb") as stream:
            raw = stream.read(4097)
        note = raw.decode("utf-8") if len(raw) <= 4096 else ""
    except (OSError, ValueError):
        note = ""
    encoding, delimiter, _ = task.features["format_hint"].split("+")
    return {"delimiter": delimiter, "encoding": encoding, "dispatch": note}


def clauses(text):
    # Each short clause stands alone. A negated or contradictory mention does
    # not provide positive evidence for that phrase elsewhere in the note.
    return [(words, bool(set(words) & NEGATIVE)) for part in CLAUSE.split(text.lower())
            if (words := WORDS.findall(part))]


def mentions(value, atoms):
    terms = value.split()
    matches = set()
    for words, negative in atoms:
        if any(words[i:i + len(terms)] == terms for i in range(len(words) - len(terms) + 1)):
            matches.add(not negative)
    return matches


def parse_rule(candidate, plans):
    if (not isinstance(candidate, dict) or set(candidate) != {"plan", "any"}
            or candidate["plan"] not in plans or not isinstance(candidate["any"], list)
            or not 1 <= len(candidate["any"]) <= 3):
        raise ValueError("A condition needs an existing plan and one to three alternatives")
    normalized = []
    for item in candidate["any"]:
        if (not isinstance(item, dict) or set(item) != {"field", "op", "value"}
                or not isinstance(item.get("value"), str)):
            raise ValueError("Invalid condition test")
        field, op, value = (item[key] for key in ("field", "op", "value"))
        if field in FIELDS and op == "eq" and value in {
                "comma", "semicolon", "tab", "pipe", "utf8", "utf-8", "utf8-sig", "utf-8-sig", "cp1252", "gb18030", "big5"}:
            pass
        elif field == "dispatch" and op == "affirmed_concept" and value in CONCEPTS:
            pass
        elif field == "dispatch" and op == "affirmed_phrase" and value == " ".join(WORDS.findall(value.lower())) \
                and 1 <= len(value.split()) <= 4 and len(value) <= 65:
            pass
        else:
            raise ValueError("The field, value or operation is outside the pre-decision vocabulary")
        normalized.append((field, op, value))
    if len(set(normalized)) != len(normalized):
        raise ValueError("Duplicate alternatives")
    return {"plan": candidate["plan"], "any": [test(atom) for atom in sorted(normalized)]}


def test(atom):
    return dict(zip(("field", "op", "value"), atom, strict=True))


def atom_match(atom, visible, parsed):
    field, op, value = atom
    if op == "eq":
        return visible[field] == value
    phrases = CONCEPTS[value] if op == "affirmed_concept" else (value,)
    polarity = set().union(*(mentions(phrase, parsed) for phrase in phrases))
    return polarity == {True}


def matches(rule, visible):
    parsed = clauses(visible["dispatch"])
    return any(atom_match((item["field"], item["op"], item["value"]), visible, parsed) for item in rule["any"])


def enumerate_rules(receipts):
    """Induce pure structural or language predicates from the supplied receipts."""
    atoms = {(f, "eq", row["visible"][f]) for row in receipts for f in FIELDS}
    atoms.update(("dispatch", "affirmed_concept", value) for value in CONCEPTS)
    analyzed = [clauses(row["visible"]["dispatch"]) for row in receipts]
    for parsed in analyzed:
        for words, negative in parsed:
            if not negative:
                atoms.update(("dispatch", "affirmed_phrase", " ".join(words[i:i + size]))
                             for size in (1, 2, 3) for i in range(len(words) - size + 1))
    supported = defaultdict(dict)
    priority = {"eq": 0, "affirmed_concept": 0, "affirmed_phrase": 1}
    for atom in sorted(atoms, key=lambda t: (priority[t[1]], len(t[2]), t)):
        mask = frozenset(i for i, row in enumerate(receipts) if atom_match(atom, row["visible"], analyzed[i]))
        outcomes = {receipts[i]["winner"] for i in mask}
        if len(outcomes) == 1 and None not in outcomes:
            plan, = outcomes
            family = atom[0] if atom[0] in FIELDS else atom[1]
            supported[plan, family].setdefault(mask, atom)

    proposals = []
    for (plan, family), candidates in sorted(supported.items()):
        combinations_by_coverage = []
        for size in range(1, min(3, len(candidates)) + 1):
            for group in combinations(candidates, size):
                mask = frozenset.union(*group)
                if len(mask) >= 2:
                    patterns = tuple(candidates[p] for p in group)
                    combinations_by_coverage.append((mask, patterns))
        # Pick on practice only. A semantic concept wins a tie over incidental words.
        covered = set()
        for mask, patterns in sorted(combinations_by_coverage, key=lambda pair: (-len(pair[0]), len(pair[1]),
                                             sum(priority[t[1]] for t in pair[1]), pair[1])):
            if len(mask - covered) < 2:
                continue
            proposals.append({"plan": plan, "any": [test(atom) for atom in patterns]})
            covered.update(mask)
    return proposals
