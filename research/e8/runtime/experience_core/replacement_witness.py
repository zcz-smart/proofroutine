"""Keep an explicitly corroborated replacement separate from related identifiers."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re

from .evidence_heads import EvidenceHeads, Notice
from .receipt_log import encode


SHA256 = re.compile(r"[a-f0-9]{64}")
ROLES = ("statement", "corroboration")
KINDS = frozenset(("replace", "void", "update", "mention", "match-asset", "recognize-successor", "none"))


def label(value):
    return isinstance(value, str) and bool(value.strip())


@dataclass(frozen=True)
class Transition:
    scope: str
    old: str
    new: str | None

    def __post_init__(self):
        if not label(self.scope) or not label(self.old) or (
                self.new is not None and (not label(self.new) or self.new == self.old)):
            raise ValueError("The source, scope and distinct requested replacement must be explicit")

    @property
    def kind(self):
        return "replace" if self.new is not None else "void"


@dataclass(frozen=True)
class Witness:
    """A semantic statement qualified by the host from a pinned source location."""
    request: Transition
    role: str
    kind: str
    issuer: str
    origin: str
    edition: str
    location: str

    def __post_init__(self):
        if (not isinstance(self.request, Transition) or self.role not in ROLES
                or not isinstance(self.kind,str) or self.kind not in KINDS
                or not all(label(x) for x in (self.issuer,self.origin,self.location))
                or not isinstance(self.edition,str) or not SHA256.fullmatch(self.edition)):
            raise ValueError("A witness needs a qualified role and exact source location")

    @property
    def source(self):
        return self.edition, self.location


def decide(request, witnesses, *, distinct_issuers, unique_successor=True):
    """Require an explicit transition plus matching proof from a separate authored record."""
    related = [w for w in witnesses if (w.request.scope,w.request.old)==(request.scope,request.old)]
    competing = [w for w in related if w.kind==w.request.kind and w.request!=request
                 and (unique_successor or w.kind=="void" or request.kind=="void")]
    exact = [w for w in related if w.request==request and w.kind==request.kind]
    if competing:
        return {"status":"conflicting-replacement","proof":()}
    left = [w for w in exact if w.role=="statement"]
    right = [w for w in exact if w.role=="corroboration"]
    if request.kind=="replace":
        right += [w for w in related if w.request==request and w.role=="corroboration"
                  and w.kind=="recognize-successor"]
    for first in left:
        for second in right:
            if (first.source != second.source and first.origin != second.origin and
                    (not distinct_issuers or first.issuer != second.issuer)):
                return {"status":"verified","proof":(first,second)}
    status = "unconfirmed" if exact else "related-only" if any(w.kind!="none" for w in related) else "held"
    return {"status":status, "proof":()}


class ReplacementHistory:
    """Append audited relations; test the exact revision whenever reading later."""
    def __init__(self, path, *, distinct_issuers):
        if type(distinct_issuers) is not bool:
            raise ValueError("Specify whether issuers must be different")
        self.heads = EvidenceHeads(path)
        self.distinct_issuers = distinct_issuers
        self.heads.db.execute("""CREATE TABLE IF NOT EXISTS replacement_proofs(
            id TEXT PRIMARY KEY, scope TEXT NOT NULL, prior_id TEXT NOT NULL,
            revision INTEGER NOT NULL, body TEXT NOT NULL)""")
        with self.heads.db:
            self.heads.db.execute("""CREATE TABLE IF NOT EXISTS replacement_settings(
                id INTEGER PRIMARY KEY CHECK(id=1), distinct_issuers INTEGER NOT NULL)""")
            self.heads.db.execute("INSERT OR IGNORE INTO replacement_settings VALUES(1,?)",(int(distinct_issuers),))
            saved, = self.heads.db.execute("SELECT distinct_issuers FROM replacement_settings WHERE id=1").fetchone()
        if saved != int(distinct_issuers):
            self.heads.db.close()
            raise ValueError("Replacement books require the same source independence rule")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.heads.__exit__(*args)

    def record(self, request, witnesses, revision):
        verdict=decide(request,witnesses,distinct_issuers=self.distinct_issuers)
        proof=verdict["proof"]
        if verdict["status"]!="verified":
            return verdict["status"]
        note=Notice("replacement/"+request.scope,request.old,revision,encode([request.kind,request.new]))
        body=encode([asdict(w) for w in proof])
        proof_id=sha256(encode([revision,body]).encode("utf8")).hexdigest()
        def archive(db, before, after):
            db.execute("INSERT OR IGNORE INTO replacement_proofs VALUES(?,?,?,?,?)",
                       (proof_id,request.scope,request.old,revision,body))
        status,_=self.heads.record(note,lambda _:True,archive=archive)
        return status

    def trace(self, scope, start, *, confirmed_current=()):
        """Follow only effective links in one snapshot. An open tail remains unknown."""
        if not label(scope) or not label(start):
            raise ValueError("A trace needs a named scope and original")
        if isinstance(confirmed_current,str):
            raise ValueError("Pass a collection of exact known-current identities")
        confirmed_current=frozenset(confirmed_current)
        view = self.heads.snapshot()
        visited = set()
        hops = []
        current = start
        while current not in visited:
            visited.add(current)
            head = view.get(("replacement/"+scope,current))
            if head is None:
                status = "current-confirmed" if current in confirmed_current else "known-path" if hops else "held"
                return {"status":status,"end":current if hops or status=="current-confirmed" else None,"hops":hops}
            if head.disputed:
                return {"status":"disputed","end":None,"hops":hops}
            if head.claim is None:
                return {"status":"held","end":None,"hops":hops}
            relation,next_id=json.loads(head.claim)
            hops.append({"old":current,"new":next_id,"revision":head.revision})
            if relation=="void":
                return {"status":"void","end":None,"hops":hops}
            current=next_id
        return {"status":"cycle","end":None,"hops":hops}
