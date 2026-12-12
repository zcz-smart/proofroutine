"""Two read-only practice tools. No assessor, cases, reference output or ranking rules."""
from decimal import Decimal
from collections import Counter
from phase6.portable import Domain

SETTINGS={
    "series":{"row":["reading","reference","absolute_gap","squared_gap","sum_pair"],
              "report":["sequence","maximum","minimum","sum"]},
    "bundle":{"field":["path","leaf","folder","extension"],
              "report":["sorted","distinct","frequencies","reverse"]}}
GUIDE={
    "series":"Pairs are (reading, reference). The row setting yields either input, their absolute difference, "
             "squared difference or sum. The report keeps row order or produces a single statistic.",
    "bundle":"Each input is a file path. field projects full paths, bare filenames, immediate containing "
             "directory paths (dot for root), or final file extensions. report orders all projected values "
             "ascending, lists distinct projected values alphabetically, counts occurrences by value, or sorts descending."}


def operate(kind,steps,data):
    schema=SETTINGS[kind]
    if set(steps)!=set(schema) or any(v not in schema[k] for k,v in steps.items()):
        raise ValueError("unsupported recipe")
    if kind=="series":
        out=[]
        for x,y in data:
            a,b=Decimal(x),Decimal(y)
            out.append(dict(reading=a,reference=b,absolute_gap=abs(a-b),
                            squared_gap=(a-b)**2,sum_pair=a+b)[steps["row"]])
        vals=dict(sequence=out,maximum=[max(out)],minimum=[min(out)],sum=[sum(out)])[steps["report"]]
        return [str(v.normalize()) for v in vals]
    out=[]
    for f in data:
        parent,_,leaf=f.rpartition("/")
        ext=leaf.rpartition(".")[2] if "." in leaf else ""
        out.append(dict(path=f,leaf=leaf,folder=parent or ".",extension=ext)[steps["field"]])
    return dict(sorted=sorted(out),distinct=sorted(set(out)),frequencies=dict(Counter(out)),
                reverse=sorted(out,reverse=True))[steps["report"]]


def domain(family,scope):
    settings=SETTINGS[family]
    return Domain(scope,"1", {k:v[0] for k,v in settings.items()},frozenset(settings),
                  frozenset(("service","channel","permission")),lambda s,d:operate(family,s,d))
