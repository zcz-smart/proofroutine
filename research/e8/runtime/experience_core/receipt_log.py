"""Append verified action evidence and its counterexamples in one durable transaction."""

from contextlib import nullcontext
import json
from pathlib import Path
import sqlite3

from experience_core import ExperienceMemory, Observation


def encode(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(",",":"))


class ReceiptLog:
    """Single writer per agent, independent business scopes. Never rewrites old evidence."""

    def __init__(self,path):
        self.db=sqlite3.connect(Path(path))
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS receipts(
            position INTEGER PRIMARY KEY AUTOINCREMENT, business TEXT NOT NULL,case_id TEXT NOT NULL,
            digest TEXT NOT NULL,scope TEXT NOT NULL,actions TEXT NOT NULL,note TEXT NOT NULL,
            outcomes TEXT NOT NULL,proofs TEXT NOT NULL,UNIQUE(business,case_id),UNIQUE(business,digest))""")

    def close(self):
        self.db.close()

    def restore(self,business):
        memory=ExperienceMemory()
        rows=self.db.execute("""SELECT scope,note,actions,case_id,digest,outcomes FROM receipts
                                WHERE business=? ORDER BY position""",(business,))
        for scope,note,actions,key,source_hash,outcomes in rows:
            obs=Observation(scope,note,tuple(json.loads(actions)))
            if memory.record(obs,json.loads(outcomes),key,source_hash)!="receipt":
                raise ValueError("Invalid recorded verification")
        return memory

    def append(self,business,memory,obs,outcomes,key,source_hash,proofs,*,commit=True):
        if not source_hash or not business:
            raise ValueError("A verified receipt needs a source hash and a business")
        record=(business,key,source_hash,obs.scope,encode(obs.ordered_actions),obs.note,encode(outcomes),encode(proofs))
        if any(outcomes.get(p["plan"])!="rejected" for p in proofs):
            raise ValueError("A negative witness must refer to a rejected action")
        # Validate using exactly the same admission rules before committing to disk.
        if ExperienceMemory().record(obs,outcomes,key,source_hash)!="receipt":
            return "unresolved"
        # A caller can include admission in a larger transaction on this connection.
        if not commit and not self.db.in_transaction:
            raise ValueError("Caller-owned receipt admission requires an open transaction")
        with self.db if commit else nullcontext():
            try:
                self.db.execute("""INSERT INTO receipts(business,case_id,digest,scope,actions,note,outcomes,proofs)
                                   VALUES(?,?,?,?,?,?,?,?)""",record)
            except sqlite3.IntegrityError:
                existing=self.db.execute("""SELECT business,case_id,digest,scope,actions,note,outcomes,proofs
                                      FROM receipts WHERE business=? AND case_id=?""",(business,key)).fetchone()
                if existing!=record:
                    raise
                if key not in memory.ids:
                    memory.record(obs,outcomes,key,source_hash)
                return "duplicate"
        return memory.record(obs,outcomes,key,source_hash)
