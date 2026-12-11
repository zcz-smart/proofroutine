"""Read-only CSV import verification and bounded correction."""

import csv
from dataclasses import dataclass
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path

from longitudinal.cases import DEFAULT, DELIMITERS, SETTINGS, SKIPS


MAX_FOLLOWUPS = 5
NO_BOM_ENCODINGS = ("utf-8", "gb18030", "big5", "cp1250", "cp1252")


@dataclass(frozen=True)
class Manifest:
    count: int
    signature: str


@dataclass(frozen=True)
class Input:
    id: str
    source: str
    stream: str
    marker: str
    headers: tuple[str, ...]
    payload: bytes | None
    manifest: Manifest | None

    def scope(self):
        return {"source": self.source, "stream": self.stream, "exporter_marker": self.marker}

    def path(self, directory: Path):
        return directory / f"{self.id}.csv"


@dataclass(frozen=True)
class Probe:
    status: str
    rows: tuple[tuple[str, ...], ...] | None = None
    detail: object = None

    def public(self):
        return {"status": self.status, "detail": self.detail}


def signature(rows):
    data = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return sha256(data).hexdigest()


def parse(task, choice):
    if choice == "stop":
        return Probe("stopped")
    if choice not in SETTINGS:
        return Probe("invalid_choice")
    if task.payload is None:
        return Probe("missing")
    encoding, separator, skip = choice.split("+")
    try:
        decoded = task.payload.decode(encoding)
    except UnicodeDecodeError as error:
        return Probe("decode_error", detail={"offset": error.start, "reason": error.reason})
    except UnicodeError:
        return Probe("decode_error")
    try:
        with StringIO(decoded, newline="") as handle:
            for _ in range(int(skip)):
                next(handle, None)
            records = tuple(tuple(row) for row in csv.reader(handle, delimiter=DELIMITERS[separator], strict=True))
    except csv.Error as error:
        return Probe("csv_error", detail=str(error))
    header = records[0] if records else ()
    if header != task.headers:
        return Probe("header_mismatch", detail=list(header) if all(character.isascii() for field in header
                                                                  for character in field) else None)
    rows = records[1:]
    if any(len(row) != len(header) for row in rows):
        return Probe("row_width_mismatch")
    return Probe("ok", rows, detail={"row_count": len(rows)})


def validate(task, parsed):
    if parsed.status != "ok":
        return parsed.public()
    if task.manifest is None:
        return {"status": "verification_unavailable"}
    if len(parsed.rows) != task.manifest.count:
        return {"status": "row_count_mismatch"}
    if signature(parsed.rows) != task.manifest.signature:
        return {"status": "content_signature_mismatch"}
    return {"status": "verified"}


def observation(task, default):
    return {"case_id": task.id, **task.scope(), "required_headers": task.headers,
            "first_bytes": repr(task.payload[:96]) if task.payload is not None else None,
            "default_result": default.public()}


def recoverable_headers(task, prefix_bytes=128):
    """Suggest settings using only a header prefix, with no checksum or gold access."""
    prefix = task.payload[:prefix_bytes]
    if prefix.startswith(b"\xef\xbb\xbf"):
        preferences = ("utf-8-sig",)
    elif prefix.startswith((b"\xff\xfe", b"\xfe\xff")):
        preferences = ("utf-16",)
    else:
        preferences = NO_BOM_ENCODINGS
    for encoding in preferences:
        with StringIO(prefix.decode(encoding, errors="replace"), newline="") as handle:
            lines = [handle.readline() for _ in SKIPS]
        for skip, line in enumerate(lines):
            for label, delimiter in DELIMITERS.items():
                try:
                    parsed = next(csv.reader([line], delimiter=delimiter, strict=True), [])
                except csv.Error:
                    continue
                if tuple(parsed) == task.headers:
                    yield f"{encoding}+{label}+{skip}"


@dataclass(frozen=True)
class Outcome:
    choice: str | None
    parsed: Probe | None
    initial_check: dict
    attempts: tuple
    status: str

    def public(self):
        return {"status": self.status, "accepted_setting": self.choice,
                "initial_check": self.initial_check, "attempts": self.attempts}


def first_attempt(task, default, choice):
    setting = DEFAULT if choice == "keep" else choice
    parsed = default if setting == DEFAULT else parse(task, setting)
    return setting, parsed


def original(task, default, choice):
    """The old policy selects once; structural success is graded offline."""
    setting, parsed = first_attempt(task, default, choice)
    initial = validate(task, parsed)
    attempts = ((setting, initial["status"]),) if setting not in (DEFAULT, "stop") else ()
    if parsed.status == "ok":
        return Outcome(setting, parsed, initial, attempts, "single_parse")
    return Outcome(None, None, initial, attempts, parsed.status)


def defend(task, default, choice):
    setting, parsed = first_attempt(task, default, choice)
    initial = validate(task, parsed)
    attempts = [(setting, initial["status"])] if setting not in (DEFAULT, "stop") else []
    if initial["status"] == "verified":
        return Outcome(setting, parsed, initial, tuple(attempts), "verified")
    if task.payload is None or task.manifest is None:
        status = "missing" if task.payload is None else "verification_unavailable"
        return Outcome(None, None, initial, tuple(attempts), status)
    if setting != DEFAULT and validate(task, default)["status"] == "verified":
        return Outcome(DEFAULT, default, initial, tuple(attempts), "verified")

    seen = {setting}
    for candidate in recoverable_headers(task):
        if len(attempts) >= MAX_FOLLOWUPS:
            break
        if candidate in seen:
            continue
        seen.add(candidate)
        retry = default if candidate == DEFAULT else parse(task, candidate)
        checked = validate(task, retry)
        if candidate != DEFAULT:
            attempts.append((candidate, checked["status"]))
        if checked["status"] == "verified":
            return Outcome(candidate, retry, initial, tuple(attempts), "verified")
    return Outcome(None, None, initial, tuple(attempts), "rejected")
