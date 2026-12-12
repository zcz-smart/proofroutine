import csv
from dataclasses import dataclass
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from longitudinal.cases import DELIMITERS, SETTINGS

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
        return {'source': self.source, 'stream': self.stream, 'exporter_marker': self.marker}

    def path(self, directory: Path):
        return directory / f'{self.id}.csv'

@dataclass(frozen=True)
class Probe:
    status: str
    rows: tuple[tuple[str, ...], ...] | None = None
    detail: object = None

    def public(self):
        return {'status': self.status, 'detail': self.detail}

def signature(rows):
    data = json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return sha256(data).hexdigest()

def parse(task, choice):
    if choice == 'stop':
        return Probe('stopped')
    if choice not in SETTINGS:
        return Probe('invalid_choice')
    if task.payload is None:
        return Probe('missing')
    encoding, separator, skip = choice.split('+')
    try:
        decoded = task.payload.decode(encoding)
    except UnicodeDecodeError as error:
        return Probe('decode_error', detail={'offset': error.start, 'reason': error.reason})
    except UnicodeError:
        return Probe('decode_error')
    try:
        with StringIO(decoded, newline='') as handle:
            for _ in range(int(skip)):
                next(handle, None)
            records = tuple((tuple(row) for row in csv.reader(handle, delimiter=DELIMITERS[separator], strict=True)))
    except csv.Error as error:
        return Probe('csv_error', detail=str(error))
    header = records[0] if records else ()
    if header != task.headers:
        return Probe('header_mismatch', detail=list(header) if all((character.isascii() for field in header for character in field)) else None)
    rows = records[1:]
    if any((len(row) != len(header) for row in rows)):
        return Probe('row_width_mismatch')
    return Probe('ok', rows, detail={'row_count': len(rows)})
