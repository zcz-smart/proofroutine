"""Verify a ProofRoutine checkout or release ZIP using synthetic jobs and no model."""

import argparse
import asyncio
from contextlib import closing
from hashlib import file_digest
from importlib.metadata import version
import json
from pathlib import Path, PurePosixPath
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile


DOMAINS = ("csv", "filing")
TOOLS = {"process_delivery", "review_candidate", "explain_delivery"}
PYTHON = (sys.executable, "-B", "-E", "-s", "-X", "utf8")


def require(condition, detail):
    if not condition:
        raise RuntimeError(str(detail))


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def prepare_package(requested, temporary):
    if requested.is_dir():
        return requested, None
    destination = temporary / "clean checkout"
    destination.mkdir()
    with ZipFile(requested) as archive:
        names = set()
        for member in archive.namelist():
            normalized = PurePosixPath(member)
            require(not normalized.is_absolute() and ".." not in normalized.parts
                    and "\\" not in member and ":" not in member,
                    f"Unsafe ZIP entry: {member}")
            key = str(normalized).casefold()
            require(key not in names, f"Duplicate ZIP entry: {member}")
            names.add(key)
        archive.extractall(destination)
    return destination, digest(requested)


def run_json(package, *args):
    command = [*PYTHON, "-S", *map(str, args)]
    result = subprocess.run(command, cwd=package, capture_output=True, text=True,
                            encoding="utf-8", timeout=30)
    require(result.returncode == 0, f"{args!r} exited {result.returncode}: {result.stderr or result.stdout}")
    return json.loads(result.stdout)


def cli(package, workspace, command, *args):
    return run_json(package, "-m", "release_v1.server", "--workspace", workspace, command, *args)


def verify(package, workspace, domain, case):
    filename = case + ".csv" if domain == "csv" else case
    product = workspace / "outbox" / domain / filename
    result = run_json(package, "examples/verify.py", domain, case, product)
    require(result["ok"], result)
    return result


def database_snapshot(workspace, domain):
    database = workspace / "state" / f"{domain}.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        require(db.execute("PRAGMA quick_check").fetchall() == [("ok",)], f"Damaged {domain} ledger")
        return {
            "cards": db.execute("SELECT card_id, state FROM v1_cards ORDER BY card_id").fetchall(),
            "deliveries": db.execute("SELECT delivery, phase FROM v1_deliveries ORDER BY delivery").fetchall(),
            "receipts": db.execute("SELECT count(*) FROM receipts").fetchone()[0],
            "reviews": db.execute("SELECT count(*) FROM v1_reviews").fetchone()[0],
        }


def verify_candidate(value):
    require(value["status"] == "accepted" and value["candidate_id"] == "practice", value)


def verify_review(value):
    require(value["status"] == "verified" and value["card_id"] == "practice", value)


def verify_reuse(value):
    require(value["status"] == "accepted" and value["decision"]["used_card"] == "practice", value)


def verify_explanation(value):
    require(value["status"] == "found" and value["delivery"]["decision"]["used_card"] == "practice", value)


def exercise_cli(package, workspace):
    require(cli(package, workspace, "setup-demo")["status"] == "ready", "Could not seed CLI demo")
    results = {}
    for domain in DOMAINS:
        verify_candidate(cli(package, workspace, "process", domain, "demo", "practice"))
        practice = verify(package, workspace, domain, "practice")
        before_review = database_snapshot(workspace, domain)
        require(not before_review["cards"] and before_review["receipts"] == 0, before_review)
        verify_review(cli(package, workspace, "review", domain, "demo", "practice", "review"))

        reuse = cli(package, workspace, "process", domain, "demo", "reuse")
        verify_reuse(reuse)
        verified = verify(package, workspace, domain, "reuse")
        verify_explanation(cli(package, workspace, "explain", domain, "demo", "reuse"))
        held = cli(package, workspace, "process", domain, "demo", "held")
        require(held["status"] == "held" and held["candidate_id"] is None, held)
        declined = verify(package, workspace, domain, "held")

        before_replay = database_snapshot(workspace, domain)
        replay = cli(package, workspace, "process", domain, "demo", "reuse")
        verify_reuse(replay)
        require(replay.get("replay") is True, replay)
        require(database_snapshot(workspace, domain) == before_replay, "Duplicate delivery changed the ledger")
        require(before_replay["cards"] == [("practice", "active")]
                and before_replay["reviews"] == before_replay["receipts"] == 1, before_replay)
        results[domain] = {"practice": practice, "reuse": verified, "held": declined, "replay": True}
    return results


def tool_report(name, reply):
    require(not reply.is_error, f"MCP tool {name} failed: {reply.content}")
    if isinstance(reply.structured_content, dict):
        return reply.structured_content
    for block in reply.content:
        if block.type == "text":
            try:
                value = json.loads(block.text)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    raise RuntimeError(f"MCP tool {name} did not return a JSON report")


async def exercise_mcp(package, workspace):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    require(cli(package, workspace, "setup-demo")["status"] == "ready", "Could not seed MCP demo")
    command, *flags = PYTHON
    wire = StdioServerParameters(command=command, cwd=package,
                                 args=[*flags, "-m", "release_v1.server", "--workspace", str(workspace)])
    results = {domain: {} for domain in DOMAINS}
    pids, tools, calls = [], [], []
    for phase in ("practice", "reuse"):
        phase_pids = set()
        async with asyncio.timeout(45):
            async with stdio_client(wire) as (reader, writer):
                async with ClientSession(reader, writer, read_timeout_seconds=15) as session:
                    await session.initialize()
                    tools = sorted(tool.name for tool in (await session.list_tools()).tools)
                    require(set(tools) == TOOLS, f"Unexpected tools: {tools}")

                    async def call(name, domain, **arguments):
                        reply = await session.call_tool(name, {"domain": domain, "business": "demo", **arguments})
                        value = tool_report(name, reply)
                        pid = value.get("server_pid")
                        require(type(pid) is int and pid > 0, f"Missing server process ID from {name}")
                        phase_pids.add(pid)
                        calls.append({"tool": name, "phase": phase, "domain": domain})
                        return value

                    for domain in DOMAINS:
                        delivery = await call("process_delivery", domain, delivery=phase)
                        if phase == "practice":
                            verify_candidate(delivery)
                            review = await call("review_candidate", domain, candidate_id="practice",
                                                review_delivery="review")
                            verify_review(review)
                        else:
                            verify_reuse(delivery)
                            verify_explanation(await call("explain_delivery", domain, delivery="reuse"))
                        results[domain][phase] = verify(package, workspace, domain, phase)

        require(len(phase_pids) == 1, f"Expected one server per MCP phase, got {phase_pids}")
        pids.extend(phase_pids)
    require(pids[0] != pids[1], "Both MCP phases unexpectedly used the same process")
    return {"sdk": version("mcp"), "tools": tools, "restarted_server": True,
            "server_processes": pids, "calls": calls, "domains": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, default=Path(__file__).resolve().parents[1],
                        help="Repository root, unpacked release directory or release ZIP")
    parser.add_argument("--mcp", action="store_true", help="Verify two local MCP stdio sessions")
    parser.add_argument("--report", type=Path, help="Write the JSON result to this path")
    args = parser.parse_args()

    with TemporaryDirectory(prefix="proofroutine smoke ") as scratch:
        root = Path(scratch).resolve()
        package, archive_hash = prepare_package(args.package.resolve(strict=True), root)
        require((package / "release_v1/server.py").is_file(), "Expected a standalone release at the package root")
        report = {"status": "pass", "package_sha256": archive_hash, "python": sys.version.split()[0],
                  "cli": exercise_cli(package, root / "CLI workspace")}
        if args.mcp:
            report["mcp"] = asyncio.run(exercise_mcp(package, root / "MCP workspace"))

    document = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(document, encoding="utf-8")
    print(document, end="")


if __name__ == "__main__":
    main()
