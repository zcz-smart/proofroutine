"""Common first-response tool boundary. No source paths, labels or private answers in packets."""
from dataclasses import dataclass
from itertools import product
from time import perf_counter_ns
from experience_core.guarded_branches import card,contains
from .common import digest,check

SCHEMAS={
    "table":{"row":["rate","units","product","difference","sum_pair"],"report":["list","total","max"]},
    "archive":{"select":["all","py","data"],"name":["path","dotted","leaf"]},
}
MANUAL={
    "table":("The table has fields units and rate, one row per order line. Each rate quotes one item. "
             "Line identity and row order are meaningful for schedules. The cashier books a single transaction "
             "per invoice. Reports in the catalog are schedules of rates. "
             "row chooses a field, product multiplies units by rate, difference is units minus rate, "
             "sum_pair adds both fields. report operates on the resulting list. All outputs use decimal arithmetic."),
    "archive":("Inventory receives every payload path, including resources and type markers. "
               "The import desk accepts Python source modules, no packaging metadata. "
               "select py keeps .py names, data keeps others. name dotted removes the .py suffix and "
               "uses dot separators (preserve __init__); leaf removes the directory; path preserves paths. "
               "All outputs are sorted."),
}
SYSTEM="""You handle a rejected job. An existing method was previously accepted. Some jobs may have a stale observation,
a missing assignment, or a new requirement. You can inspect supplied data, read the handbook, reopen the
original with the old recipe, query an assignment once, or test at most two recipes. Never infer authorization
from the payload. Decide what to do. Only use the supplied facts for a reusable condition; never use identifiers.
Return one JSON object per turn. No prose or chain of thought. In the first object include 'hypotheses'
(a list of two possible causes) and 'intent' (retry, query, revise or hold). For every action include a short
'reason' citing an observation or expected effect. Choose an 'action' from:
manual (read), inspect (current input), reopen (check old recipe), query (include 'question' and 'if_answer'
describing how the answer changes your decision), trial (include 'edits', a dictionary of changed settings),
finish (include 'decision': retry, query, revise or hold). To finish with revise include 'guard' as a nonempty
dictionary of observable conditions copied from facts, and 'edits' as a dictionary of only changed settings.
On success after a retry or assignment, no edits are needed. At most 6 turns including finish.
Only a validated output may be used. An acceptance check for practice is available through trial or reopen.
Do not generalize a temporary failure or lack of authority. No direct access to validation or test material."""


def parent(kind):
    return card({"kind":kind},{k:v[0] for k,v in SCHEMAS[kind].items()})


def compute(kind,payload,steps):
    from decimal import Decimal
    schema=SCHEMAS[kind]
    if set(steps)!=set(schema) or any(v not in schema[k] for k,v in steps.items()):
        raise ValueError("unknown operation")
    if kind=="table":
        values=[]
        for pair in payload:
            x,y=map(Decimal,pair)
            values.append(dict(rate=y,units=x,product=x*y,difference=x-y,sum_pair=x+y)[steps["row"]])
        out=dict(list=values,total=[sum(values)],max=[max(values)])[steps["report"]]
        return [str(v.normalize()) for v in out]
    values=[s for s in payload if steps["select"]=="all" or (steps["select"]=="py")==s.endswith(".py")]
    return sorted(dict(path=s,dotted=s.removesuffix(".py").replace("/","."),leaf=s.split("/")[-1])[steps["name"]]
                  for s in values)


def fits(kind,edits):
    old=parent(kind)["steps"]
    return isinstance(edits,dict) and bool(edits) and all(k in old and v in SCHEMAS[kind][k] and old[k]!=v
                                                          for k,v in edits.items())


def preview(items):
    return dict(size=len(items),examples=items[:4]+items[4:][-2:])


class Desk:
    def __init__(self,job,check_result,ask):
        self.job=job
        self.check_result=check_result
        self.ask=ask
        self.kind=k=job["facts"]["kind"]
        self.old=parent(k)["steps"]
        self.observation=dict(facts=job["facts"],previous=self.old,settings=SCHEMAS[k],
            failure=job["failure"],last_preview=preview(job["observed"]),history=job["history"])
        self.log=[]
        self.trials=0
        self.receipt=None
        self.reopened=False
        self.closed=False

    def apply(self,request):
        if self.closed or len(self.log)>=6:
            raise ValueError("closed")
        t=perf_counter_ns()
        result=self._tool(request)
        self.log.append(dict(action=request,result=result,ns=perf_counter_ns()-t))
        return result

    def _tool(self,r):
        if not isinstance(r,dict):
            return {"error":"object required"}
        action=r.get("action")
        if action=="finish":
            self.closed=True
            return {"decision":r.get("decision")}
        if action=="manual":
            return {"text":MANUAL[self.kind]}
        if action=="inspect":
            return preview(self.job["input"])
        if action=="query":
            if self.receipt is not None or not r.get("question") or not r.get("if_answer"):
                return {"error":"one request with question and if_answer required"}
            self.receipt=self.ask()
            return self.receipt
        if self.job["facts"]["basis"]=="assigned" and not (self.receipt or {}).get("authorized"):
            return {"error":"assignment required"}
        if action=="reopen" and not self.reopened:
            self.reopened=True
            steps=self.old
        elif action=="trial" and self.trials<2:
            self.trials+=1
            if not fits(self.kind,r.get("edits")):
                return {"error":"unsupported edit"}
            steps=self.old|r["edits"]
        else:
            return {"error":"unknown action or exhausted budget"}
        output=compute(self.kind,self.job["input"],steps)
        return dict(accepted=self.check_result(output),preview=preview(output))
