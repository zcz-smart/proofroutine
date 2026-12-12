"""v1 application contracts. Identifiers below are scoped, not path names."""

from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
from typing import Protocol

from experience_core.receipt_log import encode

VERSION = 1


class Conflict(ValueError):
    """Identity reused with a different body or an outdated predecessor."""


class Incompatible(ValueError):
    """Unsupported protocol, tool version or legacy schema."""


class Failure(str, Enum):
    MISSING = "missing_evidence"
    DENIED = "not_authorized"
    REJECTED = "rejected"
    TRANSIENT = "temporary_failure"
    UNKNOWN = "unknown_effect"
    CONFLICT = "binding_conflict"
    VERSION = "unsupported_version"
    BUDGET = "budget_exhausted"
    EXPIRED = "expired"


class State(str, Enum):
    RECEIVED = "received"
    RUNNING = "running"
    WAITING = "waiting"
    HELD = "held"
    STAGED = "staged"
    SENT = "sent"
    UNCERTAIN = "reconcile"
    CONFIRMED = "confirmed"
    CLOSED = "closed"


def labels(*values):
    if not all(
        type(v) is str and 0 < len(v) <= 512 and v.strip() == v and v.isprintable() for v in values
    ):
        raise ValueError("invalid label")


def number(n, minimum=0):
    if type(n) is not int or not minimum <= n <= 2**63 - 1:
        raise ValueError("invalid integer")
    return n


def key(kind, *parts):
    return sha256(encode([kind, *parts]).encode()).hexdigest()


@dataclass(frozen=True)
class Task:
    workspace: str
    business: str
    domain: str
    delivery: str
    revision: int
    input_hash: str
    family: str
    legacy: bool = False

    def __post_init__(self):
        labels(self.workspace, self.business, self.domain, self.delivery, self.family)
        number(self.revision, 1)
        if type(self.legacy) is not bool or self.legacy and self.revision != 1:
            raise ValueError("legacy delivery has no revisions")
        if (
            type(self.input_hash) is not str
            or len(self.input_hash) != 64
            or any(c not in "0123456789abcdef" for c in self.input_hash)
        ):
            raise ValueError("expected sha256")

    @property
    def id(self):
        # Legacy delivery ownership is unique across all businesses in a domain.
        return (
            key("legacy", self.workspace, self.domain, self.delivery)
            if self.legacy
            else key("task", self.workspace, self.business, self.domain, self.delivery, self.revision)
        )

    def attempt(self, sequence):
        return key("attempt", self.id, number(sequence, 1))

    def effect(self, operation, item):
        labels(operation, item)
        return key("effect", self.id, operation, item)


def independent(*tasks):
    return len(tasks) >= 2 and all(
        len({getattr(t, field) for t in tasks}) == len(tasks) for field in ("id", "family", "input_hash")
    )


@dataclass(frozen=True)
class Operation:
    name: str
    version: int
    inputs: tuple[str, ...]
    result: str
    effect: str
    retry: str

    def __post_init__(self):
        labels(self.name, self.result, *self.inputs)
        number(self.version, 1)
        if self.effect not in ("pure", "local", "external") or self.retry not in (
            "safe",
            "same_key",
            "reconcile",
        ):
            raise ValueError("unsupported effect contract")
        if self.effect == "external" and self.retry == "safe":
            raise ValueError("external effects require reconciliation or idempotency")


@dataclass(frozen=True)
class Contract:
    domain: str
    protocol: int
    operations: tuple[Operation, ...]

    def __post_init__(self):
        labels(self.domain)
        if type(self.protocol) is not int or self.protocol != VERSION:
            raise Incompatible("unknown protocol")
        if len({(o.name, o.version) for o in self.operations}) != len(self.operations):
            raise Conflict("duplicate operation")

    def resolve(self, name, version):
        for op in self.operations:
            if op.name == name and type(version) is int and op.version == version:
                return op
        raise Incompatible("unknown operation")


class DomainTask(Protocol):
    def observe(self) -> dict: ...
    def probe(self, candidates: tuple) -> tuple: ...
    def execute(self, operation: Operation, attempt: str) -> dict | Failure: ...
    def verify(self, candidate: dict, evidence_ref: str) -> dict | Failure: ...
    def seal(self, proofs: tuple) -> str: ...


class Adapter(Protocol):
    contract: Contract

    def open(self, task: Task) -> DomainTask: ...
