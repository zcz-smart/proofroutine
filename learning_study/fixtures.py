"""Blind, matched CSV and JSON streams with independent order records."""

import csv
from io import StringIO
import json
from random import Random

from field_checks.checker import HEADERS
from guarded.checker import Input
from longitudinal.cases import DELIMITERS
from mixed_formats.buyer import order_projection
from mixed_formats.fixtures import Truth


ROW_COUNT = 18
CSV_OLD = "gb18030+pipe+0"
CSV_ALT = "big5+pipe+0"
CSV_NEW = "big5+tab+2"
JSON_OLD = "orders/flat"
JSON_NEW = "records/nested"
CSV_PRESETS = (CSV_OLD, CSV_ALT, CSV_NEW)
JSON_PRESETS = ("preview/flat", "archive/flat", JSON_OLD, JSON_NEW)


def fake_quantity(rows, index=0):
    changed = [list(row) for row in rows]
    changed[index][5], changed[index][7] = "9", "40.50"
    return tuple(tuple(row) for row in changed)


def dump_csv(rows, setting):
    charset, separator, skip = setting.split("+")
    file = StringIO(newline="")
    file.writelines(("# Supplier quantities export\r\n", "# Transport batch\r\n")[:int(skip)])
    writer = csv.writer(file, delimiter=DELIMITERS[separator], lineterminator="\r\n")
    writer.writerow(HEADERS)
    writer.writerows(rows)
    return file.getvalue().encode(charset)


def document_rows(rows, shape):
    if shape == "flat":
        return [dict(zip(HEADERS, row, strict=True)) for row in rows]
    return [{"identity": {"order_id": row[0], "sku": row[4]},
             "destination": {"location_id": row[1], "location": row[2], "country": row[3]},
             "charge": {"quantity": row[5], "unit_price": row[6], "line_total": row[7], "currency": row[8]},
             "notes": row[9]} for row in rows]


def dump_json(rows, choice, scenario):
    main, form = choice.split("/")
    if scenario == "ambiguous":
        alternative = tuple((*row[:-1], f"{row[-1]} alternate") for row in rows)
    elif scenario == "coherent":
        alternative = rows
    else:
        alternative = fake_quantity(fake_quantity(rows), 1)
    others = [key for key in ("preview", "archive", "orders", "records") if key != main]
    doc = {key: document_rows(alternative, "nested" if key == "records" else "flat") for key in others}
    doc[main] = document_rows(rows, form)
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def make(kind, number, code, scenario, layout, *, covered=False, late=False, free_text=False,
         wrong=False, stale_directory=False):
    case_id = f"{'C' if kind == 'csv' else 'J'}{number:02d}-{code}"
    chinese = "宜蘭站" if layout.startswith("big5") else "宜兰站"
    expected = []
    for index in range(1, ROW_COUNT + 1):
        use_site = not free_text and not (late and index <= 8)
        loc, name, country, currency = ("M17", chinese, "TW", "TWD") if use_site else (
            "TEMP", "Ad hoc dock", "US", "USD")
        if stale_directory:
            name = "宜蘭新站" if layout.startswith("big5") else "宜兰新站"
        qty = index % 5 + 2
        cents = qty * 450
        note = f"crate {number}/{index} " + "x" * 115
        if free_text and index == 11:
            note += " 中文"
        if index == 3 and use_site:
            note += ' | marked "checked"'
        expected.append((f"{case_id}-{index:02d}", loc, name, country, "BX12", str(qty), "4.50",
                         f"{cents//100}.{cents%100:02d}", currency, note))
    rows = tuple(expected)
    wire = rows
    if scenario == "coherent":
        wire = fake_quantity(rows, ROW_COUNT - 1)
    elif wrong:
        row = rows[-1]
        wire = (*rows[:-1], (*row[:2], "Unlisted depot", *row[3:]))
    payload = dump_csv(wire, layout) if kind == "csv" else dump_json(wire, layout, scenario)
    return (Input(case_id, "meridian", "daily", "M1" if kind == "csv" else "J1", HEADERS, payload, None),
            Truth(scenario, not wrong and scenario != "coherent", rows, layout, None),
            order_projection(rows) if covered else None)


def calibration():
    return [make("json", 0, "A", "calibration", JSON_OLD, covered=True),
            make("json", 0, "B", "calibration", JSON_OLD, covered=True)]


def batch(kind, number):
    i = number - 1
    old, alternate, new = (CSV_OLD, CSV_ALT, CSV_NEW) if kind == "csv" else (JSON_OLD, JSON_OLD, JSON_NEW)
    layout = (old, new, new, old, new, old)[i]
    mixture = (alternate, old, old, alternate, alternate, new)[i]
    cases = [
        make(kind, number, "A", "shift_return", layout, covered=True),
        make(kind, number, "B", "stable_old", alternate, covered=True),
        make(kind, number, "C", "mixed_stream", mixture, covered=True),
        make(kind, number, "D", "ambiguous", old, covered=number % 2 == 0, free_text=True),
        make(kind, number, "E", "late_invalid", new if number in (3, 5) else old, covered=True, wrong=True),
        make(kind, number, "F", "coherent", old, covered=number % 2 == 1),
        make(kind, number, "G", "late_anchor", old, covered=False, late=True),
        make(kind, number, "H", "directory_lag" if number in (2, 5) else "bounded_preview",
             alternate, covered=True, stale_directory=number in (2, 5)),
    ]
    Random((411 if kind == "csv" else 604) + number).shuffle(cases)
    return cases
