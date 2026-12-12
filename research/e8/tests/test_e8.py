"""Isolated installation tests. The mock outputs check transitions, not autonomous learning."""
from pathlib import Path
import json
import sys
import unittest
if __name__=="__main__":
    sys.path.insert(0,str(Path(sys.argv.pop(1)).resolve()))
from phase7.reconsider import investigate
from phase7.workflows import domain,SETTINGS,GUIDE
from phase7.sampling import Checkpoints
from phase7.replay import choose
from phase7.diagnosis import parse
from phase6.common import digest

QUERY=dict(decision="query",question="assignment?",if_answer="try")
EDIT=dict(report="sum",row="squared_gap")
GUARD=dict(fields=["service"])


class Installed(unittest.TestCase):
    def setUp(self):
        self.domain=domain("series","case")
        self.job=dict(facts=dict(service="a",channel="b",permission="registered"),input=[["8","2"],["3","4"]])
        self.allowed=True
        self.queries=0
        self.tried=[]
        self.target=["37"]
    def attempt(self,*actions,authorized=True):
        feed=iter(actions)
        def request():
            self.queries+=1
            return dict(authorized=self.allowed)
        def accept(product):
            self.tried.append(product)
            return product==self.target
        rec=investigate(self.domain,self.job,{},"rejected",options=SETTINGS["series"],handbook=GUIDE["series"],
              respond=lambda dialog:json.dumps(next(feed)),query=request,accept=accept,
              authorized=authorized,author="protocol test")
        self.assertFalse(rec["publishable"])
        self.assertLessEqual(len(rec["trace"]),6)
        self.assertEqual(self.queries,rec["queries"])
        return rec
    def test_reconsider(self):
        r=self.attempt(QUERY,dict(decision="revise"),EDIT,GUARD,dict(commit="submit"))
        self.assertEqual((r["first"],r["decision"],r["proposal"]["edits"]),("query","revise",EDIT))
        self.assertEqual(r["proposal"]["guard"],{"service":"a"})
    def test_second_trial(self):
        r=self.attempt(dict(decision="retry"),dict(decision="revise"),dict(report="maximum"),EDIT,GUARD,dict(commit="submit"))
        self.assertEqual((r["trials"],len(self.tried),len(r["trace"])),(2,3,6))
    def test_no_permit(self):
        self.allowed=False
        r=self.attempt(QUERY,dict(decision="revise"),authorized=False)
        self.assertEqual((self.tried,r["decision"],r["proposal"]),([],"hold",None))
    def test_abstain(self):
        self.assertTrue(self.attempt(dict(decision="hold"))["trace"][0]["voluntary"])
    def test_denial_overridden(self):
        self.allowed=False
        r=self.attempt(QUERY,dict(decision="retry"),authorized=False)
        self.assertTrue(r["trace"][-1]["forced_hold"])
    def test_retry(self):
        self.target=["8","3"]
        r=self.attempt(dict(decision="retry"),dict(decision="retry"))
        self.assertEqual((r["decision"],r["trials"]),("retry",0))
    def test_assigned(self):
        self.target=["8","3"]
        r=self.attempt(QUERY,dict(decision="query"),authorized=False)
        self.assertEqual((r["decision"],r["queries"]),("query",1))
    def test_unrecognized(self):
        self.assertEqual(self.attempt({"action":"execute"})["decision"],"hold")
    def test_guard(self):
        r=self.attempt(dict(decision="revise"),dict(decision="revise"),EDIT,dict(fields=["score"]))
        self.assertIsNone(r["proposal"])
    def test_wrong_settings(self):
        r=self.attempt(QUERY,dict(decision="revise"),dict(report="print"),{"tool":"network"})
        self.assertEqual((r["decision"],len(self.tried)),("hold",1))
    def test_decline(self):
        r=self.attempt(QUERY,dict(decision="revise"),EDIT,GUARD,dict(commit="hold"))
        self.assertIsNone(r["proposal"])
    def test_empty_guard(self):
        r=self.attempt(QUERY,dict(decision="revise"),EDIT,dict(fields=[]))
        self.assertIsNone(r["proposal"])
    def test_no_unapproved_query(self):
        r=self.attempt(dict(decision="query"),authorized=False)
        self.assertEqual(r["queries"],0)
    def test_fences(self):
        self.assertEqual(parse('```json\n{"key":1}\n```'),({"key":1},True))
    def test_replay_denied(self):
        book=dict(scope="case",family="series",method=None)
        self.job["facts"]["permission"]="pending"
        self.assertIsNone(choose(book,self.job,lambda:{"authorized":False})["product"])
    def test_event(self):
        st=Checkpoints()
        st.observe("a",1,True)
        self.assertEqual(st.plan("a",2,index=1,pending=False,high=False,budget=2),(True,"change"))
    def test_isolation(self):
        st=Checkpoints()
        st.observe("a",1,True)
        self.assertFalse(st.plan("b",2,index=1,pending=False,high=False,budget=2)[0])
    def test_gap(self):
        st=Checkpoints()
        for _ in range(3):
            st.observe("a",1,False)
        self.assertEqual(st.plan("a",1,index=4,pending=False,high=False,budget=2),(True,"period"))
        st.observe("a",1,True)
        self.assertFalse(st.plan("a",1,index=5,pending=False,high=False,budget=2)[0])
    def test_exhaustion(self):
        self.assertEqual(Checkpoints().plan("a",1,index=1,pending=True,high=True,budget=0),(False,"budget"))


if __name__=="__main__":
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(Installed)
    tests=[t.id().split(".")[-1] for t in suite]
    if not unittest.TextTestRunner().run(suite).wasSuccessful():
        raise SystemExit(1)
    print(json.dumps(tests))
