"""Phase 6 integration checks. Run against an extracted package in isolated mode."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
import json
import itertools
from dataclasses import replace
if __name__=="__main__":
    sys.path.insert(0,str(Path(sys.argv.pop(1)).resolve()))
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from phase6 import example,shadow,session,active,intake,rules
from phase6.common import load,save,digest
from experience_core.signed_packet import signed
from proofroutine.storage import Store
from proofroutine.access import Policy,Grant
from proofroutine.contracts import Conflict
from proofroutine.continuity.journal import Journal


class Runtime(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder=Path(self.tmp.name)
        self.private=Ed25519PrivateKey.generate()
        self.pub=self.private.public_key().public_bytes_raw().hex()
        self.db=self.enterContext(Store(self.folder/"run.sqlite","shadow/test"))
        self.live=self.enterContext(Store(self.folder/"learn.sqlite","internal"))
        self.api=example.workspace(self.live,self.pub)
        self.proposal=dict(guard=dict(channel="partner"),edits=dict(case="lower",space="strip"),author="fixture")
        self.practice=self.issue("practice","a","partner"," ONE","one")
        self.rows=[self.issue(*r) for r in [
            ("positive","b","partner"," TWO","two"),("positive","c","partner"," SIX","six"),
            ("near","d","other"," Two"," Two"),("old","e","legacy","ONE","ONE")]]
    def issue(self,role,origin,channel,value,truth,expires=15):
        return signed(self.private,dict(scope=self.api.reg.scope,track=self.api.track,
            job=example.view(channel,value),role=role,origin=origin,expected=truth,expires=expires))
    def propose(self):
        return self.api.propose("author",self.practice,self.proposal,["manual test"])
    def test_no_shadow_learning(self):
        with self.assertRaises(PermissionError):
            example.workspace(self.db,self.pub).reg.require("author","propose")
    def test_restart(self):
        self.assertFalse(example.run(self.folder)["external"])
    def test_scope(self):
        self.proposal["guard"]={"channel":"other"}
        with self.assertRaises(Conflict):
            self.propose()
    def test_unknown_fact(self):
        with self.assertRaises(ValueError):
            replace(self.api.domain,visible=frozenset(["answer"]))
    def test_expired_practice(self):
        self.api.reg.clock=lambda:15
        with self.assertRaises(Conflict):
            self.propose()
    def test_tamper(self):
        self.practice["body"]["expected"]="hello"
        with self.assertRaises(Conflict):
            self.propose()
    def test_no_bad_incident(self):
        self.practice=self.issue("practice","a","partner","one","one")
        with self.assertRaises(Conflict):
            self.propose()
    def test_wrong_role(self):
        with self.assertRaises(PermissionError):
            self.api.review("author",self.propose(),self.rows,12)
    def test_reused_input(self):
        self.rows[0]=self.issue("positive","z","partner"," ONE","one")
        with self.assertRaises(Conflict):
            self.api.review("checker",self.propose(),self.rows,12)
    def test_related_origin(self):
        self.rows[0]=self.issue("positive","a","partner"," TWO","two")
        self.assertEqual(self.api.review("checker",self.propose(),self.rows,12)["status"],"rejected")
    def test_expires(self):
        with self.assertRaises(Conflict):
            self.api.review("checker",self.propose(),self.rows,17)
    def test_old_regression(self):
        self.rows[3]=self.issue("old","e","legacy","ONE","one")
        self.assertEqual(self.api.review("checker",self.propose(),self.rows,12)["status"],"rejected")
    def test_incomplete(self):
        self.assertEqual(self.api.review("checker",self.propose(),self.rows[:-1],12)["status"],"pending")
    def test_suspension(self):
        review=self.api.review("checker",self.propose(),self.rows,12)
        self.api.reg.activate("owner",review["review"])
        book=self.api.export("operator",self.private)
        self.api.reg.clock=lambda:12
        self.assertEqual(self.api.preview("operator",book,example.view("partner"," CAT"))["status"],"held")
    def diagnose(self,actions,authorized=True):
        feed=iter(actions)
        return session.diagnose(self.api.domain,example.view("partner"," ONE"),"rejected",[],
              respond=lambda m:json.dumps(next(feed)),handbook="test",inspect=str,
              query=lambda:{"authorized":False},accept=lambda x:x=="one",authorized=authorized,
              options=dict(case=["keep","lower"],space=["keep","strip"]),author="fixture")
    def test_proposal_path(self):
        log=self.diagnose([dict(action="manual",intent="revise"),dict(action="trial",edits=self.proposal["edits"]),
                          dict(action="finish",decision="revise",**self.proposal)])
        self.assertEqual(log["proposal"],self.proposal)
        self.assertFalse(log["publishable"])
        p=self.api.propose("author",self.practice,log["proposal"],log)
        self.assertEqual(self.api.review("checker",p,self.rows,12)["status"],"passed")
    def test_query_limit(self):
        q=dict(action="query",intent="query",question="permit?",if_answer="reopen")
        log=self.diagnose([q,q,dict(action="finish",decision="revise",**self.proposal)],False)
        self.assertEqual((log["queries"],log["proposal"],log["decision"]),(1,None,"hold"))
    def test_trial_limit(self):
        log=self.diagnose([dict(intent="revise",action="trial",**self.proposal)]*6)
        self.assertEqual((log["trials"],log["decision"]),(2,"hold"))
    def test_relation(self):
        items=[(dict(a=2,b=3,c=i),i==6) for i in (5,6,7)]
        choices=session.relations(items,{"a","b","c"})
        self.assertIn([dict(left=["a","b"],op="eq",right="c")],choices["conditions"])
    def test_no_private_fields(self):
        with self.assertRaises(ValueError):
            session.relations([],{"answer","x"})

    def paired(self):
        roles=["witness","operator","scorer","auditor"]
        policy=Policy({n:Grant(self.db.workspace,"market",n,"normal") for n in roles})
        compare=shadow.Shadow(Journal(self.db,"market",policy),
             {n:Ed25519PrivateKey.generate() for n in ("baseline","candidate")})
        compare.observe("id","source","edition",1,1)
        snap=dict(input="job",cache=[],approvals=[],negative=[],budget=1)
        return compare,snap
    def test_sealed_pair(self):
        audit,snap=self.paired()
        def arm(state):
            self.assertEqual(state,snap)
            state["cache"].append("local")
            return dict(status="accepted",product="done",queries=1,attempts=1,choice="old")
        audit.compare("id",snap,arm,arm,deadline=7,clock=itertools.count(1).__next__)
        audit.score("id","accepted","done",8)
        report=audit.report()
        self.assertTrue(report["isolated"] and not report["prohibited"])
        self.assertEqual(report["arms"]["candidate"]["correct"],1)
        with self.assertRaises(Conflict):
            audit.compare("id",snap,arm,arm)
    def test_incomplete_snapshot(self):
        audit,snap=self.paired()
        del snap["negative"]
        with self.assertRaises(Conflict):
            audit.compare("id",snap,None,None)
    def test_early_score(self):
        audit,_=self.paired()
        with self.assertRaises(Conflict):
            audit.score("id","accepted","ok",100)
    def costs(self,extra):
        common=[dict(arm="shared",category=k,ref=k,unit="ticks",basis="measured",amount=1,
                     orders=["1","2","3"],incurred="1") for k in shadow.COSTS]
        return shadow.totals(["1","2","3"],common+extra,basis="measured",unit="ticks",reserve_from=2)
    def charge(self,n,arm="baseline",basis="measured"):
        return dict(arm=arm,category="tools",ref=n,unit="ticks",basis=basis,amount=int(n),orders=[n],incurred=n)
    def test_unknown_price(self):
        self.assertIsNone(self.costs([self.charge("1"),self.charge("2",basis="unknown")])["net"])
    def test_no_double_charge(self):
        with self.assertRaises(Conflict):
            self.costs([self.charge("1")]*2)
    def test_recovery_position(self):
        c=self.costs([self.charge("1"),self.charge("2","candidate"),self.charge("3")])
        self.assertEqual((c["first"],c["sustained"],c["net"]),("1","3",2))
    def test_reinstatement(self):
        review=Ed25519PrivateKey.generate()
        m=rules.ScopeMemory(self.pub,review.public_key().public_bytes_raw().hex())
        spec=rules.Contract("asset","1","area","blob","reinstate",10)
        plan=dict(generation=1,recipe="new")
        m.block("area",3)
        voted=spec.attest(review,5,digest(plan))
        self.assertFalse(m.restore(spec,spec.attest(self.private,2,plan),voted,6))
        self.assertTrue(m.restore(spec,spec.attest(self.private,4,plan),voted,6))
        self.assertIsNone(spec.allows(voted,m.review,10))
    def test_value_stop(self):
        q=active.Question("q",(0,1),1,1,100)
        pick=lambda b:active.select("value",[(0,),(1,)],[q],(0,1),frozenset(),frozenset(),b,0,5)[0]
        self.assertEqual(pick(1),q)
        self.assertIsNone(pick(0))
    def test_external_pending(self):
        p=Path(intake.__file__).with_name("external.json")
        self.assertEqual(intake.review(p,p)["status"],"pending")


if __name__=="__main__":
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(Runtime)
    ids=[t.id().split(".")[-1] for t in suite]
    if not unittest.TextTestRunner().run(suite).wasSuccessful():
        raise SystemExit(1)
    print(json.dumps(ids))
