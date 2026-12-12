"""Internal, host-owned event store. Never expose this connection to agents."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from experience_core.receipt_log import encode
from .contracts import Conflict, Incompatible, key, labels, number

SCHEMA = 1
DDL = (
    "CREATE TABLE metadata(workspace TEXT PRIMARY KEY, schema_version INTEGER NOT NULL)",
    """CREATE TABLE events(seq INTEGER PRIMARY KEY, business TEXT NOT NULL, kind TEXT NOT NULL,
       identity TEXT NOT NULL, received INTEGER NOT NULL, body TEXT NOT NULL, chain TEXT NOT NULL,
       UNIQUE(business,kind,identity))""",
    """CREATE TABLE latest(business TEXT, stream TEXT, seq INTEGER REFERENCES events(seq),
       PRIMARY KEY(business,stream))""",
    "CREATE TABLE objects(digest TEXT PRIMARY KEY, data BLOB NOT NULL)",
)


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def head(db):
    return db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]


def objects_hash(data):
    return sha256(data).hexdigest()


class Store:
    def __init__(self, path, workspace):
        labels(workspace)
        self.workspace = workspace
        self.path = Path(path)
        self.db = db = sqlite3.connect(self.path, isolation_level=None)
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            with transaction(db):
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not tables and db.execute("PRAGMA user_version").fetchone() == (0,):
                    for sql in DDL:
                        db.execute(sql)
                    db.execute("INSERT INTO metadata VALUES (?,?)", (workspace, SCHEMA))
                    db.execute("PRAGMA user_version=1")
                elif not {"metadata", "events", "latest", "objects"} <= tables:
                    raise Incompatible("unknown tables; migrate a copy offline")
                if db.execute("PRAGMA user_version").fetchone() != (SCHEMA,) or db.execute(
                    "SELECT * FROM metadata"
                ).fetchall() != [(workspace, SCHEMA)]:
                    raise Incompatible("wrong workspace or unknown schema; migrate a copy offline")
        except BaseException:
            db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    @property
    def revision(self):
        return head(self.db)

    @contextmanager
    def write(self, expected):
        with transaction(self.db):
            if self.revision != number(expected):
                raise Conflict("stale predecessor")
            yield self

    def append(self, business, kind, identity, received, data, *, stream=None, blob=None):
        if not self.db.in_transaction:
            raise RuntimeError("transaction required")
        stream = stream or key("stream", kind, identity)
        labels(business, kind, identity, stream)
        number(received)
        obj = objects_hash(blob) if blob is not None else None
        body = encode({"data": data, "stream": stream, "object": obj})
        old = self.db.execute(
            "SELECT seq,body FROM events WHERE business=? AND kind=? AND identity=?",
            (business, kind, identity),
        ).fetchone()
        if old:
            if old[1] != body:
                raise Conflict("identity changed")
            return old[0]
        if obj:
            self.db.execute("INSERT OR IGNORE INTO objects VALUES (?,?)", (obj, blob))
        last = self.db.execute(
            "SELECT seq,received,chain FROM events ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        previous, clock, chain = last or (0, 0, self.workspace)
        if received < clock:
            raise Conflict("receipt clock moved backwards")
        row = (previous + 1, business, kind, identity, received, body)
        self.db.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?)", (*row, key("event", chain, *row)))
        self.db.execute("INSERT OR REPLACE INTO latest VALUES (?,?,?)", (business, stream, row[0]))
        return row[0]

    def history(self, business, cutoff, until):
        number(cutoff)
        number(until)
        if cutoff > self.revision:
            raise Conflict("unknown future revision")
        for seq, kind, identity, at, body in self.db.execute(
            "SELECT seq,kind,identity,received,body FROM events WHERE business=? AND seq<=? AND received<=? ORDER BY seq",
            (business, cutoff, until),
        ):
            yield dict(seq=seq, kind=kind, id=identity, received=at, **json.loads(body))

    def original(self, business, seq):
        result = self.db.execute(
            """SELECT digest,data FROM objects JOIN events
            ON digest=json_extract(body,'$.object') WHERE business=? AND seq=?""",
            (business, seq),
        ).fetchone()
        if result is None or objects_hash(result[1]) != result[0]:
            raise Conflict("missing or changed original")
        return result[1]

    def verify(self, *, rebuild=False):
        with self.write(self.revision):
            latest, previous, chain = {}, 0, self.workspace
            if self.db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise Conflict("invalid database")
            for row in self.db.execute("SELECT * FROM events ORDER BY seq"):
                seq, business, _, _, _, raw, signature = row
                chain = key("event", chain, *row[:-1])
                if chain != signature or seq != previous + 1:
                    raise Conflict("broken event chain")
                previous = seq
                value = json.loads(raw)
                if value["object"]:
                    self.original(business, seq)
                latest[business, value["stream"]] = seq
            rebuilt = {(b, s, n) for (b, s), n in latest.items()}
            if rebuild:
                self.db.execute("DELETE FROM latest")
                self.db.executemany("INSERT INTO latest VALUES (?,?,?)", sorted(rebuilt))
            if rebuilt != set(self.db.execute("SELECT * FROM latest")):
                raise Conflict("projection mismatch")
            return chain

    def backup(self, target):
        if self.db.in_transaction:
            raise RuntimeError("finish transaction before backup")
        with Path(target).open("xb"):
            pass
        with closing(sqlite3.connect(target)) as duplicate:
            self.db.backup(duplicate)
        with Store(target, self.workspace) as restored:
            return restored.verify()
