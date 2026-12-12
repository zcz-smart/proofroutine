MERGE = 'read:$format|split|merge|submit'
PREFERRED = ('final', 'detail', 'orders', 'confirmed')

def section_plan(role):
    return f'read:$format|split|select:{role}|merge|submit'
