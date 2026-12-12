from workflow_study.routing import PREFERRED, section_plan

def _menu(plans):
    items = tuple(plans)
    if not items or any((not isinstance(p, str) or not p for p in items)) or len(set(items)) != len(items):
        raise ValueError('A complete, nonempty menu of distinct plan IDs is required')
    return items

def _declared(features):
    return {section_plan(s['role']) for s in features.get('sections', ()) if s.get('label') == 'current_export'}

def fixed_rank(menu, features):
    """Honor an explicit mark, then the existing Skill, then physical/menu order."""
    plans = _menu(menu)
    declared = _declared(features)
    physical = list(dict.fromkeys((section_plan(s['role']) for s in features.get('sections', ()))))
    priority = dict.fromkeys([*(section_plan(r) for r in PREFERRED), *physical, *plans])
    position = {p: i for i, p in enumerate(priority)}
    return sorted(plans, key=lambda p: (p not in declared, position[p]))
