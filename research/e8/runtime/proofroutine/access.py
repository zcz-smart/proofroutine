"""Host-side policy. Callers receive a bound session, never credentials or database handles."""

from dataclasses import dataclass
from types import MappingProxyType

from .contracts import VERSION, Incompatible, labels, number

RIGHTS = {
    "operator": {"observe", "submit", "attempt", "explain"},
    "learner": {"observe", "propose"},
    "reviewer": {"observe", "verify", "review"},
    "publisher": {"observe", "verify", "publish", "activate"},
    "cashier": {"pay", "meter"},
    "witness": {"receive"},
    "auditor": {"explain"},
    "scorer": {"grade"},
    "administrator": {"configure", "backup"},
}
MODES = ("normal", "shadow", "replay")
READS = {"observe", "explain"}
SHADOW_ACTIONS = READS | {"receive", "attempt", "grade", "meter"}
# Explicitly public, typed signals. No score fields, hashes, free-form nested blobs or buyer rows.
TRUSTED_FIELDS = frozenset({"edition", "intake_channel"})
PUBLIC = TRUSTED_FIELDS | {"format", "purpose"}


@dataclass(frozen=True)
class Grant:
    workspace: str
    business: str
    role: str
    mode: str
    fields: frozenset[str] = frozenset()

    def __post_init__(self):
        labels(self.workspace, self.business)
        if self.role not in RIGHTS or self.mode not in MODES:
            raise PermissionError("unknown role or mode")
        if not isinstance(self.fields, frozenset) or not self.fields <= PUBLIC:
            raise PermissionError("unapproved fields")


class Policy:
    def __init__(self, grants):
        self._grants = MappingProxyType(dict(grants))

    def require(self, identity, workspace, business, action, protocol=VERSION):
        grant = self._grants.get(identity)
        if grant is None or (workspace, business) != (grant.workspace, grant.business):
            raise PermissionError("outside grant")
        if workspace.startswith("shadow/") and action not in SHADOW_ACTIONS:
            raise PermissionError("shadow effects forbidden")
        if action not in RIGHTS[grant.role] or grant.mode != "normal" and action not in READS:
            raise PermissionError("operation denied")
        if type(protocol) is not int or protocol != VERSION:
            raise Incompatible("unsupported protocol")
        return grant

    def visible(self, identity, workspace, business, records, cutoff):
        grant = self.require(identity, workspace, business, "observe")
        number(cutoff)
        return [
            {
                k: value
                for k, value in row["facts"].items()
                if k in grant.fields and type(value) in (str, bool, int)
            }
            for row in records
            if row["workspace"] == workspace
            and row["business"] == business
            and row["kind"] == "public"
            and number(row["received"]) <= cutoff
        ]
