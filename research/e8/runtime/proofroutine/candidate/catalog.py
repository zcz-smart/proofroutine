"""Frozen host-side dispatch table. Only adapter-controlled arguments enter the worker."""

from importlib import import_module
from .extensions import require

# Each tuple is an operation and its delivery class, in T01..T37 order.
ROUTES = [
    ("compat:ExperienceWorkspace.process", "core"),
    ("compat:ScopedWorkspace.process", "core"),
    ("candidate.domains:preview", "core"),
    ("learning.workspace:Workspace.propose_conditions", "research"),
    ("learning.plans:demonstrate", "research"),
    ("learning.plans:search", "optional"),
    ("learning.release:ReleaseLearning.qualify", "research"),
    ("learning.diagnosis:DiagnosticService.investigate", "optional"),
    ("learning.plans:restore", "research"),
    ("learning.diagnosis:diagnose", "research"),
    ("candidate.domains:calendar", "research"),
    ("learning.bridges:bridge", "optional"),
    ("continuity.recovery:Recovery.review", "research"),
    ("candidate.domains:absent", "research"),
    ("candidate.domains:verify_manifest", "optional"),
    ("!experience_core.replacement_witness:decide", "research"),
    ("candidate.domains:locate", "research"),
    ("candidate.domains:reconcile", "research"),
    ("learning.workspace:Relations.discover", "optional"),
    ("!experience_core.receipt_choices:compare_explanations", "optional"),
    ("learning.qualification:Qualification.daily", "optional"),
    ("learning.registry:Registry.trial", "research"),
    ("continuity.inbox:Inbox.receive", "research"),
    ("continuity.dependencies:Dependencies.observe", "research"),
    ("continuity.publication:Publication.validate", "research"),
    ("continuity.strategy:Strategies.decide", "shadow"),
    ("continuity.strategy:Strategies.observe", "shadow"),
    ("continuity.recovery:Recovery.rollback", "research"),
    ("continuity.delivery:Desk.take", "research"),
    ("continuity.delivery:Desk.batch", "research"),
    ("continuity.dependencies:Dependencies.select", "research"),
    ("candidate.paired:PairedAudit.measure", "research"),
    ("continuity.planning:plan", "optional"),
    ("continuity.finance:Account.settle", "research"),
    ("continuity.finance:Account.book", "optional"),
    ("candidate.paired:PairedAudit.observe", "research"),
    ("candidate.paired:PairedAudit.report", "research"),
]
CATALOG = {f"T{n:02}": v for n, v in enumerate(ROUTES, 1)}


class Host:
    def __init__(self, *, research=False, enabled=(), disabled=(), shadow_journal=None):
        self.enabled, self.disabled = frozenset(enabled), frozenset(disabled)
        if (self.enabled | self.disabled) - CATALOG.keys():
            raise ValueError("unknown capability")
        self.research, self.shadow = research, shadow_journal

    def resolve(self, code, version=1):
        if type(version) != int or version != 1 or code not in CATALOG:
            raise ValueError("unknown operation")
        spec, mode = CATALOG[code]
        if (
            code in self.disabled
            or mode != "core"
            and not self.research
            or mode in ("optional", "shadow")
            and code not in self.enabled
        ):
            raise PermissionError(code)
        if mode == "shadow":
            if (
                self.shadow is None
                or self.shadow.guard
                or not self.shadow.store.workspace.startswith("shadow/")
            ):
                raise PermissionError("isolated store required")
        if mode != "core":
            require("signatures")
        if code == "T07":
            require("release")
        module, path = spec.split(":")
        target = import_module(module[1:] if module.startswith("!") else "proofroutine." + module)
        for name in path.split("."):
            target = getattr(target, name)
        if mode == "shadow":

            def limited(strategy, *args, **kwargs):
                if (
                    strategy.j is not self.shadow
                    or self.shadow.guard
                    or "limited" in strategy.modes.values()
                ):
                    raise PermissionError("shadow only")
                return target(strategy, *args, **kwargs)

            return limited
        if code == "T12":

            def framework(name, service):
                if name not in ("langgraph", "llamaindex"):
                    raise ValueError("unsupported framework")
                require(name)
                return target(name, service)

            return framework
        return target
