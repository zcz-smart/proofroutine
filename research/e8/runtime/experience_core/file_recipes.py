"""Bounded, composable operations for the two document intake adapters."""

from decimal import Decimal, InvalidOperation
from itertools import product
import re
from xml.etree import ElementTree


STAGES = {
    "calendar": (("physical_lines", "join_continuations", "trim_continuations"),
                 ("first_colon", "colon_outside_quotes"), ("preserve_text", "decode_text_escapes")),
    "coordinates": (("unqualified", "local_names", "document_namespace"),
                    ("waypoints_only", "scan_descendants", "document_point_paths"), ("keep_coordinate_text", "six_decimals")),
}
LEGACY = {domain: [step[0] for step in stages] for domain, stages in STAGES.items()}
MOVES = {
    "physical_lines": "Use physical lines as delivered.",
    "join_continuations": "If a line begins with a space or tab, append it to the previous line, removing one initial character.",
    "trim_continuations": "Append continuation lines after removing all leading spaces and tabs.",
    "first_colon": "Split a property at its first colon.",
    "colon_outside_quotes": "Find the value separator without treating colons inside quoted parameters as separators.",
    "preserve_text": "Keep the field text exactly as read.",
    "decode_text_escapes": "Decode backslash escapes for comma, semicolon, newline, and backslash in TEXT fields.",
    "unqualified": "Match bare XML element tags only.",
    "local_names": "Match a tag by its local name, ignoring the namespace.",
    "document_namespace": "Only accept tags in the same namespace as the root element.",
    "waypoints_only": "Select just direct waypoint children of the root.",
    "scan_descendants": "Find matching names anywhere below the root.",
    "document_point_paths": "Use root/waypoint, root/route/routepoint, and root/track/segment/trackpoint paths.",
    "keep_coordinate_text": "Keep latitude and longitude attributes as they appear.",
    "six_decimals": "Format latitude and longitude in fixed six-decimal notation.",
}


def valid_plan(domain, plan):
    stages = STAGES[domain]
    return isinstance(plan, list) and len(plan) == len(stages) and all(op in step for op, step in zip(plan, stages, strict=True))


def all_plans(domain):
    return (list(candidate) for candidate in product(*STAGES[domain]))


def calendar_fields(raw, plan, fields=("SUMMARY", "DESCRIPTION")):
    fold, separator, text = plan
    lines = []
    for line in raw.decode("utf-8-sig").splitlines():
        if lines and fold != "physical_lines" and line.startswith((" ", "\t")):
            lines[-1] += line[1:] if fold == "join_continuations" else line.lstrip(" \t")
        else:
            lines.append(line)
    scope, events = [], []
    for line in lines:
        if separator == "colon_outside_quotes":
            match = re.match(r'((?:[^\":]|"[^\"]*")*):(.*)', line)
            if not match:
                continue
            key, value = match.groups()
        else:
            key, mark, value = line.partition(":")
            if not mark:
                continue
        name = key.split(";", 1)[0].strip().upper()
        if name == "BEGIN":
            scope.append(value.strip().upper())
            if scope == ["VCALENDAR", "VEVENT"]:
                events.append({field.lower(): "" for field in fields})
        elif name == "END":
            if not scope or scope.pop() != value.strip().upper():
                return None
        elif scope == ["VCALENDAR", "VEVENT"] and name in fields:
            if text == "decode_text_escapes" and name in ("SUMMARY", "DESCRIPTION"):
                value = re.sub(r"\\([,;\\nN])", lambda match: "\n" if match[1].lower() == "n" else match[1], value)
            events[-1][name.lower()] = value
    return events if not scope else None


def gpx_tree(raw):
    text = raw.decode("utf-8-sig")
    if "\x00" in text or "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        return None
    root = ElementTree.fromstring(text)
    prefix, _, base = root.tag.rpartition("}")
    if base != "gpx" or prefix not in ("", "{http://www.topografix.com/GPX/1/0", "{http://www.topografix.com/GPX/1/1"):
        return None
    return root, prefix + "}" if prefix else ""


def _coordinates(raw, plan):
    qualifier, search, numbers = plan
    tree = gpx_tree(raw)
    if tree is None:
        return None
    root, namespace = tree

    def matches(node, name):
        if qualifier == "local_names":
            return node.tag.rsplit("}", 1)[-1] == name
        return node.tag == (namespace + name if qualifier == "document_namespace" else name)

    def walk(path):
        nodes = [root]
        for label in path:
            nodes = [child for node in nodes for child in node if matches(child, label)]
        return nodes

    paths = {"waypoint": ("wpt",), "routepoint": ("rte", "rtept"), "trackpoint": ("trk", "trkseg", "trkpt")}
    results = {}
    for name, path in paths.items():
        if search == "waypoints_only" and name != "waypoint":
            nodes = []
        elif search == "scan_descendants":
            nodes = [item for item in root.iter() if matches(item, path[-1])]
        else:
            nodes = walk(path)
        points = []
        for item in nodes[:4]:
            lat, lon = item.attrib["lat"], item.attrib["lon"]
            lat_value, lon_value = Decimal(lat), Decimal(lon)
            if not lat_value.is_finite() or not lon_value.is_finite() or abs(lat_value) > 90 or abs(lon_value) > 180:
                return None
            label = next((child.text or "" for child in item if matches(child, "name")), "")
            points.append([format(lat_value, ".6f"), format(lon_value, ".6f"), label] if numbers == "six_decimals" else [lat, lon, label])
        results[name] = points
    return results


def execute(domain, raw, plan):
    if not valid_plan(domain, plan) or len(raw) > 512_000:
        return None
    try:
        return calendar_fields(raw, plan) if domain == "calendar" else _coordinates(raw, plan)
    except (UnicodeError, ElementTree.ParseError, KeyError, InvalidOperation):
        return None
