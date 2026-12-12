"""Sealed-pair adapter and cost accounting. No payment or dispatch interface."""
from collections import Counter
from time import perf_counter_ns,time_ns
from experience_core.signed_packet import signed
from proofroutine.candidate.paired import PairedAudit
from proofroutine.contracts import Conflict,number,labels
from .common import digest

COSTS=("adaptation","research","model","tools","trials","qualification","write","maintenance",
       "human_review","wait","loss")
BASIS=("actual","measured","converted","simulated","unknown")


class Shadow:
    """The trusted caller supplies read-only local runners and independently authorized signers."""
    def __init__(self,journal,signers):
        if not journal.store.workspace.startswith("shadow/") or journal.guard:
            raise Conflict("dedicated shadow workspace required")
        self.j=journal
        self.signers=signers
        self.audit=PairedAudit(journal,signers={name:sk.public_key().public_bytes_raw().hex()
                                                for name,sk in signers.items()})

    def observe(self,uid,source,edition,first_seen,ordinal):
        return self.audit.observe("witness",uid,source,edition,first_seen,ordinal=ordinal)

    def compare(self,uid,snapshot,baseline,candidate,*,deadline=None,clock=time_ns):
        if self.j.get("pair",uid):
            raise Conflict("pair already sealed")
        arrival=self.j.get("arrival",uid)
        if not arrival or not arrival.get("ordinal"):
            raise Conflict("missing arrival")
        if set(snapshot)!={"input","cache","approvals","negative","budget"}:
            raise Conflict("missing state")
        # Collect both commitments before either runner can change local state.
        sides={}
        for arm in ("baseline","candidate"):
            context={k:digest(snapshot[k]) for k in ("input","cache","approvals","negative")}
            context.update(budget=number(snapshot["budget"]),as_of=number(clock()))
            packet=signed(self.signers[arm],dict(arm=arm,uid=uid,ordinal=arrival["ordinal"],
                                                  context=context,deadline=deadline))
            sides[arm]=dict(context=context,commitment=packet)
        from copy import deepcopy
        for arm,runner in (("baseline",baseline),("candidate",candidate)):
            start=perf_counter_ns()
            result=runner(deepcopy(snapshot))
            if set(result)!={"status","choice","attempts","queries","product"}:
                raise Conflict("invalid local result")
            sides[arm]["result"]=result | dict(elapsed_ns=perf_counter_ns()-start,ready_at=number(clock()))
        self.audit.pair("operator",uid,**sides,deadline=deadline)
        return self.j.get("pair",uid)

    def score(self,uid,status,product,received):
        self.audit.grade("scorer",uid,status,product,received)

    def report(self):
        return self.audit.report("auditor",self.j.store.revision)


def totals(order_ids,charges,*,basis,unit,reserve_from):
    """Integer minor units only. Pair-level common costs cancel. Unknown is not zero."""
    labels(unit)
    if basis not in BASIS[:-1] or not order_ids or len(set(order_ids))!=len(order_ids):
        raise ValueError("incommensurable or duplicate input")
    if not 0<=reserve_from<len(order_ids):
        raise ValueError("reserve window")
    index={v:i for i,v in enumerate(order_ids)}
    seen=set()
    covered=set()
    unknown=[]
    spend=Counter()
    delta=[0]*len(index)
    for row in charges:
        arm=row["arm"]
        category=row["category"]
        ref=row["ref"]
        labels(ref)
        if ref in seen or arm not in ("baseline","candidate","shared") or category not in COSTS:
            raise Conflict("duplicate charge or invalid allocation")
        seen.add(ref)
        if not row["orders"] or not set(row["orders"])<=index.keys():
            raise Conflict("unmatched expense")
        if row["basis"] not in BASIS:
            raise Conflict("missing cost basis")
        if row["basis"]=="unknown":
            unknown.append(ref)
            continue
        if row["unit"]!=unit or row["basis"]!=basis:
            continue
        n=number(row["amount"])
        at=index[row["incurred"]]
        # A shared investment enters only once, at the actual time incurred.
        spend[arm]+=n
        delta[at]+=n*{"baseline":1,"candidate":-1,"shared":0}[arm]
        for uid in row["orders"]:
            for k in (("baseline","candidate") if arm=="shared" else (arm,)):
                covered.add((uid,k,category))
    from itertools import accumulate,product
    gaps=set(product(index,("baseline","candidate"),COSTS))-covered
    cumulative=list(accumulate(delta))
    last=max((i for i,v in enumerate(cumulative) if v<=0),default=-1)
    final=not unknown and not gaps
    return dict(unit=unit,basis=basis,spend=dict(spend),known_curve=cumulative,
                gaps=sorted(gaps),unknown=unknown,complete=final,
                net=cumulative[-1] if final else None,
                first=next((order_ids[i] for i,v in enumerate(cumulative) if final and v>0),None),
                sustained=order_ids[last+1] if final and last+1<=reserve_from else None)
