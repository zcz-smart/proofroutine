"""Host-owned local learning interface over E6. Exports can only produce previews."""
from dataclasses import dataclass
from time import perf_counter_ns
from copy import deepcopy

from experience_core.guarded_branches import card
from experience_core.signed_packet import signed
from proofroutine.learning.plans import minimal
from proofroutine.contracts import Conflict,key,labels
from .common import digest


@dataclass(frozen=True)
class Domain:
    name: str
    version: str
    original: dict
    editable: frozenset
    visible: frozenset
    execute: object

    def __post_init__(self):
        labels(self.name,self.version,*self.visible,*self.editable)
        if not self.editable<=self.original.keys() or not self.editable or not callable(self.execute):
            raise ValueError("unregistered method")
        if self.visible & {"domain","answer","id","expected","target","version","score","labels","truth"}:
            raise ValueError("not a public fact")

    @property
    def root(self):
        return card({"domain":self.name},self.original)

    def perform(self,method,job):
        if (set(job)!={"facts","input"} or set(job["facts"])!=self.visible or
               any(type(v) not in (str,int,bool) for v in job["facts"].values())):
            raise Conflict("unexpected inputs")
        return self.execute(deepcopy(method["steps"]),deepcopy(job["input"]))


def contains(guard,facts):
    return all(k in facts and digest(v)==digest(facts[k]) for k,v in guard.items())


class Learning:
    """The host supplies the pure domain function, clock, roles and pinned witness key."""
    def __init__(self,registry,domain):
        self.reg,self.domain=registry,domain
        self.track=key("phase6-domain",domain.name,domain.version,domain.root,sorted(domain.visible),sorted(domain.editable))

    def _case(self,packet):
        row=self.reg.verify(packet)
        if (not row or set(row)!={"origin","track","job","expected","role","scope","expires"}
                or row["track"]!=self.track or row["scope"]!=self.reg.scope
                or type(row["expires"]) is not int or row["expires"]<=self.reg.clock()
                or row["expected"] is None):
            raise Conflict("missing current witness")
        labels(row["origin"])
        return row

    def propose(self,actor,incident,proposal,trace,*,restart=False):
        self.reg.require(actor,"propose")
        report=self._case(incident)
        if report["role"]!="practice" or set(proposal)!={"guard","edits","author"}:
            raise Conflict("need a verified incident and an attributed proposal")
        labels(proposal["author"])
        active=self.reg.current(actor,self.track)
        previous=self.reg._latest(self.track)
        if restart!=bool(previous and not active):
            raise Conflict("explicit restart from original required after withdrawal")
        parent=active["method"]["child"] if active else self.domain.root
        job=report["job"]
        facts=job["facts"] | {"domain":self.domain.name}
        if (not set(proposal["guard"])<=self.domain.visible or not contains(proposal["guard"],facts)
                or not contains(parent["guard"],facts)):
            raise Conflict("private condition")
        trial=[]
        def passes(steps):
            out=self.domain.perform(dict(steps=steps),job)
            valid=out is not None and digest(out)==digest(report["expected"])
            trial.append(dict(steps=steps,output=digest(out),valid=valid))
            return valid
        if passes(parent["steps"]):
            raise Conflict("old method still works")
        child,edge=minimal(parent,facts,proposal["guard"],proposal["edits"],
                            editable=self.domain.editable,passes=passes)
        method=dict(parent=parent,child=child,edge=edge)
        provenance=dict(trace=trace,proposal=proposal,incident=incident,tests=trial,
                        inherits=bool(active),restart=restart)
        return self.reg._propose(actor,"branch",self.track,method,[report["origin"]],provenance)

    def review(self,actor,proposal,packets,expires):
        self.reg.require(actor,"review")
        item=self.reg._get("proposal",proposal)
        if not item or item["track"]!=self.track or item["base"]!=self.reg._latest(self.track):
            raise Conflict("different or stale proposal")
        incident=self._case(item["provenance"]["incident"])
        seen={digest(incident["job"]["input"])}
        methods=item["method"]
        if expires>incident["expires"]:
            raise Conflict("exceeds mandate")
        rows,proof=[],[]
        for packet in packets:
            row=self._case(packet)
            job,role=row["job"],row["role"]
            asset=digest(job["input"])
            if asset in seen or role not in ("positive","near","old") or expires>row["expires"]:
                raise Conflict("reused or unsupported validation")
            seen.add(asset)
            facts=job["facts"]|{"domain":self.domain.name}
            previous=self._choose(actor,facts)
            if previous is None:
                old=methods["parent"] if item["provenance"]["restart"] else self.domain.root
            else:
                old=previous
            observed=self.domain.perform(old,job)
            selected=contains(methods["child"]["guard"],facts)
            candidate=self.domain.perform(methods["child"],job) if selected else observed
            correct=digest(candidate)==digest(row["expected"])
            fixed=correct and digest(observed)!=digest(candidate) and old==methods["parent"]
            passed=selected==(role=="positive") and correct and (not selected or fixed)
            rows.append(dict(case=digest(job),asset=asset,origin=row["origin"],label=role,passed=passed))
            proof.append(dict(packet=packet,selected=selected,previous=observed,candidate=candidate,
                              corrected=fixed,passed=passed))
        return self.reg._review(actor,proposal,rows,expires,proof)

    def _choose(self,actor,facts):
        record=self.reg.current(actor,self.track)
        if not record and self.reg._latest(self.track):
            return None
        while record:
            method=record["method"]
            if contains(method["child"]["guard"],facts):
                return method["child"]
            record=self.reg.history(actor,record["depends"]) if record["depends"] else None
        return self.domain.root

    def export(self,actor,private):
        self.reg.require(actor,"attempt")
        active=self.reg.current(actor,self.track)
        if not active or self.reg.frozen:
            raise Conflict("no current method")
        packet=signed(private,dict(track=self.track,version=active["version"],scope=self.reg.scope,
                                   method=digest(active["method"]),publishable=False))
        if not self.reg.verify(packet):
            raise Conflict("untrusted signer")
        return packet

    def preview(self,actor,packet,job):
        self.reg.require(actor,"attempt")
        start=perf_counter_ns()
        def authorized():
            active=self.reg.current(actor,self.track)
            return active and not self.reg.frozen and self.reg.verify(packet)==dict(
                track=self.track,version=active["version"],scope=self.reg.scope,
                method=digest(active["method"]),publishable=False)
        held=dict(status="held",publishable=False)
        if not authorized():
            return held
        method=self._choose(actor,job["facts"]|{"domain":self.domain.name})
        if not method:
            return held
        value=self.domain.perform(method,job)
        if value is None or not authorized():
            return held
        return dict(status="preview",publishable=False,method=method["id"],product=value,
                    elapsed_ns=perf_counter_ns()-start)
