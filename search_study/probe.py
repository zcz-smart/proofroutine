"""Shared full routing and six-row buyer checks for variable section menus."""

import csv
from dataclasses import dataclass

from drift_probe.guard import FLAT_ENCODINGS, SAMPLE_ROWS, Sample, compare
from field_checks.checker import HEADERS
from longitudinal.cases import DELIMITERS
from workflow_study.engine import MARKER, ROLE, Result
from workflow_study.routing import MERGE, PREFERRED, Routed, section_plan, try_plans


def candidate_plans(observation):
    """All single-section reads, in the fixed program's ordinary priority order."""
    roles = tuple(dict.fromkeys(section["role"] for section in observation["sections"]))
    if not all(ROLE.fullmatch(role) for role in roles):
        raise ValueError("invalid_section_role")
    ordered = [role for role in PREFERRED if role in roles]
    ordered.extend(role for role in roles if role not in PREFERRED)
    return tuple(section_plan(role) for role in ordered)


def checked_menu(observation, ranked):
    ranked = tuple(ranked)
    menu = candidate_plans(observation)
    if len(ranked) != len(menu) or set(ranked) != set(menu):
        raise ValueError("ranking_must_permute_entire_section_menu")
    return ranked


def full_route(task, ranked):
    """Try real full validators until they accept, hold, or exhaust the common fallback."""
    ranked = checked_menu(task._observation, ranked)
    if task.buyer is None:
        return Routed(Result("held", ("buyer_unavailable",)), (), "buyer_unavailable")
    # MERGE is an extra safety fallback, outside the N ranked single-section choices.
    # All attempts including MERGE use the task's existing byte-level full validator.
    return try_plans((*ranked, MERGE), task.execute)


@dataclass(frozen=True)
class ProbeDecision:
    order: tuple
    status: str
    trace: dict

    def public(self):
        return {"order": self.order, "status": self.status, **self.trace}


class PairSample(Sample):
    def selected_flat(self, sections, targets):
        """Follow raw markers; decode business rows only in the two requested sections."""
        samples = {}
        cursor, end = 0, len(self.raw)
        for index, section in enumerate(sections):
            role = section["role"]
            marker, cursor = self.line(cursor, end)
            if not (1 <= len(marker) <= 2 and marker[0] == MARKER + role):
                raise ValueError("unconfirmed_marker")
            header, data_start = self.line(cursor, end)
            if header != HEADERS:
                raise ValueError("unconfirmed_header")
            if index + 1 == len(sections):
                cursor = end
            else:
                boundary = self.find(b"\n@section:", data_start, end)
                if boundary < 0:
                    raise ValueError("missing_section_boundary")
                cursor = boundary + 1
            if role not in targets:
                continue
            if section["records"] < SAMPLE_ROWS or data_start >= cursor:
                raise ValueError("too_few_rows")
            # Seek to beginning, middle and end by byte position, without indexing rows.
            last = cursor - 1 if self.raw[cursor-1:cursor] == b"\n" else cursor
            positions = [data_start]
            for anchor in ((data_start + last) // 2, last):
                prev = self.find(b"\n", data_start, anchor, reverse=True)
                positions.append(max(data_start, prev + 1))
            if len(set(positions)) != SAMPLE_ROWS:
                raise ValueError("overlapping_sample")
            samples[role] = [(pos, self.line(pos, cursor)[0]) for pos in positions]
            if len(samples) == len(targets):
                return samples
        raise ValueError("missing_target_sections")


def check_pair(raw, observation, buyer, ranked):
    """Reorder only the top pair and only on unique positive and negative buyer evidence."""
    ranked = checked_menu(observation, ranked)
    trace = {"mode": "none", "reason": "", "checked_rows": 0, "parsed_records": 0,
             "bytes_decoded": 0, "byte_search_span": 0, "buyer_lookups": 0, "roles": {}}

    def decision(status, reason, ordering=ranked):
        trace["reason"] = reason
        return ProbeDecision(ordering, status, trace)

    if not buyer:
        return decision("inconclusive", "no_buyer_orders")
    sections = observation["sections"]
    role_for = {section_plan(section["role"]): section["role"] for section in sections}
    if len(ranked) < 2 or len(role_for) != len(sections):
        return decision("inconclusive", "unsupported_layout")
    first, second = (role_for[plan] for plan in ranked[:2])
    try:
        encoding, delimiter, skip = observation["format_hint"].split("+")
        if encoding not in FLAT_ENCODINGS or skip != "0":
            return decision("inconclusive", "unsupported_layout")
        sample = PairSample(raw, encoding, DELIMITERS[delimiter], trace)
        # Newlines are safe seek positions only after this charged whole-file quote check.
        if sample.find(b'"', 0, len(raw)) < 0:
            trace["mode"] = "flat_byte_offsets"
            rows = sample.selected_flat(sections, (first, second))
        else:
            trace["mode"] = "quoted_prefix_record_indices"
            rows = sample.quoted((first, second))
        first_verdict = compare(first, rows[first], buyer, trace)
        second_verdict = compare(second, rows[second], buyer, trace)
    except (KeyError, ValueError, csv.Error):
        return decision("inconclusive", "unreadable_sample")
    if (first_verdict, second_verdict) == ("pass", "mismatch"):
        return decision("confirmed", "only_first_supported")
    if (first_verdict, second_verdict) == ("mismatch", "pass"):
        return decision("swapped", "only_second_supported", (ranked[1], ranked[0], *ranked[2:]))
    return decision("inconclusive", "no_unique_supported_section")
