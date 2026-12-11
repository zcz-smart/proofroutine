"""Independent checker for the v1.0 synthetic CSV and filing examples."""

import argparse
import csv
from hashlib import file_digest
import json
from os.path import lexists
from pathlib import Path


MANIFEST = Path(__file__).with_name("expected.json")


def verify_csv(destination, expected):
    if not destination.is_file() or destination.is_symlink():
        raise ValueError("Expected one regular CSV file")
    with destination.open(encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle, strict=True)
        if next(reader, None) != expected["header"]:
            raise ValueError("CSV header does not match")
        rows = list(reader)
    if len(rows) != len(expected["rows"]):
        raise ValueError(f"Expected {len(expected['rows'])} CSV rows, found {len(rows)}")
    for index, (actual, reference) in enumerate(zip(rows, expected["rows"]), 2):
        if actual != reference:
            raise ValueError(f"CSV row {index} does not match")
    return {"rows": len(rows)}


def verify_filing(destination, expected):
    if not destination.is_dir() or destination.is_symlink() or destination.is_junction():
        raise ValueError("Expected one regular archive directory")
    files = {}
    directories = set()
    for path in destination.rglob("*"):
        relative = path.relative_to(destination).as_posix()
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"Unexpected link in archive: {relative}")
        if path.is_dir():
            directories.add(relative)
        elif path.is_file():
            with path.open("rb") as handle:
                files[relative] = file_digest(handle, "sha256").hexdigest()
        else:
            raise ValueError(f"Unexpected archive entry: {relative}")
    if directories != set(expected["directories"]):
        raise ValueError("Archive directories do not match")
    if files.keys() != expected["files"].keys():
        raise ValueError("Archive file paths do not match")
    for relative, digest in files.items():
        if digest != expected["files"][relative]:
            raise ValueError(f"Archive file bytes do not match: {relative}")
    return {"files": len(files)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    expected = json.loads(MANIFEST.read_text(encoding="utf-8"))
    parser.add_argument("domain", choices=sorted(expected))
    parser.add_argument("case")
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    cases = expected[args.domain]
    if args.case not in cases:
        parser.error(f"unknown {args.domain} case: {args.case}")
    case = cases[args.case]
    report = {"domain": args.domain, "case": args.case, "expected_status": case["status"]}
    try:
        if case["status"] == "held":
            if lexists(args.destination):
                raise ValueError("Held case unexpectedly published a destination")
            detail = {"published": False}
        else:
            verify = verify_csv if args.domain == "csv" else verify_filing
            detail = verify(args.destination, case)
    except (OSError, ValueError, csv.Error) as error:
        print(json.dumps({**report, "ok": False, "error": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps({**report, "ok": True, **detail}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
