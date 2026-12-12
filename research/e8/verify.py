"""Rebuild the published E8 archive from this checkout, then test a fresh extraction."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo


HERE = Path(__file__).resolve().parent
RUNTIME = HERE / "runtime"
SHA256 = "0a59b4a2d5c5c3c3fbb0d12794ddd0abce01ab8d916d1d73ecbe0a54c8c59f7b"


def rebuild():
    manifest = (RUNTIME / "SHA256SUMS").read_bytes()
    entries = [line.split("  ", 1) for line in manifest.decode().splitlines()]
    archive = BytesIO()
    with ZipFile(archive, "w") as output:
        for expected, name in entries + [(sha256(manifest).hexdigest(), "SHA256SUMS")]:
            path = (RUNTIME / name).resolve()
            if not path.is_relative_to(RUNTIME) or path == RUNTIME:
                raise ValueError("Unexpected member path")
            data = path.read_bytes()
            if sha256(data).hexdigest() != expected:
                raise ValueError(f"File mismatch: {name}")
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            output.writestr(info, data)
    raw = archive.getvalue()
    if sha256(raw).hexdigest() != SHA256:
        raise ValueError("Archive does not match the research build")
    return raw


def check_archive(raw):
    with TemporaryDirectory() as tmp:
        with ZipFile(BytesIO(raw)) as z:
            z.extractall(tmp)
        for name, count in (("test_runtime.py", 28), ("test_e8.py", 19)):
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", str(HERE / "tests" / name), tmp],
                cwd=tmp, stdout=subprocess.PIPE, encoding="utf-8", check=True, timeout=120,
            )
            tests = json.loads(proc.stdout)
            if len(tests) != count or len(set(tests)) != count:
                raise RuntimeError(f"Unexpected test count for {name}")
        subprocess.run([sys.executable, "-B", "-E", "-s", "-X", "utf8", "-m", "phase6.example"],
                       cwd=tmp, check=True, timeout=120)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Save the verified ZIP to a new file")
    parser.add_argument("--build-only", action="store_true", help="Skip runtime tests")
    args = parser.parse_args()
    bundle = rebuild()
    print("E8 SHA-256", SHA256, flush=True)
    if args.output:
        with args.output.open("xb") as f:
            f.write(bundle)
    if not args.build_only:
        check_archive(bundle)
        print("47 interface tests and restart/withdrawal example passed.")
