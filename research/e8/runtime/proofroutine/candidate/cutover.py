"""Stopped-store migration. Trusted controller holds the writer lease until it has fenced the next host."""

from proofroutine.contracts import Conflict, key


KINDS = (
    "settled",
    "dispatch",
    "cost",
    "limit",
    "refund",
    "posting",
    "expired",
    "signal",
    "ended",
    "approval",
    "used",
    "manual",
    "attempted",
    "buyer",
    "terms",
)


def inventory(j):
    result = {k: {} for k in KINDS}
    for _, kind, uid, data in j.rows(*KINDS):
        result[kind][uid] = key("payload", data)
    from proofroutine.continuity.finance import Account

    account = Account(j)
    result["pending"] = sorted(
        uid for uid in result["dispatch"] if uid not in result["settled"] and not account.cancelled(uid)
    )
    return result


def copy_stopped(j, actor, path):
    j.require(actor, "backup")
    before = j.store.verify()
    chain = j.store.backup(path)
    if chain != before or j.store.verify() != before:
        raise Conflict("writer active")
    return dict(
        chain=chain, revision=j.store.revision, workspace=j.store.workspace, inventory=inventory(j)
    )


def check_copy(j, manifest):
    if (
        manifest["workspace"] != j.store.workspace
        or j.store.verify() != manifest["chain"]
        or manifest["revision"] != j.store.revision
        or manifest["inventory"] != inventory(j)
    ):
        raise Conflict("copy not current")


def rollback(j, actor, manifest):
    """A decision alone never grants publishing rights. Any new effect requires a mapped, rechecked successor."""
    j.require(actor, "configure")
    j.store.verify()
    with j.write():
        seq = manifest["revision"]
        if seq:
            if j.store.db.execute("SELECT chain FROM events WHERE seq=?", (seq,)).fetchone() != (
                manifest["chain"],
            ):
                raise Conflict("foreign snapshot")
        elif manifest["chain"] != j.store.workspace:
            raise Conflict("wrong workspace")
        changes = [dict(seq=n, kind=k, id=u) for n, k, u, _ in j.rows() if n > seq and k != "handoff"]
        return dict(
            action="stop" if changes else "eligible-for-fenced-takeover",
            new=changes,
            pending=inventory(j)["pending"],
            can_publish=False,
        )
