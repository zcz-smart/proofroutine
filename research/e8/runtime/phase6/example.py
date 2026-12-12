"""Internal rehearsal only. Use your own issuer, source evidence and independent grading for R06."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import subprocess

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from proofroutine.storage import Store
from proofroutine.learning.registry import Registry
from proofroutine.access import Grant,Policy
from experience_core.signed_packet import signed
from .portable import Domain,Learning
from .common import check,load,save


def normalize(steps,value):
    if steps["space"] not in ("keep","strip") or steps["case"] not in ("keep","lower"):
        raise ValueError("unknown step")
    value=value.strip() if steps["space"]=="strip" else value
    return value.lower() if steps["case"]=="lower" else value


def workspace(store,issuer):
    roles={"author":"learner","checker":"reviewer","owner":"publisher","operator":"operator"}
    policy=Policy({n:Grant(store.workspace,"demo",r,"normal") for n,r in roles.items()})
    reg=Registry(store,"demo",policy,issuer,clock=lambda:1)
    domain=Domain("catalog","1",dict(space="keep",case="keep"),frozenset(["space","case"]),
                  frozenset(["channel"]),normalize)
    return Learning(reg,domain)


def view(channel,value):
    return dict(facts=dict(channel=channel),input=value)


def restart(folder):
    with Store(folder/"demo.sqlite","local") as store:
        api=workspace(store,load(folder/"public.json"))
        result=api.preview("operator",load(folder/"book.json"),view("partner"," PeAR "))
        check(result["product"]=="pear" and not result["publishable"],result)
        save(folder/"child.json",result)


def run(folder):
    private=Ed25519PrivateKey.generate()
    issuer=private.public_key().public_bytes_raw().hex()
    save(folder/"public.json",issuer)
    path=folder/"demo.sqlite"
    def train(api,suffix):
        def seal(role,source,channel,raw,truth):
            return signed(private,dict(origin=source+suffix,track=api.track,scope=api.reg.scope,role=role,
                                       job=view(channel,raw+suffix),expected=truth+suffix,expires=15))
        # Host supplied fixtures. Tagging this author as a model would be incorrect.
        practice=seal("practice","one","partner"," FIG","fig")
        prop=api.propose("author",practice,dict(guard={"channel":"partner"},
             edits=dict(space="strip",case="lower"),author="example author"),["rejected catalog value"],
             restart=bool(suffix))
        results=api.review("checker",prop,[seal(*r) for r in [
            ("positive","two","partner"," XYZ","xyz"),("positive","three","partner"," ABC","abc"),
            ("near","four","preview"," ABCD"," ABCD"),("old","five","legacy","X","X")]],12)
        check(results["status"]=="passed",results)
        return api.reg.activate("owner",results["review"]),api.export("operator",private)
    with Store(path,"local") as db:
        api=workspace(db,issuer)
        v1,old=train(api,"")
        save(folder/"book.json",old)
    subprocess.run([sys.executable,"-B","-m","phase6.example","restart",str(folder.resolve())],
                   cwd=Path(__file__).resolve().parents[1],check=True,timeout=45)
    with Store(path,"local") as db:
        api=workspace(db,issuer)
        api.reg.withdraw("checker",v1,"recheck")
        job=view("partner"," PeAR ")
        check(api.preview("operator",old,job)["status"]=="held","revocation")
        v2,new=train(api,"2")
        check(v1!=v2 and api.preview("operator",old,job)["status"]=="held","stale permission")
        check(api.preview("operator",new,job)["product"]=="pear","fresh permission")
        check(api.preview("operator",new,view("legacy"," PeAR "))["product"]==" PeAR ","retention")
        db.verify()
    return dict(restart=load(folder/"child.json"),first=v1,second=v2,external=False)


if __name__=="__main__":
    if len(sys.argv)>1 and sys.argv[1]=="restart":
        restart(Path(sys.argv[2]))
    else:
        with TemporaryDirectory() as work:
            print(run(Path(work)))
