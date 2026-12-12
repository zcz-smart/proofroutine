"""Evidence-backed action ranking for agents; uses only the Python standard library."""

from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
import json
import re


def words(text):
    return set(re.findall(r"\w+", text.strip().casefold()))


def conditions(note):
    if not note:
        return ()
    return (("equals", note), *(("token", word) for word in sorted(words(note))))


@dataclass(frozen=True)
class Observation:
    """The domain supplies visible context, reasonable defaults, and declared preferences."""
    scope: str
    note: str
    ordered_actions: tuple
    declared: frozenset = frozenset()

    def __post_init__(self):
        actions = self.ordered_actions
        if (not self.scope or not actions or any(not isinstance(p, str) or not p for p in actions)
                or len(actions) != len(set(actions)) or not self.declared.issubset(actions)):
            raise ValueError("Expected a scope, distinct complete actions and valid preferences")

    @property
    def key(self):
        return self.scope, tuple(sorted(self.ordered_actions))


@dataclass
class EvidenceIndex:
    receipts: list = field(default_factory=list)
    frequencies: Counter = field(default_factory=Counter)
    matches: dict = field(default_factory=lambda: defaultdict(Counter))
    families: list = field(default_factory=list)

    def add(self, receipt):
        plan = receipt["successful_plan"]
        self.receipts.append(receipt)
        self.frequencies[plan] += 1
        for key in conditions(receipt["note"]):
            self.matches[key][plan] += 1
        tokens = words(receipt["note"])
        self.families = [f for f in self.families if f["plan"] == plan or not tokens.intersection(f["terms"])]

    def support(self, note):
        pure, partial = set(), {}
        size = len(self.receipts)
        if size >= 2 and len(self.frequencies) == 1:
            pure.update(self.frequencies)
        for key in conditions(note):
            counts = self.matches.get(key, {})
            matched = sum(counts.values())
            if matched < 2 or matched == size:
                continue
            if len(counts) == 1:
                if len(self.frequencies) > 1:
                    pure.update(counts)
            else:
                for plan, count in counts.items():
                    if count >= 2 and count * size > self.frequencies[plan] * matched:
                        partial[plan] = max(partial.get(plan, 0), count / matched)
        tokens = words(note)
        pure.update(f["plan"] for f in self.families if tokens.intersection(f["terms"]))
        if len(self.matches.get(("equals", note), {})) > 1:
            pure.clear()
        return pure, partial


class ExperienceMemory:
    """Update after verification, rank before acting, persist the actual receipts."""

    def __init__(self):
        self.scopes = {}
        self.ids = set()
        self.hashes = set()

    def record(self, observation, outcomes, receipt_id, digest):
        if not receipt_id or set(outcomes) != set(observation.ordered_actions):
            raise ValueError("A receipt ID and a verdict for every candidate are required")
        if receipt_id in self.ids or (digest is not None and digest in self.hashes):
            return "duplicate"
        verdicts = {p: ("accepted" if s else "rejected") if isinstance(s, bool) else s for p, s in outcomes.items()}
        winners = [p for p, status in verdicts.items() if status == "accepted"]
        if len(winners) != 1 or set(verdicts.values()) - {"accepted", "rejected", "output_mismatch"}:
            return "unresolved"
        index = self.scopes.setdefault(observation.key, EvidenceIndex())
        index.add({"id": receipt_id, "digest": digest, "note": observation.note.strip().casefold(),
                   "successful_plan": winners[0], "outcomes": dict(sorted(verdicts.items()))})
        self.ids.add(receipt_id)
        if digest is not None:
            self.hashes.add(digest)
        return "receipt"

    def choose(self, observation):
        index = self.scopes.get(observation.key)
        base = observation.ordered_actions
        if not index or len(index.receipts) < 2:
            return list(base), None
        pure, partial = index.support(observation.note.strip().casefold())
        ranked = sorted(base, key=lambda p: (p not in pure, -partial.get(p, 0),
                                             p not in observation.declared, -index.frequencies[p]))
        return ranked, ranked[0] if len(pure) == 1 else None

    def to_dict(self):
        return {"scopes": [{"scope": name, "menu": list(menu), "receipts": deepcopy(index.receipts),
                            "families": deepcopy(index.families)} for (name, menu), index in sorted(self.scopes.items())]}

    @classmethod
    def from_dict(cls, snapshot):
        obj = cls()
        for entry in snapshot["scopes"]:
            for receipt in entry["receipts"]:
                obs = Observation(entry["scope"], receipt["note"], tuple(entry["menu"]))
                status = obj.record(obs, receipt["outcomes"], receipt["id"], receipt["digest"])
                if status != "receipt" or receipt["outcomes"].get(receipt["successful_plan"]) != "accepted":
                    raise ValueError("Invalid saved verification evidence")
            index = obj.scopes[entry["scope"], tuple(sorted(entry["menu"]))]
            for family in entry["families"]:
                evidence = [r for r in index.receipts if words(r["note"]).intersection(family["terms"])]
                independent = set(family["independent"])
                if (not independent or not independent.issubset(family["evidence"])
                        or set(r["id"] for r in evidence) != set(family["evidence"])
                        or any(r["successful_plan"] != family["plan"] for r in evidence)):
                    raise ValueError("Saved rule does not match its verification receipts")
            index.families = deepcopy(entry["families"])
        return obj


class CardStore:
    """Single-agent checkpoint, keyed by domain/run namespace in a caller-owned SQLite connection."""

    def __init__(self, db, namespace):
        self.db, self.namespace = db, str(namespace)
        self.db.execute("CREATE TABLE IF NOT EXISTS experience_cards(namespace TEXT PRIMARY KEY, snapshot TEXT NOT NULL)")

    def write(self, memory):
        state = json.dumps(memory.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO experience_cards VALUES (?,?)", (self.namespace, state))

    def load(self, memory_class=ExperienceMemory):
        row = self.db.execute("SELECT snapshot FROM experience_cards WHERE namespace=?", (self.namespace,)).fetchone()
        if row is None:
            raise KeyError(self.namespace)
        return memory_class.from_dict(json.loads(row[0]))
