"""Phase 6 common boundary. Explicit source, scope, version and time before use."""
from dataclasses import asdict, dataclass
from experience_core.signed_packet import signed,verifier
from proofroutine.contracts import key, number
from proofroutine.continuity.planning import Offer, coordinate, execute_query
from proofroutine.continuity.finance import Account
from .common import digest,check


@dataclass(frozen=True)
class Contract:
    subject: str
    version: str
    scope: str
    original: str
    purpose: str
    expires: int

    def allows(self, packet, issuer, now, *, not_before=0):
        body=verifier(issuer)(packet) if packet else None
        if (not body or set(body)!={"contract","issued","value"} or body["contract"]!=asdict(self)
                or not number(not_before)<=number(body["issued"])<=number(now)<number(self.expires)):
            return None
        return body["value"]

    def attest(self, private, at, value):
        return signed(private,dict(contract=asdict(self),issued=number(at),value=value))


def query(account,uid,offer,at,deadline,reply):
    """One isolated, metered simulation. A returned non-answer is still a request."""
    decision=coordinate(account,"cashier",uid,[["receipt"]],[],[offer],"sim",at,deadline,[uid],mode="request")
    if not decision["route"]:
        return None,decision["reason"]
    result=execute_query(account,"cashier",uid,offer,lambda:at,lambda *_: reply())
    if result["status"]!="submitted":
        return None,result["status"]
    account.settle_query("cashier",uid,offer,"request",offer.fee,key("ref",uid),occurred_at=at)
    return result["reply"],"answered" if result["reply"] is not None else "unavailable"


class ScopeMemory:
    """Tombstones are independent of the last usable recipe. Restoration needs two principals."""
    def __init__(self, authority, review):
        check(authority!=review,"independent countersignature required")
        self.authority,self.review=authority,review
        self.stopped={}
        self.methods={}
        self.generation={}

    def block(self,scope,at):
        self.stopped[scope]=max(at,self.stopped.get(scope,0))

    def restore(self,spec,proof,control,now):
        scope=spec.scope
        if scope not in self.stopped or spec.purpose!="reinstate":
            return False
        after=self.stopped[scope]+1
        plan=spec.allows(proof,self.authority,now,not_before=after)
        valid=spec.allows(control,self.review,now,not_before=after)
        if not plan or valid!=digest(plan) or not isinstance(plan,dict):
            return False
        if number(plan["generation"])<=self.generation.get(scope,0):
            return False
        self.methods[scope]=plan["recipe"]
        self.generation[scope]=plan["generation"]
        del self.stopped[scope]
        return True
