"""Describe a finite set of executable explanations using only observed receipts and public inputs."""
from .receipt_log import encode


def compare_explanations(methods, receipts, questions, execute):
    """Partition surviving methods by what each predicts. No answer to any question is required."""
    methods=list(methods)
    receipts=list(receipts)
    questions=list(questions)
    if not methods or not receipts:
        raise ValueError("Expected a method vocabulary and at least one observed receipt")
    if len({encode(m) for m in methods})!=len(methods):
        raise ValueError("Duplicate method")
    ids=[q["id"] for q in questions]
    if any(not isinstance(k,str) or not k for k in ids) or len(ids)!=len(set(ids)):
        raise ValueError("Question IDs must be unambiguous")
    if any(r["observed"] is None for r in receipts):
        raise ValueError("An unresolved lookup is not a receipt")
    remaining=[]
    unconfirmed=[]
    for method in methods:
        partial=False
        for receipt in receipts:
            value=execute(method,receipt["input"])
            if value is None:
                partial=True
            elif encode(value)!=encode(receipt["observed"]):
                break
        else:
            remaining.append(method)
            if partial:
                unconfirmed.append(method)
    options=[]
    for q in questions:
        groups={}
        unknown=[]
        for method in remaining:
            value=execute(method,q["input"])
            if value is None:
                unknown.append(method)
            else:
                groups.setdefault(encode(value),{"outcome":value,"methods":[]})["methods"].append(method)
        guaranteed=0
        if groups:
            guaranteed=len(remaining)-len(unknown)-max(len(g["methods"]) for g in groups.values())
        options.append(dict(id=q["id"],outcomes=list(groups.values()),unknown=unknown,
                            guaranteed_eliminations=guaranteed))
    return dict(compatible=remaining,incomplete_history=unconfirmed,questions=options)


def agreed_steps(methods, regions, step_for):
    """Propose local steps shared by all live explanations. The host must independently verify each proposal."""
    methods=list(methods)
    shared={}
    for name,condition in regions.items():
        steps=[step_for(method,condition) for method in methods]
        if steps and all(step is not None for step in steps) and len({encode(step) for step in steps})==1:
            shared[name]=steps[0]
    return shared
