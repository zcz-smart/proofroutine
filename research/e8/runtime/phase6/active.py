"""Choose observations using their consequences for the remaining decisions."""
from dataclasses import dataclass,asdict
from fractions import Fraction
from functools import lru_cache
from itertools import combinations
from proofroutine.continuity.planning import Offer,plan


@dataclass(frozen=True)
class Question:
    name: str
    outcomes: tuple
    fee: int
    delay: int
    reliability: int
    prerequisite: str=""


def actions(worlds,possible):
    if not possible:
        raise ValueError("inconsistent evidence")
    return [v[0] if len(set(v))==1 else None for v in zip(*(worlds[i] for i in possible),strict=True)]


def completed(worlds,ids):
    return sum(v is not None for v in actions(worlds,ids))


def partitions(q,ids):
    groups={}
    for i in ids:
        groups.setdefault(q.outcomes[i],[]).append(i)
    return {k:tuple(v) for k,v in groups.items()}


def select(policy,worlds,offers,ids,done,tried,budget,at,deadline):
    """All calls depend exclusively on visible possibilities, quotes and past replies."""
    ref={o.name:o for o in offers}
    if len(ref)!=len(offers) or any(len(o.outcomes)!=len(worlds) for o in offers):
        raise ValueError("ambiguous quote")
    def options(subset,success,used,cash,t):
        return [q for q in offers if q.name not in used and q.fee<=cash and t+q.delay<deadline
                and (not q.prerequisite or q.prerequisite in success)
                and (len(partitions(q,subset))>1 or any(k.prerequisite==q.name for k in offers))]
    if None not in actions(worlds,ids):
        return None,"sufficient"
    now=options(ids,done,tried,budget,at)
    if not now:
        return None,"no affordable observation"
    if policy=="fixed":
        return now[0],"registered order"
    if policy=="coverage":
        def coverage(q):
            return sum(any(actions(worlds,g)[i] is not None for g in partitions(q,ids).values())
                       for i,v in enumerate(actions(worlds,ids)) if v is None)
        return max(now,key=lambda q:(coverage(q),-q.fee,-q.delay)),"potential coverage"
    if policy=="current":
        # Characterize sets that guarantee at least one newly confirmed action in every outcome.
        goals=[]
        for size in range(1,min(budget,len(offers))+1):
            for group in combinations([o for o in offers if o.name not in tried],size):
                parts=[ids]
                for q in group:
                    parts=[sub for g in parts for sub in partitions(q,g).values()]
                if min(completed(worlds,g) for g in parts)>completed(worlds,ids):
                    goals.append([q.name for q in group])
        quotes=[Offer(q.name,(q.prerequisite,) if q.prerequisite else (),(q.name,),q.fee,q.delay,deadline,
                      probability=q.reliability,discrimination=len(partitions(q,ids))) for q in offers]
        result=plan(goals,done,quotes,budget,at,deadline,tried=tried)
        return (ref[result["route"][0]] if result["route"] else None),result["reason"]
    if policy!="value":
        raise ValueError(policy)

    @lru_cache(None)
    def solve(subset,success,used,cash,t):
        base=completed(worlds,subset)
        best=(Fraction(0),None)
        if base==len(worlds[0]):
            return best
        for q in options(subset,success,used,cash,t):
            left=cash-q.fee
            later=t+q.delay
            spent=used|{q.name}
            prob=Fraction(q.reliability,100)
            value=-Fraction(15*q.fee+4*q.delay,100)
            for group in partitions(q,subset).values():
                gain=completed(worlds,group)-base
                follow=solve(group,success|{q.name},spent,left,later)[0]
                value+=prob*Fraction(len(group),len(subset))*(gain+follow)
            if prob<1:
                value+=(1-prob)*solve(subset,success,spent,left,later)[0]
            if value>best[0]:
                best=(value,q)
        return best
    gain,first=solve(tuple(ids),frozenset(done),frozenset(tried),budget,at)
    return first,("expected gain "+str(gain) if first else "no positive gain")
