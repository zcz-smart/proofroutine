"""Run inside the extracted package with cryptography installed. No network."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from proofroutine.candidate.adapter import Adapter, Service, seal
from proofroutine.contracts import Task, Conflict, Incompatible
from proofroutine.storage import Store
from proofroutine.access import Grant, Policy
from proofroutine.continuity.journal import Journal
from proofroutine.continuity.delivery import Desk, LocalReceiver, Guarantees
from experience_core.signed_packet import verifier


def demo(root):
    owner, reviewer = [Ed25519PrivateKey.generate() for _ in range(2)]
    policy = Policy(
        {
            r: Grant("test", "demo", r, "normal")
            for r in ("operator", "reviewer", "administrator", "publisher", "cashier", "witness")
        }
    )
    raw = b"abc\r\n"
    task = Task("test", "demo", "lines", "first", 1, sha256(raw).hexdigest(), "batch-A")
    ticket = seal(owner, task, "normalize/1", "lf", 10)
    current = {"lf": True}
    with Store(root / "work.sqlite", "test") as store:
        j = Journal(store, "demo", policy)

        def service(spec):
            return Service(
                spec,
                j,
                owner.public_key().public_bytes_raw().hex(),
                reviewer,
                {"normalize/1": lambda b: b.replace(b"\r\n", b"\n")},
                lambda t, c, b: c == "lf" and b.splitlines() == raw.splitlines() and b"\r" not in b,
                lambda m, now: current[m["contract"]],
            )

        preview = service(Adapter("lines"))
        result = preview.process("operator", "reviewer", ticket, raw, 1)
        proof, out = result["receipt"], result["output"]
        if not verifier(reviewer.public_key().public_bytes_raw().hex())(proof):
            raise AssertionError("signature")
        delivery = service(Adapter("lines", current=True, confirmation=True))
        receiver = LocalReceiver(
            root / "buyer.sqlite", Guarantees("test-buyer", True, True, True, False, True)
        )
        desk = Desk(j, receiver, "publisher", "cashier", "witness", delivery.validate)
        desk.take("administrator", "example")
        for fn, error in [
            (lambda: preview.stage(desk, proof, out, 1), PermissionError),
            (lambda: Adapter("lines", version=2), Incompatible),
            (lambda: delivery.process("operator", "reviewer", ticket, b"other", 1), Conflict),
            (
                lambda: delivery.process(
                    "operator", "reviewer", seal(owner, task, "normalize/2", "lf", 10), raw, 1
                ),
                Incompatible,
            ),
        ]:
            try:
                fn()
            except error:
                continue
            raise AssertionError("unsafe operation")
        uid = delivery.stage(desk, proof, out, 2)
        current["lf"] = False
        if desk.send(uid, 3) != "held" or receiver.query(uid):
            raise AssertionError("stale")
        current["lf"] = True
        if desk.send(uid, 4) != "confirmed" or receiver.query(uid)["digest"] != proof["body"]["digest"]:
            raise AssertionError("confirmation")
        return dict(read=preview.spec.describe(), delivery=delivery.spec.describe(), confirmed=uid)


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        print(demo(Path(folder)))
