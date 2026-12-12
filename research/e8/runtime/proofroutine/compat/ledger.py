"""One local writer, legacy projections and A events on the same connection."""

from contextlib import closing, contextmanager
import sqlite3
from time import time_ns
from uuid import uuid4

from experience_core.receipt_log import ReceiptLog
from proofroutine.contracts import Incompatible, key
from proofroutine.storage import Store
from .legacy import v1

EXTRA = """
CREATE TABLE IF NOT EXISTS b_holds(
  business TEXT, card_id TEXT, evidence TEXT NOT NULL, PRIMARY KEY(business,card_id));
CREATE TABLE IF NOT EXISTS b_intents(
  delivery TEXT PRIMARY KEY, temp TEXT NOT NULL, device TEXT NOT NULL, inode TEXT NOT NULL);
"""


def event(store, business, kind, identity, data, **kwargs):
    last = store.db.execute("SELECT received FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    return store.append(business, kind, identity, max(time_ns(), last[0] if last else 0), data, **kwargs)


class Ledger(ReceiptLog):
    def __init__(self, store, authorize):
        # Let the legacy owner initialize its own receipts schema once.
        super().__init__(store.path)
        self.close()
        self.store, self.db, self.authorize = store, store.db, authorize

    def append(self, business, memory, obs, outcomes, case_id, digest, proofs, *, commit=False):
        self.authorize(business, "activate")
        if commit or not self.db.in_transaction:
            raise RuntimeError("admission must share the review transaction")
        answer = super().append(business, memory, obs, outcomes, case_id, digest, proofs, commit=False)
        event(self.store, business, "admission", case_id, {"digest": digest, "verdicts": outcomes})
        return answer


@contextmanager
def ledger(host, domain):
    if domain not in v1.DOMAINS:
        raise ValueError("Choose csv or filing")
    v1._safe_node(host.state)
    lock = host.state / "compat.lease"
    path = host.state / (domain + ".sqlite3")
    for p in (lock, path):
        for suffix in ("", "-wal", "-shm", "-journal"):
            v1._safe_node(p.with_name(p.name + suffix))
    with closing(sqlite3.connect(lock, timeout=10)) as lease:
        with lease:
            lease.execute("BEGIN EXCLUSIVE")
            lease.execute(
                "CREATE TABLE IF NOT EXISTS profile(singleton INTEGER PRIMARY KEY, id TEXT, version TEXT, policy INTEGER, proof INTEGER)"
            )
            lease.execute(
                "INSERT OR IGNORE INTO profile VALUES(1,?,?,?,?)",
                (uuid4().hex, host.profile, host.policy is not None, host.proof_current is not None),
            )
        lease.execute("BEGIN EXCLUSIVE")
        workspace, profile, bound, proof = lease.execute(
            "SELECT id,version,policy,proof FROM profile WHERE singleton=1"
        ).fetchone()
        if profile != host.profile:
            raise Incompatible("open with the original compatibility profile")
        if (bound and host.policy is None) or (proof and host.proof_current is None):
            raise Incompatible("this workspace requires its host authorization and proof checks")
        with Store(path, key("domain", workspace, domain)) as store:
            log = Ledger(store, lambda business, action: host.require(store, business, action))
            # Do not stamp v1_config. The old writer must reject this schema.
            store.db.executescript(
                v1.SCHEMA[v1.SCHEMA.index("CREATE TABLE IF NOT EXISTS v1_deliveries") :] + EXTRA
            )
            yield log
