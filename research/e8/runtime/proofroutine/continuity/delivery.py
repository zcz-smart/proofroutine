"""Single workspace per receiver namespace. Local intent, fenced remote commit, then local settlement."""

from contextlib import closing
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import sqlite3
from experience_core.receipt_log import encode
from proofroutine.compat.effects import Capabilities, Receipt, cost
from proofroutine.contracts import key, number, labels, Conflict
from .finance import Account


@dataclass(frozen=True)
class Guarantees(Capabilities):
    partial: bool
    atomic: bool
    fenced: bool

    def __post_init__(self):
        super().__post_init__()
        if any(type(x) != bool for x in (self.partial, self.atomic, self.fenced)):
            raise ValueError("explicit guarantees")


class LocalReceiver:
    """Isolated durable buyer. Persistent high-water chain outside the restorable worker DB."""

    def __init__(self, path, capabilities):
        self.path, self.cap = path, capabilities
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(
                """
            CREATE TABLE IF NOT EXISTS authority(id INTEGER PRIMARY KEY,generation INTEGER,seq INTEGER,chain TEXT);
            INSERT OR IGNORE INTO authority VALUES(1,0,0,'');
            CREATE TABLE IF NOT EXISTS deliveries(effect TEXT PRIMARY KEY, request TEXT, receipt TEXT, body BLOB);
            """
            )

    def _fence(self, db, j, take=False, generation=None):
        if j.store.workspace.startswith("shadow/"):
            raise PermissionError("shadow effects forbidden")
        if db is j.store.db:
            j.attach_authority(self.path)
            table = "receiver.authority"
        else:
            db.execute("BEGIN IMMEDIATE")
            table = "main.authority"
        gen, seq, chain = db.execute(f"SELECT generation,seq,chain FROM {table}").fetchone()
        if generation is not None and gen != generation:
            raise Conflict("former writer")
        if seq and j.store.db.execute("SELECT chain FROM events WHERE seq=?", (seq,)).fetchone() != (
            chain,
        ):
            raise Conflict("stale workspace")
        # Remote delivery has its own durable receipt. Never advance the checkpoint
        # from that independent transaction, which may observe an uncommitted journal.
        if generation is not None:
            return gen
        latest = j.store.db.execute("SELECT seq,chain FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        if take:
            gen += 1
        if latest:
            db.execute(f"UPDATE {table} SET generation=?,seq=?,chain=? WHERE id=1", (gen, *latest))
        elif take:
            db.execute(f"UPDATE {table} SET generation=? WHERE id=1", (gen,))
        return gen

    def take(self, j):
        if not j.store.db.in_transaction:
            with j.write():
                return self._fence(j.store.db, j, True)
        return self._fence(j.store.db, j, True)

    def checkpoint(self, j):
        self._fence(j.store.db, j)

    def query(self, uid):
        if not self.cap.query:
            raise PermissionError("lookup unavailable")
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT receipt FROM deliveries WHERE effect=?", (uid,)).fetchone()
            return json.loads(row[0]) if row else None

    def admit(self, uid, item, body):
        return {}

    def commit(self, j, generation, rows, atomic):
        number(generation, 1)
        if atomic and not self.cap.atomic:
            raise Conflict("atomic unsupported")
        if len(rows) > 1 and not atomic:
            raise Conflict("unbound batch")
        replies = {}
        with closing(sqlite3.connect(self.path)) as db, db:
            self._fence(db, j, generation=generation)
            for uid, item, body in rows:
                if sha256(body).hexdigest() != item["digest"]:
                    raise Conflict("changed bytes")
                prior = db.execute(
                    "SELECT request,receipt FROM deliveries WHERE effect=?", (uid,)
                ).fetchone()
                request = key("request", item)
                if prior:
                    if not self.cap.idempotent or prior[0] != request:
                        raise Conflict("duplicate")
                    replies[uid] = json.loads(prior[1])
                else:
                    authorization = j.get("attempted", uid)
                    if not authorization or not Account(j).authorized(uid, item):
                        raise Conflict("unstaged release")
                    proof = self.admit(uid, item | authorization, body)
                    reply = dict(
                        effect=uid,
                        digest=item["digest"],
                        amount=item["quote"],
                        reference=key("ack", uid, request),
                        request=request,
                        authorization=authorization,
                        proof=proof,
                    )
                    db.execute(
                        "INSERT INTO deliveries VALUES(?,?,?,?)", (uid, request, encode(reply), body)
                    )
                    replies[uid] = reply
        return replies


class Desk:
    def __init__(self, j, receiver, actor, cashier, witness, validate):
        if j.store.workspace.startswith("shadow/"):
            raise PermissionError("shadow effects forbidden")
        self.j, self.receiver, self.actor, self.cashier, self.witness, self.validate = (
            j,
            receiver,
            actor,
            cashier,
            witness,
            validate,
        )
        self.account = Account(j)
        j.guard = receiver.checkpoint
        self.gen = None

    def take(self, admin, host):
        self.j.require(admin, "configure")
        self.j.store.verify()
        with self.j.write():
            generation = self.receiver.take(self.j)
            self.j.put("handoff", str(generation), dict(host=host, receiver=self.receiver.cap.name))
        self.gen = generation
        return self.pending()

    def _writer(self):
        self.j.require(self.actor, "publish")
        self.j.require(self.cashier, "pay")
        if (
            not self.gen
            or not self.j.get("handoff", str(self.gen))
            or self.j.get("handoff", str(self.gen + 1))
        ):
            raise Conflict("former writer")

    def pending(self):
        return {
            uid: row for _, _, uid, row in self.j.rows("dispatch")
            if not self.j.get("settled", uid) and not self.account.cancelled(uid)
        }

    def _expire(self, rows, now):
        """Close only provably unsent items. An atomic group shares its earliest cutoff."""
        closed = {}
        for uid, row in rows:
            if self.j.get("attempted", uid) or self.j.get("settled", uid) or self.j.get("posting", uid):
                continue
            reference = key("deadline", uid, row["deadline"])
            self.account._post(uid, key("request", row), "void", 0, reference)
            self.j.put("expired", uid, dict(at=now, deadline=row["deadline"], batch=row["batch"]))
            closed[uid] = "expired"
        return closed

    def expire(self, now):
        """Explicit sweep for deadlines with no send call, including after handoff."""
        number(now)
        with self.j.write():
            self._writer()
            rows = [(u, r) for u, r in self.pending().items() if "cap" in r]
            groups = {r["batch"] for _, r in rows if r["batch"] and now >= r["deadline"]}
            return self._expire(
                [(u, r) for u, r in rows if now >= r["deadline"] or r["batch"] in groups], now
            )

    def reconcile_v1(self, uid, receiver):
        """Import B06 confirmations by query only, even after publication rights ended."""
        self.j.require(self.witness, "receive")
        self.j.require(self.cashier, "pay")
        row = self.j.get("dispatch", uid)
        cap = receiver.capabilities
        if not row or row.get("receiver") != cap.name:
            raise Conflict("wrong B06 receiver")
        if self.j.get("settled", uid):
            return "confirmed"
        if not row["query"] or not cap.query:
            return "manual"
        try:
            receipt = receiver.query(uid)
        except OSError:
            return "reconcile"
        if not isinstance(receipt, Receipt) or (receipt.effect, receipt.digest) != (uid, row["digest"]):
            return "manual"
        labels(receipt.reference)
        if number(receipt.amount) > row["quote"]:
            raise Conflict("old quote exceeded")
        with self.j.write():
            self.j.put(
                "settled",
                uid,
                dict(
                    status="confirmed",
                    effect=uid,
                    reference=receipt.reference,
                    amount=receipt.amount,
                    unit=row["unit"],
                ),
            )
            cost(
                self.j.store,
                self.j.business,
                key("paid", uid),
                row["task"],
                "paid",
                row["unit"],
                receipt.amount,
                key("reserve", uid),
            )
            self.account.balance()
        return "confirmed"

    def stage(
        self,
        task,
        item,
        body,
        quote,
        ceiling,
        unit,
        contract,
        edition,
        approval,
        deadline,
        *,
        strict=True,
        batch=None,
        revision=1
    ):
        cap = self.receiver.cap
        labels(task, item, unit, contract, edition, approval)
        if not isinstance(body, bytes) or not body:
            raise ValueError("body")
        if type(strict) != bool or strict and not cap.fenced:
            raise Conflict("cannot fence")
        uid = key("effect", task, "send", item)
        row = dict(
            task=task,
            item=item,
            digest=sha256(body).hexdigest(),
            cap=asdict(cap),
            unit=unit,
            quote=quote,
            edition=edition,
            contract=contract,
            approval=approval,
            revision=number(revision, 1),
            deadline=number(deadline),
            strict=strict,
            batch=batch,
        )
        with self.j.write():
            self._writer()
            if self.j.get("settled", uid) and not self.j.get("dispatch", uid):
                raise Conflict("already settled")
            self.account.reserve(uid, row, unit, quote, ceiling, "buyer-confirmed", [task])
            self.j.put("dispatch", uid, row, blob=body)
        return uid

    def _ack(self, uid, row, reply):
        self.j.require(self.witness, "receive")
        self.j.require(self.cashier, "pay")
        if (
            reply.get("effect") != uid
            or reply.get("digest") != row["digest"]
            or reply.get("request") != key("request", row)
            or reply.get("authorization") != self.j.get("attempted", uid)
        ):
            raise Conflict("unbound receipt")
        with self.j.write():
            self.account._post(
                uid, reply["request"], "buyer-confirmed", reply["amount"], reply["reference"]
            )
            self.j.put("settled", uid, dict(status="confirmed", unit=row["unit"], **reply))
            approval = self.j.get("approval", reply["authorization"]["approval"])
            if approval:
                self.j.put(
                    "used",
                    uid,
                    dict(card=approval["card"], artifact=row["digest"], path=approval["path"]),
                )

    def send(self, uid, now, **kwargs):
        return self.batch([uid], now, **kwargs)[uid]

    def batch(self, uids, now, *, atomic=False, after_commit=None):
        cap = self.receiver.cap
        if not uids or len(set(uids)) != len(uids):
            raise Conflict("empty or repeated item")
        if atomic and not cap.atomic or not atomic and len(uids) > 1 and not cap.partial:
            raise Conflict("unsupported batch")
        answer = {}
        todo = []
        group = key("atomic", sorted(uids)) if atomic else None
        for uid in uids:
            row = self.j.get("dispatch", uid)
            if not row or row.get("cap") != asdict(cap) or row["batch"] != group:
                raise Conflict("incompatible intent")
            if self.j.get("settled", uid):
                answer[uid] = "confirmed"
                continue
            if self.account.cancelled(uid):
                answer[uid] = "expired" if self.j.get("expired", uid) else "cancelled"
                continue
            if self.j.get("posting", uid):
                answer[uid] = "manual"
                continue
            previous = self.j.get("attempted", uid)
            if previous:
                try:
                    receipt = self.receiver.query(uid) if cap.query else None
                except OSError:
                    answer[uid] = "reconcile"
                    continue
                if receipt:
                    self._ack(uid, row, receipt)
                    answer[uid] = "confirmed"
                    continue
                if not cap.idempotent:
                    answer[uid] = "manual"
                    with self.j.write():
                        self.j.put("manual", uid, dict(reason="unknown_effect"))
                    continue
            todo.append((uid, row))
        if atomic and answer:
            return answer | {uid: "reconcile" for uid, _ in todo}
        for group_rows in [todo] if atomic and todo else [[v] for v in todo]:
            with self.j.write():
                self._writer()
                if any(number(now) >= row["deadline"] for _, row in group_rows):
                    answer.update({uid: "reconcile" for uid, _ in group_rows})
                    answer.update(self._expire(group_rows, now))
                    continue
                if any(
                    not self.account.authorized(uid, row)
                    or not self.validate(uid, row, self._body(uid), now)
                    for uid, row in group_rows
                ):
                    answer.update({uid: "held" for uid, _ in group_rows})
                    continue
                for uid, row in group_rows:
                    release = next(
                        (
                            d
                            for _, _, _, d in reversed(list(self.j.rows("renewed")))
                            if d["effect"] == uid
                        ),
                        row,
                    )
                    self.j.put(
                        "attempted",
                        uid,
                        {k: release[k] for k in ("contract", "revision", "approval", "edition")},
                    )
            # Serialize with revocations/revisions until the receiver has made its decision.
            try:
                with self.j.write():
                    self._writer()
                    payload = []
                    for uid, row in group_rows:
                        raw = self._body(uid)
                        if (
                            self.j.get("settled", uid)
                            or not self.account.authorized(uid, row)
                            or number(now) >= row["deadline"]
                            or not self.validate(uid, row, raw, now)
                        ):
                            break
                        payload.append((uid, row, raw))
                    if len(payload) != len(group_rows):
                        answer.update({uid: "held" for uid, _ in group_rows})
                        continue
                    receipts = self.receiver.commit(self.j, self.gen, payload, atomic)
                if after_commit:
                    after_commit()
                for uid, row in group_rows:
                    self._ack(uid, row, receipts[uid])
                    answer[uid] = "confirmed"
            except OSError:
                answer.update({uid: "reconcile" for uid, _ in group_rows})
        return answer

    def _body(self, uid):
        seq = self.j.store.db.execute(
            "SELECT seq FROM events WHERE business=? AND kind='dispatch' AND identity=?",
            (self.j.business, uid),
        ).fetchone()[0]
        return self.j.store.original(self.j.business, seq)
