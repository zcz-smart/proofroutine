"""Check a few real CSV records against independent orders before the first full read."""

import csv
from bisect import bisect_left
from dataclasses import dataclass
from io import StringIO

from field_checks.checker import HEADERS
from longitudinal.cases import DELIMITERS
from mixed_formats.buyer import order_projection
from workflow_study.engine import MARKER, ROLE, tokens
from workflow_study.routing import base_plans, resolved, section_plan


SAMPLE_ROWS = 3
MAX_LINE_BYTES = 16 * 1024
MAX_PREFIX_BYTES = 32 * 1024
MAX_PREFIX_RECORDS = 64
FLAT_ENCODINGS = {"utf-8", "big5", "gb18030"}


@dataclass
class ProbeDecision:
    status: str
    preferred: str | None
    trace: dict

    def public(self):
        return {"status": self.status, "preferred": self.preferred, **self.trace}


class Sample:
    def __init__(self, raw, encoding, delimiter, trace):
        self.raw, self.encoding, self.delimiter, self.trace = raw, encoding, delimiter, trace

    def find(self, needle, start, end, *, reverse=False):
        method = self.raw.rfind if reverse else self.raw.find
        found = method(needle, start, end)
        # Logical search span, including unsuccessful searches. Searches can overlap.
        span = end - start if found < 0 else (end - found if reverse else found + len(needle) - start)
        self.trace["byte_search_span"] += span
        return found

    def line(self, start, end):
        stop = self.find(b"\n", start, min(end, start + MAX_LINE_BYTES))
        if stop < 0 and end - start > MAX_LINE_BYTES:
            raise ValueError("oversized_line")
        stop = stop + 1 if stop >= 0 else end
        self.trace["bytes_decoded"] += stop - start
        text = self.raw[start:stop].decode(self.encoding)
        reader = csv.reader(StringIO(text, newline=""), delimiter=self.delimiter, strict=True)
        row = next(reader, None)
        if row is None or next(reader, None) is not None:
            raise ValueError("unexpected_line_boundary")
        self.trace["parsed_records"] += 1
        return tuple(row), stop

    def flat(self, sections):
        # The quote scan establishes that physical newlines are record boundaries.
        # Markers and headers are checked from the bytes, never from fixture offsets.
        cursor, end = 0, len(self.raw)
        samples = {}
        for number, section in enumerate(sections):
            role = section["role"]
            marker, cursor = self.line(cursor, end)
            if not (1 <= len(marker) <= 2 and marker[0] == MARKER + role):
                raise ValueError("unconfirmed_marker")
            header, data_start = self.line(cursor, end)
            if header != HEADERS:
                raise ValueError("unconfirmed_header")
            if number < len(sections) - 1:
                match = self.find(b"\n@section:", data_start, end)
                if match < 0:
                    raise ValueError("missing_section_boundary")
                cursor = match + 1
            else:
                cursor = end
            if section["records"] < SAMPLE_ROWS or data_start >= cursor:
                raise ValueError("too_few_rows")
            last = cursor - 1 if self.raw[cursor-1:cursor] == b"\n" else cursor
            mid = (data_start + last) // 2
            starts = [data_start]
            for anchor in (mid, last):
                prev = self.find(b"\n", data_start, anchor, reverse=True)
                starts.append(prev + 1 if prev >= 0 else data_start)
            if len(set(starts)) != SAMPLE_ROWS:
                raise ValueError("overlapping_sample")
            samples[role] = [(pos, self.line(pos, cursor)[0]) for pos in starts]
        return samples

    def quoted(self, roles):
        # Seek-free fallback for quoted or multiline CSV. Never interpret a marker
        # in the middle of a quoted field. Missing coverage yields no preference.
        buf = self.raw[:MAX_PREFIX_BYTES]
        if len(buf) < len(self.raw):
            stop = self.find(b"\n", 0, len(buf), reverse=True)
            if stop < 0:
                raise ValueError("truncated_prefix")
            buf = buf[:stop + 1]
        self.trace["bytes_decoded"] += len(buf)
        reader = csv.reader(StringIO(buf.decode(self.encoding), newline=""), delimiter=self.delimiter, strict=True)
        samples = {role: [] for role in roles}
        role, in_rows = None, False
        for index in range(MAX_PREFIX_RECORDS):
            value = next(reader, None)
            if value is None:
                break
            row = tuple(value)
            self.trace["parsed_records"] += 1
            if 1 <= len(row) <= 2 and row[0].startswith(MARKER) and ROLE.fullmatch(row[0][len(MARKER):]):
                role, in_rows = row[0][len(MARKER):], False
            elif row == HEADERS:
                if in_rows:
                    role = None
                in_rows = True
            elif in_rows and role in samples and len(samples[role]) < SAMPLE_ROWS:
                samples[role].append((index, row))
                if all(len(rows) == SAMPLE_ROWS for rows in samples.values()):
                    break
        return samples


def compare(role, samples, buyer, trace):
    entries, matches, ids = [], [], set()
    for pos, row in samples:
        trace["checked_rows"] += 1
        if len(row) != len(HEADERS) or not row[0] or row[0] in ids:
            status = "uncertain"
        else:
            ids.add(row[0])
            trace["buyer_lookups"] += 1
            # orders_for() and order_projection() both guarantee sorted order IDs.
            # No per-file dict or hidden order index is built by this intervention.
            ix = bisect_left(buyer, (row[0],))
            if ix == len(buyer) or buyer[ix][0] != row[0]:
                status = "mismatch"
            elif ix + 1 < len(buyer) and buyer[ix + 1][0] == row[0]:
                status = "uncertain"
            else:
                status = "match" if order_projection((row,))[0] == buyer[ix] else "mismatch"
        matches.append(status)
        entries.append({"position": pos, "order_id": row[0] if row else None, "status": status})
    if len(matches) != SAMPLE_ROWS or "uncertain" in matches:
        verdict = "inconclusive"
    else:
        verdict = "mismatch" if "mismatch" in matches else "pass"
    trace["roles"][role] = {"verdict": verdict, "rows": entries}
    return verdict


def probe(raw, observation, buyer, old_plan):
    """Return the first full-read preference. All final decisions use the original full validator."""
    trace = {"mode": "none", "reason": "", "checked_rows": 0, "parsed_records": 0,
             "bytes_decoded": 0, "byte_search_span": 0, "buyer_lookups": 0, "roles": {}}

    def result(status, reason, preferred=None):
        trace["reason"] = reason
        return ProbeDecision(status, preferred, trace)

    if not old_plan:
        return result("no_card", "no_preference")
    if not buyer:
        return result("inconclusive", "no_buyer_orders")
    try:
        parts = tokens(old_plan)
        setting = observation["format_hint"]
        encoding, separator, skip = setting.split("+")
        if len(parts) != 5 or resolved(old_plan, observation).split("|")[0] != "read:" + setting:
            return result("inconclusive", "unsupported_card")
        sections = observation["sections"]
        roles = [s["role"] for s in sections]
        target = parts[2][len("select:"):]
        menu = base_plans(observation)
        if (encoding not in FLAT_ENCODINGS or skip != "0" or len(roles) != 2 or len(set(roles)) != 2
                or target not in roles or any(section_plan(r) not in menu for r in roles)):
            return result("inconclusive", "unsupported_layout")
        sampler = Sample(raw, encoding, DELIMITERS[separator], trace)
        if sampler.find(b'"', 0, len(raw)) < 0:
            trace["mode"] = "flat_byte_offsets"
            samples = sampler.flat(sections)
        else:
            trace["mode"] = "quoted_prefix_record_indices"
            samples = sampler.quoted(roles)
        verdicts = {role: compare(role, samples[role], buyer, trace) for role in roles}
        other = next(role for role in roles if role != target)
        if verdicts[target] == "pass" and verdicts[other] == "mismatch":
            return result("pass", "only_old_supported", old_plan)
        if verdicts[target] == "mismatch" and verdicts[other] == "pass":
            return result("mismatch", "only_other_supported", section_plan(other))
        return result("inconclusive", "no_unique_supported_section")
    except (KeyError, ValueError, csv.Error):
        return result("inconclusive", "unreadable_sample")
