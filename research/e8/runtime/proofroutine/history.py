"""Read-only host lookup for signed-off, isolated stage-A mapping artefacts."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .contracts import Conflict, key
from .storage import SCHEMA


def lookup(snapshot, expected_sha, namespace, domain, business, delivery):
    """Trusted offline caller supplies the pinned file digest and exact previous owner."""
    path = Path(snapshot).resolve()
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected_sha:
        raise Conflict("unverified history snapshot")
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(raw)
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("SELECT * FROM metadata").fetchall() != [("offline-preflight", SCHEMA)]:
            raise Conflict("wrong snapshot type")
        row = db.execute(
            """SELECT body FROM events WHERE business=? AND kind='delivery'
                         AND json_extract(body,'$.data.business')=?
                         AND json_extract(body,'$.data.legacy_id')=?""",
            (key("archive", namespace, domain), business, delivery),
        ).fetchone()
        return json.loads(row[0])["data"] if row else None
