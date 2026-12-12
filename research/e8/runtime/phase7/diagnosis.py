"""Optional first-decision protocol. Only the caller supplies facts, permitted operations and checkers."""
from copy import deepcopy
from time import perf_counter_ns
import json
from phase6.common import digest

ROUTER="""You are handling a rejected business request. Decide the FIRST appropriate intervention given
the evidence. Your old recipe served the previous request. The same job may now need different handling.
Use only these operations:
retry = run the old recipe against a fresh original once.
query = ask for a pending assignment; if authorized this includes a fresh run.
revise = propose a different recipe for a durable mismatch.
hold = stop without any attempt.
Do not assume permission. Registered users already have permission; a pending assignment can only be
confirmed by query. You do not know the answer in advance. Do not change a recipe for a temporary
read failure. Available settings are alternatives, not lists to submit.
Reply with one JSON object. Include decision (one of the four operation names), reason (short evidence),
hypotheses (two short possible causes), and, for query, question and if_answer (how it changes the action).
No explanations outside JSON."""

PATCH="""Design a reusable local recipe. Use the visible business request and the allowed settings.
Only change what is necessary. Choose the smallest stable observable condition that distinguishes
the customer need from other requests. Do not use examples, IDs or output content as conditions.
Return ONE JSON object with two fields: guard (a nonempty dictionary copied from facts),
and edits (a dictionary from setting name to ONE allowed string value per changed setting).
You may combine settings. Do not submit lists or invented values. This is your own proposed repair;
it must be trialled and independently verified."""

def parse(text):
    s=text.strip()
    fence=False
    if s.startswith(("```json\n","```\n")) and s.endswith("```"):
        s=s.split("\n",1)[1][:-3]
        fence=True
    try:
        v=json.loads(s)
    except ValueError:
        v=None
    return (v if isinstance(v,dict) else {}),fence


def investigate(domain,job,history,previous_failure,*,options,handbook,respond,query,accept,authorized,
                author,feedback=None):
    if (type(authorized) is not bool or domain.visible!=set(job["facts"]) or not author
            or set(options)!=domain.editable or not all(domain.original[k] in v for k,v in options.items())):
        raise ValueError("unregistered scope")
    started=perf_counter_ns()
    observation=dict(facts=job["facts"],history=history,failure=previous_failure,previous=domain.original,
                     settings=options,handbook=handbook)
    if feedback is not None:
        observation["practice_feedback"]=feedback
    messages=[dict(role="system",content=ROUTER),dict(role="user",content=json.dumps(observation))]
    log=[]
    count=0
    queries=0
    decision="hold"
    proposal=None
    def ask(prompt=None):
        if prompt:
            messages.append(dict(role="user",content=prompt))
        if len(log)>=6 or perf_counter_ns()-started>300*10**9:
            return {}
        raw=respond(deepcopy(messages))
        messages.append(dict(role="assistant",content=raw))
        a,wrapped=parse(raw)
        log.append(dict(raw=raw,parsed=a,unwrapped=wrapped))
        return a if perf_counter_ns()-started<=300*10**9 else {}
    first=ask()
    intent=first.get("decision")
    request=(intent=="query" and first.get("question") and first.get("if_answer"))
    if request:
        response=query()
        queries+=1
        authorized=response.get("authorized") is True
        log[-1]["reply"]=response
    if intent=="retry" or request:
        result=dict(authorized=authorized)
        if authorized:
            out=domain.perform(domain.root,job)
            result.update(accepted=accept(out) is True,output=digest(out))
        log[-1]["observation"]=result
        final=ask(json.dumps(result)+'\nRecord your final disposition in JSON with field "commit": '
                  'use "use" to use this result, or "hold" to defer.')
        if final.get("commit")=="use" and result.get("accepted"):
            decision=intent
        elif final.get("commit")!="hold":
            log[-1]["forced_hold"]=True
    elif intent=="revise" and authorized:
        message=PATCH
        for trial in range(2):
            choice=ask(message)
            scope,steps=choice.get("guard"),choice.get("edits")
            count+=1
            valid=(isinstance(scope,dict) and scope and all(k in domain.visible and
                 digest(v)==digest(job["facts"][k]) for k,v in scope.items()) and
                 isinstance(steps,dict) and all(k in options and v in options[k] for k,v in steps.items()))
            delta={k:v for k,v in steps.items() if v!=domain.original[k]} if valid else {}
            result=dict(accepted=False)
            if 0<len(delta)<=4:
                out=domain.perform(dict(steps=domain.original|delta),job)
                result.update(accepted=accept(out) is True,output=digest(out),delta=delta)
            else:
                result.update(error="invalid condition, setting or empty change")
            log[-1]["trial"]=result
            if result["accepted"]:
                final=ask('The trial passed on the practice job. Return JSON with "commit": "submit" '
                          'to request independent review of your proposed method, or "hold" to stop.')
                if final.get("commit")=="submit":
                    proposal=dict(guard=scope,edits=delta,author=author)
                    decision="revise"
                break
            message=json.dumps(result)+"\nOne remaining trial. "+PATCH
    elapsed=perf_counter_ns()-started
    if elapsed>300*10**9:
        decision,proposal="hold",None
    return dict(opening=observation,first=intent,decision=decision,proposal=proposal,trace=log,
                trials=count,queries=queries,elapsed_ns=elapsed,publishable=False)
