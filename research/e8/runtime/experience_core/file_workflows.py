"""Compose registered document operations in a typed, bounded pipeline."""

from collections import defaultdict
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from itertools import pairwise
from xml.etree import ElementTree

from .calendar_terminal_step import exact_terminal_typo
from .file_recipes import calendar_fields, gpx_tree, execute as direct
from .gpx_totals_step import elevation_totals


EDIT = ("calendar", "coordinates")
MAX_STEPS = 6
FIELDS = ("UID", "RECURRENCE-ID", "SEQUENCE", "STATUS", "DTSTART", "SUMMARY")


def _ics(raw):
    return calendar_fields(raw, ("join_continuations", "colon_outside_quotes", "decode_text_escapes"), FIELDS)


def detached(rows):
    return [row for row in rows if row["recurrence-id"]]


def current_rows(rows, keyed):
    groups = defaultdict(list)
    for row in rows:
        if not row["uid"]:
            return None
        version = int(row["sequence"] or 0)
        if version < 0:
            return None
        groups[keyed(row)].append((version, row))
    winners = []
    for matches in groups.values():
        highest = max(version for version, _ in matches)
        best = [row for version, row in matches if version == highest]
        if any(row != best[0] for row in best[1:]):
            return None
        winners.append(best[0])
    return winners


def occurrence_csv(rows):
    return {"occurrences": sorted([[row[k] for k in ("uid", "recurrence-id", "dtstart", "summary")] for row in rows])}


def _track(raw):
    tree = gpx_tree(raw)
    if tree is None:
        return None
    root, prefix = tree
    segments = []
    for track in root.findall(prefix + "trk"):
        for segment in track.findall(prefix + "trkseg"):
            points = []
            for point in segment.findall(prefix + "trkpt"):
                value = point.findtext(prefix + "ele")
                height = Decimal(value) if value and value.strip() else None
                if height is not None and not height.is_finite():
                    return None
                points.append(height)
            segments.append(points)
    return segments


def positive_gains(pairs):
    return sum((max(right - left, Decimal(0)) for left, right in pairs), Decimal(0))


OPS = {
    "read_event_fields": ("calendar", "events", _ics, "Read unfolded, quoted, top-level calendar event fields."),
    "detached_only": ("events", "events", detached, "Keep records that name an original occurrence (RECURRENCE-ID)."),
    "by_uid": ("events", "events", lambda r: current_rows(r, lambda x: x["uid"]), "Choose greatest sequence per UID; conflicting ties are unresolved."),
    "by_occurrence": ("events", "events", lambda r: current_rows(r, lambda x: (x["uid"], x["recurrence-id"])),
                      "Choose greatest sequence per (UID, RECURRENCE-ID); conflicting ties are unresolved."),
    "without_cancelled": ("events", "events", lambda r: [x for x in r if x["status"].upper() != "CANCELLED"], "Remove cancelled records."),
    "occurrence_report": ("events", "report", occurrence_csv, "Emit the canonical sorted occurrence report."),
    "read_track_segments": ("coordinates", "segments", _track, "Read elevation values by core GPX track segment; a missing height remains missing."),
    "join_segments": ("segments", "segments", lambda rows: [[x for row in rows for x in row]], "Join segments into one continuous stream."),
    "drop_missing_points": ("segments", "segments", lambda rows: [[x for x in row if x is not None] for row in rows],
                            "Remove missing point heights before testing adjacency."),
    "pair_neighbours": ("segments", "pairs", lambda rows: [pair for row in rows for pair in pairwise(row)], "Form adjacent pairs within each segment."),
    "treat_missing_as_zero": ("pairs", "numbers", lambda rows: [(a or Decimal(0), b or Decimal(0)) for a, b in rows], "Replace unknown height by 0."),
    "drop_incomplete_pairs": ("pairs", "numbers", lambda rows: [(a, b) for a, b in rows if a is not None and b is not None],
                              "Drop each pair with an unknown endpoint; never bridge the missing point."),
    "gain_report": ("numbers", "report", lambda rows: {"gain_m": format(positive_gains(rows), ".3f")}, "Sum positive elevation changes only."),
    "variation_report": ("numbers", "report", lambda rows: {"gain_m": format(sum((abs(b - a) for a, b in rows), Decimal(0)), ".3f")},
                         "Sum the absolute elevation variation."),
    "repair_exact_terminal_marker": ("calendar", "calendar", exact_terminal_typo,
                                     "Repair only a sole final END:VCALENDARD marker in a single calendar."),
    "ascent_descent_report": ("numbers", "report", elevation_totals,
                              "Report positive ascent and absolute descent separately in metres."),
}


def valid_workflow(domain, plan):
    if (not isinstance(plan, dict) or set(plan) != {"kind", "steps"} or plan["kind"] != "composed/v1"
            or not isinstance(plan["steps"], list) or not 1 <= len(plan["steps"]) <= MAX_STEPS
            or not all(isinstance(key, str) and key in OPS for key in plan["steps"]) or len(set(plan["steps"])) != len(plan["steps"])):
        return False
    current = domain
    for name in plan["steps"]:
        source, target, *_ = OPS[name]
        if source != current:
            return False
        current = target
    return current == "report"


def workflows(domain, *, excluded=()):
    def expand(kind, path):
        if kind == "report":
            yield {"kind": "composed/v1", "steps": list(path)}
        elif len(path) < MAX_STEPS:
            for name, (source, target, *_) in OPS.items():
                if source == kind and name not in path and name not in excluded:
                    yield from expand(target, (*path, name))

    return list(expand(domain, ()))


def execute(domain, raw, plan):
    if not isinstance(plan, dict):
        return direct(domain, raw, plan)
    return runner(domain, raw)(plan)


def runner(domain, raw):
    """Reuse common prefixes while searching one original; never share across orders."""
    @lru_cache(maxsize=128)
    def walk(path):
        if not path:
            return raw
        before = walk(path[:-1])
        if before is None:
            return None
        try:
            return OPS[path[-1]][2](before)
        except (UnicodeError, ElementTree.ParseError, ValueError, InvalidOperation, KeyError):
            return None

    def run(plan):
        if len(raw) <= 512_000 and valid_workflow(domain, plan):
            return walk(tuple(plan["steps"]))
        return None

    return run
