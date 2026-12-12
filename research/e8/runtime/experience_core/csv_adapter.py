from experience_core import Observation
from search_study.policy import fixed_rank
from workflow_study.routing import section_plan

def observe(menu, features):
    ranked = tuple(fixed_rank(menu, features))
    marked = frozenset((section_plan(s['role']) for s in features.get('sections', ()) if s.get('label') == 'current_export'))
    return Observation(features['section_signature'], features.get('dispatch_note', ''), ranked, marked)
