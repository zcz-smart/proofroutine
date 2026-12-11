"""An online learning budget based on a business's own observed retry and writing costs."""

from dataclasses import dataclass


@dataclass(frozen=True)
class BudgetDecision:
    learn: bool
    reason: str
    prior_arrivals: int
    prior_purchases: int
    prior_writes: int
    retry_events: int
    retry_budget_ns: int
    expected_write_ns: int
    spent_learning_ns: int

    def as_dict(self):
        return vars(self).copy()


@dataclass
class _History:
    arrivals: int = 0
    purchases: int = 0
    writes: int = 0
    retry_events: int = 0
    retry_budget_ns: int = 0
    spent_learning_ns: int = 0

    @property
    def price_ns(self):
        # Failed acquisition costs also belong to the price of obtaining usable receipts.
        if self.writes:
            return (self.spent_learning_ns + self.writes - 1) // self.writes
        return self.spent_learning_ns

    def reason(self):
        if self.arrivals < 2:
            return "await_repeat"
        if not self.retry_events:
            return "no_retry_cost"
        if not self.writes and self.retry_events < 2:
            return "await_repeated_retry"
        if self.retry_budget_ns < self.price_ns:
            return "below_observed_price"
        return "funded_receipt" if self.writes else "explore_price"


_ALLOWED = {"funded_receipt", "explore_price"}


class LearningBudget:
    """One writer per chronological stream. decide() takes only an opaque business key.

    No workload horizon or future class is required. A repeated costly retry earns
    a first opportunity to measure learning. After that, new receipts have to be
    funded by retry time accumulated since the previous purchase. This historical
    budget measures a potential saving, not an observed counterfactual gain.
    """

    def __init__(self):
        self._businesses = {}

    def snapshot(self):
        """Save only sufficient historical counts and costs, never future arrivals."""
        return {name: vars(history).copy() for name, history in self._businesses.items()}

    @classmethod
    def from_snapshot(cls, histories):
        budget = cls()
        for name, counters in histories.items():
            if (not isinstance(name, str) or not name or set(counters) != set(_History.__dataclass_fields__)
                    or any(type(x) is not int or x < 0 for x in counters.values())):
                raise ValueError("Invalid learning budget checkpoint")
            state = _History(**counters)
            if state.writes > state.purchases or state.purchases > state.arrivals or state.retry_events > state.arrivals:
                raise ValueError("Inconsistent historical counts")
            budget._businesses[name] = state
        return budget

    def decide(self, business):
        state = self._businesses.get(business)
        if state is None:
            state = _History()
        reason = state.reason()
        return BudgetDecision(reason in _ALLOWED, reason, state.arrivals, state.purchases,
                              state.writes, state.retry_events, state.retry_budget_ns,
                              state.price_ns, state.spent_learning_ns)

    def observe(self, business, *, retry_ns, learning_ns, wrote):
        """Record feedback after processing one arrival.

        retry_ns counts this agent's rejected full attempts preceding an independently
        accepted result. Tasks never accepted have zero eligible retry_ns. learning_ns
        includes verification, evidence, and durable writes incurred only for learning.
        An unactionable approval incurs no charge and can be tried at a later arrival.
        """
        if (type(retry_ns) is not int or retry_ns < 0 or type(learning_ns) is not int
                or learning_ns < 0 or type(wrote) is not bool):
            raise ValueError("Expected nonnegative integer nanoseconds and a boolean write outcome")
        state = self._businesses.setdefault(business, _History())
        purchased = wrote or learning_ns > 0
        if purchased and state.reason() not in _ALLOWED:
            raise ValueError("Learning was charged before the business earned a decision to learn")
        state.arrivals += 1
        if purchased:
            state.purchases += 1
            state.writes += int(wrote)
            state.spent_learning_ns += learning_ns
            # The old opportunity is consumed, including this purchase's pre-write routing.
            # Measure new waste under the updated memory before buying another receipt.
            state.retry_events = 0
            state.retry_budget_ns = 0
        elif retry_ns:
            state.retry_events += 1
            state.retry_budget_ns += retry_ns
