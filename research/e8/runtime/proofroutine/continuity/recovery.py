"""Separate byte identity, buyer edition, dependencies and time-limited approval."""

from hashlib import sha256
from proofroutine.contracts import key, number, labels, Conflict


def csv_reviewer(source, output, verify_step):
    from proofroutine.compat.domains import terminal

    def review(step, body, old, context):
        if step == "buyer-acceptance":
            return (
                output.read_bytes() == body
                and terminal("csv", source, output)
                and output.read_bytes() == body
            )
        return verify_step(step, body, old, context)

    return review


class Recovery:
    def __init__(self, graph):
        self.g, self.j = graph, graph.j

    def review(
        self,
        actor,
        uid,
        card,
        body,
        edition,
        contract,
        expires,
        *,
        previous=None,
        relation=None,
        trial=None,
        verify,
        now=0
    ):
        self.j.require(actor, "review")
        labels(card, edition, contract)
        if trial is not None:
            labels(trial)
        number(expires, 1)
        digest = sha256(body).hexdigest()
        with self.j.write():
            path = self.g.select(card, now=now, delivery=(contract, edition))
            if not path or number(now) >= expires:
                raise Conflict("missing proof")
            old = self.j.get("approval", previous) if previous else None
            if previous and (not old or old["trial"] is not None or old["card"] != card):
                raise Conflict("invalid predecessor")
            changes = []
            if not old or old["digest"] != digest:
                changes.append("fetch-original")
            if old and (old["edition"] != edition or old["contract"] != contract):
                if not relation or not verify("relationship", body, old, relation):
                    raise Conflict("missing relationship")
                changes.append("relationship")
            for step, proof in path.items():
                if not old or old["path"].get(step) != proof or old["digest"] != digest:
                    changes.append("redo:" + step)
            changes += ["current-proof", "buyer-acceptance"]
            if not all(verify(step, body, old, path) for step in changes if step != "relationship"):
                raise Conflict("failed review")
            data = dict(
                card=card,
                digest=digest,
                edition=edition,
                contract=contract,
                path=path,
                expires=expires,
                issued=now,
                previous=previous,
                relation=relation,
                checks=changes,
                trial=trial,
            )
            if previous:
                if previous == uid:
                    raise Conflict("new approval required")
                self.j.put("ended", previous, dict(successor=uid))
            self.j.put("approval", uid, data, blob=body)
            return data

    def stop(self, actor, uid, reason):
        self.j.require(actor, "review")
        with self.j.write():
            if not self.j.get("approval", uid):
                raise Conflict("unknown approval")
            self.j.put("ended", uid, dict(reason=reason))

    def current(self, uid, effect, digest, edition, contract, now):
        r = self.j.get("approval", uid)
        if not r or self.j.get("ended", uid) or not r["issued"] <= number(now) < r["expires"]:
            return False
        if r["trial"] is not None and r["trial"] != effect:
            return False
        return (digest, edition, contract) == (
            r["digest"],
            r["edition"],
            r["contract"],
        ) and self.g.select(r["card"], now=now, delivery=(contract, edition)) == r["path"]

    def rollback(self, actor, snapshot, now, contract):
        self.j.require(actor, "activate")
        with self.j.write():
            retained = []
            for uid in snapshot:
                r = self.j.get("approval", uid)
                if (
                    r
                    and not r["trial"]
                    and self.current(uid, None, r["digest"], r["edition"], contract, now)
                ):
                    retained.append(uid)
            self.j.put(
                "restored",
                key("view", snapshot, self.j.store.revision),
                dict(requested=snapshot, retained=retained, at=now),
            )
            return retained
