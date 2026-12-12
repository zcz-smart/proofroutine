"""Persist authenticated publications independently of their arrival order."""
from dataclasses import dataclass
from hashlib import sha256
from itertools import product
import sqlite3

from .receipt_log import encode


def _name(value):
    return isinstance(value,str) and bool(value.strip())


@dataclass(frozen=True)
class Notice:
    authority: str
    subject: str
    revision: int
    claim: str | None

    def __post_init__(self):
        if not _name(self.authority) or not _name(self.subject):
            raise ValueError("Authority and subject are required")
        if type(self.revision) is not int or not 0 < self.revision <= 2**63-1:
            raise ValueError("Expected a positive authority revision")
        if self.claim is not None and not _name(self.claim):
            raise ValueError("A nonempty claim or a withdrawal is required")

    @property
    def key(self):
        return self.authority,self.subject


@dataclass(frozen=True)
class Head:
    revision: int
    claim: str | None
    disputed: bool


@dataclass(frozen=True)
class HeadCursor:
    stream: str
    sequence: int
    mark: str | None
    scope: str


@dataclass(frozen=True)
class HeadUpdate:
    cursor: HeadCursor
    rebuild: bool
    heads: dict[tuple[str, str], Head | None]


@dataclass(frozen=True)
class RevisionFloor:
    authority: str
    subject: str
    minimum_revision: int

    def __post_init__(self):
        Notice(self.authority, self.subject, self.minimum_revision, None)

    @property
    def key(self):
        return self.authority, self.subject


def evidence_requirements(groups):
    """Canonical groups are AND; sources inside a group are OR."""
    required=set()
    for group in groups:
        members=set()
        for leaf in group:
            if (not isinstance(leaf,(list,tuple)) or len(leaf)!=3
                    or not all(_name(value) for value in leaf)):
                raise ValueError("Expected authority, subject and exact claim")
            members.add(tuple(leaf))
        if not members:raise ValueError("An evidence requirement cannot be empty")
        required.add(tuple(sorted(members)))
    if not required:raise ValueError("Guarded delivery requires evidence")
    return tuple(sorted(required))


def alternative_requirements(routes):
    """Express any complete verified route using grouped transactional requirements.

    Every route is a set of exact evidence leaves. The caller independently checks
    that all routes authorize the same deliverable and binds the result to its ticket.
    """
    choices = {
        frozenset(group[0] for group in evidence_requirements((leaf,) for leaf in route))
        for route in routes
    }
    if not choices:
        raise ValueError("At least one verified route is required")
    smallest = [choice for choice in choices if not any(other < choice for other in choices)]
    groups = {frozenset(picks) for picks in product(*smallest)}
    return evidence_requirements(group for group in groups if not any(other < group for other in groups))


def support_snapshot(db,groups):
    """Read supporting records within the caller's transaction."""
    required=evidence_requirements(groups)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='evidence_heads'").fetchone():
        return None
    witness=[]
    for group in required:
        for authority,subject,claim in group:
            row=db.execute("""SELECT revision FROM evidence_heads
                WHERE authority=? AND subject=? AND claim=? AND disputed=0""",(authority,subject,claim)).fetchone()
            if row:
                witness.append((authority,subject,claim,row[0]))
                break
        else:
            return None
    return witness


class EvidenceHeads:
    """The transport authenticates notices. SQLite commits the notice and its effective state together."""

    def __init__(self, path):
        self.db=sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS evidence_notices (
                authority TEXT NOT NULL, subject TEXT NOT NULL, revision INTEGER NOT NULL,
                body TEXT NOT NULL, PRIMARY KEY(authority,subject,revision,body)
            );
            CREATE TABLE IF NOT EXISTS evidence_heads (
                authority TEXT NOT NULL, subject TEXT NOT NULL, revision INTEGER NOT NULL,
                claim TEXT, disputed INTEGER NOT NULL CHECK(disputed IN (0,1)),
                PRIMARY KEY(authority,subject)
            );
            CREATE TABLE IF NOT EXISTS stale_evidence_batches (
                body TEXT NOT NULL PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS evidence_floors (
                authority TEXT NOT NULL, subject TEXT NOT NULL, revision INTEGER NOT NULL,
                PRIMARY KEY(authority,subject)
            );
            CREATE TABLE IF NOT EXISTS evidence_head_stream (
                id INTEGER PRIMARY KEY CHECK(id=1), name TEXT NOT NULL
            );
            INSERT OR IGNORE INTO evidence_head_stream VALUES (1, lower(hex(randomblob(16))));
            CREATE TABLE IF NOT EXISTS evidence_head_changes (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT, mark TEXT NOT NULL,
                authority TEXT NOT NULL, subject TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS evidence_head_insert AFTER INSERT ON evidence_heads BEGIN
                INSERT INTO evidence_head_changes(mark,authority,subject)
                VALUES(lower(hex(randomblob(16))), NEW.authority, NEW.subject);
            END;
            CREATE TRIGGER IF NOT EXISTS evidence_head_update AFTER UPDATE ON evidence_heads
                WHEN OLD.revision IS NOT NEW.revision OR OLD.claim IS NOT NEW.claim OR OLD.disputed IS NOT NEW.disputed BEGIN
                INSERT INTO evidence_head_changes(mark,authority,subject)
                VALUES(lower(hex(randomblob(16))), NEW.authority, NEW.subject);
            END;
            CREATE TRIGGER IF NOT EXISTS evidence_head_delete AFTER DELETE ON evidence_heads BEGIN
                INSERT INTO evidence_head_changes(mark,authority,subject)
                VALUES(lower(hex(randomblob(16))), OLD.authority, OLD.subject);
            END;
        """)

    def __enter__(self):
        return self

    def __exit__(self,*args):
        self.db.close()

    def head(self,key):
        row=self.db.execute("SELECT revision,claim,disputed FROM evidence_heads WHERE authority=? AND subject=?",
                            key).fetchone()
        return Head(row[0],row[1],bool(row[2])) if row is not None else None

    def snapshot(self, *, keys=None):
        if keys is None:
            rows = self.db.execute("SELECT * FROM evidence_heads")
        else:
            keys = tuple(keys)
            if not keys:
                return {}
            values = ",".join("(?,?)" for _ in keys)
            rows = self.db.execute(f"""WITH requested(authority,subject) AS (VALUES {values})
                SELECT h.* FROM requested JOIN evidence_heads h USING(authority,subject)""",
                                   [value for key in keys for value in key])
        return {(a,s):Head(r,c,bool(d)) for a,s,r,c,d in rows}

    def read_changes(self, cursor=None, *, keys=None):
        """Return a consistent head view or its changes, rebuilding after a stale or forked cursor."""
        wanted = set(keys) if keys is not None else None
        scope = sha256(encode(None if wanted is None else sorted(wanted)).encode("utf8")).hexdigest()
        with self.db:
            self.db.execute("BEGIN")
            stream, = self.db.execute("SELECT name FROM evidence_head_stream WHERE id=1").fetchone()
            tip = self.db.execute("SELECT sequence,mark FROM evidence_head_changes ORDER BY sequence DESC LIMIT 1").fetchone()
            sequence, mark = tip or (0, None)
            current = HeadCursor(stream, sequence, mark, scope)
            if cursor is None or cursor.stream != stream or cursor.scope != scope or not self._has_cursor(cursor):
                return HeadUpdate(current, True, self.snapshot(keys=wanted))
            changed = {(a, s) for a, s in self.db.execute("""SELECT DISTINCT authority,subject FROM evidence_head_changes
                                                               WHERE sequence>?""", (cursor.sequence,))}
            if wanted is not None:
                changed &= wanted
            return HeadUpdate(current, False, {key: self.head(key) for key in changed})

    def _has_cursor(self, cursor):
        if cursor.sequence == 0:
            first = self.db.execute("SELECT min(sequence) FROM evidence_head_changes").fetchone()[0]
            return cursor.mark is None and first in (None, 1)
        row = self.db.execute("SELECT mark FROM evidence_head_changes WHERE sequence=?", (cursor.sequence,)).fetchone()
        return row is not None and row[0] == cursor.mark

    def prune_changes(self, keep):
        """Retain a bounded history; consumers older than it rebuild from current heads."""
        if type(keep) is not int or keep < 1:
            raise ValueError("Keep at least the latest change")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return self.db.execute("""DELETE FROM evidence_head_changes WHERE sequence <
                (SELECT sequence FROM evidence_head_changes ORDER BY sequence DESC LIMIT 1 OFFSET ?)""", (keep - 1,)).rowcount

    def observe_floor(self, signal, authenticate):
        """Persist a verified freshness bound without inventing a new claim."""
        if not isinstance(signal, RevisionFloor) or authenticate(signal) is not True:
            return "untrusted"
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            changed = self.db.execute("""INSERT INTO evidence_floors VALUES(?,?,?)
                ON CONFLICT(authority,subject) DO UPDATE SET revision=excluded.revision
                WHERE excluded.revision>evidence_floors.revision""", (*signal.key, signal.minimum_revision)).rowcount
            if not changed:
                return "unchanged"
            self.db.execute("DELETE FROM evidence_heads WHERE authority=? AND subject=? AND revision<?",
                            (*signal.key, signal.minimum_revision))
        return "advanced"

    def record(self, notice, authenticate, *, archive=None):
        """Optionally archive the verified input within the same transaction as its head."""
        if not isinstance(notice,Notice) or authenticate(notice) is not True:
            return "untrusted",None
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            prior = self.head(notice.key)
            state, head = self._record(notice, prior)
            if archive is not None:
                archive(self.db, prior, head)
            return state, head

    def record_batch(self, notices, authenticate):
        """Apply one publisher revision's distinct claims in a single transaction.

        The host authenticates the entire packet and owns the subject coverage.
        If an overlapping subject is newer, archive the packet without applying it.
        """
        packet = tuple(notices)
        if (not packet or any(not isinstance(item, Notice) for item in packet)
                or len({(item.authority, item.revision) for item in packet}) != 1
                or len({item.key for item in packet}) != len(packet)):
            raise ValueError("Expected distinct subjects from one publisher revision")
        if authenticate(packet) is not True:
            return tuple(("untrusted", None) for _ in packet)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            previous = [self.head(item.key) for item in packet]
            paired = list(zip(packet, previous))
            if any(self._too_old(item, old) for item, old in paired):
                body = encode(sorted((item.authority, item.subject, item.revision, item.claim)
                                     for item in packet))
                self.db.execute("INSERT OR IGNORE INTO stale_evidence_batches VALUES(?)", (body,))
                return tuple(("stale", old) for old in previous)
            return tuple(self._record(item, old) for item, old in paired)

    def _archive(self, notice):
        return self.db.execute("INSERT OR IGNORE INTO evidence_notices VALUES(?,?,?,?)",
                               (*notice.key, notice.revision, encode(notice.claim))).rowcount

    def _too_old(self, notice, old):
        if old is not None and old.revision > notice.revision:
            return True
        return bool(self.db.execute("SELECT 1 FROM evidence_floors WHERE authority=? AND subject=? AND revision>?",
                                    (*notice.key, notice.revision)).fetchone())

    def _record(self, notice, old):
        if self._archive(notice) == 0:
            return "duplicate", old
        if self._too_old(notice, old):
            return "stale", old
        disputed = old is not None and notice.revision == old.revision
        head = Head(notice.revision, None if disputed else notice.claim, disputed)
        if head != old:
            self.db.execute("""INSERT INTO evidence_heads VALUES(?,?,?,?,?) ON CONFLICT(authority,subject)
                DO UPDATE SET revision=excluded.revision, claim=excluded.claim, disputed=excluded.disputed""",
                            (*notice.key, head.revision, head.claim, head.disputed))
        return ("disputed" if disputed else "advanced"), head
