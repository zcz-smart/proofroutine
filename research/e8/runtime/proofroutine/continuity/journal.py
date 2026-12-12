"""Share A's transaction, permissions and clocks with B. No credentials in worker packets."""

import json
from contextlib import ExitStack, contextmanager
from pathlib import Path
from proofroutine.contracts import Conflict
from proofroutine.storage import transaction
from proofroutine.compat.ledger import event


class Journal:
    def __init__(self, store, business, policy):
        self.store, self.business, self.policy = store, business, policy
        self.guard = None
        self._attached = None

    def require(self, actor, action):
        self.policy.require(actor, self.store.workspace, self.business, action)

    @contextmanager
    def write(self, expected=None, *, latest=False):
        """Use latest only for decisions made entirely after acquiring the writer lock."""
        if latest and expected is not None:
            raise ValueError("cannot combine latest with an expected revision")
        tx = (transaction(self.store.db) if latest else
              self.store.write(self.store.revision if expected is None else expected))
        with ExitStack() as cleanup:
            with tx:
                self._cleanup = cleanup
                try:
                    start = self.store.revision
                    yield self
                    if self.guard and self.store.revision != start:
                        self.guard(self)
                finally:
                    self._cleanup = None

    def attach_authority(self, path):
        """Enlist the local receiver only for progress writes, until commit or rollback."""
        db = self.store.db
        if not db.in_transaction or not getattr(self, "_cleanup", None):
            raise Conflict("journal transaction required")
        path = Path(path).resolve(strict=True)
        if self._attached is not None:
            if path != self._attached:
                raise Conflict("different receiver")
            return
        db.execute("ATTACH DATABASE ? AS receiver", (str(path),))
        self._attached = path
        self._cleanup.callback(self._detach)
        # Multi-file atomic commit needs durable on-disk rollback journals on both files.
        for name in ("main", "receiver"):
            mode = db.execute(f"PRAGMA {name}.journal_mode").fetchone()[0]
            sync = db.execute(f"PRAGMA {name}.synchronous").fetchone()[0]
            if mode not in ("delete", "truncate", "persist") or sync < 2:
                raise Conflict("durable rollback journals required")

    def _detach(self):
        self.store.db.execute("DETACH DATABASE receiver")
        self._attached = None

    def put(self, kind, uid, data, **kwargs):
        return event(self.store, self.business, kind, uid, data, **kwargs)

    def get(self, kind, uid):
        row = self.store.db.execute(
            "SELECT body FROM events WHERE business=? AND kind=? AND identity=?",
            (self.business, kind, uid),
        ).fetchone()
        return json.loads(row[0])["data"] if row else None

    def rows(self, *kinds):
        sql = "SELECT seq,kind,identity,body FROM events WHERE business=?"
        if kinds:
            sql += " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
        for seq, kind, uid, row in self.store.db.execute(sql + " ORDER BY seq", (self.business, *kinds)):
            yield seq, kind, uid, json.loads(row)["data"]

    def history(self):
        return self.store.history(self.business, self.store.revision, 2**63 - 1)
