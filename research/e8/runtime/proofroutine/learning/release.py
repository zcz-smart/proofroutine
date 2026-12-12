"""Learn an audit branch from a verified incident. Evaluation and activation have separate principals."""

import json

from experience_core.signed_packet import verifier
from proofroutine.contracts import key, Conflict
from .gate import freeze, load_book, validate
from .plans import minimal

TRACK = "release-gate"


def parse_reply(raw, facts, parent):
    candidate = raw["candidate"]
    if raw.get("error") or set(candidate) != {"conditions_json", "expression_json", "reason"}:
        raise ValueError("malformed reply")
    criteria = json.loads(candidate["conditions_json"])
    repair = isinstance(criteria, dict) and set(criteria) == {"facts"}
    if repair:
        criteria = criteria["facts"]
    if (
        not isinstance(criteria, dict)
        or not criteria
        or not criteria.keys() <= {"claim", "obligations", "scope"}
        or any(k in parent["guard"] or facts.get(k) != v for k, v in criteria.items())
    ):
        raise ValueError("guard_not_visible_or_fixed_version")
    expr = json.loads(candidate["expression_json"])
    if not validate(expr):
        raise ValueError("unsupported_expression")
    if facts["obligations"] == "joint":
        member = facts.get("scope") == "manifest"
        body = expr
        if member:
            if expr.get("over") != "manifest" or expr.get("reduce") != "all":
                raise ValueError("missing_manifest_coverage")
            body = expr["body"]
        terms = body.get("terms", [])
        if (
            body.get("combine") != "all"
            or len(terms) != 2
            or {t.get("clock") for t in terms} != {"log", "registry"}
            or any(t.get("file") != ("member" if member else "anchor") for t in terms)
        ):
            raise ValueError("missing_required_clock")
    return criteria, expr, repair


class ReleaseLearning:
    def __init__(self, registry, old, engine, issuer):
        self.reg = registry
        self.old = old
        load_book(old)
        self.engine = engine
        self.authenticate = verifier(issuer)

    def book(self, actor):
        active = self.reg.current(actor, TRACK)
        if active:
            return active["method"]
        if self.reg._latest(TRACK):
            return freeze({"cards": [], "edges": []})
        return self.old

    def _restart_basis(self, actor):
        # The original trusted book may itself have branches. Recover its exact
        # contents by removing the first locally learned child and its edge.
        version = self.reg._latest(TRACK)
        if not version or self.reg.current(actor, TRACK):
            raise Conflict("restart only after loss of eligibility")
        while version:
            first = self.reg.history(actor, version)
            version = first["base"]
        data = first["method"]["data"]
        basis = freeze(dict(cards=data["cards"][:-1], edges=data["edges"][:-1]))
        if basis != self.old:
            raise Conflict("different initial release book")
        return basis

    def propose(self, actor, packet, raw, *, feedback=None, restart=False):
        self.reg.require(actor, "propose")
        job = self.authenticate(packet)
        if not job or job != raw["attempt"]["request"]:
            raise Conflict("reply bound to a different request")
        snapshot = self._restart_basis(actor) if restart else self.book(actor)
        data = snapshot["data"]
        index = load_book(snapshot)
        (selected,) = index.select(job["facts"])
        parent = index.cards[selected]
        engine = self.engine(snapshot)
        actual = engine.audit(packet, {})
        reference = self.engine(None).audit(packet, {})
        if actual["result"] == reference["result"] or "unknown" in (
            actual["result"],
            reference["result"],
        ):
            raise ValueError("not a verified failure")
        incident = key("incident", job, snapshot["digest"])
        original = raw["candidate"]
        record = dict(
            actor=actor,
            source="sealed_replay",
            inherits=not restart,
            restart_from=snapshot["digest"] if restart else None,
            incident=incident,
            target=dict(job["facts"]),
            source_package=job["package"],
            raw=original,
            reply=key("reply", raw),
            before=actual["result"],
            expected=reference["result"],
            feedback=feedback,
            parent=selected,
        )
        try:
            scope, expr, repaired = parse_reply(raw, job["facts"], parent)

            def passes(steps):
                from .gate import execute, state

                source = engine.loaded[job["package"], job["version"]]

                def lookup(clock, name):
                    return None if [clock, name] in job["withheld"] else source.lookup(clock, name)[0]

                return state(execute(steps["audit"], job, source.members, lookup)) == reference["result"]

            child, edge = minimal(
                parent,
                job["facts"],
                scope,
                {"audit": expr},
                editable={"audit"},
                passes=passes,
                ancestors=index.cards,
            )
            edge["incident"] = incident
            record.update(
                interface_repair="unwrap_facts" if repaired else None, normalized=child, edge=edge
            )
        except (ValueError, TypeError, KeyError) as exc:
            record["rejected"] = str(exc)
            with self.reg.store.write(self.reg.store.revision):
                self.reg._put("rejected_reply", key("rejected", record), record)
            return record
        revised = freeze({"cards": data["cards"] + [child], "edges": data["edges"] + [edge]})
        load_book(revised)
        proposal = self.reg._propose(actor, "branch", TRACK, revised, [job["manifest"]], record)
        return record | {"proposal": proposal}

    def qualify(self, actor, proposal, packets, expires):
        self.reg.require(actor, "review")
        item = self.reg._get("proposal", proposal)
        if not item or item["track"] != TRACK or item["base"] != self.reg._latest(TRACK):
            raise Conflict("invalid predecessor")
        target = item["provenance"].get("target")
        if not target or target.get("obligations") != "joint":
            raise Conflict("re-propose with a signed joint incident")
        restart = item["provenance"].get("restart_from")
        if restart and restart != self._restart_basis(actor)["digest"]:
            raise Conflict("changed restart basis")
        parent = self.engine(self.old if restart else self.book(actor))
        service = self.engine(item["method"])
        oracle = self.engine(None)
        child = item["method"]["data"]["cards"][-1]["id"]
        rows = []
        proof = []
        # Determine routing from the verified incident and buyer contract, never
        # from the candidate's guard, selected card or response.
        controls = []
        for packet in packets:
            job = self.authenticate(packet)
            if not job or job["manifest"] in item["origins"]:
                raise Conflict("invalid or reused material")
            expected = oracle.audit(packet, {})
            if "reads" not in expected:
                raise Conflict("unusable qualification material")
            facts = job["facts"]
            applies = (facts["obligations"] == "joint" and
                       facts.get("scope", "file") == target.get("scope", "file"))
            label = ("unknown" if expected["result"] == "unknown" else
                     "positive" if applies else "old" if facts["claim"] == "registry" else "near")
            asset = key("ticket", {k: v for k, v in job.items() if k != "id"})
            if any(c[1]["id"] == job["id"] or c[2] == asset for c in controls):
                raise Conflict("derived duplicate")
            controls.append((packet, job, asset, expected["result"], label, applies))
        support = set()
        for packet, job, asset, expected, label, applies in controls:
            prior = parent.audit(packet, {})
            got = service.audit(packet, {})
            origin = key("group", job["package"], label)
            ok = (got["result"] == expected and "card" in got and "card" in prior
                  and (got["card"] == child) == applies
                  and (applies or got["card"] == prior["card"]))
            independent = job["package"] != item["provenance"]["source_package"]
            corrected = (independent and ok and label == "positive" and prior["result"] != "unknown"
                         and prior["result"] != expected)
            proof.append(
                dict(
                    id=job["id"],
                    asset=asset,
                    origin=origin,
                    expected=expected,
                    label=label,
                    independent=independent,
                    manifest=job["manifest"],
                    previous=prior["result"],
                    corrected=corrected,
                    observed=got["result"],
                    passed=ok,
                    card=got.get("card"),
                )
            )
            # Distinct versions or questions on one package give only one vote per role.
            identity = (label, job["manifest"])
            if independent and label != "unknown" and origin not in support and identity not in support:
                support.update((identity, origin))
                rows.append(dict(case=job["id"], asset=asset, origin=origin, label=label, passed=ok))
        error = "failed_control" if any(not p["passed"] for p in proof) else None
        if not error and (not any(p["corrected"] for p in proof)
                          or not {"unknown", "after_cutoff", "by_cutoff"} <= {p["expected"] for p in proof}):
            return self.reg._review(actor, proposal, [], expires, proof)
        return self.reg._review(actor, proposal, rows, expires, proof, error=error)
