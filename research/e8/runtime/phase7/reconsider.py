"""An explicit opportunity to reconsider after the requested check. No solution templates."""
from time import perf_counter_ns
from copy import deepcopy
import json
from .diagnosis import ROUTER,parse
from phase6.common import digest


def investigate(domain,job,history,previous_failure,*,options,handbook,respond,query,accept,authorized,
                author,feedback=None):
    if (type(authorized) is not bool or domain.visible!=set(job["facts"]) or not author
            or set(options)!=domain.editable or not all(domain.original[k] in v for k,v in options.items())):
        raise ValueError("unregistered scope")
    start=perf_counter_ns()
    opening=dict(facts=job["facts"],history=history,failure=previous_failure,previous=domain.original,
                 settings=options,handbook=handbook)
    if feedback is not None:
        opening["practice_feedback"]=feedback
    dialog=[dict(role="system",content=ROUTER),dict(role="user",content=json.dumps(opening))]
    trace=[]
    decision="hold"
    proposal=None
    queries=0
    trials=0

    def ask(text=None):
        if text:
            dialog.append(dict(role="user",content=text))
        if len(trace)>=6 or perf_counter_ns()-start>300*10**9:
            return {}
        raw=respond(deepcopy(dialog))
        dialog.append(dict(role="assistant",content=raw))
        action,wrapped=parse(raw)
        trace.append(dict(raw=raw,parsed=action,unwrapped=wrapped))
        return action if perf_counter_ns()-start<=300*10**9 else {}

    first=ask()
    intent=first.get("decision")
    if intent=="query" and first.get("question") and first.get("if_answer"):
        reply=query()
        queries=1
        trace[0]["reply"]=reply
        authorized=reply.get("authorized") is True
    permitted=(intent in ("retry","revise") or bool(queries))
    status=dict(original_permission=job["facts"].get("permission"),authorized=authorized)
    if permitted and authorized:
        old=domain.perform(domain.root,job)
        status.update(old_recipe_passed=accept(old) is True,old_product=digest(old))
    trace[0]["observation"]=status
    if permitted:
        follow=ask("Verified observation: "+json.dumps(status)+
           '\nReconsider the business request. Choose your final disposition. Answer JSON with '
           '"decision" and a short "reason". retry means fresh original alone solved it; '
           'query means a required assignment was obtained and the original recipe works; '
           'revise means an authorized new method is needed; hold means abstain.')
        choice=follow.get("decision")
        if choice=="hold":
            trace[-1]["voluntary"]=True
        elif choice in ("retry","query") and status.get("old_recipe_passed") and (choice!="query" or queries):
            decision=choice
        elif choice=="revise" and authorized:
            prompt="""Propose the recipe yourself. Here are the only allowed settings and alternatives: %s.
Return a JSON dictionary mapping setting names to single string choices, with no wrapper.
You may combine settings. The guard will be requested separately. No other fields."""%json.dumps(options)
            for i in range(2):
                patch=ask(prompt)
                trials+=1
                valid=all(k in options and v in options[k] for k,v in patch.items())
                delta={k:v for k,v in patch.items() if v!=domain.original[k]} if valid else {}
                test=dict(accepted=False)
                if 0<len(delta)<=4:
                    out=domain.perform(dict(steps=domain.original|delta),job)
                    test.update(accepted=accept(out) is True,output=digest(out),delta=delta)
                else:
                    test.update(error="empty or invalid patch")
                trace[-1]["trial"]=test
                if not test["accepted"]:
                    prompt="Trial failed. One remaining attempt. "+prompt
                    continue
                condition=ask("The practice trial passed. Select the minimum observable facts required "
                  "for reuse in other projects. Choose stable predictors of the requested behavior, "
                  "avoiding incidental attributes. Available facts: "+json.dumps(job["facts"])+
                  '. Return JSON with "fields" equal to a list of the selected FIELD NAMES only, '
                  'and "reason" explaining why. Actual values will be matched exactly.')
                keys=condition.get("fields")
                if (isinstance(keys,list) and keys and all(isinstance(k,str) and k in domain.visible for k in keys)
                        and len(set(keys))==len(keys)):
                    guard={k:job["facts"][k] for k in keys}
                    trace[-1]["bound"]=guard
                    final=ask("Your condition is "+json.dumps(guard)+". Return JSON with "
                        '"commit": "submit" for independent review or "hold" to stop.')
                    if final.get("commit")=="submit":
                        decision="revise"
                        proposal=dict(guard=guard,edits=delta,author=author)
                break
        else:
            trace[-1]["forced_hold"]=True
    elif intent=="hold":
        trace[0]["voluntary"]=True
    else:
        trace[0]["forced_hold"]=True
    elapsed=perf_counter_ns()-start
    if elapsed>300*10**9:
        decision,proposal="hold",None
    return dict(opening=opening,first=intent,decision=decision,proposal=proposal,trace=trace,
        queries=queries,trials=trials,elapsed_ns=elapsed,publishable=False)
