"""C01/C03. Integrate verified discovery with B's normal process, replay and publication."""

from contextlib import contextmanager, closing
import json
import sqlite3
from types import SimpleNamespace

from experience_core.receipt_log import encode
from experience_core.relational_guard import normalize_guard, matches_guard, candidate_guards
from proofroutine.compat import ScopedWorkspace
from proofroutine.compat.legacy import v1
from proofroutine.contracts import Conflict, key
from release_discovery.engine import DiscoveryWorkspace, SCHEMA
from release_discovery.rules import parse_rule
from time import time_ns
from .registry import Registry, _Eligibility


class Relations:
    """Opt-in host vocabulary. A missing operand never votes for a plan."""

    def __init__(self, numeric, categories):
        self.numeric, self.categories = set(numeric), categories
        if self.numeric & set(categories) or (self.numeric | set(categories)) & {
            "answer",
            "buyer",
            "expected",
            "id",
            "target",
            "score",
        }:
            raise ValueError("not a public vocabulary")

    def match(self, rule, facts):
        terms = normalize_guard(rule, self.numeric, self.categories)
        return matches_guard(terms, facts, self.categories)

    def discover(self, rows):
        return candidate_guards(rows, self.numeric, self.categories)

    def _examples(self, reg, domain, packets):
        rows = []
        for packet in packets:
            row = reg.verify(packet)
            if (
                not row
                or set(row) != {"scope", "domain", "origin", "asset", "facts", "label", "outcome"}
                or (
                    row["scope"] != reg.scope
                    or row["domain"] != domain
                    or type(row["outcome"]) is not bool
                    or not set(row["facts"]) <= self.numeric | set(self.categories)
                )
            ):
                raise PermissionError("untrusted relation example")
            rows.append(row)
        return rows

    def propose(self, reg, actor, domain, packets):
        reg.require(actor, "propose")
        rows = self._examples(reg, domain, packets)
        if not rows or any(r["label"] != "practice" for r in rows):
            raise Conflict("practice only")
        guards = self.discover([(row["facts"], row["outcome"]) for row in rows])
        if not guards:
            raise Conflict("no distinguishing observations")
        return reg._propose(
            actor,
            "condition",
            "relation-" + domain,
            dict(domain=domain, guard=guards[0]),
            [r["origin"] for r in rows],
            dict(assets=[r["asset"] for r in rows]),
        )

    def qualify(self, reg, actor, proposal, domain, packets, expires):
        reg.require(actor, "review")
        item = reg._get("proposal", proposal)
        if not item or item["track"] != "relation-" + domain:
            raise Conflict("wrong relation")
        rows = []
        for row in self._examples(reg, domain, packets):
            expected = row["outcome"]
            label = row["label"]
            correct = label == "old" or label == ("positive" if expected else "negative")
            passed = (
                correct
                and row["asset"] not in item["provenance"]["assets"]
                and self.match(item["method"]["guard"], row["facts"]) is expected
            )
            rows.append(
                dict(
                    case=row["asset"],
                    label=label,
                    origin=row["origin"],
                    asset=row["asset"],
                    passed=passed,
                )
            )
        return reg._review(actor, proposal, rows, expires, packets)

    def decide(self, reg, actor, domain, facts):
        current = reg.current(actor, "relation-" + domain)
        if not current:
            return None
        return self.match(current["method"]["guard"], facts)


class _IsolatedDiscovery(DiscoveryWorkspace):
    """Run the legacy qualification algorithm on disposable projections only."""

    def __init__(self, host, db):
        self.root, self.inbox, self.adapters = host.root, host.inbox, host.adapters
        self.db = db
        self.frozen = False

    @contextmanager
    def _ledger(self, domain):
        yield SimpleNamespace(db=self.db)


def _parents(db, business):
    return db.execute(
        """SELECT * FROM v1_cards WHERE business=? AND state='active' AND NOT EXISTS
           (SELECT 1 FROM b_holds WHERE business=? AND card_id=v1_cards.card_id) ORDER BY card_id""",
        (business, business),
    ).fetchall()


class Workspace(DiscoveryWorkspace, ScopedWorkspace):
    profile = "C1"

    def __init__(self, workspace, *, authority, learning_policy, clock=time_ns, **options):
        super().__init__(workspace, **options)
        self.authority, self.learning_policy = authority, learning_policy
        self.clock = clock

    def _rank_cards(self, db, domain, business, delivery, task, input_hash):
        if domain == "csv" and not _Eligibility(db, business, self.clock)._active("csv-conditions"):
            # Skip projected SQL rules, but retain independently qualified baseline cards.
            return ScopedWorkspace._rank_cards(self, db, domain, business, delivery, task, input_hash)
        return super()._rank_cards(db, domain, business, delivery, task, input_hash)

    def _registry(self, log, business):
        return Registry(
            log.store,
            business,
            self.learning_policy(log.store.workspace, business),
            self.authority,
            frozen=self.frozen,
            clock=self.clock,
        )

    def collect(self, actor, domain, business, delivery):
        with self._ledger(domain) as log:
            return self._registry(log, business).intake(actor, delivery)

    def discover(self, *args, **kwargs):
        raise PermissionError("use propose_conditions, qualify_conditions and activate_conditions")

    def propose_conditions(self, actor, business, train, *, rules=None):
        v1._identifier(business)
        with self._ledger("csv") as log:
            reg = self._registry(log, business)
            reg.require(actor, "propose")
            parents = _parents(log.db, business)
            if (
                len(parents) != 2
                or len({p[3] for p in parents}) != 2
                or len({p[2] for p in parents}) != 1
                or any("scope" not in json.loads(p[4]) for p in parents)
            ):
                raise ValueError("two independently scoped methods required")
            train = list(train)
            rows = [self._receipt(name, json.loads(parents[0][2]), parents[0][3]) for name in train]
            if not rows or any(r["status"] != "independently_verified" for r in rows):
                raise ValueError("missing practice proof")
            from release_discovery.rules import enumerate_rules

            plans = {p[3] for p in parents}
            generated = enumerate_rules(rows) if rules is None else rules
            methods = [parse_rule(r, plans) for r in generated]
            if not methods or len(methods) > 128:
                raise ValueError("empty or excessive candidate set")
            return reg._propose(
                actor,
                "condition",
                "csv-conditions",
                dict(parents=key("parents", parents), rules=methods, train=train),
                [r["input_sha256"] for r in rows],
                {"origin": "program" if rules is None else "explicit"},
            )

    def qualify_conditions(self, actor, business, proposal, review, old, expires):
        with self._ledger("csv") as log, closing(sqlite3.connect(":memory:")) as temp:
            reg = self._registry(log, business)
            reg.require(actor, "review")
            record = reg._get("proposal", proposal)
            if not record or record["track"] != "csv-conditions":
                raise Conflict("no such proposal")
            spec = record["method"]
            parents = _parents(log.db, business)
            if key("parents", parents) != spec["parents"]:
                raise Conflict("parents changed")
            if not review or not old:
                return reg._review(actor, proposal, [], expires, {})
            temp.executescript(v1.SCHEMA + SCHEMA)
            temp.executemany("INSERT INTO v1_cards VALUES(?,?,?,?,?,?,?)", parents)
            result = _IsolatedDiscovery(self, temp).discover(
                business, spec["train"], list(review), list(old), candidates=spec["rules"]
            )
            practice, checks, legacy = (
                result[n] for n in ("receipts", "independent_review", "old_tasks")
            )
            if sorted(r["input_sha256"] for r in practice) != record["origins"]:
                raise Conflict("practice changed")
            buyers = [row["buyer"]["sha256"] for row in practice + checks + legacy]
            if None in buyers or len(set(buyers)) != len(buyers):
                raise Conflict("duplicate or missing buyer source")
            accepted = []
            for r in result["results"]:
                if not r["admitted"]:
                    continue
                positive = [x for x in checks if x["delivery"] in r["review_positives"]]
                if len({x["source_sha256"] for x in positive}) >= 2:
                    accepted.append(r["id"])
            projections = [
                list(r)
                for r in temp.execute("SELECT * FROM discovered_conditions ORDER BY id")
                if r[1] in accepted
            ]
            proof = dict(
                projections=projections,
                checks=result["results"],
                inputs={r["delivery"]: r["input_sha256"] for r in practice + checks + legacy},
            )
            if not projections:
                return reg._review(actor, proposal, [], expires, proof, error="no_admissible_rule")
            evidence = {}
            for r in result["results"]:
                if r.get("id") not in accepted:
                    continue
                for label, names in (
                    ("positive", r["review_positives"]),
                    ("negative", r["near_negatives_skipped"]),
                ):
                    for name in names:
                        evidence.setdefault(name, label)
                        if label == "negative":
                            break
                if "negative" in evidence.values() and list(evidence.values()).count("positive") >= 2:
                    break
            rows = [
                dict(
                    case=r["delivery"],
                    asset=r["input_sha256"],
                    origin=r["buyer"]["sha256"],
                    label=evidence.get(r["delivery"], "old"),
                    passed=True,
                )
                for r in checks + legacy
                if r in legacy or r["delivery"] in evidence
            ]
            return reg._review(actor, proposal, rows, expires, proof) | {"rules": len(accepted)}

    def activate_conditions(self, actor, business, stamp):
        with self._ledger("csv") as log:
            reg = self._registry(log, business)

            def project(spec):
                proof = reg._get("qualification", stamp)["proof"]
                if key("parents", _parents(log.db, business)) != spec["parents"] or any(
                    v1._fingerprint(self._source("csv", name)) != h for name, h in proof["inputs"].items()
                ):
                    raise Conflict("parent or evidence changed")
                stops = dict(
                    log.db.execute(
                        "SELECT id,suspended FROM discovered_conditions WHERE business=? AND suspended IS NOT NULL",
                        (business,),
                    )
                )
                log.db.execute("DELETE FROM discovered_conditions WHERE business=?", (business,))
                log.db.executemany(
                    "INSERT INTO discovered_conditions VALUES(?,?,?,?,?,?)", proof["projections"]
                )
                log.db.executemany(
                    "UPDATE discovered_conditions SET suspended=? WHERE business=? AND id=?",
                    [(reason, business, rule) for rule, reason in stops.items()],
                )

                return dict(
                    parents=spec["parents"],
                    rules=[
                        dict(id=r[1], parent=r[2], rule=json.loads(r[3])) for r in proof["projections"]
                    ],
                )

            return reg._activate(actor, stamp, project)

    def withdraw_conditions(self, actor, business, version, reason):
        with self._ledger("csv") as log:
            reg = self._registry(log, business)
            reg.policy.require(actor, reg.store.workspace, business, "review")
            with reg.store.write(reg.store.revision):
                if not reason or version != reg._latest("csv-conditions"):
                    raise Conflict("wrong condition version")
                reg._put("withdrawn", version, dict(actor=actor, reason=reason))
                log.db.execute(
                    "UPDATE discovered_conditions SET suspended=? WHERE business=? AND suspended IS NULL",
                    (encode({"withdrawn": version}), business),
                )

    def _record_counterexamples(self, db, business, report):
        decision = report["decision"]
        if decision.get("scope_selection", {}).get("kind") == "learned_condition":
            contrary = {
                c["card_id"]: c["new_counterexample"]
                for c in decision["cards"]
                if "new_counterexample" in c
            }
            for hit in decision["discovery"]["matched"]:
                if hit["parent"] in contrary:
                    db.execute(
                        "UPDATE discovered_conditions SET suspended=? WHERE business=? AND id=?",
                        (encode(contrary[hit["parent"]]), business, hit["id"]),
                    )
        super()._record_counterexamples(db, business, report)
