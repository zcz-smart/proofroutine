import csv
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from experience_core import Observation
from experience_core.csv_adapter import observe as to_observation
from experience_core.runtime import EvidenceUnavailable
from field_checks.checker import HEADERS
from guarded.checker import Input
from mixed_formats.buyer import order_projection
from search_study.fixtures import public_observation
from search_study.probe import candidate_plans, check_pair
from workflow_study.engine import PLAIN, Result, checked, execute, partition, read_records
from workflow_study.routing import MERGE, section_plan

@dataclass(frozen=True)
class Delivery:
    task: Input
    buyer: tuple | None

def buyer_orders(raw):
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, UnicodeError):
        return None
    if not isinstance(parsed, list) or not parsed:
        return None
    if any((not isinstance(row, list) or len(row) != 7 or (not all((isinstance(field, str) for field in row))) for row in parsed)):
        return None
    orders = tuple(sorted(map(tuple, parsed)))
    return orders if len({row[0] for row in orders}) == len(orders) else None

class CsvTask:
    """One immutable supplier delivery and its independent buyer evidence."""

    def __init__(self, folder):
        self.folder = Path(folder)
        raw = (self.folder / 'delivery.csv').read_bytes()
        orders_path = self.folder / 'buyer.json'
        self.order_bytes = orders_path.read_bytes() if orders_path.is_file() else None
        orders = buyer_orders(self.order_bytes)
        self.ready = orders is not None
        supplier = Input(self.folder.name, '', 'orders', '', HEADERS, raw, None)
        self.delivery = Delivery(supplier, orders)
        self.features = public_observation(self.delivery)
        menu = candidate_plans(self.features)
        self.observation = to_observation(menu, self.features) if menu else Observation('unrecognized-csv', '', (PLAIN,))
        self.fallback = (MERGE,) if menu else ()
        self._by_order = {row[0]: row for row in orders} if self.ready else {}
        self._sections = None
        self._groups = {}
        self._witnesses = {}

    def probe(self, prior):
        if not self.ready or len(prior) < 2:
            return (list(prior), [])
        sampled = check_pair(self.delivery.task.payload, self.features, self.delivery.buyer, prior)
        rows = [dict(row, plan=section_plan(role)) for role, details in sampled.trace['roles'].items() for row in details['rows']]
        return (list(sampled.order), rows)

    def _load_sections(self):
        if self._sections is None:
            physical = partition(read_records(self.delivery.task, self.features['format_hint']))
            groups = {}
            for section in physical:
                groups.setdefault(section_plan(section.role), []).extend(section.rows)
            self._groups = {plan: tuple(rows) for plan, rows in groups.items()}
            self._sections = physical

    def distinguishing_row(self, plans):
        """Find one order both methods parse whose buyer-visible values differ."""
        self._load_sections()
        rows_by_plan = []
        for plan in plans:
            rows = self._groups.get(plan, ())
            if not rows or any((len(row) != len(HEADERS) for row in rows)):
                return None
            projection = {row[0]: row for row in order_projection(rows)}
            if len(projection) != len(rows):
                return None
            rows_by_plan.append(projection)
        left, right = rows_by_plan
        for order_id in sorted(left.keys() & right.keys()):
            if left[order_id] != right[order_id]:
                return (order_id, dict(zip(plans, (left[order_id], right[order_id]), strict=True)))
        return None

    def buyer_row(self, order_id):
        return self._by_order.get(order_id)

    def _witness_at(self, plan, i):
        row = self._groups[plan][i]
        if len(row) != len(HEADERS):
            return {'plan': plan, 'kind': 'row_width', 'row': i, 'width': len(row)}
        observed = order_projection((row,))[0]
        order = self._by_order.get(row[0])
        if observed != order:
            return {'plan': plan, 'kind': 'buyer_mismatch', 'row': i, 'observed': list(observed), 'buyer': None if order is None else list(order)}
        return None

    def _first_witness(self, plan):
        if plan not in self._witnesses:
            found = None
            for i in range(len(self._groups[plan])):
                found = self._witness_at(plan, i)
                if found is not None:
                    break
            self._witnesses[plan] = found
        return self._witnesses[plan]

    def _ambiguous(self, rows):
        for plan, rival in self._groups.items():
            if rival != rows and self._first_witness(plan) is None and checked(rival, self.delivery.buyer).ok:
                return True
        if len(self._sections) != len(self._groups):
            return any((s.rows != rows and checked(s.rows, self.delivery.buyer).ok for s in self._sections))
        return False

    def execute(self, plan):
        if not self.ready:
            return Result('held', ('buyer_unavailable',))
        if plan == PLAIN:
            return execute(self.delivery, self.features, plan)
        try:
            self._load_sections()
        except (ValueError, UnicodeError, csv.Error) as exc:
            return Result('rejected', (type(exc).__name__,))
        if plan == MERGE:
            rows = tuple((row for section in self._sections for row in section.rows))
        elif plan in self._groups:
            rows = self._groups[plan]
        else:
            return Result('rejected', ('unknown_section',))
        outcome = checked(rows, self.delivery.buyer)
        if not outcome.ok:
            return Result('rejected', outcome.issues)
        if self._ambiguous(rows):
            return Result('held', ('conflicting_supported_sections',))
        if outcome.registered != len(rows):
            return Result('held', ('incomplete_site_evidence',))
        return Result('accepted', rows=rows, setting=self.features['format_hint'])

    def publish(self, destination, result):
        if result.status != 'accepted':
            return
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=destination.parent) as scratch:
            staging = Path(scratch, 'import.csv')
            with staging.open('w', encoding='utf-8', newline='') as handle:
                writer = csv.writer(handle, lineterminator='\n')
                writer.writerow(HEADERS)
                writer.writerows(result.rows)
            with staging.open(encoding='utf-8', newline='') as handle:
                reader = csv.reader(handle, strict=True)
                if tuple(next(reader)) != HEADERS or tuple(map(tuple, reader)) != result.rows:
                    raise ValueError('Staged CSV differs from validated rows')
            staging.replace(destination)

    def verify(self, plan):
        self._load_sections()
        witness = self._first_witness(plan) if plan in self._groups else None
        if witness is not None:
            return ('rejected', dict(witness))
        result = self.execute(plan)
        proof = {'plan': plan, 'kind': 'full_verdict', 'issues': list(result.issues)}
        return (result.status, proof if result.status == 'rejected' else None)

    def seal(self, proofs):
        raw = (self.folder / 'delivery.csv').read_bytes()
        if raw != self.delivery.task.payload or (self.folder / 'buyer.json').read_bytes() != self.order_bytes:
            raise EvidenceUnavailable('CSV or independent buyer orders changed during verification')
        for proof in proofs:
            plan = proof['plan']
            if plan not in self.observation.ordered_actions:
                raise ValueError('Unknown negative-evidence plan')
            if proof['kind'] == 'full_verdict':
                result = self.execute(plan)
                if result.status != 'rejected' or list(result.issues) != proof.get('issues'):
                    raise ValueError('Unsupported full CSV rejection')
            else:
                i = proof.get('row')
                if type(i) is not int or not 0 <= i < len(self._groups[plan]) or self._witness_at(plan, i) != proof:
                    raise ValueError('CSV row and buyer order do not support the rejection')
        return sha256(raw).hexdigest()

class CsvAdapter:
    name = 'csv'

    def open(self, source):
        return CsvTask(source)
