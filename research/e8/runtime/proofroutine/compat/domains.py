"""Selection sees only the observation. The host verifies real bytes before release."""

import csv
from dataclasses import dataclass
import json
from pathlib import PurePosixPath

from cross_domain.csv_domain import buyer_orders, HEADERS
from proofroutine.contracts import Contract, Operation, VERSION
from .legacy import v1, v11

CONTRACTS = {
    name: Contract(
        name,
        VERSION,
        (
            Operation("observe", 1, ("input",), "observation", "pure", "safe"),
            Operation("probe", 1, ("candidates",), "order", "pure", "safe"),
            Operation("execute", 1, ("plan",), "trial", "pure", "safe"),
            Operation("verify", 1, ("trial", "evidence"), "verdict", "pure", "safe"),
            Operation("stage", 1, ("trial",), "digest", "local", "same_key"),
            Operation("publish", 1, ("intent",), "confirmation", "local", "reconcile"),
        ),
    )
    for name in v1.DOMAINS
}


@dataclass(frozen=True, slots=True)
class Selection:
    observation: object
    ready: bool
    check: object = None


def terminal(domain, source, output, *, validated=None):
    """Reopen the product and independent evidence, including all unprobed rows."""
    v1._safe_node(output)
    if domain == "csv":
        buyer = buyer_orders((source / "buyer.json").read_bytes())
        with output.open(encoding="utf-8", newline="") as stream:
            rows = csv.reader(stream, strict=True)
            if tuple(next(rows, ())) != HEADERS or not buyer:
                return False
            actual = []
            for index, row in enumerate(rows):
                if len(row) != len(HEADERS):
                    return False
                if validated is not None and (index >= len(validated) or tuple(row) != validated[index]):
                    return False
                actual.append(tuple(row[i] for i in (0, 1, 4, 5, 6, 7, 8)))
        return (validated is None or len(actual) == len(validated)) and tuple(sorted(actual)) == buyer

    expected = json.loads((source / "manifest.json").read_bytes(), object_pairs_hook=v11.unique_object)
    if not isinstance(expected, dict) or not expected or not output.is_dir():
        return False
    folders = {str(p) for name in expected for p in PurePosixPath(name).parents if str(p) != "."}
    files, dirs = {}, set()
    for path in output.rglob("*"):
        v1._safe_node(path)
        name = path.relative_to(output).as_posix()
        if path.is_dir():
            dirs.add(name)
        elif path.is_file():
            files[name] = v1._file_hash(path)
        else:
            return False
    return files == expected and dirs == folders


def public(value):
    # Witness rows, predictions and raw buyer replies stay inside the verifier.
    if isinstance(value, dict):
        return {
            k: public(v)
            for k, v in value.items()
            if k not in {"buyer", "observed", "buyer_row", "predictions", "order_id", "row_data", "raw"}
        }
    if isinstance(value, (tuple, list)):
        return [public(x) for x in value]
    return value
