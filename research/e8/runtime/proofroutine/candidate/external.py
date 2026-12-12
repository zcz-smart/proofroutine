"""Check completeness and binding. Independent judgment is never inferred from a form."""

from hashlib import sha256
from pathlib import Path
import json
import sys

STEPS = (
    "proposal",
    "positive",
    "near",
    "old",
    "freeze",
    "restart",
    "reuse",
    "pause",
    "revalidate",
    "recover",
)


def audit(record, package):
    gaps = []
    if record.get("package_sha256") != sha256(Path(package).read_bytes()).hexdigest():
        gaps.append("package")
    if (
        not record.get("participant")
        or record.get("participant") == record.get("reviewer")
        or not record.get("reviewer")
    ):
        gaps.append("independent people")
    for field in ("holdout", "authorization", "review_record", "environment"):
        if not record.get(field):
            gaps.append(field)
    for field in ("no_core_changes", "no_hidden_tools", "no_answers", "independent"):
        if record.get(field) is not True:
            gaps.append(field)
    for field in ("help", "manual", "failures", "changes"):
        if not isinstance(record.get(field), list):
            gaps.append(field)
    trace = record.get("steps", [])
    minutes = 0
    if [s.get("name") for s in trace] != list(STEPS):
        gaps.append("trace")
    for item in trace:
        if not item.get("artifact") or item.get("passed") is not True:
            gaps.append(item.get("name"))
        n = item.get("minutes")
        if type(n) != int or n < 0:
            gaps.append("minutes")
        else:
            minutes += n
    if not minutes or minutes != record.get("minutes"):
        gaps.append("total time")
    return dict(
        status="pending" if gaps else "ready-for-independent-review", gaps=gaps, minutes=minutes or None
    )


if __name__ == "__main__":
    print(json.dumps(audit(json.loads(Path(sys.argv[1]).read_bytes()), sys.argv[2])))
