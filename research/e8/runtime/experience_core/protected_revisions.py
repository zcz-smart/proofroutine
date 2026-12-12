"""Compile a conditional local change without rewriting approved operations."""

import json

from .guarded_branches import card, changes
from .receipt_log import encode


def refine(parent, visible, refinements, replacements, *, editable):
    """Only the caller assigns editable steps; a candidate cannot grant itself access."""
    if parent != card(parent["guard"], parent["steps"]):
        raise ValueError("Parent card content does not match its ID")
    if not isinstance(refinements, dict) or not refinements:
        raise ValueError("A visible condition is required")
    if any(key in parent["guard"] or key not in visible or encode(visible[key]) != encode(value)
           for key, value in refinements.items()):
        raise ValueError("The condition must narrow the parent using presently visible facts")
    if any(key not in visible or encode(visible[key]) != encode(value) for key, value in parent["guard"].items()):
        raise ValueError("The practice task is outside the parent card")
    grants = set(editable)
    if not grants <= parent["steps"].keys():
        raise ValueError("The reviewer named an unknown operation")
    if not isinstance(replacements, dict) or not replacements or not replacements.keys() <= grants:
        raise ValueError("The candidate attempted to rewrite a protected operation")
    steps = json.loads(encode(parent["steps"] | replacements))
    guard = json.loads(encode(parent["guard"] | refinements))
    child = card(guard, steps)
    return child, changes(parent, child)
