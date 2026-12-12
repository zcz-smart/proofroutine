from workflow_study.engine import observe

def public_observation(case):
    observation = observe(case)
    notes, sections = (set(), [])
    for section in observation['sections']:
        label = section.get('label', '')
        declaration = label.endswith(' ~ current_export')
        note_field = label.removesuffix(' ~ current_export')
        if note_field.startswith('dispatch_note='):
            notes.add(note_field.removeprefix('dispatch_note='))
        sections.append({'role': section['role'], 'records': section['records'], **({'label': 'current_export'} if declaration else {})})
    return {**observation, 'sections': sections, 'dispatch_note': next(iter(notes)) if len(notes) == 1 else ''}
