"""A lossless SQLite archive for card books, with shared operations and optional local edits."""
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .guarded_branches import CardIndex, card, changes
from .receipt_log import encode


CORE_EDGE_FIELDS = frozenset({"parent", "child", "incident", "edits"})


def _details_body(details):
    body = encode(details)
    return body, sha256(body.encode("utf-8")).hexdigest()


def _pool(value,items):
    body=encode(value)
    found=items.get(body)
    if found is not None:return found
    ident=len(items)+1
    items[body]=ident
    return ident


def write_packed_book(path,cards,evidence,edges=None):
    cards=tuple(cards)
    evidence=tuple(evidence)
    notes={r["id"]:encode(r) for r in evidence}
    if len(notes)!=len(evidence):raise ValueError("Duplicate proof ID")
    index=CardIndex(cards,edges)
    links=index.parent_edges or {}
    operations={}
    programs={}
    records=[]
    details = {}
    for ident,node in sorted(index.cards.items()):
        if card(node["guard"],node["steps"])!=node:raise ValueError("Card content does not match its ID")
        edge=links.get(ident)
        if edge is None:
            steps=node["steps"]
        else:
            if edge["incident"] not in notes:raise ValueError("Unknown branch proof")
            steps={name:delta["to"] for name,delta in edge["edits"].items()}
            extra = {key: value for key, value in edge.items() if key not in CORE_EDGE_FIELDS}
            if extra:
                details[ident] = extra
        source={name:_pool(body,operations) for name,body in sorted(steps.items())}
        program=_pool(source,programs)
        records.append((ident,encode(node["guard"]),program,edge["parent"] if edge else None,edge["incident"] if edge else None))
    payload={
        "packed_info":[(2 if details else 1,int(edges is not None))],
        "packed_ops":[(n,body) for body,n in operations.items()],
        "packed_programs":[(n,body) for body,n in programs.items()],
        "packed_nodes":records,
        "packed_proofs":list(notes.items()),
    }
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='book_info'").fetchone():
            raise ValueError("Archive must be written to a separate path")
        db.execute("CREATE TABLE IF NOT EXISTS packed_info (version INTEGER PRIMARY KEY, linked INTEGER NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS packed_ops (id INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS packed_programs (id INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS packed_nodes
            (id TEXT PRIMARY KEY, guard TEXT NOT NULL, program INTEGER NOT NULL, parent TEXT, incident TEXT)""")
        db.execute("CREATE TABLE IF NOT EXISTS packed_proofs (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        if details:
            db.execute("CREATE TABLE IF NOT EXISTS packed_edge_details (body TEXT PRIMARY KEY, digest TEXT NOT NULL)")
            payload["packed_edge_details"] = [_details_body(details)]
        bound=db.execute("SELECT 1 FROM packed_info").fetchone()
        for table,rows in payload.items():
            if bound:
                stored=set(db.execute("SELECT * FROM "+table))
                if stored!=set(rows):raise ValueError("Packed archive is already bound to a different edition")
            else:
                placeholders=",".join("?" for _ in rows[0]) if rows else None
                if placeholders:
                    db.executemany("INSERT INTO "+table+" VALUES("+placeholders+")",rows)


def read_packed_book(path):
    uri=Path(path).resolve(strict=True).as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True)) as db:
        flags=list(db.execute("SELECT * FROM packed_info"))
        if flags not in ([(1,0)],[(1,1)],[(2,1)]):raise ValueError("Unknown packed edition")
        version, linked = flags[0]
        values={i:json.loads(v) for i,v in db.execute("SELECT * FROM packed_ops")}
        programs={i:{k:values[v] for k,v in json.loads(body).items()}
                  for i,body in db.execute("SELECT * FROM packed_programs")}
        notes={i:json.loads(body) for i,body in db.execute("SELECT * FROM packed_proofs")}
        records={i:(json.loads(scope),program,base,ref)
                 for i,scope,program,base,ref in db.execute("SELECT * FROM packed_nodes")}
        details = _read_details(db, version, records)
    if any(v.get("id")!=i for i,v in notes.items()):raise ValueError("Broken incident record")
    children=defaultdict(list)
    pending=[]
    for i,(_,_,base,ref) in records.items():
        if base is None:
            if ref is not None:raise ValueError("Root has branch proof")
            pending.append(i)
        else:
            if not linked or base not in records or ref not in notes:raise ValueError("Dangling archive relation")
            children[base].append(i)
    cards={}
    edges=[]
    while pending:
        ident=pending.pop()
        scope,pid,base,ref=records[ident]
        steps=programs[pid]
        if base is not None:
            steps={**cards[base]["steps"],**steps}
        node=card(scope,steps)
        if node["id"]!=ident:raise ValueError("Reconstructed card does not match its ID")
        cards[ident]=node
        if base is not None:
            patch=changes(cards[base],node)
            if patch.keys()!=programs[pid].keys():raise ValueError("Archive contains a redundant step edit")
            edges.append(dict(parent=base,child=ident,incident=ref,edits=patch) | details.get(ident, {}))
        pending.extend(children[ident])
    if len(cards)!=len(records):raise ValueError("Cyclic archive relation")
    return CardIndex(cards.values(),edges if linked else None),[notes[k] for k in sorted(notes)]


def _read_details(db, version, records):
    has_details = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='packed_edge_details'").fetchone()
    if version == 1 and not has_details:
        return {}
    if version != 2 or not has_details:
        raise ValueError("Packed branch details do not match the edition")
    rows = list(db.execute("SELECT body,digest FROM packed_edge_details"))
    if len(rows) != 1:
        raise ValueError("Missing or repeated branch details")
    body, mark = rows[0]
    if not isinstance(body, str) or sha256(body.encode("utf-8")).hexdigest() != mark:
        raise ValueError("Packed branch details were changed")
    details = json.loads(body)
    if (not isinstance(details, dict) or not details
            or any(child not in records or records[child][2] is None or not isinstance(extra, dict)
                   or not extra or extra.keys() & CORE_EDGE_FIELDS for child, extra in details.items())):
        raise ValueError("Packed branch details do not identify valid edges")
    return details
