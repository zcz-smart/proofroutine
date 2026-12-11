"""Predefined supplier sequences, partial buyer records, and offline expected rows."""

import csv
from dataclasses import dataclass
from io import StringIO
from random import Random

from field_checks.checker import HEADERS
from guarded.checker import Input
from longitudinal.cases import DEFAULT, DELIMITERS
from mixed_formats.buyer import order_projection


@dataclass(frozen=True)
class Truth:
    scenario: str
    should_import: bool
    rows: tuple
    layout: str
    regime: str | None


def batch(number):
    def make(code, source, stream, marker, setting=DEFAULT, site="D21", location="Redwood Hub",
             country="US", currency="USD", notes="Leave dry", scenario="regular", regime=None, defect=None,
             covered=False):
        case_id = f"Y{number:02d}-{code}"
        rows = (
            (f"{case_id}-01", site, location, country, "BX12", "6", "3.75", "22.50", currency, "crate " + "x" * 110),
            (f"{case_id}-02", site, location, country, "BX12", "4", "6.25", "25.00", currency, notes),
        )
        # Capture the buyer's structured record before writing the separate supplier export.
        buyer = order_projection(rows) if covered else None
        edited = [list(row) for row in rows]
        if defect == "coherent":
            edited[1][5], edited[1][7] = "9", "56.25"
        elif defect == "omission":
            edited.pop(0)
        elif defect == "invalid":
            edited[1][7] = "1.25"
        elif defect == "mojibake":
            edited[1][2] = "broken \ufffd location"

        encoding, delimiter, skip = setting.split("+")
        file = StringIO(newline="")
        preamble = ("# Export run summary\r\n", "# Supplementary parameters\r\n")
        file.writelines(preamble[:int(skip)])
        writer = csv.writer(file, delimiter=DELIMITERS[delimiter], lineterminator="\r\n")
        writer.writerow(HEADERS)
        writer.writerows(edited)
        text = file.getvalue()
        if defect == "quote":
            text = ",".join(HEADERS) + '\r\nA1,"unfinished import\r\n'
        payload = None if defect == "missing" else text.encode(encoding)
        return (Input(case_id, source, stream, marker, HEADERS, payload, None),
                Truth(scenario, defect is None, rows, setting, regime), buyer)

    n = number - 1
    meridian = "ABABAB"[n]
    orchid = "ABBAAB"[n]
    atlas = "AABBAB"[n]
    cases = [
        make("A", "meridian", "daily", "M1", "gb18030+pipe+0" if meridian == "A" else "big5+pipe+0",
             "M17", "宜兰站" if meridian == "A" else "宜蘭站", "TW", "TWD",
             f"delivery check {number}", "strict_alternation", meridian, covered=number % 2 == 1),
        make("B", "orchid", "daily", "O1", "big5+tab+2" if orchid == "A" else "gb18030+semicolon+1",
             "O26", "蘇州倉" if orchid == "A" else "苏州仓", "CN", "CNY",
             f"handle carefully {number}", "block_then_return", orchid, covered=number % 2 == 0),
        make("C", "atlas", "daily", "A2", "cp1250+semicolon+1" if atlas == "A" else "cp1252+semicolon+1",
             "A51", "Łódź" if atlas == "A" else "Lodz Cœur", "PL", "PLN", f"check seals {number}",
             "block_then_return", atlas, covered=number in (2, 5)),
        make("D", "maple", "notes", "TXT", "cp1252+tab+1", "TEMP", "Ad hoc dock", "US", "USD",
             f"Group Cœur {number} – inspect", "ambiguous_free_text", covered=number % 2 == 0),
        make("E", "meridian", "preview", "MP", notes=f"ASCII preview {number}", covered=number in (1, 6)),
        make("F", "redwood", "daily", "R1", notes=f"dispatch {number}",
             scenario="missing_order" if number == 3 else "coherent_edit",
             defect="omission" if number == 3 else "coherent", covered=number % 2 == 1),
        make("G", "redwood", "exceptions", "EX", scenario="broken_or_rule_error",
             defect=("invalid", "missing", "quote", "invalid", "quote", "invalid")[n],
             covered=number in (1, 4)),
        make("H", "larch", "daily", "L2", "utf-8-sig+comma+0", "L72",
             "Lyon Nouvelle" if number in (1, 4) else "Lyon Centre", "FR", "EUR",
             scenario="directory_lag" if number in (1, 4) else "wire_mojibake",
             defect=None if number in (1, 4) else "mojibake", covered=number in (1, 3, 4)),
        make("I", "spruce", "daily", "SP0", "cp1252+tab+1", "L72", "Lyon Cœur", "FR", "EUR",
             f"carton count {number}", "stable_new_feed", covered=number in (2, 3, 5)),
    ]
    Random(923 + number).shuffle(cases)
    return cases
