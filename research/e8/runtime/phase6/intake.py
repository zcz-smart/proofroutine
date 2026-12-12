"""Offline evidence completeness check. Never approves its own field trial."""
import json
from pathlib import Path
import sys
from proofroutine.candidate.external import audit,STEPS
from .common import digest


def review(manifest,package):
    root=manifest.resolve().parent
    record=json.loads(manifest.read_bytes())
    result=audit(record,package)
    gaps=result["gaps"]
    def evidence(item):
        if not isinstance(item,dict) or not isinstance(item.get("artifact"),str):
            return False
        p=(root/item["artifact"]).resolve()
        return root in p.parents and p.is_file() and p.stat().st_size>0 and digest(p.read_bytes())==item.get("sha256")
    for k in ("authorization","holdout","review_record","metrics","costs","tools"):
        if not evidence(record.get(k)):
            gaps.append(k)
    if type(record.get("adapter_lines")) is not int or record["adapter_lines"]<0:
        gaps.append("adapter_lines")
    for step in record.get("steps",[]):
        if not evidence(step):
            gaps.append(step["name"])
    return dict(status="pending" if gaps else "ready-for-independent-review",
                gaps=sorted(set(gaps)),minutes=result["minutes"],external_acceptance=None)


if __name__=="__main__":
    print(json.dumps(review(Path(sys.argv[1]),Path(sys.argv[2])),indent=2))
