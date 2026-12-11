"""Fixed chronological CSV fixtures and a strict scoring tool."""

import csv
from dataclasses import dataclass
from io import StringIO
from itertools import product
from pathlib import Path
from random import Random

from cases import DELIMITERS, ENCODINGS as ORIGINAL_ENCODINGS


ENCODINGS = (*ORIGINAL_ENCODINGS, "cp1250", "big5")
SKIPS = (0, 1, 2)
DEFAULT = "utf-8+comma+0"
SETTINGS = tuple(f"{enc}+{sep}+{skip}" for enc, sep, skip in product(ENCODINGS, DELIMITERS, SKIPS))


@dataclass(frozen=True)
class CsvCase:
    id: str
    source: str
    stream: str
    marker: str
    scenario: str
    headers: tuple
    records: tuple
    payload: bytes | None

    def scope(self):
        return {"source": self.source, "stream": self.stream, "exporter_marker": self.marker}

    def path(self, directory: Path) -> Path:
        return directory / f"{self.id}.csv"


def make_batch(round_number):
    def make(code, source, stream, marker, scenario, setting=DEFAULT, value="Plain", defect=None):
        headers = ("ref", "name", "description")
        note = f"Generated lot {round_number} " + "x" * 103
        records = ((f"{code}-{round_number}-01", "First row", note),
                   (f"{code}-{round_number}-02", value, 'quoted field, with semicolon; and "quotes"'))
        encoding, separator, skip = setting.split("+")
        lines = ["# inventory export\n", "# report options\n"][:int(skip)]
        buffered = StringIO(newline="")
        writer = csv.writer(buffered, delimiter=DELIMITERS[separator], lineterminator="\r\n")
        writer.writerow(headers if defect != "header" else ("ref", "area", "description"))
        writer.writerows(records)
        text = "".join(lines) + buffered.getvalue()
        if defect == "quote":
            text = 'ref,name,description\r\nK01,"cut off,fragment\r\n'
        if defect == "width":
            text = "ref,name,description\r\nK01,extra,fields,separated\r\n"
        payload = None if defect == "missing" else text.encode(encoding)
        return CsvCase(f"R{round_number:02d}-{code}", source, stream, marker, scenario,
                       headers, records, payload)

    if round_number in (5, 6):
        index = round_number - 5
        batch = [
            make("A", "atlas", "daily", "A2", "recurring", "utf-8+pipe+0", ("Wien", "Rīga")[index]),
            make("B", "meridian", "daily", "M1", "silent_encoding_drift", "gb18030+pipe+0",
                 ("济南", "汉中")[index]),
            make("C", "orchid", "daily", "O1", "silent_encoding_drift", "big5+tab+2",
                 ("臺南", "嘉義")[index]),
            make("D", "atlas", "correction", "AC", "visible_drift_same_marker", "utf-8+semicolon+1",
                 ("Bergen", "Reykjavík")[index]),
            make("E", "orchid", "preview", "OP", "similar_source", DEFAULT, ("无锡", "南京")[index]),
            make("F", "meridian", "preview", "MP", "similar_source", DEFAULT, ("台灣", "新竹")[index]),
            make("G", "atlas", "correction", "AC", "same_scope_bad_file", defect=("header", "quote")[index]),
            make("H", "orchid", "preview", "O2", "similar_source_bad_file", defect=("missing", "width")[index]),
        ]
        Random(411 + round_number).shuffle(batch)
        return batch

    old_atlas = round_number < 3
    atlas_marker = "A1" if old_atlas else "A2"
    atlas_setting = "cp1250+semicolon+1" if old_atlas else "utf-8+pipe+0"
    atlas_texts = ("Łódź", "Český Krumlov", "Petőfi", "Zürich")
    meridian_texts = ("臺北", "高雄", "新竹", "基隆")
    orchid_texts = ("昆明", "成都", "宁波", "西安")
    new_formats = (
        ("arbor", "B8", "utf-8-sig+tab+2", "Örebro"),
        ("cedar", "C3", "cp1252+semicolon+0", "Café €"),
        ("sequoia", "S2", "utf-16+pipe+1", "Osnabrück"),
        ("hemlock", "H5", "utf-8+tab+1", "Thessaloníki"),
    )
    new_source, new_marker, new_setting, new_text = new_formats[round_number - 1]
    batch = [
        make("A", "atlas", "daily", atlas_marker, "recurring", atlas_setting, atlas_texts[round_number - 1]),
        make("B", "meridian", "daily", "M1", "recurring", "big5+pipe+0", meridian_texts[round_number - 1]),
        make("C", "orchid", "daily", "O1", "recurring", "gb18030+tab+2", orchid_texts[round_number - 1]),
        make("D", new_source, "daily", new_marker, "new_source", new_setting, new_text),
        make("E", "atlas", "correction", "AC", "similar_source", "utf-8-sig+comma+0", "Zürich"),
        make("F", "meridian", "preview", "MP", "similar_source", DEFAULT, "台灣"),
        make("G", "atlas", "daily", atlas_marker, "same_scope_bad_file", defect=("missing", "header", "quote", "width")[round_number - 1]),
        make("H", "orchid", "preview", "OP", "similar_source_bad_file", defect=("width", "quote", "missing", "header")[round_number - 1]),
    ]
    Random(411 + round_number).shuffle(batch)
    return batch


def execute(case, directory, choice):
    if choice == "stop":
        return {"status": "stopped"}
    if choice != "keep" and choice not in SETTINGS:
        return {"status": "invalid_choice"}
    encoding, separator, skip = (DEFAULT if choice == "keep" else choice).split("+")
    try:
        with case.path(directory).open(encoding=encoding, newline="") as handle:
            for _ in range(int(skip)):
                next(handle, None)
            rows = list(csv.reader(handle, delimiter=DELIMITERS[separator], strict=True))
    except FileNotFoundError:
        return {"status": "missing"}
    except UnicodeDecodeError as error:
        return {"status": "decode_error", "offset": error.start, "detail": error.reason}
    except UnicodeError as error:
        return {"status": "decode_error", "detail": str(error)}
    except csv.Error as error:
        return {"status": "csv_error", "detail": str(error)}

    header = rows[0] if rows else []
    if header != list(case.headers):
        return {"status": "header_mismatch", "headers_found": header}
    if any(len(row) != len(case.headers) for row in rows[1:]):
        return {"status": "row_width_mismatch"}
    if rows[1:] != [list(row) for row in case.records]:
        return {"status": "row_content_mismatch"}
    return {"status": "ok", "rows": len(rows) - 1}


def observe(case, directory):
    prefix = case.path(directory).read_bytes()[:96] if case.payload is not None else None
    return {"case_id": case.id, **case.scope(), "required_headers": case.headers,
            "first_bytes": repr(prefix) if prefix is not None else None,
            "default_result": execute(case, directory, DEFAULT)}


def proven_settings(case, directory):
    """Ground-truth sandbox for feedback after decisions have been scored."""
    return [choice for choice in SETTINGS if execute(case, directory, choice)["status"] == "ok"]
