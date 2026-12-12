"""Bounded diagnosis from public observations, fresh reads and scoped receipts."""

from hashlib import sha256
import re
from subprocess import check_output
from zipfile import ZipFile

from experience_core.guarded_branches import card, contains
from proofroutine.contracts import key
from .plans import search, minimal

OLD = {
    "git": dict(source="inbox", filter="AM", reader="lines"),
    "zip": dict(source="inbox", filter="nonempty", reader="name"),
}
ALTERNATIVES = {
    "git": ({"reader": "nul"}, {"filter": "AMT"}),
    "zip": ({"reader": "entry"}, {"filter": "files"}),
}
PUBLIC = {"key", "facts", "refs", "cached"}


def diagnose(reason, *, choices=(), excluded=()):
    direct = {
        "temporary_failure": ("retry", "reopen"),
        "missing_evidence": ("hold", "request_receipt"),
        "not_authorized": ("hold", "check_authority"),
        "edition_changed": ("hold", "check_edition"),
        "wrong_method": ("fallback", "verify_alternative"),
        "step_failure": ("propose", "test_edit"),
        "unknown_effect": ("reconcile", "query_effect"),
    }
    if reason in direct:
        action, check = direct[reason]
        return dict(reason=reason, action=action, check=check, remaining=[])
    alive = sorted(set(choices) - set(excluded))
    if choices and not alive:
        return dict(reason="unexplained", action="propose", check="test_new_method", remaining=[])
    return dict(
        reason="unknown",
        action="hold",
        check="contrast" if len(alive) > 1 else "seek_witness",
        remaining=alive,
    )


class Files:
    def __init__(self, git, archives):
        self.git, self.archives = git, archives

    def read(self, d, job, recipe, *, cached=False):
        if set(job) != PUBLIC or d not in OLD or set(recipe) != set(OLD[d]):
            raise ValueError("expected a public order and registered operations")
        if recipe["source"] not in ("inbox", "review", "dispatch"):
            raise ValueError("unknown source")
        for name in ("filter", "reader"):
            if recipe[name] not in {OLD[d][name], *(x.get(name) for x in ALTERNATIVES[d] if name in x)}:
                raise ValueError("unsupported operation")
        ref = job["cached"] if cached else job["refs"][recipe["source"]]
        if d == "git":
            if (
                not isinstance(ref, list)
                or len(ref) != 2
                or not all(re.fullmatch("[0-9a-f]{40}", x) for x in ref)
            ):
                raise ValueError("expected two registered objects")
            nul = recipe["reader"] == "nul"
            wire = check_output(
                [
                    "git",
                    "--git-dir=" + str(self.git),
                    "-c",
                    "core.quotepath=true",
                    "diff",
                    "--no-ext-diff",
                    "--no-renames",
                    "--diff-filter=" + recipe["filter"],
                    "--name-only",
                    *(["-z"] if nul else []),
                    *ref,
                    "--",
                ],
                timeout=15,
            )
            return sorted(x.decode("utf8") for x in wire.split(b"\x00" if nul else b"\n") if x)
        if not isinstance(ref, str) or not re.fullmatch("[0-9a-f]{64}", ref):
            raise ValueError("expected a registered archive")
        result = []
        path = self.archives / (ref + ".zip")
        if sha256(path.read_bytes()).hexdigest() != ref:
            raise ValueError("changed archive")
        with ZipFile(path) as archive:
            members = archive.infolist()
            if len(members) > 4096 or sum(x.file_size for x in members) > 64 * 1024 * 1024:
                raise ValueError("archive resource limit")
            for item in members:
                if item.is_dir() or (recipe["filter"] == "nonempty" and not item.file_size):
                    continue
                data = archive.read(item if recipe["reader"] == "entry" else item.filename)
                result.append([item.filename, sha256(data).hexdigest()])
        return result


class DiagnosticService:
    def __init__(self, registry, domain, files):
        self.reg, self.domain, self.files = registry, domain, files
        self.track = "diagnosis-" + domain
        self.original = OLD[domain]

    def investigate(self, actor, job, check, ask, *, allow_joint=False):
        self.reg.require(actor, "propose")

        def test(recipe, **options):
            return check(self.files.read(self.domain, job, recipe, **options))

        if test(self.original, cached=True):
            return dict(action="unchanged")
        if job["cached"] != job["refs"]["inbox"]:
            if test(self.original):
                return diagnose("temporary_failure")
            return diagnose("unknown", choices=["source", "reader", "filter"])
        guard = {"edition": job["facts"]["edition"], "workflow": job["facts"]["workflow"]}
        proof = None
        if job["facts"]["basis"] == "registered":
            packet = ask()
            proof = self.reg.verify(packet)
            if (
                not proof
                or proof.get("business") != self.reg.business
                or proof.get("edition") != guard["edition"]
                or proof.get("source") not in ("dispatch", "review")
            ):
                return diagnose("missing_evidence")
            guard["basis"] = "registered"
            patches = [{"source": proof["source"]}]
        else:
            patches = ALTERNATIVES[self.domain]
        cache = {key("steps", self.original): False}

        def passed(steps):
            ident = key("steps", steps)
            if ident not in cache:
                cache[ident] = test(steps)
            return cache[ident]

        patch, trace = search(patches, lambda change: passed(self.original | change))
        if not patch and allow_joint and len(patches) == 2:
            joint = patches[0] | patches[1]
            if passed(self.original | joint):
                patch = joint
                trace.append({"patch": joint, "passed": True})
        if not patch:
            return diagnose(
                "unknown", choices=["reader", "filter"], excluded=[next(iter(p)) for p in patches]
            )
        child, edge = minimal(
            card({}, self.original),
            job["facts"],
            guard,
            patch,
            editable=set(self.original),
            passes=passed,
        )
        decision = diagnose("wrong_method" if proof else "step_failure")
        proposal = self.reg._propose(
            actor,
            "branch",
            self.track,
            child,
            [key("asset", job["refs"])],
            dict(source="bounded_search", trace=trace, assignment=proof, edits=edge, job=job["key"]),
        )
        return decision | dict(
            action="revise", proposal=proposal, trace=trace, edits=patch, ablations=edge["ablations"]
        )

    def assess(self, actor, proposal, examples, expires):
        self.reg.require(actor, "review")
        item = self.reg._get("proposal", proposal)
        if not item or item["track"] != self.track:
            raise ValueError("wrong domain")
        method = item["method"]
        rows = []
        for job, packet in examples:
            body = self.reg.verify(packet)
            asset = key("asset", job["refs"])
            if not body or (body["business"], body["job"]) != (self.reg.business, key("order", job)):
                raise PermissionError("untrusted qualification evidence")
            applies = contains(method["guard"], job["facts"])
            actual = self.files.read(self.domain, job, method["steps"] if applies else self.original)
            ok = key("output", actual) == body["digest"] and applies == (body["label"] == "positive")
            rows.append(dict(case=job["key"], origin=asset, asset=asset, label=body["label"], passed=ok))
        return self.reg._review(actor, proposal, rows, expires, [p for _, p in examples])

    def process(self, actor, job, allowed):
        self.reg.require(actor, "attempt")
        active = self.reg.current(actor, self.track)
        method = active and active["method"]
        applies = bool(method and contains(method["guard"], job["facts"]))
        recipe = method["steps"] if applies else self.original
        if not allowed:
            return None, "no_final_permission", None
        if job["facts"]["basis"] == "registered" and recipe["source"] == "inbox":
            options = [
                self.files.read(self.domain, job, recipe | dict(source=k)) for k in ("dispatch", "review")
            ]
            return (
                (options[0], "unanimous", None)
                if options[0] == options[1]
                else (None, "missing_assignment", None)
            )
        return (
            self.files.read(self.domain, job, recipe),
            "branch" if applies else "old",
            active["version"] if applies else None,
        )
