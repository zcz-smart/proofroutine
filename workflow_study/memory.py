"""Classify independently verified receipts before proposing a workflow card."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Receipt:
    case_id: str
    fingerprint: str
    scope: str
    plan: str | None
    verified: bool


@dataclass(frozen=True)
class Proposal:
    status: str
    scope: str
    plans: tuple


def propose(receipts, normalize):
    """Give automatic writing only convergent, in-scope, independently verified traces."""
    if len(receipts) != 2:
        return Proposal("insufficient_evidence", "", ())
    left, right = receipts
    if (not all(receipt.verified and receipt.plan and receipt.fingerprint for receipt in receipts)
            or left.case_id == right.case_id or left.fingerprint == right.fingerprint):
        return Proposal("insufficient_evidence", "", ())
    if not left.scope or left.scope != right.scope:
        return Proposal("different_scope", "", ())
    plans = tuple(dict.fromkeys(normalize(receipt.plan, receipt.scope) for receipt in receipts))
    return Proposal("automatic" if len(plans) == 1 else "review", left.scope, plans)
