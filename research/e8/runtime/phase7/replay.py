"""Isolated, offline replay only. No issuer private key, training fixtures or model in process."""
from pathlib import Path
import sys,json
if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from experience_core.signed_packet import verifier
from experience_core.guarded_branches import CardIndex
from proofroutine.learning.plans import restore
from phase6.common import check,load
from phase7.workflows import domain


def choose(book,job,lookup):
    spec=domain(book["family"],book["scope"])
    cards=[spec.root]
    edges=[]
    if book["method"]:
        method=book["method"]
        edge=method["edge"]
        check(method["parent"]==spec.root and
              restore(spec.root,edge["switch"],edge["edits"])==method["child"],"disconnected card")
        cards.append(method["child"])
        edges.append(edge)
    held=dict(product=None,method=None,branch=False,publishable=False)
    if job["facts"].get("permission")!="registered":
        if job["facts"].get("permission")!="pending" or lookup().get("authorized") is not True:
            return held
    index=CardIndex(cards,edges)
    matches=index.select(job["facts"]|{"domain":spec.name})
    if len(matches)!=1:
        return held
    card=index.cards[matches[0]]
    return dict(product=spec.perform(card,job),method=card["id"],branch=card!=spec.root,publishable=False)


if __name__=="__main__":
    body=verifier(sys.argv[1])(load(Path("book.json")))
    check(body and body["mode"]=="offline" and body["publishable"] is False,"invalid origin")
    for line in sys.stdin:
        req=json.loads(line)
        def lookup():
            print('{"request":"permit"}',flush=True)
            return json.loads(sys.stdin.readline())
        print(json.dumps(choose(body["books"][req["scope"]],req["job"],lookup)),flush=True)
