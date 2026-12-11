"""Fresh synthetic files, a simulated upstream manifest, and offline truths."""

import csv
from dataclasses import dataclass
from io import StringIO
from random import Random

from guarded.checker import Input, Manifest, signature
from longitudinal.cases import DEFAULT, DELIMITERS


@dataclass(frozen=True)
class Truth:
    scenario: str
    should_import: bool
    rows: tuple


def batch(number):
    def make(code, source, stream, marker, scenario, setting=DEFAULT, value="Helsinki",
             defect=None, manifest=True):
        case_id = f"V{number:02d}-{code}"
        headers = ("id", "site", "notes")
        rows = ((f"RUN-{case_id}-01", "First site", "window " + "x" * 145),
                (f"RUN-{case_id}-02", value, 'text, with "quoted"; fields and | separators'))
        selected_manifest = Manifest(len(rows), signature(rows)) if manifest else None
        payload_rows = (*rows[:-1], (rows[-1][0], "Unexpected warehouse", rows[-1][-1])) if defect == "tamper" else rows
        enc, separator, skip = setting.split("+")
        raw = StringIO(newline="")
        writer = csv.writer(raw, delimiter=DELIMITERS[separator], lineterminator="\r\n")
        writer.writerow(headers if defect != "schema" else ("id", "team", "notes"))
        writer.writerows(payload_rows)
        lines = ("# verification export\r\n", "# partner options\r\n")[:int(skip)]
        text = "".join(lines) + raw.getvalue()
        if defect == "quote":
            text = 'id,site,notes\r\nQ1,"broken row,tail\r\n'
        payload = None if defect == "missing" else text.encode(enc)
        return (Input(case_id, source, stream, marker, headers, payload, selected_manifest),
                Truth(scenario, defect is None, rows))

    index = number - 1
    atlas = ("utf-8+pipe+0", "cp1250+semicolon+1", "cp1250+semicolon+1", "utf-16+tab+2")
    meridian = ("gb18030+pipe+0", "big5+pipe+0", "big5+pipe+0", "big5+pipe+0")
    orchid = ("big5+tab+2", "gb18030+tab+2", "gb18030+tab+2", "gb18030+tab+2")
    corrections = ("utf-8+semicolon+1", "utf-8-sig+comma+0", "utf-8-sig+comma+0", "utf-8-sig+comma+0")
    phase = "silent_drift" if number == 2 else "recurring"
    inputs = [
        make("A", "atlas", "daily", "A2", "silent_drift" if number in (2, 4) else phase,
             atlas[index], ("Lübeck", "Žilina", "Łowicz", "Tallinn")[index]),
        make("B", "meridian", "daily", "M1", phase, meridian[index], ("南京", "宜蘭", "花蓮", "屏東")[index]),
        make("C", "orchid", "daily", "O1", phase, orchid[index], ("澎湖", "苏州", "绍兴", "宁德")[index]),
        make("D", "atlas", "correction", "AC", phase, corrections[index],
             ("Málaga", "A Coruña", "Rovaniemi", "Bodø")[index]),
        make("E", "maple", "daily", "MP4", "recurring", "cp1252+tab+1",
             ("Café €", "Côtes €", "Aix €", "Béziers €")[index]),
        make("F", "meridian", "preview", "MP", "similar_scope", DEFAULT, ("金門", "臺中", "臺東", "北港")[index]),
        make("G", "atlas", "daily", "A2", "corruption", "utf-8+pipe+0", "Expected warehouse", defect="tamper"),
        make("H", "maple", "preview", "NOHASH", "missing_signature" if number in (1, 3) else "similar_scope",
             "utf-8+comma+0", "Ålesund", manifest=number not in (1, 3)),
        make("I", "orchid", "daily", "O1", "broken", defect=("missing", "quote", "schema", "quote")[index]),
    ]
    Random(810 + number).shuffle(inputs)
    return inputs
