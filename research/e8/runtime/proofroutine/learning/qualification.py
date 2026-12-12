"""Adapters for scoped file workflows and reuse of dual-signed routine receipts."""

from hashlib import sha256
from experience_core.file_workflows import valid_workflow
from experience_core.recipe_qualification import certify
from experience_core.routine_qualification import RoutineQualification
from experience_core.signed_packet import verifier
from proofroutine.contracts import key, Conflict


class Qualification:
    """Constructed by the host, never by a proposal. Issuer keys are fixed for the workspace."""

    def __init__(self, registry, operator_key):
        self.reg = registry
        self.buyer_key = registry._get("learning_authority", registry.scope)["key"]
        if bytes.fromhex(self.buyer_key) == bytes.fromhex(operator_key):
            raise PermissionError("separate operator and witness required")
        self.operator_key = operator_key
        with registry.store.write(registry.store.revision):
            registry._put("operator_key", registry.scope, {"key": operator_key})

    def workflow(self, actor, scope, candidate, origin):
        if not valid_workflow(scope, candidate.get("recipe")):
            raise ValueError("unsupported workflow")
        return self.reg._propose(
            actor, "workflow", "file-" + scope, candidate, [origin], dict(scope=scope)
        )

    def certify_file(self, actor, proposal, grant, packets, books, material, current, expires):
        self.reg.require(actor, "review")
        item = self.reg._get("proposal", proposal)
        if not item or item["kind"] != "workflow":
            raise Conflict("wrong candidate")

        def checked(digest):
            raw = material(digest)
            if raw is None or sha256(raw).hexdigest() != digest:
                return None
            return raw

        auth = verifier(self.operator_key)(grant)
        if not auth or auth.get("scope") != item["provenance"]["scope"]:
            raise PermissionError("unbound grant")
        result, verified = certify(
            item["method"],
            grant,
            packets,
            books=books,
            reviewer=verifier(self.operator_key),
            buyer=self.reg.verify,
            material=checked,
            current=current,
        )
        if verified is None:
            state = result["state"]
            pending = (
                state
                in {"original-unavailable", "insufficient-independent-coverage", "incomplete-evidence"}
                and len(packets) <= 32
            )
            return self.reg._review(
                actor, proposal, [], expires, result, error=None if pending else state
            )
        child, edits, evidence = verified
        rows = [
            dict(case=b["case"], origin=b["origin"], asset=b["asset"], label=b["class"], passed=True)
            for b in (self.reg.verify(p) for p in packets)
        ]
        return self.reg._review(
            actor, proposal, rows, expires, dict(child=child, edits=edits, evidence=evidence)
        )

    def propose_policy(self, actor, kind, method, origin):
        if kind == "ranking":
            record = self.reg._get("learning_input", origin)
            if not record or not record["first_success"] or record["method"] != method:
                raise Conflict("an observed winner is required")
            plan = dict(plan=method, condition=record["condition"], domain=record["domain"])
            origin = record["origin"]
        elif kind == "evidence" and method in ("one_distinguishing_order", "current_assignment"):
            plan = dict(operation=method, limit=1, version=1)
        else:
            raise ValueError("unregistered operation")
        return self.reg._propose(
            actor, kind, kind + "-" + key("policy", plan), plan, [origin], {"origin": "receipt"}
        )

    def daily(self, actor, proposal, mandate, packets, expires):
        self.reg.require(actor, "review")
        from experience_core.routine_qualification import Obligation

        item = self.reg._get("proposal", proposal)
        spec = verifier(self.operator_key)(mandate)
        if (
            not item
            or item["kind"] not in ("ranking", "evidence")
            or not spec
            or spec.get("scope") != self.reg.scope
            or spec.get("proposal") != proposal
            or not spec.get("needs")
        ):
            raise PermissionError("independent mandate required")
        needs = [Obligation(**n["need"]) for n in spec["needs"]]
        groups = {n["need"]["name"]: n["label"] for n in spec["needs"]}
        verifier_ = RoutineQualification(
            buyer_key=self.buyer_key,
            operator_key=self.operator_key,
            contract=proposal,
            now=self.reg.clock(),
            excluded=item["origins"],
        )
        verdict = verifier_.select(needs, packets)
        if not verdict["certified"]:
            rejected = any("contradiction" in v for v in verdict["unconfirmed"].values())
            return self.reg._review(
                actor, proposal, [], expires, verdict, error="contradiction" if rejected else None
            )
        rows = []
        for name, r in verdict["accepted"].items():
            body = r["packet"]["body"]
            expires = min(expires, body["expires"])
            rows.append(
                dict(
                    case=r["order"],
                    origin=body["operation"]["body"]["source"],
                    asset=r["material"],
                    passed=True,
                    label=groups[name],
                )
            )
        return self.reg._review(actor, proposal, rows, expires, verdict)
