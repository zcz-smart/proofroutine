"""Application boundary. The trusted launcher supplies authenticated grants and actor IDs."""

from dataclasses import asdict
import json

from .contracts import Conflict, State
from .access import TRUSTED_FIELDS
from .storage import Store, objects_hash


class Workspace:
    def __init__(self, path, name, policy):
        self._store = Store(path, name)
        self.policy = policy
        self.name = name

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self._store.__exit__(*args)

    @property
    def revision(self):
        return self._store.revision

    def require(self, actor, business, action):
        return self.policy.require(actor, self.name, business, action)

    def submit(self, actor, task, signals, received, expected, original=None):
        if task.workspace != self.name:
            raise PermissionError("cross-workspace task")
        grant = self.require(actor, task.business, "submit")
        if not set(signals) <= grant.fields - TRUSTED_FIELDS or any(
            type(v) not in (str, bool, int) for v in signals.values()
        ):
            raise PermissionError("unapproved observation")
        if original is not None:
            if objects_hash(original) != task.input_hash:
                raise Conflict("original changed")
        with self._store.write(expected):
            if task.legacy:
                for business, identity, body in self._store.db.execute(
                    "SELECT business,identity,body FROM events WHERE kind='task'"
                ):
                    if task.id == identity and business != task.business:
                        raise Conflict("legacy owner changed")
                    old = json.loads(body)["data"]["task"]
                    if (
                        business == task.business
                        and old["domain"] == task.domain
                        and old["legacy"]
                        and task.id != identity
                        and old["input_hash"] == task.input_hash
                    ):
                        raise Conflict("legacy duplicate input")
            return self._store.append(
                task.business,
                "task",
                task.id,
                received,
                {"task": asdict(task), "state": State.RECEIVED.value, "signals": signals},
                blob=original,
            )

    def observations(self, actor, business, cutoff, until):
        self.require(actor, business, "observe")
        rows = (
            dict(
                workspace=self.name,
                business=business,
                received=e["received"],
                kind="public",
                facts=e["data"]["signals"],
            )
            for e in self._store.history(business, cutoff, until)
            if e["kind"] == "task"
        )
        return self.policy.visible(actor, self.name, business, rows, until)

    def backup(self, actor, destination):
        # A business administrator is not a workspace-wide backup principal.
        self.require(actor, "*", "backup")
        return self._store.backup(destination)
