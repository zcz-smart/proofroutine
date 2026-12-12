"""Closed operation catalog, two-step searches and constrained branch construction."""

from itertools import combinations, islice
from copy import deepcopy
from hashlib import sha256
import json
import re

from experience_core.typed_plan import Signature, compile_plan
from experience_core.guarded_branches import card, contains
from experience_core.protected_revisions import refine
from proofroutine.contracts import key

SIGNATURES = {
    "read": Signature("start", "raw", (("input", "source"),)),
    "normalize": Signature("raw", "rows", (("format", "codec"),)),
    "check": Signature("rows", "checked", (("against", "receipt"),)),
    "stage": Signature("checked", "preview", (("output", "temporary"),)),
}
FIELDS = {"current": "source", "csv": "codec", "buyer": "receipt", "scratch": "temporary"}


class Manuals:
    """Local, digest-pinned documentation. The query is selected from a closed vocabulary."""

    queries = {
        "git diff path format": ("git/", "diff", "path", "-z"),
        "zip member identity": ("python/", "zipfile", "zipinfo", "name"),
    }

    def __init__(self, path, digest):
        self.path, self.digest = path, digest

    def __call__(self, query):
        family, *terms = self.queries[query]
        raw = self.path.read_bytes()
        if sha256(raw).hexdigest() != self.digest:
            raise ValueError("manual snapshot changed")
        results = []
        for document, line, text in json.loads(raw):
            if not document.startswith(family):
                continue
            words = set(re.findall(r"[a-z]+|-[a-z]", (document + " " + text).lower()))
            score = len(words.intersection(terms))
            if score >= 2:
                results.append((-score, document, line, text[:1550]))
        return [dict(manual=d, line=i, text=snippet) for _, d, i, snippet in sorted(results)[:3]]


def compile_actions(actions, version=1):
    if type(version) != int or version != 1:
        raise ValueError("unknown interpreter")
    return compile_plan(actions, SIGNATURES, FIELDS, initial="start", terminal="preview", limit=4)


def replay(actions, tools, *, version=1):
    value = None
    for step in compile_actions(actions, version):
        value = tools[step.operation](value, **dict(step.references))
        if value is None:
            return None
    return value


def demonstrate(trace, tools):
    recipe = [{"op": step["op"], "args": step["args"]} for step in trace]
    if replay(recipe, tools) is None:
        raise ValueError("incomplete demonstration")
    return dict(recipe=recipe, source=key("demo", trace))


def search(candidates, check, manual=None, query=None, limit=2):
    """The isolated manual receives a vocabulary query, never an order, target or answer."""
    if type(limit) != int or not 1 <= limit <= 8:
        raise ValueError("invalid search budget")
    trace = []
    for candidate in islice(candidates, limit):
        ok = check(candidate)
        trace.append({"patch": candidate, "passed": ok})
        if ok is True:
            return candidate, trace
    if manual and query in ("git diff path format", "zip member identity"):
        trace.append({"manual": manual(query)})
    return None, trace


def restore(parent, scope, edits):
    result = deepcopy(parent["steps"])
    for step, edit in edits.items():
        if step not in result or result[step] != edit["from"]:
            raise ValueError("wrong parent step")
        result[step] = edit["to"]
    return card(scope, result)


def minimal(
    parent, visible, scope, patch, *, editable, passes, expand=False, extension_grant=None, ancestors=()
):
    """Host binds editable fields, scope extension capability and an independent practice test."""
    if (
        parent != card(parent["guard"], parent["steps"])
        or not 1 <= len(patch) <= 4
        or not patch.keys() <= set(editable)
        or not patch.keys() <= parent["steps"].keys()
    ):
        raise ValueError("invalid edit")
    if set(scope) & {"version", "package", "delivery", "offset", "answer", "id"}:
        raise ValueError("incident identity is not a condition")
    if expand:
        child = card(scope, parent["steps"] | patch)
        if (
            not contains(scope, parent["guard"])
            or scope == parent["guard"]
            or not contains(scope, visible)
            or extension_grant != key("extend", parent["id"], child["id"])
        ):
            raise PermissionError("explicit authorization for this wider method required")
        edits = {k: {"from": parent["steps"][k], "to": v} for k, v in patch.items()}
    else:
        child, edits = refine(parent, visible, scope, patch, editable=editable)
    if (
        child["id"] in ancestors
        or child["id"] == parent["id"]
        or restore(parent, child["guard"], edits) != child
    ):
        raise ValueError("cycle or unbound edits")
    if passes(child["steps"]) is not True:
        raise ValueError("practice still fails")
    ablations = []
    for n in range(len(edits)):
        for kept in combinations(sorted(edits), n):
            verdict = passes(parent["steps"] | {k: edits[k]["to"] for k in kept})
            if verdict is not False:
                raise ValueError("redundant or unproven combination")
            ablations.append({"kept": list(kept), "passed": False})
    return child, dict(
        parent=parent["id"],
        child=child["id"],
        edits=edits,
        switch=child["guard"],
        ablations=ablations,
        change="extension" if expand else "narrowing",
    )
