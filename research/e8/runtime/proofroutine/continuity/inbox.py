"""Head authority and field witnesses are distinct. Wakes are hints, never approvals."""

from collections import defaultdict
from experience_core.receipt_log import encode
from experience_core.signed_packet import verifier
from proofroutine.contracts import key, labels, number, Conflict


class Inbox:
    def __init__(self, journal, authority, witnesses, archive=None):
        self.j = journal
        self.archive = archive
        self.head = verifier(authority)
        self.keys = {f: bytes.fromhex(pk).hex() for f, pk in witnesses.items()}
        self.witnesses = {field: verifier(pk) for field, pk in witnesses.items()}

    def _clean(self, p):
        body = self.head(p)
        if body is None:
            raw = p.get("body") if isinstance(p, dict) else None
            if not isinstance(raw, dict):
                return
            field = raw.get("field")
            if raw.get("kind") == "joint":
                facts = raw.get("value")
                if field is not None or not isinstance(facts, dict) or not facts:
                    return
                if not all(isinstance(k, str) and k in self.keys for k in facts):
                    return
                if len({self.keys[k] for k in facts}) != 1:
                    return
                field = next(iter(facts))
            if not isinstance(field, str) or field not in self.witnesses:
                return
            body = self.witnesses[field](p)
            if not body or body.get("kind") not in ("fact", "joint"):
                return
        elif body.get("kind") not in {"head", "revoke"}:
            return
        if set(body) != {
            "workspace",
            "business",
            "subject",
            "purpose",
            "epoch",
            "version",
            "kind",
            "field",
            "value",
            "expires",
        }:
            return
        if (body["workspace"], body["business"]) != (self.j.store.workspace, self.j.business):
            return
        labels(body["subject"], body["version"], body["purpose"])
        number(body["epoch"], 1)
        number(body["expires"], 1)
        if body["kind"] == "fact":
            labels(body["field"], body["value"])
        elif body["kind"] == "joint":
            for name, value in body["value"].items():
                labels(name, value)
        elif body["field"] is not None or body["value"] is not None:
            return
        return body

    def receive(self, actor, packet, now):
        self.j.require(actor, "receive")
        number(now)
        if not self._clean(packet):
            return "rejected"
        uid = key("signed", packet)
        with self.j.write():
            if self.j.get("signed", uid):
                return "duplicate"
            if self.archive:
                target = self.archive / uid
                raw = encode(packet).encode()
                try:
                    with target.open("xb") as f:
                        f.write(raw)
                except FileExistsError:
                    if target.read_bytes() != raw:
                        raise Conflict("changed original")
            self.j.put(
                "signed", uid, dict(packet=packet, at=number(now), archived=self.archive is not None)
            )
            self._wake(now)
        return "recorded"

    def decide(self, subject, purpose, fields, now, *, version=None, epoch=None, rule=None):
        labels(subject, purpose, *fields)
        if not fields:
            raise ValueError("empty bundle")
        number(now)
        heads = defaultdict(set)
        values = defaultdict(set)
        observed = defaultdict(set)
        joint = set()
        revoked = set()
        for _, _, uid, row in self.j.rows("signed"):
            if row["at"] > now:
                continue
            packet = row["packet"]
            data = self._clean(packet)
            if not data or key("signed", packet) != uid:
                return {}, "corrupt"
            if (subject, purpose) != (data["subject"], data["purpose"]):
                continue
            if row["archived"]:
                if self.archive is None:
                    return {}, "missing-original"
                try:
                    if (self.archive / uid).read_bytes() != encode(packet).encode():
                        return {}, "corrupt"
                except OSError:
                    return {}, "missing-original"
            e, v = data["epoch"], data["version"]
            if data["kind"] == "head":
                heads[e].add((v, data["expires"]))
            elif data["kind"] == "revoke":
                revoked.add((e, v))
            else:
                facts = (data["value"] if data["kind"] == "joint"
                         else {data["field"]: data["value"]})
                for name, value in facts.items():
                    observed[e, v, name].add(value)
                    if now < data["expires"]:
                        values[e, v, name].add(value)
                if data["kind"] == "joint" and now < data["expires"] and set(facts) == set(fields):
                    joint.add((e, v))
        if not heads:
            return {}, "missing-head"
        e = max(heads)
        versions = {v for v, _ in heads[e]}
        if len(versions) != 1:
            return {}, "head-conflict"
        v = versions.pop()
        if (version is not None and v != version) or (epoch is not None and epoch != e):
            return {}, "changed"
        if (e, v) in revoked:
            return {}, "revoked"
        if max(t for _, t in heads[e]) <= now:
            return {}, "expired"
        result = {}
        for f in fields:
            if len(observed[e, v, f]) > 1:
                return {}, "conflict"
            available = values[e, v, f]
            if len(available) != 1:
                return {}, "conflict" if available else "missing-field"
            result[f] = next(iter(available))
        if rule is not None:
            if result != rule["expected"]:
                return {}, "value-mismatch"
            if rule["joint"] and (e, v) not in joint:
                return {}, "joint-required"
            if rule["independent"] and len({self.keys[f] for f in fields}) != len(fields):
                return {}, "independent-required"
        return result, "verified"

    def wait(self, actor, uid, scope, deadline, now):
        self.j.require(actor, "submit")
        with self.j.write():
            if number(deadline) <= now:
                raise Conflict("deadline")
            _, reason = self.decide(**scope, now=now)
            self.j.put("waiting", uid, dict(owner=actor, scope=scope, deadline=deadline, reason=reason))
            self._wake(now)

    def project(self, graph, actor, reviewer, subject, purpose, fields, epoch, version, now, *,
                contract=None, expected=None, joint=False, independent=False):
        """Bind a reviewer-approved predicate. Legacy yes-only projections are observation only."""
        if graph.j is not self.j:
            raise Conflict("wrong workspace")
        self.j.require(actor, "receive")
        self.j.require(reviewer, "review")
        labels(subject, purpose, version, *fields)
        number(epoch, 1)
        if not fields or len(set(fields)) != len(fields):
            raise ValueError("unique fields required")
        if contract is not None:
            labels(contract)
            if purpose != "deliver" or expected is None:
                raise Conflict("delivery purpose and expected values required")
        if expected is None:
            expected = dict.fromkeys(fields, "yes")
        if not isinstance(expected, dict) or set(expected) != set(fields):
            raise Conflict("incomplete predicate")
        labels(*expected.values())
        if type(joint) is not bool or type(independent) is not bool or (joint and independent):
            raise Conflict("incompatible signing requirements")
        rule = dict(contract=contract, expected=dict(expected), joint=joint, independent=independent)
        source = "bundle-v2/" + key("bundle-v2", subject, purpose, sorted(fields), rule)
        scope = dict(subject=subject, purpose=purpose, fields=sorted(fields),
                     version=version, epoch=epoch, rule=rule)
        values, reason = self.decide(**scope, now=now)
        if graph.inbox is not self:
            raise Conflict("unbound verifier")
        if values or reason in ("revoked", "conflict", "missing-field", "value-mismatch",
                                "joint-required", "independent-required"):
            with self.j.write():
                self.j.put(
                    "bundle", key("scope", source, epoch), dict(source=source, epoch=epoch, scope=scope)
                )
            graph.observe(actor, "head", source, epoch)
            if values:
                graph.observe(actor, "attest", source, epoch)
            elif reason in ("revoked", "conflict"):
                graph.observe(reviewer, "revoke", source, epoch)
        return source, reason

    def close(self, actor, uid, reason):
        self.j.require(actor, "review")
        with self.j.write():
            if not self.j.get("waiting", uid):
                raise Conflict("unknown task")
            self.j.put("closed-wait", uid, dict(reason=reason))

    def ready(self, actor, uid, now):
        self.j.require(actor, "submit")
        row = self.j.get("waiting", uid)
        if not row or row["owner"] != actor or now >= row["deadline"] or self.j.get("closed-wait", uid):
            return {}
        return self.decide(**row["scope"], now=now)[0]

    def _wake(self, now):
        for _, _, uid, row in list(self.j.rows("waiting")):
            try:
                valid = self.ready(row["owner"], uid, now)
            except PermissionError:
                continue
            if valid and not self.j.get("wake", uid):
                self.j.put("wake", uid, dict(at=now))
