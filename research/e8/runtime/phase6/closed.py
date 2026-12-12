"""Read only signed methods and public orders. No model, training loop or private grading input."""
import json
from pathlib import Path
import sys
if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from experience_core.signed_packet import verifier
from experience_core.guarded_branches import CardIndex
from proofroutine.learning.plans import restore
from phase6.common import check,load
from phase6.lab import compute,parent


def apply(books,job,lookup):
    facts=job["facts"]
    kind=facts["kind"]
    book=books[kind]
    for edge in book["edges"]:
        check(restore(parent(kind),edge["switch"],edge["edits"])==book["cards"][-1],"bad change")
    choices=CardIndex(book["cards"],book["edges"])
    selected=choices.select(facts)
    asked=facts["basis"]=="assigned"
    if (asked and not lookup().get("authorized")) or len(selected)!=1:
        return dict(product=None,asked=asked,branch=False,method=None)
    c=choices.cards[selected[0]]
    return dict(product=compute(kind,job["input"],c["steps"]),asked=asked,
                branch=c["id"]!=parent(kind)["id"],method=c["id"])


def main():
    body=verifier(sys.argv[1])(load(Path("book.json")))
    check(body and body["protocol"]==1 and body["publishable"] is False,"invalid book")
    for line in sys.stdin:
        def query():
            print('{"ask":"assignment"}',flush=True)
            return json.loads(sys.stdin.readline())
        result=apply(body["books"],json.loads(line),query)
        print(json.dumps(result,ensure_ascii=True),flush=True)


if __name__=="__main__":
    main()
