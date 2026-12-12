"""A blind agent session over registered local callbacks. No arbitrary code, credentials or release."""
from copy import deepcopy
import json
from time import perf_counter_ns
from experience_core.relational_guard import candidate_guards
from .common import digest
from .lab import SYSTEM
from proofroutine.contracts import Conflict


def relations(practice,fields):
    """Enumerate inspectable integer relations on public practice rows, never activate them."""
    if not 2<=len(fields)<=6 or set(fields)&{"answer","id","target","score","truth","version"}:
        raise ValueError("provide 2-6 approved public columns")
    data=[]
    for values,label in practice:
        if type(label) is not bool or any(type(values.get(f)) is not int for f in fields):
            raise ValueError("missing practice fact")
        data.append(({f:values[f] for f in fields},label))
    return dict(author="program",observations=digest(data),conditions=candidate_guards(data,set(fields),{}))


def diagnose(domain,job,failure,history,*,respond,handbook,inspect,query,accept,options,
             authorized,author,previous=None,feedback=None):
    """Host controls every tool. Return a proposal and provenance only, never a usable approval."""
    if type(authorized) is not bool or not author:
        raise Conflict("need explicit authority and author")
    old=deepcopy(domain.original if previous is None else previous)
    if set(old)!=set(domain.original) or set(options)!=domain.editable or set(job["facts"])!=domain.visible:
        raise Conflict("check the domain contract")
    opening=dict(facts=job["facts"],previous=old,failure=failure,history=history,settings=options)
    if feedback is not None:
        opening["practice_feedback"]=feedback
    messages=[dict(role="system",content=SYSTEM),dict(role="user",content=json.dumps(opening))]
    called=set()
    trials=0
    trace=[]
    decision="hold"
    proposal=None
    start=perf_counter_ns()
    for i in range(6):
        raw=respond(deepcopy(messages))
        try:
            req=json.loads(raw) if isinstance(raw,str) else None
        except ValueError:
            req=None
        if not isinstance(req,dict):
            req={}
        action=req.get("action")
        edits=req.get("edits")
        valid=(isinstance(edits,dict) and 0<len(edits)<=4 and
               all(k in options and v in options[k] and v!=old[k] for k,v in edits.items()))
        result=dict(error="unsupported or unavailable")
        t=perf_counter_ns()
        if t-start>300*10**9:
            result=dict(error="expired")
        elif action=="manual":
            result=dict(text=handbook)
        elif action=="query" and "query" not in called and req.get("question") and req.get("if_answer"):
            called.add(action)
            result=query()
            authorized=result.get("authorized") is True
        elif authorized and action=="inspect":
            result=dict(preview=inspect(deepcopy(job["input"])))
        elif authorized and ((action=="reopen" and action not in called) or
                             (action=="trial" and trials<2 and valid)):
            called.add(action)
            trials+=int(action=="trial")
            steps=old if action=="reopen" else old|edits
            product=domain.perform(dict(steps=steps),job)
            result=dict(accepted=accept(product) is True,output=digest(product))
        elif action=="finish":
            choice=req.get("decision")
            if authorized and choice=="revise" and valid:
                scope=req.get("guard")
                if isinstance(scope,dict) and scope and all(k in domain.visible and
                        digest(v)==digest(job["facts"][k]) for k,v in scope.items()):
                    proposal=dict(guard=scope,edits=edits,author=author)
                    decision=choice
            if authorized and choice in ("retry","query") and ("query" in called or choice=="retry"):
                if any(x["action"].get("action")=="reopen" and x["result"].get("accepted") is True for x in trace):
                    decision=choice
            result=dict(decision=decision)
        trace.append(dict(raw=raw,action=req,result=result,tool_ns=perf_counter_ns()-t))
        if action=="finish" or perf_counter_ns()-start>300*10**9:
            break
        messages.extend([dict(role="assistant",content=str(raw)),
            dict(role="user",content=json.dumps(dict(observation=result,turns_left=5-i)))])
    elapsed=perf_counter_ns()-start
    if elapsed>300*10**9 or not trace[0]["action"].get("intent"):
        decision,proposal="hold",None
    return dict(decision=decision,proposal=proposal,author=author,opening=opening,
                manual=digest(handbook),practice=digest(job),trace=trace,trials=trials,
                queries=int("query" in called),elapsed_ns=elapsed,publishable=False)
