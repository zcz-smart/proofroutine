from hybrid_study.documents import SAFE

class SourceChanged(OSError):
    """The current delivery no longer matches the evidence used for its receipt."""

def destination(raw):
    try:
        lines = raw.decode('utf-8').splitlines()
    except UnicodeError:
        return (None, 'unreadable_source')
    if len(lines) < 2 or not lines[0].startswith('Folder: ') or (not lines[1].startswith('Document: ')):
        return (None, 'bad_metadata')
    namespace, name = (lines[0][8:], lines[1][10:])
    if not SAFE.fullmatch(namespace) or not name.endswith('.txt') or (not SAFE.fullmatch(name[:-4])):
        return (None, 'bad_destination')
    return (namespace + '/' + name, None)
