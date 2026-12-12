"""Offline, one-way historical mapping. No live workspaces or promotion APIs."""

from collections import Counter
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from proofroutine.contracts import Task, Conflict, key, labels
from proofroutine.storage import Store
from release_v1.engine import _fingerprint, _identifier, _safe_node

from hashlib import sha256

def digest(path):
    return sha256(path.read_bytes()).hexdigest()

PLANS = {
    "csv": {
        "read:$format|split|select:" + role + "|merge|submit" for role in ("confirmed", "detail", "final")
    },
    "filing": {"scan|select:" + role + "|file" for role in ("office", "signed", "review")},
}


def sealed_hash(path):
    """Only a stopped, explicitly archived source is supported. Never open source SQLite."""
    _safe_node(path)
    for ext in ("-wal", "-journal"):
        p = Path(str(path) + ext)
        if p.exists() and p.stat().st_size:
            raise Conflict("unmerged sidecar; require a consistent offline backup")
    return digest(path)


@contextmanager
def snapshot(source):
    source = Path(source)
    fingerprint = sealed_hash(source)
    with TemporaryDirectory() as folder:
        copy = Path(folder) / "snapshot.sqlite"
        copy.write_bytes(source.read_bytes())
        if digest(copy) != fingerprint or sealed_hash(source) != fingerprint:
            raise Conflict("source changed during snapshot")
        with closing(sqlite3.connect(copy.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise Conflict("damaged archive")
            yield db, fingerprint
    if sealed_hash(source) != fingerprint:
        raise Conflict("source changed during review")


def locate(workspace, domain, delivery, expected, flavor, *, output=False):
    _identifier(delivery)
    extra = {"v11": "train-v11", "discovery": "parent-training"}.get(flavor)
    roots = [workspace] + ([workspace.parent / extra] if extra else [])
    for root in roots:
        name = delivery + (".csv" if output and domain == "csv" else "")
        p = root / ("outbox" if output else "inbox") / domain / name
        if p.exists():
            if not p.resolve().is_relative_to(root.resolve()) or _fingerprint(p) != expected:
                raise Conflict("legacy material mismatch: " + name)
            return root.name
    return None


def map_source(source, namespace, flavor, domain):
    """Return deterministic data-only records. Source rows stay addressable by archived key."""
    labels(namespace)
    workspace = source.parent.parent
    with snapshot(source) as (db, fingerprint):
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        header = {"source": fingerprint, "domain": domain, "flavor": flavor, "namespace": namespace}
        if (
            flavor not in ("v1", "v11", "discovery")
            or domain not in PLANS
            or not {"v1_config", "v1_deliveries", "v1_cards", "v1_reviews"} <= tables
            or (("discovered_conditions" in tables) != (flavor == "discovery"))
            or [tuple(r) for r in db.execute("SELECT * FROM v1_config")] != [(1, 1, domain)]
        ):
            return [("source_only", header | {"reason": "unsupported"})]
        effects, contrary, approvals, candidates, rules = [], [], [], [], []
        delivered = {}
        for row in db.execute("SELECT * FROM v1_deliveries ORDER BY delivery"):
            doc = json.loads(row["report"])
            identifier = row["delivery"]
            b = row["business"]
            task = Task(namespace, b, domain, identifier, 1, row["input_hash"], row["input_hash"], True)
            for k, value in (
                ("delivery", identifier),
                ("business", b),
                ("domain", domain),
                ("input_sha256", task.input_hash),
                ("output_sha256", row["output_hash"]),
            ):
                if doc.get(k) != value:
                    raise Conflict("legacy delivery binding mismatch")
            source_root = locate(workspace, domain, identifier, task.input_hash, flavor)
            output_root = None
            if row["output_hash"]:
                output_root = locate(
                    workspace, domain, identifier, row["output_hash"], flavor, output=True
                )
            if row["phase"] not in ("finished", "prepared"):
                raise Conflict("unknown phase")
            if row["phase"] == "prepared":
                status = "unresolved"
            elif row["output_hash"] and doc["status"] == "accepted":
                status = "confirmed"
            elif not row["output_hash"] and doc["status"] != "accepted":
                status = "no_effect"
            else:
                raise Conflict("inconsistent publication")
            decision = doc["decision"]
            rec = dict(
                legacy_id=identifier,
                business=b,
                task=task.id,
                input_hash=task.input_hash,
                input_root=source_root,
                output_root=output_root,
                output_hash=row["output_hash"],
                effect=task.effect("publish", "whole"),
                status=status,
                verdict=doc["status"],
                phase=row["phase"],
                report_hash=key("legacy-report", doc),
                reason=doc.get("reason"),
                used_card=decision.get("used_card"),
                method_order=decision["prior"],
                condition_ref=key("condition", decision["condition"]),
                verification_ref=key("verification", doc.get("independent_evidence")),
                attempts=[{"status": a["status"], "plan": a["plan"]} for a in decision["attempts"]],
                missing=not source_root or bool(row["output_hash"] and not output_root),
            )
            effects.append(("delivery", rec))
            delivered[b, identifier] = rec
            if doc.get("candidate_id"):
                candidates.append(
                    (
                        "candidate",
                        dict(
                            business=b,
                            task=task.id,
                            legacy_id=doc["candidate_id"],
                            state="historical-only",
                        ),
                    )
                )
        verified = set()
        for row in db.execute("SELECT * FROM v1_reviews ORDER BY business,card_id,delivery"):
            doc = json.loads(row["report"])
            b, cid, delivery = row["business"], row["card_id"], row["delivery"]
            root = locate(workspace, domain, delivery, row["input_hash"], flavor)
            original = delivered.get((b, cid))
            ok = bool(
                root
                and original
                and not original["missing"]
                and original["status"] == "confirmed"
                and original["input_hash"] != row["input_hash"]
                and doc.get("status") == "verified"
                and doc.get("card_id") == cid
                and doc.get("review_delivery") == delivery
                and doc.get("plan") in PLANS[domain]
            )
            if ok:
                verified.add((b, cid, doc["plan"], delivery))
            approvals.append(
                (
                    "review",
                    dict(
                        business=b,
                        legacy_id=cid,
                        delivery=delivery,
                        input_hash=row["input_hash"],
                        report_hash=key("review", doc),
                        checked=ok,
                    ),
                )
            )
        parents = {}
        for row in db.execute("SELECT * FROM v1_cards ORDER BY business,card_id"):
            b, cid, plan = row["business"], row["card_id"], row["plan"]
            evidence = json.loads(row["evidence"])
            identity = dict(business=b, legacy_id=cid)
            if row["contrary"]:
                contrary.append(
                    ("counterexample", identity | {"evidence_hash": key("counter", row["contrary"])})
                )
            ok = (b, cid, plan, evidence.get("review", {}).get("delivery")) in verified
            if "scope" in evidence:
                contrast = evidence["scope"].get("contrast", {})
                ok = bool(
                    ok
                    and flavor != "v1"
                    and contrast.get("delivery")
                    and contrast.get("input_sha256")
                    and locate(workspace, domain, contrast["delivery"], contrast["input_sha256"], flavor)
                )
            state = (
                "suspended"
                if row["contrary"] or row["state"] == "suspended"
                else ("historical-only" if ok and row["state"] == "active" else "quarantine")
            )
            if state == "historical-only" and "scope" in evidence:
                parents[b, cid] = plan
            approvals.append(
                (
                    "card",
                    identity
                    | dict(
                        state=state,
                        old_state=row["state"],
                        plan=plan,
                        method=key("method", domain, plan),
                        scoped="scope" in evidence,
                        binding=key("card", row["condition"], evidence),
                    ),
                )
            )
        if flavor == "discovery":
            for row in db.execute("SELECT * FROM discovered_conditions ORDER BY business,id"):
                parent = (row["business"], row["parent_id"])
                rule = json.loads(row["rule"])
                ok = (
                    parent in parents
                    and parents[parent] == rule.get("plan")
                    and len({v for (b, _), v in parents.items() if b == parent[0]}) == 2
                )
                rules.append(
                    (
                        "rule",
                        dict(
                            business=parent[0],
                            legacy_id=row["id"],
                            parent=parent[1],
                            rule_hash=key("rule", rule, row["evidence"]),
                            state=(
                                "suspended"
                                if row["suspended"]
                                else ("historical-only" if ok else "quarantine")
                            ),
                        ),
                    )
                )
        records = effects + contrary + approvals + candidates + rules
        header["mapping"] = key("records", records)
        header["rows"] = len(records)
        return [("source", header), *records]


def import_records(store: Store, namespace, records, *, stop_after=None, batch=32):
    """Each chunk and its cursor commit together. Restart verifies the complete source identity."""
    if batch < 1 or not records or records[0][1]["namespace"] != namespace:
        raise ValueError("invalid source")
    business = key("archive", namespace, records[0][1]["domain"])
    version = key("mapping", records)
    while True:
        with store.write(store.revision) as tx:
            row = tx.db.execute(
                "SELECT body FROM events WHERE business=? AND kind='cursor' ORDER BY seq DESC LIMIT 1",
                (business,),
            ).fetchone()
            cursor = json.loads(row[0])["data"] if row else {"version": version, "next": 0}
            if cursor["version"] != version:
                raise Conflict("different source or map; use a new isolated namespace")
            start = cursor["next"]
            if start == len(records):
                return Counter(k for k, _ in records)
            end = min(start + batch, len(records))
            for j in range(start, end):
                kind, payload = records[j]
                tx.append(business, kind, str(j), 0, payload)
            tx.append(business, "cursor", str(end), 0, dict(version=version, next=end), stream="cursor")
        if stop_after is not None and end >= stop_after:
            raise InterruptedError("injected after durable checkpoint")
