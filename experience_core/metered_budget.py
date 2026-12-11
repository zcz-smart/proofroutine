"""Settle measured marginal costs after a completed delivery, in the host's own units."""

from dataclasses import asdict, dataclass
import json


def amount(value, *, optional=False):
    if optional and value is None:
        return
    if type(value) is not int or value < 0:
        raise ValueError("Costs must be nonnegative integers; unavailable charges use None")


@dataclass
class History:
    arrivals: int = 0
    purchases: int = 0
    writes: int = 0
    retry_events: int = 0
    priced_retry_events: int = 0
    retry_ns: int = 0
    retry_units: int = 0
    learning_ns: int = 0
    learning_units: int = 0
    unpriced_purchases: int = 0
    last_purchase_id: int = 0
    reset_after_id: int = 0

    def price(self, total):
        return (total + self.writes - 1) // self.writes if self.writes else total

    def reason(self, objective):
        if self.arrivals < 2:
            return "await_repeat"
        if not self.retry_events:
            return "no_retry_cost"
        events = self.retry_events if objective == "time" else self.priced_retry_events
        if not self.writes and events < 2:
            if self.retry_events >= 2 and objective != "time":
                return "missing_meter"
            return "await_repeated_retry"
        if objective in ("charge", "both"):
            if self.unpriced_purchases or not self.priced_retry_events:
                return "missing_meter"
            if self.retry_units < self.price(self.learning_units) or (objective == "charge" and not self.retry_units):
                return "below_observed_price"
        if objective in ("time", "both") and (not self.retry_ns or self.retry_ns < self.price(self.learning_ns)):
            return "below_observed_price"
        return "funded_receipt" if self.writes else "explore_price"

    def observe(self, bill, retried, purchased, settlement_id):
        self.arrivals += 1
        if purchased:
            self.purchases += 1
            self.last_purchase_id = settlement_id
            self.writes += int(bill["wrote"])
            self.learning_ns += bill["learning_ns"]
            if bill["learning_units"] is None:
                self.unpriced_purchases += 1
            else:
                self.learning_units += bill["learning_units"]
            self.retry_events = self.priced_retry_events = self.retry_ns = self.retry_units = 0
        elif retried:
            self.retry_events += 1
            self.retry_ns += bill["retry_ns"]
            if bill["retry_units"] is not None:
                self.priced_retry_events += 1
                self.retry_units += bill["retry_units"]


@dataclass(frozen=True)
class MeteredDecision:
    learn: bool
    reason: str
    objective: str
    charge_unit: str
    prior_arrivals: int
    prior_purchases: int
    prior_writes: int
    retry_events: int
    priced_retry_events: int
    retry_budget_ns: int
    expected_write_ns: int
    spent_learning_ns: int
    retry_budget_units: int
    expected_write_units: int | None
    spent_learning_units: int | None

    def as_dict(self):
        return asdict(self)


class MeteredBudget:
    """One lease holder per ledger. Settlements and running totals commit together."""

    def __init__(self, db, objective, charge_unit):
        if objective not in ("time", "charge", "both") or not isinstance(charge_unit,str) or not charge_unit.strip():
            raise ValueError("Specify a valid cost objective and a nonempty billing unit")
        self.db, self.objective, self.charge_unit = db, objective, charge_unit
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS metered_config (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), objective TEXT NOT NULL, charge_unit TEXT NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO metered_config VALUES(1,?,?)", (objective, charge_unit))
            if db.execute("SELECT objective,charge_unit FROM metered_config").fetchone() != (objective, charge_unit):
                raise ValueError("This ledger has a different cost objective or billing unit")
            db.execute("CREATE TABLE IF NOT EXISTS metered_history (business TEXT PRIMARY KEY, state TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS metered_receipt_heads (business TEXT PRIMARY KEY, position INTEGER NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS receipts_business_position ON receipts(business,position)")
            db.execute("""CREATE TABLE IF NOT EXISTS metered_deliveries (
                business TEXT NOT NULL, delivery TEXT NOT NULL, local TEXT, external TEXT, bill TEXT,
                PRIMARY KEY(business,delivery))""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_unsettled_delivery_per_business
                ON metered_deliveries(business) WHERE bill IS NULL""")
            # An interrupted handle may already have committed a card. A different
            # writer may also add cards while this metered host is closed.
            interrupted = db.execute("SELECT business FROM metered_deliveries WHERE local IS NULL").fetchall()
            self.recovered_businesses = [row[0] for row in interrupted]
            tracked = db.execute("""SELECT business FROM metered_history UNION SELECT business FROM metered_deliveries
                                  WHERE bill IS NULL""").fetchall()
            self.changed_businesses = [business for business, in tracked if self._sync_receipts(business)]
            db.execute("DELETE FROM metered_deliveries WHERE local IS NULL")

    def _history(self, business):
        row = self.db.execute("SELECT state FROM metered_history WHERE business=?", (business,)).fetchone()
        return History(**json.loads(row[0])) if row else History()

    def _save(self, business, state):
        self.db.execute("INSERT OR REPLACE INTO metered_history VALUES(?,?)", (business,json.dumps(asdict(state))))

    def _reset(self, business):
        last = self.db.execute("SELECT COALESCE(MAX(rowid),0) FROM metered_deliveries WHERE business=? AND local IS NOT NULL",
                               (business,)).fetchone()[0]
        self._save(business, History(reset_after_id=last))

    def _receipt_position(self, business):
        return self.db.execute("SELECT COALESCE(MAX(position),0) FROM receipts WHERE business=?", (business,)).fetchone()[0]

    def _save_receipt_position(self, business, value):
        self.db.execute("INSERT OR REPLACE INTO metered_receipt_heads VALUES(?,?)", (business,value))

    def _sync_receipts(self, business):
        current = self._receipt_position(business)
        head = self.db.execute("SELECT position FROM metered_receipt_heads WHERE business=?", (business,)).fetchone()
        if head and head[0] == current:
            return False
        # For a ledger created before watermarks existed, budget history with
        # existing receipts cannot certify whether those cards changed offline.
        changed = (head is not None or current != 0)
        if changed:
            self._reset(business)
        self._save_receipt_position(business,current)
        return changed

    def decide(self, business):
        state = self._history(business)
        why = state.reason(self.objective)
        units = None if state.unpriced_purchases else state.learning_units
        return MeteredDecision(why in ("explore_price","funded_receipt"), why, self.objective, self.charge_unit,
                               state.arrivals, state.purchases, state.writes, state.retry_events, state.priced_retry_events,
                               state.retry_ns, state.price(state.learning_ns), state.learning_ns,
                               state.retry_units, None if units is None else state.price(units), units)

    def begin(self, business, delivery):
        with self.db:
            if self.db.execute("SELECT 1 FROM metered_deliveries WHERE business=? AND bill IS NULL", (business,)).fetchone():
                raise ValueError("Settle the previous delivery before starting another for this business")
            if self.db.execute("SELECT 1 FROM metered_deliveries WHERE business=? AND delivery=?", (business, delivery)).fetchone():
                raise ValueError("Already settled; use a new delivery_id for a separate execution")
            self.db.execute("INSERT OR IGNORE INTO metered_receipt_heads VALUES(?,?)",
                            (business, self._receipt_position(business)))
            self.db.execute("INSERT INTO metered_deliveries(business,delivery) VALUES(?,?)", (business, delivery))

    def stage(self, business, delivery, local, retried, purchased):
        values = dict(**local,retried=retried,purchased=purchased)
        with self.db:
            if local["wrote"]:
                self._save_receipt_position(business, self._receipt_position(business))
            self.db.execute("UPDATE metered_deliveries SET local=? WHERE business=? AND delivery=? AND local IS NULL",
                            (json.dumps(values),business,delivery))

    def interrupt(self, business, delivery):
        # Apply the same conservative recovery immediately if the caller catches an exception.
        with self.db:
            self._sync_receipts(business)
            self.db.execute("DELETE FROM metered_deliveries WHERE business=? AND delivery=? AND local IS NULL",
                            (business,delivery))

    def settle(self, business, delivery, *, retry_overhead_ns=0, learning_overhead_ns=0,
               retry_units=None, learning_units=None):
        amount(retry_overhead_ns)
        amount(learning_overhead_ns)
        amount(retry_units, optional=True)
        amount(learning_units, optional=True)
        supplied = dict(retry_overhead_ns=retry_overhead_ns, learning_overhead_ns=learning_overhead_ns,
                        retry_units=retry_units, learning_units=learning_units)
        with self.db:
            row = self.db.execute("SELECT local,external,bill,rowid FROM metered_deliveries WHERE business=? AND delivery=?",
                                  (business,delivery)).fetchone()
            if row is None or row[0] is None:
                raise ValueError("No completed delivery with this identity to settle")
            if row[2] is not None:
                if json.loads(row[1]) != supplied:
                    raise ValueError("Conflicting settlement for the same delivery")
                return json.loads(row[2])
            local = json.loads(row[0])
            if not local["retried"] and (retry_overhead_ns or retry_units):
                raise ValueError("Retry costs require a verified acceptance after a rejected attempt")
            if not local["purchased"] and (learning_overhead_ns or learning_units):
                raise ValueError("Learning costs require a learning operation")
            bill = dict(retry_ns=local["retry_ns"]+retry_overhead_ns, learning_ns=local["learning_ns"]+learning_overhead_ns,
                        retry_units=retry_units,learning_units=learning_units,wrote=local["wrote"])
            state = self._history(business)
            if row[3] > state.reset_after_id:
                state.observe(bill, local["retried"], local["purchased"], row[3])
                self._save(business,state)
            self.db.execute("UPDATE metered_deliveries SET external=?,bill=? WHERE business=? AND delivery=?",
                            (json.dumps(supplied),json.dumps(bill),business,delivery))
        return bill

    def complete_charge(self, business, delivery, *, retry_units=None, learning_units=None):
        """Resolve an unknown charge when late telemetry arrives. Prior decisions stay intact."""
        amount(retry_units, optional=True)
        amount(learning_units, optional=True)
        with self.db:
            row = self.db.execute("SELECT rowid,local,bill FROM metered_deliveries WHERE business=? AND delivery=?",
                                  (business,delivery)).fetchone()
            if row is None or row[2] is None:
                raise ValueError("Complete the initial settlement before supplying late charges")
            ident, local, bill = row[0], json.loads(row[1]), json.loads(row[2])
            state = self._history(business)
            for key, value in (("retry_units", retry_units), ("learning_units", learning_units)):
                if value is None or bill[key] == value:
                    continue
                if bill[key] is not None:
                    raise ValueError("Cannot replace a known charge")
                if key == "retry_units":
                    if value and not local["retried"]:
                        raise ValueError("No eligible retry to charge")
                    if local["retried"] and ident > max(state.last_purchase_id,state.reset_after_id):
                        state.priced_retry_events += 1
                        state.retry_units += value
                else:
                    if value and not local["purchased"]:
                        raise ValueError("No learning operation to charge")
                    if local["purchased"] and ident > state.reset_after_id:
                        state.unpriced_purchases -= 1
                        state.learning_units += value
                bill[key] = value
            self._save(business,state)
            self.db.execute("UPDATE metered_deliveries SET bill=? WHERE business=? AND delivery=?",
                            (json.dumps(bill), business, delivery))
        return bill
