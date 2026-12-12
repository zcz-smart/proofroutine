"""Bounded forward planning. Only the verifier supplies observed facts, never the predictions."""

from dataclasses import dataclass, asdict
from proofroutine.contracts import number, labels, key, Conflict


def covered(start, end, verified_intervals):
    """Half-open intervals for one already authenticated scope."""
    cursor = number(start)
    if number(end) <= start:
        raise ValueError("range")
    for lo, hi in sorted(verified_intervals):
        if number(lo) >= number(hi):
            raise ValueError("range")
        if lo > cursor:
            break
        cursor = max(cursor, hi)
    return cursor >= end


@dataclass(frozen=True)
class Offer:
    name: str
    needs: tuple
    adds: tuple
    fee: int
    delay: int
    expires: int
    probability: int = 100
    discrimination: int = 1
    waiting: int = 1

    def __post_init__(self):
        labels(self.name, *self.needs, *self.adds)
        for n in (self.fee, self.delay, self.expires, self.discrimination, self.waiting):
            number(n)
        if number(self.probability) > 100:
            raise ValueError("percentage")


def plan(paths, observed, offers, budget, now, deadline, *, tried=(), depth=6, limit=5000):
    number(budget)
    number(now)
    number(deadline)
    number(depth, 1)
    number(limit, 1)
    if len({o.name for o in offers}) != len(offers):
        raise ValueError("ambiguous offer")
    goals = [set(path) for path in paths if path]
    by_name = {o.name: o for o in offers}
    observed = set(observed)

    def ready(state):
        return any(g <= state for g in goals)

    def redundant(seq):
        # Don't reward a high-information detour that never changes the decision.
        for omit in seq:
            possible = observed.copy()
            for name in seq:
                op = by_name[name]
                if name != omit and set(op.needs) <= possible:
                    possible.update(op.adds)
            if ready(possible):
                return True
        return False

    def stop(reason):
        return dict(reason=reason, route=[])

    if now >= deadline:
        return stop("deadline")
    if ready(set(observed)):
        return stop("sufficient")
    frontier = [(set(observed), [], now, 0, 1, 0, 0)]
    best = None
    visited = 0
    while frontier and visited < limit:
        state, route, t, cost, chance, info, jobs = frontier.pop()
        visited += 1
        if len(route) >= depth:
            continue
        for o in offers:
            finish = t + o.delay
            if (
                o.name in tried
                or o.name in route
                or not o.probability
                or not set(o.needs) <= state
                or not set(o.adds) - state
                or cost + o.fee > budget
                or finish >= min(deadline, o.expires)
            ):
                continue
            facts = state.union(o.adds)
            seq = route + [o.name]
            fee = cost + o.fee
            likelihood = chance * o.probability / 100
            gain = info + o.discrimination
            pending = max(jobs, o.waiting)
            if ready(facts):
                if redundant(seq):
                    continue
                rank = (
                    -likelihood * (1 + pending) * (1 + gain) / (1 + fee + finish - now),
                    fee,
                    finish,
                    len(seq),
                    seq,
                )
                if best is None or rank < best[0]:
                    best = (
                        rank,
                        dict(
                            reason="query",
                            route=seq,
                            fee=fee,
                            finish=finish,
                            probability=likelihood,
                            coverage=pending,
                            information=gain,
                        ),
                    )
            else:
                frontier.append((facts, seq, finish, fee, likelihood, gain, pending))
    if best:
        return best[1]
    return stop("search-limit" if frontier else "no-feasible-path")


def _status(account, uid, row, now):
    """Read the durable outcome first. Only v2 reservations prove an unsent operation."""
    j = account.j
    if now < row["at"]:
        raise Conflict("clock moved backwards")
    if not row["decision"]["route"]:
        return row["decision"]["reason"]
    posted = j.get("posting", uid)
    if posted:
        return "closed" if posted["trigger"] == "void" else "settled"
    if (not row.get("query") or j.get("query_started", uid) or j.get("timeout", uid)):
        return "reconcile"
    if now >= row["query"]["start_before"]:
        return "deadline"
    return "reserved"


def _close(account, uid, row, reason, now):
    query = row["query"]
    account._post(uid, query["request"], "void", 0, key("query-close", uid))
    account.j.put("query_closed", uid, dict(reason=reason, at=now))


def expire_queries(account, actor, now):
    """Sweep provably unsent reservations only. Never infer noncharge from a timeout."""
    j = account.j
    j.require(actor, "pay")
    number(now)
    closed = []
    with j.write(latest=True):
        for _, _, uid, row in list(j.rows("prediction")):
            if row.get("query") and _status(account, uid, row, now) == "deadline":
                _close(account, uid, row, "deadline", now)
                closed.append(uid)
    return closed


def coordinate(
    account,
    actor,
    request,
    paths,
    facts,
    offers,
    unit,
    now,
    deadline,
    shared_by,
    *,
    tried=(),
    mode="valid-reply"
):
    """Reserve just the next step. Re-plan using actual partial replies or timeouts."""
    j = account.j
    j.require(actor, "pay")
    number(now)
    number(deadline)
    if mode not in ("request", "valid-reply"):
        raise Conflict("unsupported query settlement")
    with j.write(latest=True):
        previous = j.get("prediction", request)
        scope = key(
            "input",
            paths,
            sorted(facts),
            [asdict(o) for o in offers],
            unit,
            deadline,
            sorted(shared_by),
            sorted(tried),
            mode,
        )
        if previous:
            if previous["scope"] != scope:
                raise ValueError("replan under a new request")
            status = _status(account, request, previous, now)
            if status == "deadline" and previous.get("query"):
                _close(account, request, previous, status, now)
            return dict(reason=status, route=[], historical=True,
                        prediction=previous["decision"], executable=False)
        if j.get("terms", request):
            raise Conflict("request already used")
        available = account.balance()["available"].get(unit, 0)
        d = plan(paths, facts, offers, available, now, deadline, tried=tried)
        query = None
        if d["route"]:
            first = next(o for o in offers if o.name == d["route"][0])
            terms = account.reserve(request, asdict(first), unit, first.fee, available, mode, shared_by)
            # Preserve feasibility for the entire quoted path, including intermediate expiry.
            delay, start_before = 0, deadline
            by_name = {o.name:o for o in offers}
            for name in d["route"]:
                op = by_name[name]
                delay += op.delay
                start_before = min(start_before, min(deadline, op.expires) - delay)
            query = dict(request=terms["request"], terms=key("terms", terms),
                         start_before=start_before, deadline=deadline, expires=first.expires)
        j.put("prediction", request, dict(scope=scope, decision=d, at=now, budget=available, query=query))
        return d | dict(historical=False, executable=False)


def execute_query(account, actor, request, offer, clock, send):
    """Trusted adapter invokes send(uid, current_offer) once. An uncertain outcome stays reserved."""
    j = account.j
    j.require(actor, "pay")
    if not callable(send):
        raise TypeError("query adapter required")
    with j.write(latest=True):
        row = j.get("prediction", request)
        if not row:
            raise Conflict("unknown prediction")
        now = number(clock())
        status = _status(account, request, row, now)
        if status != "reserved":
            if status == "deadline" and row.get("query"):
                _close(account, request, row, status, now)
            return dict(status=status, sent=False)
        query = row["query"]
        if query["request"] != key("request", asdict(offer)):
            _close(account, request, row, "quote_changed", now)
            return dict(status="quote_changed", sent=False)
        terms = j.get("terms", request)
        if key("terms", terms) != query["terms"] or not account.funded(request, terms):
            raise Conflict("invalid query reservation")
        j.put("query_started", request, dict(at=now, request=query["request"]))
    # Durable claim precedes the external call. A crash after the claim requires reconciliation.
    j.require(actor, "pay")
    at = number(clock())
    if at < now or at >= query["start_before"]:
        with j.write(latest=True):
            _close(account, request, row, "clock_or_deadline", at)
        return dict(status="clock_or_deadline", sent=False)
    try:
        reply = send(request, offer)
    except OSError:
        return dict(status="reconcile", sent=True)
    return dict(status="submitted", sent=True, reply=reply)
