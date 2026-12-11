"""Show which verified receipts are relevant to a decision, without changing memory."""

from collections import defaultdict

from experience_core import conditions, words


def trace_choice(memory, observation):
    ranked, supported = memory.choose(observation)
    index = memory.scopes.get(observation.key)
    trace = {"ranked": list(ranked), "supported": supported, "conditions": [], "families": [],
             "success_counts": {}, "receipts": {}}
    if not index:
        return trace
    note = observation.note.strip().casefold()
    trace["success_counts"] = dict(index.frequencies)
    referenced = set()
    for operator, value in conditions(note):
        counts = index.matches.get((operator, value))
        if not counts:
            continue
        matches = defaultdict(list)
        for receipt in index.receipts:
            if (operator, value) in conditions(receipt["note"]):
                matches[receipt["successful_plan"]].append(receipt["id"])
                referenced.add(receipt["id"])
        trace["conditions"].append({"operator": operator, "value": value, "receipt_ids_by_winner": dict(matches)})
    for family in index.families:
        if words(note).intersection(family["terms"]):
            trace["families"].append({k:list(v) if isinstance(v, list) else v for k,v in family.items()})
            referenced.update(family["evidence"])
    # With an unconditional prior the proof is the set of past wins, including contrary wins.
    if not referenced:
        referenced.update(r["id"] for r in index.receipts)
    for r in index.receipts:
        if r["id"] in referenced:
            trace["receipts"][r["id"]] = {"digest":r["digest"], "note":r["note"], "outcomes":dict(r["outcomes"])}
    return trace
