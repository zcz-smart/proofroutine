"""Installable stdio MCP service and a Python CLI for the same local workspace."""

import argparse
import json
import os
from pathlib import Path
from shutil import copytree

from release_v1 import __version__
from release_v1.engine import DOMAINS, ExperienceWorkspace, inspect_legacy


def make_server(workspace):
    from mcp.server import MCPServer

    engine = ExperienceWorkspace(workspace)
    server = MCPServer("agent-experience")

    @server.tool()
    async def process_delivery(domain: str, business: str, delivery: str) -> dict:
        """Process the named sealed inbox directory with the independent buyer/approval evidence."""
        return engine.process(domain, business, delivery) | {"server_pid": os.getpid()}

    @server.tool()
    async def review_candidate(domain: str, business: str, candidate_id: str, review_delivery: str) -> dict:
        """Test the candidate against a different delivery that carries independent evidence."""
        return engine.review(domain, business, candidate_id, review_delivery) | {"server_pid": os.getpid()}

    @server.tool()
    async def explain_delivery(domain: str, business: str, delivery: str) -> dict:
        """Look up the recorded choice, conditions, proof, reasons, and current card state."""
        return engine.explain(domain, business, delivery) | {"server_pid": os.getpid()}

    return server


def setup_demo(workspace):
    root = Path(workspace).resolve()
    source = Path(__file__).resolve().parents[1] / "examples"
    if not (source / "expected.json").is_file():
        source = Path(__file__).resolve().parent / "examples"
    if root.exists():
        if not root.is_dir() or any(root.iterdir()):
            raise ValueError("Use a new or empty workspace for the demo")
    engine = ExperienceWorkspace(root)
    for domain in DOMAINS:
        copytree(source / domain / "inbox", engine.inbox / domain, dirs_exist_ok=True)
    return {"status": "ready", "workspace": str(root), "business": "demo", "version": __version__}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--workspace", type=Path)
    subcommands = parser.add_subparsers(dest="command")
    subcommands.add_parser("setup-demo")
    for name in ("process", "review", "explain"):
        command = subcommands.add_parser(name)
        command.add_argument("domain", choices=DOMAINS)
        command.add_argument("business")
        command.add_argument("delivery")
        if name == "review":
            command.add_argument("review_delivery")
    legacy = subcommands.add_parser("inspect-legacy")
    legacy.add_argument("ledger", type=Path)
    args = parser.parse_args(argv)
    if args.command == "inspect-legacy":
        answer = inspect_legacy(args.ledger)
    else:
        if args.workspace is None:
            parser.error("--workspace is required")
        if args.command is None:
            make_server(args.workspace).run(transport="stdio")
            return
        if args.command == "setup-demo":
            answer = setup_demo(args.workspace)
        else:
            engine = ExperienceWorkspace(args.workspace)
            if args.command == "review":
                answer = engine.review(args.domain, args.business, args.delivery, args.review_delivery)
            else:
                method = engine.process if args.command == "process" else engine.explain
                answer = method(args.domain, args.business, args.delivery)
    print(json.dumps(answer, ensure_ascii=True))


if __name__ == "__main__":
    main()
