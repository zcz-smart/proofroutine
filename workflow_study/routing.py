"""Shared executor for bounded, verified alternatives to an experience card."""

from dataclasses import dataclass

from workflow_study.engine import PLAIN, Result, execute


MERGE = "read:$format|split|merge|submit"
PREFERRED = ("final", "detail", "orders", "confirmed")
BASE = "base"
MAX_FALLBACK_PLANS = 8


def section_plan(role):
    return f"read:$format|split|select:{role}|merge|submit"


def base_plans(observation):
    sections = observation["sections"]
    if not sections or len(sections) == 1 and sections[0]["role"] == "unlabeled":
        return (PLAIN,)
    roles = tuple(dict.fromkeys(section["role"] for section in sections))
    explicitly_supported = [section_plan(role) for role in PREFERRED if role in roles]
    alternatives = [section_plan(role) for role in roles if role not in PREFERRED and role != "unlabeled"]
    return tuple((explicitly_supported + [MERGE] + alternatives)[:MAX_FALLBACK_PLANS])


def resolved(plan, observation):
    return plan.strip().lower().replace("read:$format", f"read:{observation['format_hint']}", 1)


@dataclass(frozen=True)
class Routed:
    result: Result
    attempts: tuple
    reason: str


def route(case, observation, preferred=None, *, fallback_reason="base", run_plan=execute):
    """Try a supplied plan once, then deterministic alternatives with the same checks."""
    if case.buyer is None:
        return Routed(Result("held", ("buyer_unavailable",)), (), "buyer_unavailable")
    return try_plans(base_plans(observation), lambda plan: run_plan(case, observation, plan),
                     preferred, identify=lambda plan: resolved(plan, observation), fallback_reason=fallback_reason)


def try_plans(alternatives, execute_plan, preferred=None, *, identify=str, fallback_reason="base"):
    """Execute each distinct candidate at most once, stopping on verified or held output."""
    tried, attempts = set(), []
    reason = fallback_reason
    first = () if not preferred or preferred.strip().lower() == "stop" else (preferred,)
    last = Result("held", ("no_base_plan",))
    for plan in (*first, *alternatives):
        key = identify(plan)
        if key in tried:
            continue
        tried.add(key)
        last = execute_plan(plan)
        attempts.append((plan, last))
        if last.status != "rejected":
            return Routed(last, tuple(attempts), "preferred" if first and len(attempts) == 1 else reason)
        if first and len(attempts) == 1:
            reason = "preferred_failed"
    return Routed(last, tuple(attempts), reason)
