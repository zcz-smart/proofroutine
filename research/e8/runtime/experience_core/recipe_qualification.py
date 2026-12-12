"""Stage a repair only after independent evidence matches its new and old scopes."""

from hashlib import sha256

from .file_workflows import execute, valid_workflow
from .guarded_branches import contains, write_book
from .protected_revisions import refine
from .receipt_log import encode


CLASSES = {"failure": 2, "confirm": 2, "outside": 1, "ambiguous": 1}


def fingerprint(value):
    return sha256(encode(value).encode("utf8")).hexdigest()


def _digest(value):
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def certify(candidate, grant, packets, *, books, reviewer, buyer, material, current, evaluate=execute):
    authorization = reviewer(grant)
    required = {"kind", "scope", "profile", "epoch", "parent", "candidate", "cases"}
    if (not isinstance(candidate, dict) or set(candidate) != {"recipe", "reason"} or not isinstance(candidate["reason"], str)
            or not 0 < len(candidate["reason"]) <= 400 or not authorization or set(authorization) not in (required, required | {"variant"})
            or authorization["kind"] != "recipe-qualification/v1" or authorization["candidate"] != fingerprint(candidate)
            or not isinstance(authorization["profile"], str) or not 0 < len(authorization["profile"]) <= 80
            or not isinstance(authorization["scope"], str) or not isinstance(authorization["parent"], str)
            or "variant" in authorization and (not isinstance(authorization["variant"], str) or not 0 < len(authorization["variant"]) <= 80)
            or type(authorization["epoch"]) is not int or not 0 < authorization["epoch"] <= 2**63 - 1):
        return {"state": "unconfirmed-grant"}, None
    scope, epoch, profile = (authorization[key] for key in ("scope", "epoch", "profile"))
    if not valid_workflow(scope, candidate["recipe"]):
        return {"state": "invalid-recipe"}, None
    if scope not in books or authorization["parent"] not in books[scope].cards or not current(scope, epoch):
        return {"state": "inactive-parent-or-epoch"}, None
    observed = {"scope": scope, "lane": "pilot", "profile": profile}
    refinement = {"profile": profile}
    if "variant" in authorization:
        refinement = {"source_variant": authorization["variant"]}
        observed.update(refinement)
    parent = books[scope].cards[authorization["parent"]]
    try:
        child, changes = refine(parent, observed, refinement, {"recipe": candidate["recipe"]}, editable={"recipe"})
    except ValueError:
        return {"state": "incompatible-parent"}, None

    manifest = authorization["cases"]
    if (not isinstance(manifest, dict) or not 6 <= len(manifest) <= 32 or not isinstance(packets, list)
            or len(manifest) != len(packets) or any(not _digest(mark) for mark in manifest.values())):
        return {"state": "incomplete-evidence"}, None
    case_fields = {"kind", "case", "scope", "epoch", "class", "facts", "asset", "origin", "expect"}
    sources = {label: set() for label in CLASSES}
    seen, assets, outcomes = set(), set(), []
    for packet in packets:
        witness = buyer(packet)
        if (not witness or set(witness) != case_fields or witness["kind"] != "qualification-example/v1"
                or witness["scope"] != scope or type(witness["epoch"]) is not int or witness["epoch"] != epoch
                or not isinstance(witness["case"], str) or witness["case"] in seen
                or manifest.get(witness["case"]) != fingerprint(packet)
                or not isinstance(witness["class"], str) or witness["class"] not in CLASSES
                or not isinstance(witness["facts"], dict) or set(witness["facts"]) != set(observed)
                or not contains(parent["guard"], witness["facts"]) or not _digest(witness["asset"])
                or not _digest(witness["origin"]) or witness["asset"] in assets):
            return {"state": "unconfirmed-evidence"}, None
        key = witness["case"]
        classification, expected = witness["class"], witness["expect"]
        inside = contains(child["guard"], witness["facts"])
        if inside != (classification != "outside") or (expected is not None if classification == "ambiguous" else not _digest(expected)):
            return {"state": "unsupported-coverage"}, None
        raw = material(witness["asset"])
        if raw is None:
            return {"state": "original-unavailable"}, None
        inherited = evaluate(scope, raw, parent["steps"]["recipe"])
        chosen = evaluate(scope, raw, child["steps"]["recipe"]) if inside else inherited
        actual = fingerprint(chosen) if chosen is not None else None
        previous = fingerprint(inherited) if inherited is not None else None
        if actual != expected or (classification == "failure" and previous == expected):
            return {"state": "independent-check-failed", "case": key}, None
        seen.add(key)
        assets.add(witness["asset"])
        sources[classification].add(witness["origin"])
        outcomes.append({"case": key, "before": previous, "after": actual})
    if any(len(sources[label]) < count for label, count in CLASSES.items()) or sources["failure"] & sources["confirm"]:
        return {"state": "insufficient-independent-coverage"}, None
    id_ = fingerprint(grant)
    evidence = {"id": id_, "grant": grant, "proofs": sorted(packets, key=lambda packet: packet["body"]["case"]),
                "observed": sorted(outcomes, key=lambda item: item["case"]), "reason": candidate["reason"]}
    return {"state": "verified", "enrollment": id_, "checked": len(seen), "card": child["id"]}, (child, changes, evidence)


def stage(directory, original, previous, parent, result):
    child, edits, evidence = result
    id_ = evidence["id"]
    edge = {"parent": parent, "child": child["id"], "incident": id_, "edits": edits, "when": child["guard"]}
    if original.parent_edges is None:
        raise ValueError("The submitted parent book lacks verified lineage")
    if child["id"] in original.cards:
        raise ValueError("An existing card cannot replace its qualification")
    nodes = [*original.cards.values(), child]
    edges = [*original.parent_edges.values(), edge]
    output = {}
    for shape in ("flat", "linked"):
        path = directory / f"{id_}-{shape}.sqlite"
        write_book(path, nodes, [*previous, evidence], edges if shape == "linked" else None)
        output[shape] = {"file": path.name, "sha256": sha256(path.read_bytes()).hexdigest()}
    return output
