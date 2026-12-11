"""Translate public CSV observations and reading actions into the shared experience API."""

from experience_core import ExperienceMemory, Observation
from search_study.policy import fixed_rank
from workflow_study.routing import section_plan


def observe(menu, features):
    ranked = tuple(fixed_rank(menu, features))
    marked = frozenset(section_plan(s["role"]) for s in features.get("sections", ())
                       if s.get("label") == "current_export")
    return Observation(features["section_signature"], features.get("dispatch_note", ""), ranked, marked)


class CsvMemory(ExperienceMemory):
    def learn(self, features, outcomes, receipt_id, digest=None):
        return self.record(observe(outcomes, features), outcomes, receipt_id, digest)

    def rank_with_support(self, menu, features):
        return self.choose(observe(menu, features))

    def rank(self, menu, features):
        return self.rank_with_support(menu, features)[0]

    def frequency_rank(self, menu, features):
        obs = observe(menu, features)
        index = self.scopes.get(obs.key)
        if index is None or len(index.receipts) < 2:
            return list(obs.ordered_actions)
        return sorted(obs.ordered_actions, key=lambda p: -index.frequencies[p])
