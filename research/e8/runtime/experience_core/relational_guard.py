"""Evaluate small, inspectable conditions over facts available before execution."""

from itertools import combinations
from operator import eq, ge, gt, le, lt
from math import prod


OPERATORS = {"eq": eq, "gt": gt, "ge": ge, "lt": lt, "le": le}


def normalize_guard(terms, numeric_fields, categorical_fields):
    if not isinstance(terms, list) or not 1 <= len(terms) <= 2:
        raise ValueError("Expected one or two conjuncts")
    result = []
    for term in terms:
        if not isinstance(term, dict) or set(term) != {"left", "op", "right"}:
            raise ValueError("Invalid condition shape")
        left, op, right = term["left"], term["op"], term["right"]
        if not isinstance(left, list) or not 1 <= len(left) <= 2 or not all(isinstance(f, str) for f in left):
            raise ValueError("Expected named operands")
        if not isinstance(right, str) or not isinstance(op, str) or op not in OPERATORS:
            raise ValueError("Invalid comparison")
        if left[0] in categorical_fields:
            if len(left) != 1 or op != "eq" or right not in categorical_fields[left[0]]:
                raise ValueError("Expected a known categorical value")
        elif not set(left) <= numeric_fields or len(set(left)) != len(left) or right not in numeric_fields or right in left:
            raise ValueError("Numeric comparisons need distinct named numeric fields")
        result.append({"left": sorted(left), "op": op, "right": right})
    if len(result) == 2 and result[0] == result[1]:
        raise ValueError("Duplicate conditions")
    return sorted(result, key=lambda clause: (clause["left"], clause["op"], clause["right"]))


def matches_guard(guard, facts, categories):
    """None keeps unknown facts distinct from a supported negative condition."""
    outcomes = []
    for term in guard:
        fields = term["left"]
        if fields[0] in categories:
            value = facts.get(fields[0])
            outcomes.append(value == term["right"] if isinstance(value, str) else None)
        else:
            left, right = [facts.get(name) for name in fields], facts.get(term["right"])
            outcomes.append(OPERATORS[term["op"]](prod(left), right)
                            if type(right) is int and all(type(x) is int for x in left) else None)
    return False if False in outcomes else True if None not in outcomes else None


def candidate_guards(observations, numeric_fields, categories):
    """Conjunctions of at most two conditions, ranked by simplicity on shared practice data."""
    arithmetic = [(left, op, field) for count in (1, 2)
                  for left in combinations(sorted(numeric_fields), count)
                  for field in sorted(numeric_fields.difference(left)) for op in OPERATORS]
    categorical = [((field,), "eq", choice) for field, choices in sorted(categories.items()) for choice in sorted(choices)]
    atoms = [{"left": list(left), "op": op, "right": right} for left, op, right in arithmetic + categorical]
    data = [(facts, outcome) for facts, outcome in observations if outcome is not None]
    if {value for _, value in data} != {False, True}:
        return []
    viable = []
    for atom in atoms:
        mask = [matches_guard([atom], facts, categories) for facts, _ in data]
        if all(given is True for given, (_, truth) in zip(mask, data, strict=True) if truth):
            viable.append((atom, mask))
    found = []
    for size in (1, 2):
        for clauses in combinations(viable, size):
            if all(any(entry[1][i] is False for entry in clauses) for i, (_, truth) in enumerate(data) if not truth):
                found.append(normalize_guard([item[0] for item in clauses], numeric_fields, categories))
    return found
