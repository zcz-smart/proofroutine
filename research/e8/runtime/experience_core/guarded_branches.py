"""Verified local edits and scope matching for immutable, externally learned procedures."""
from hashlib import sha256
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .receipt_log import encode


def card(guard, steps):
    if not isinstance(guard,dict) or not isinstance(steps,dict) or not steps:
        raise ValueError("A card needs named steps and a scope")
    value = {"guard":dict(guard), "steps":dict(steps)}
    return {**value, "id":sha256(encode(value).encode()).hexdigest()}


def contains(broader, narrower):
    return all(k in narrower and narrower[k]==v for k,v in broader.items())


def changes(parent, child):
    if not contains(parent["guard"],child["guard"]) or parent["guard"]==child["guard"]:
        raise ValueError("A fork must refine the observed parent scope")
    if parent["steps"].keys()!=child["steps"].keys():
        raise ValueError("This adapter supports replacement of named operations")
    edits = {k:{"from":before,"to":child["steps"][k]} for k,before in parent["steps"].items() if child["steps"][k]!=before}
    if not edits:
        raise ValueError("No change to parent procedure")
    return edits


class CardIndex:
    """Return every most-specific matching card; unordered conflicts remain visible to the host."""
    def __init__(self, cards, edges=None):
        cards=list(cards)
        self.cards={c["id"]:c for c in cards}
        if len(self.cards)!=len(cards):
            raise ValueError("Repeated card ID")
        self.children=None
        self.parent_edges=None
        if edges is not None:
            self.children={cid:[] for cid in self.cards}
            self.parent_edges={}
            for edge in edges:
                p,c=edge["parent"],edge["child"]
                if c in self.parent_edges or edge["edits"]!=changes(self.cards[p],self.cards[c]):
                    raise ValueError("Invalid stored relationship")
                self.parent_edges[c]=edge
                self.children[p].append(c)
            self.roots=self.cards.keys()-self.parent_edges.keys()

    def lineage(self, card_id):
        """Return recorded local changes in replay order from the oldest known ancestor."""
        if self.parent_edges is None:
            raise ValueError("This edition has no recorded parent links")
        if card_id not in self.cards:
            raise KeyError(card_id)
        result=[]
        while card_id in self.parent_edges:
            edge=self.parent_edges[card_id]
            result.append(edge)
            card_id=edge["parent"]
        return list(reversed(result))

    def select(self, facts):
        matches=[]
        pending=list(self.cards if self.children is None else self.roots)
        while pending:
            key=pending.pop()
            if contains(self.cards[key]["guard"],facts):
                matches.append(key)
                if self.children is not None:
                    pending.extend(self.children[key])
        return sorted(k for k in matches if not any(self.cards[k]["guard"]!=self.cards[j]["guard"]
                      and contains(self.cards[k]["guard"],self.cards[j]["guard"]) for j in matches))


def write_book(path, cards, evidence, edges=None):
    """Write an immutable snapshot. Never overwrite a different existing edition."""
    with closing(sqlite3.connect(path)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS card_book (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS book_evidence (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS book_info (id INTEGER PRIMARY KEY CHECK(id=1), linked INTEGER NOT NULL)")
            CardIndex(cards,edges)
            expected={c["id"]:encode(c) for c in cards}
            proof={r["id"]:encode(r) for r in evidence}
            if len(proof)!=len(evidence):
                raise ValueError("Duplicate receipt ID")
            previous=db.execute("SELECT linked FROM book_info WHERE id=1").fetchone()
            if previous and bool(previous[0])!=(edges is not None):
                raise ValueError("Book representation already bound")
            for name,items in (("card_book",expected),("book_evidence",proof)):
                if previous:
                    if dict(db.execute("SELECT id,body FROM "+name))!=items:
                        raise ValueError("Snapshot already bound to different contents")
                else:
                    db.executemany("INSERT INTO "+name+" VALUES(?,?)",items.items())
            if edges is not None:
                db.execute("CREATE TABLE IF NOT EXISTS book_edges(child TEXT PRIMARY KEY, body TEXT NOT NULL)")
                items={e["child"]:encode(e) for e in edges}
                if any(e["incident"] not in proof for e in edges):
                    raise ValueError("Missing counterexample receipt")
                if previous:
                    if dict(db.execute("SELECT child,body FROM book_edges"))!=items:
                        raise ValueError("Snapshot already bound to different edges")
                else:
                    db.executemany("INSERT INTO book_edges VALUES(?,?)",items.items())
            if not previous:
                db.execute("INSERT INTO book_info VALUES(1,?)",(int(edges is not None),))


def open_book(path):
    db=sqlite3.connect(Path(path).resolve(strict=True).as_uri()+"?mode=ro",uri=True)
    try:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'packed_info'").fetchone():
            from .packed_branches import read_packed_book
            return read_packed_book(path)
        linked,=db.execute("SELECT linked FROM book_info WHERE id=1").fetchone()
        cards=[json.loads(v) for v, in db.execute("SELECT body FROM card_book ORDER BY id")]
        records=[json.loads(v) for v, in db.execute("SELECT body FROM book_evidence ORDER BY id")]
        edges=[json.loads(v) for v, in db.execute("SELECT body FROM book_edges ORDER BY child")] if linked else None
        return CardIndex(cards,edges),records
    finally:
        db.close()


def combine_books(path, sources, *, linked=True):
    """Hand off complete editions, keeping receipts and earlier changes across project boundaries."""
    sources=tuple(sources)
    if not sources:
        raise ValueError("Expected at least one source edition")
    cards,receipts,parents={},{},{}

    def merge(store,key,value):
        if key in store and encode(store[key])!=encode(value):
            raise ValueError("Conflicting records for "+key)
        store[key]=value

    for source in sources:
        index,evidence=open_book(source)
        if linked and index.parent_edges is None:
            raise ValueError("A linked handoff needs editions with recorded parent links")
        for node in index.cards.values():
            if node!=card(node["guard"],node["steps"]):
                raise ValueError("Card content does not match its identifier")
            merge(cards,node["id"],node)
        for receipt in evidence:
            merge(receipts,receipt["id"],receipt)
        for child,edge in (index.parent_edges or {}).items():
            merge(parents,child,edge)
    write_book(path,list(cards.values()),list(receipts.values()),list(parents.values()) if linked else None)
