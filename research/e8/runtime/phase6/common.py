"""Local research records. A sealed run is never an output directory for a second run."""
from hashlib import sha256
import json
from pathlib import Path
from time import time_ns

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = HERE/"materials"
RUNS = HERE/"runs"


def encoded(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",",":"), allow_nan=False).encode()


def digest(x):
    return sha256(x if isinstance(x,bytes) else encoded(x)).hexdigest()


def load(p):
    return json.loads(p.read_bytes())


def save(path, obj):
    path.parent.mkdir(exist_ok=True, parents=True)
    raw = encoded(obj)+b"\n"
    if path.exists():
        if path.read_bytes()!=raw:
            raise FileExistsError(path)
    else:
        with path.open("xb") as out:
            out.write(raw)
    return digest(raw)


def check(ok, why):
    if not ok:
        raise ValueError(why)


def hashes(files):
    return {p.relative_to(ROOT).as_posix():digest(p.read_bytes()) for p in sorted(set(files))}


def freeze(name, paths, settings):
    check(name and name.replace("-","").isalnum(), "use a new simple run id")
    run = RUNS/name
    run.mkdir(parents=True, exist_ok=False)
    save(run/"seal.json", dict(settings=settings, issued_ns=time_ns(),
         inputs=hashes([HERE/"baseline.json", HERE/"预登记.md", *paths])))
    return run


def verify(run):
    inputs = load(run/"seal.json")["inputs"]
    for path,h in inputs.items():
        check(digest((ROOT/path).read_bytes())==h, path)


def finish(run):
    verify(run)
    save(run/"artifacts.json",hashes(p for p in run.rglob("*") if p.is_file()
         and p.name!="artifacts.json" and "__pycache__" not in p.parts))
