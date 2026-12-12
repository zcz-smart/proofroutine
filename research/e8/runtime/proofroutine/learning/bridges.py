"""Minimal offline hosts. Only a signed manifest, sealed tickets and local proofs are visible."""

from typing import TypedDict
from pathlib import Path
import sqlite3
from experience_core.signed_packet import signed, verifier
from .gate import FrozenGate


class Job(TypedDict):
    packet: dict
    result: dict


def bridge(host, service):
    async def audit(packet: dict) -> dict:
        """Check one release ticket against the frozen method and local evidence."""
        return service.audit(packet, {})

    if host == "langgraph":
        from langchain_core.tools import tool
        from langgraph.graph import END, START, StateGraph

        operation = tool(audit)

        async def node(state):
            return {"result": await operation.ainvoke({"packet": state["packet"]})}

        graph = StateGraph(Job)
        graph.add_node("audit", node)
        graph.add_edge(START, "audit")
        graph.add_edge("audit", END)
        runner = graph.compile()

        async def invoke(packet):
            return (await runner.ainvoke({"packet": packet}))["result"]

    elif host == "llamaindex":
        from llama_index.core.tools import FunctionTool

        operation = FunctionTool.from_defaults(async_fn=audit)

        async def invoke(packet):
            return (await operation.acall(packet=packet)).raw_output

    else:
        raise ValueError("unknown host")
    return invoke


def export_live(registry, actor, secret, catalog_digest, issuer):
    """Sign the current version, never transfer a reusable publication grant."""
    registry.require(actor, "attempt")
    active = registry.current(actor, "release-gate")
    owner = secret.public_key().public_bytes_raw().hex()
    if (registry.frozen or registry.store.workspace.startswith("shadow/") or not active
            or registry._get("learning_authority", registry.scope) != {"key": owner}):
        raise PermissionError("no current release approval")
    book = active["method"]
    binding = dict(scope=registry.scope, version=active["version"], owner=owner, digest=book["digest"])
    return signed(secret, dict(interpreter="audit/1", catalog=catalog_digest, issuer=issuer,
                               books={"linked": book}, binding=binding))


def eligible(registry, actor, binding):
    """Read from the host's current authority, never from a copied manifest alone."""
    if registry is None or not actor or not binding:
        return False
    try:
        registry.require(actor, "attempt")
        active = registry.current(actor, "release-gate")
        return bool(active and not registry.frozen and not registry.store.workspace.startswith("shadow/")
                    and registry.scope == binding["scope"]
                    and registry._get("learning_authority", registry.scope) == {"key": binding["owner"]}
                    and active["version"] == binding["version"]
                    and active["method"]["digest"] == binding["digest"])
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, PermissionError):
        return False


def live_binding(owner, data):
    binding = data.get("binding")
    if (not isinstance(binding, dict) or binding.get("owner") != owner
            or set(data["books"]) != {"linked"}
            or binding.get("digest") != data["books"]["linked"]["digest"]):
        return None
    return binding


async def run(host, authority, manifest, tickets, catalog, *, mode="replay", registry=None, actor=None):
    """Only the live path may use a current card. Outcomes are never publication tokens."""
    if mode not in ("replay", "live"):
        raise ValueError("unknown execution mode")
    data = verifier(authority)(manifest)
    if not data or data.get("interpreter") != "audit/1":
        raise PermissionError("unapproved book")
    binding = live_binding(authority, data) if mode == "live" else None
    def allowed():
        return mode == "replay" or eligible(registry, actor, binding)

    def held(reason):
        return dict(result="unknown", status="held", reason=reason, mode=mode, publishable=False)

    result = {}
    tickets = list(tickets)
    for arm, snapshot in data["books"].items():
        dispatch = None
        answers = []
        for packet in tickets:
            if not allowed():
                answers.append(held("approval_unavailable"))
                continue
            try:
                if dispatch is None or mode == "live":
                    service = FrozenGate(
                        Path(catalog), data["catalog"], data["issuer"], book=snapshot, direct=arm == "direct"
                    )
                    dispatch = bridge(host, service)
                outcome = await dispatch(packet)
            except (OSError, ValueError):
                if mode == "replay":
                    raise
                answers.append(held("proof_unavailable"))
                continue
            if not allowed():
                answers.append(held("approval_unavailable"))
                continue
            outcome.update(mode=mode, publishable=False)
            if mode == "live" and outcome["result"] == "unknown":
                outcome["status"] = "held"
            outcome.pop("wall_ns", None)
            for read in outcome.get("reads", []):
                read.pop("wall_ns", None)
            answers.append(outcome)
        result[arm] = answers
    return result
