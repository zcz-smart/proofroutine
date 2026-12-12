"""Host adapters over independently authenticated, current records. Never infer absence from silence."""

from datetime import date
from hashlib import sha256
from proofroutine.contracts import labels, number
from proofroutine.continuity.planning import covered


def preview(probes, read, check, budget):
    """Stop at sufficient evidence. An ambiguous preview can only request the next authorized read."""
    trace = []
    for probe in probes:
        if len(trace) >= number(budget):
            break
        value = read(probe)
        trace.append((probe, value))
        verdict = check(tuple(trace))
        if verdict is True or verdict is False:
            return verdict, trace
    return None, trace


def verify_manifest(authority, packet, scope, version, epoch, now, artifact):
    from experience_core.signed_packet import verifier

    m = verifier(authority)(packet)
    return bool(
        m
        and m.get("kind") == "manifest/1"
        and m.get("scope") == scope
        and m.get("version") == version
        and type(m.get("epoch")) == int
        and m["epoch"] == number(epoch, 1)
        and m.get("complete") is True
        and number(m["expires"]) > number(now)
        and m.get("digest") == sha256(artifact).hexdigest()
    )


def locate(raw, anchor, purpose, role, on, edition):
    """Validate the exact dated clause a reviewer identified. Do not guess missing context."""
    labels(purpose, role, edition)
    start, end = number(anchor["start"]), number(anchor["end"])
    if start >= end or end > len(raw) or sha256(raw).hexdigest() != anchor["source"]:
        return False
    if (anchor["edition"], anchor["purpose"], anchor["role"], anchor["section"]) != (
        edition,
        purpose,
        role,
        "operative",
    ):
        return False
    return raw[start:end] == anchor["quote"].encode("utf8") and date.fromisoformat(
        anchor["from"]
    ) <= date.fromisoformat(on) < date.fromisoformat(anchor["until"])


def calendar(authority, packet, region, head, day, now):
    from experience_core.signed_packet import verifier

    m = verifier(authority)(packet)
    if (
        not m
        or m.get("kind") != "calendar/1"
        or (m["region"], m["head"]) != (region, head)
        or number(m["expires"]) <= number(now)
    ):
        return None
    if not date.fromisoformat(m["first"]) <= date.fromisoformat(day) < date.fromisoformat(m["end"]):
        return None
    if m.get("complete") is not True:
        return None
    if not isinstance(m.get("closed"), list):
        return None
    return day in m["closed"]


def absent(pages, source, snapshot, lo, hi):
    selected = [
        r for r in pages if (r["source"], r["snapshot"]) == (source, snapshot) and r["complete"] is True
    ]
    if any(any(lo <= x < hi for x in p["members"]) for p in selected):
        return False
    return True if covered(lo, hi, [(p["first"], p["end"]) for p in selected]) else None


def reconcile(checks, contract, now, budget, query):
    """Conflict cannot settle on a majority. Query only within the current scope."""
    current = [c["value"] for c in checks if c["contract"] == contract and c["expires"] > number(now)]
    if not current:
        return None
    if len(set(current)) == 1:
        return current[0]
    if not number(budget):
        return None
    reply = query(contract)
    if reply and reply["contract"] == contract and reply["expires"] > now and reply["value"] in current:
        return reply["value"]
    return None
