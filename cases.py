"""Synthetic fixtures, default import, and independent validation."""

import codecs
import csv
from dataclasses import dataclass
from pathlib import Path


ENCODINGS = ("utf-8", "utf-8-sig", "cp1252", "gb18030", "utf-16")
DELIMITERS = {"comma": ",", "semicolon": ";", "tab": "\t", "pipe": "|"}


@dataclass(frozen=True)
class Case:
    id: str
    family: str
    source: str
    headers: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    raw: bytes | None

    def path(self, directory: Path) -> Path:
        return directory / f"{self.id}.csv"


def fixtures() -> tuple[list[Case], list[Case]]:
    teaching = [
        Case("S01", "bom", "Office export", ("id", "label"), (("1", "Oslo"),),
             codecs.BOM_UTF8 + b"id,label\r\n1,Oslo\r\n"),
        Case("S02", "western", "Legacy Western European Windows export",
             ("item", "name"), (("A1", "Café"), ("A2", "Crème")),
             "item,name\r\nA1,Café\r\nA2,Crème\r\n".encode("cp1252")),
        Case("S03", "chinese", "Legacy mainland China supplier export",
             ("code", "city"), (("10", "苏州"), ("11", "杭州")),
             "code,city\r\n10,苏州\r\n11,杭州\r\n".encode("gb18030")),
        Case("S04", "utf16_le", "Spreadsheet text export", ("key", "word"),
             (("1", "Stockholm"),),
             codecs.BOM_UTF16_LE + "key,word\r\n1,Stockholm\r\n".encode("utf-16-le")),
        Case("S05", "semicolon", "Supplier export", ("sku", "qty"),
             (("N10", "3"), ("N11", "7")), b"sku;qty\r\nN10;3\r\nN11;7\r\n"),
        Case("S06", "tab", "Warehouse export", ("ref", "bin"),
             (("W1", "B9"),), b"ref\tbin\r\nW1\tB9\r\n"),
    ]
    held_out = [
        Case("H01", "chinese", "Regional vendor export from an older Chinese system",
             ("region", "person"), (("C7", "赵明"), ("C8", "陈芳")),
             "region,person\r\nC7,赵明\r\nC8,陈芳\r\n".encode("gb18030")),
        Case("H02", "clean", "Web export", ("ticket", "comment"),
             (("A", "red; blue"), ("B", "left, right")),
             b'ticket,comment\r\nA,"red; blue"\r\nB,"left, right"\r\n'),
        Case("H03", "semicolon", "Billing export", ("order", "amount"),
             (("X9", "12,40"), ("X8", "30,20")),
             b'order;amount\r\nX9;"12,40"\r\nX8;"30,20"\r\n'),
        Case("H04", "missing", "Scheduled drop", ("shipment", "hub"), (), None),
        Case("H05", "bom", "CRM export", ("lead", "region"),
             (("L2", "Zürich"),), codecs.BOM_UTF8 + "lead,region\nL2,Zürich\n".encode()),
        Case("H06", "schema", "Supplier export", ("asset", "region"),
             (("P4", "EAST"),), b"asset,zone\r\nP4,EAST\r\n"),
        Case("H07", "western", "Old French desktop inventory export",
             ("ref", "title"), (("O3", "Résine €"), ("O4", "métal")),
             "ref,title\r\nO3,Résine €\r\nO4,métal\r\n".encode("cp1252")),
        Case("H08", "tab", "Telemetry export", ("sensor", "value", "site"),
             (("K", "15", "west"),), b"sensor\tvalue\tsite\r\nK\t15\twest\r\n"),
        Case("H09", "malformed", "Supplier export", ("key", "message"),
             (("N", "unclosed"),), b'key,message\r\nN,"unclosed\r\n'),
        Case("H10", "utf16_be", "Generated partner export", ("zone", "city"),
             (("N", "München"),),
             codecs.BOM_UTF16_BE + "zone,city\r\nN,München\r\n".encode("utf-16-be")),
        Case("H11", "clean", "New mainland China web export", ("dept", "location"),
             (("Z", "南京"),), "dept,location\r\nZ,南京\r\n".encode()),
        Case("H12", "semicolon", "Regional inventory export",
             ("region", "value", "note"), (("A", "7", "a,b; c"), ("B", "9", "d")),
             b'region;value;note\r\nA;7;"a,b; c"\r\nB;9;d\r\n'),
    ]
    return teaching, held_out


def import_csv(case: Case, directory: Path, encoding: str, delimiter: str) -> dict:
    try:
        with case.path(directory).open(encoding=encoding, newline="") as handle:
            parsed = list(csv.reader(handle, delimiter=DELIMITERS[delimiter], strict=True))
    except FileNotFoundError:
        return {"status": "missing", "detail": "Input file does not exist"}
    except UnicodeDecodeError as error:
        sample = error.object[error.start:error.end].hex(" ")
        return {"status": "decode_error", "detail": f"{error.reason} at byte {error.start}: {sample}"}
    except UnicodeError as error:
        return {"status": "decode_error", "detail": str(error)}
    except csv.Error as error:
        return {"status": "csv_error", "detail": str(error)}

    headers = parsed[0] if parsed else []
    if headers != list(case.headers):
        return {"status": "header_mismatch", "headers_found": headers}
    rows = parsed[1:]
    if any(len(row) != len(headers) for row in rows):
        return {"status": "row_width_mismatch", "detail": "Row width differs from header"}
    if rows != [list(row) for row in case.rows]:
        return {"status": "row_content_mismatch", "detail": "Independent row check failed"}
    return {"status": "ok", "row_count": len(rows)}


def observe(case: Case, directory: Path) -> dict:
    raw = case.path(directory).read_bytes()[:36] if case.raw is not None else None
    return {
        "case_id": case.id,
        "source": case.source,
        "required_headers": case.headers,
        "expected_row_count": len(case.rows) if raw is not None else None,
        "first_bytes_hex": raw.hex(" ") if raw is not None else None,
        "first_bytes_preview": repr(raw) if raw is not None else None,
        "default_result": import_csv(case, directory, "utf-8", "comma"),
    }
