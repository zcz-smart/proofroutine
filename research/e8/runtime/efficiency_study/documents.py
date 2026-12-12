from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from experience_core import Observation
from hybrid_study.documents import catalog_source, execute, publish, scope_key
from online_study.run import require

def load(path):
    return json.loads(path.read_text(encoding='utf-8'))

def file_hash(data):
    return sha256(data).hexdigest()

def archive_manifest(folder):
    return tuple(sorted(((path.relative_to(folder).as_posix(), file_hash(path.read_bytes())) for path in folder.rglob('*') if path.is_file())))

def plan(group):
    return f'scan|select:{group}|file'

def observation(folder):
    paths = catalog_source(folder)
    scope = scope_key(paths)
    public = load(folder / 'intake.json')
    require(set(public['order']) == set(scope.split(',')), 'Document intake and actual folders differ')
    marked = frozenset({plan(public['preferred'])}) if public['preferred'] else frozenset()
    base = tuple(sorted((plan(g) for g in public['order']), key=lambda p: (p not in marked, p != plan('signed'))))
    return (paths, Observation(scope, public['note'], base, marked))

def probe(folder, paths, prior, manifest):
    lookups, verdicts = ([], [])
    if manifest is not None:
        for candidate in prior[:2]:
            group = candidate.split('|')[1][7:]
            subset = [rel for rel in paths if rel.split('/')[0] == group]
            picks = sorted({0, len(subset) // 2, len(subset) - 1}) if subset else []
            matches = []
            for i in picks:
                rel = subset[i]
                destination, match = (None, None)
                try:
                    data = (folder / rel).read_bytes()
                    lines = data.decode('utf-8').splitlines()
                    if len(lines) >= 2 and lines[0].startswith('Folder: ') and lines[1].startswith('Document: '):
                        destination = lines[0][8:] + '/' + lines[1][10:]
                        match = manifest.get(destination) == file_hash(data)
                except (OSError, UnicodeError):
                    pass
                matches.append(match)
                lookups.append((rel, destination, match))
            verdicts.append('pass' if len(matches) == 3 and all(matches) else 'mismatch' if False in matches else 'unknown')
    require(len(lookups) <= 6, 'Exceeded document probe budget')
    chosen = [prior[1], prior[0], *prior[2:]] if verdicts == ['mismatch', 'pass'] else list(prior)
    return (chosen, lookups)

def commit(folder, result, expected):
    if result.status != 'accepted':
        return
    folder.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=folder.parent) as scratch:
        stage = Path(scratch, 'stage')
        publish(stage, result)
        require(archive_manifest(stage) == expected, 'Staged archive failed its path/content manifest')
        stage.rename(folder)
