"""State for one time-ordered stream. The caller checks eligibility and accounts for the query."""
from dataclasses import dataclass,field


@dataclass
class Checkpoints:
    delivery_batch: dict=field(default_factory=dict)
    unchecked: dict=field(default_factory=dict)

    def plan(self,scope,batch,*,index,pending,high,budget,policy="adaptive"):
        if policy not in ("interval","change-fixed","adaptive"):
            raise ValueError("unknown policy")
        if type(budget) is not int or budget<0 or type(index) is not int or index<0:
            raise ValueError("budget or index")
        gap=self.unchecked.get(scope,0)
        changed=scope in self.delivery_batch and batch!=self.delivery_batch[scope]
        if not budget:
            return False,"budget"
        if high or pending:
            return True,"high" if high else "suspended"
        if changed and policy!="interval":
            return True,"change"
        if (index%4==3 if policy=="change-fixed" else gap>=3):
            return True,"period"
        return False,"no trigger"

    def observe(self,scope,batch,verified):
        self.delivery_batch[scope]=batch
        self.unchecked[scope]=0 if verified is True else self.unchecked.get(scope,0)+1
