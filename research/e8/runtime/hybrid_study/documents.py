from dataclasses import dataclass
from hashlib import sha256
import re
from shutil import copyfile
from workflow_study.engine import Result
BASE = 'scan|file'
SAFE = re.compile('[a-z][a-z0-9_-]{0,40}', re.ASCII)

def catalog_source(folder):
    return tuple(sorted((path.relative_to(folder).as_posix() for path in folder.glob('*/*.txt'))))

def scope_key(paths):
    return ','.join(sorted({path.split('/')[0] for path in paths}))

def normalize(plan, scope):
    words = tuple(plan.split('|'))
    if not 2 <= len(words) <= 4 or words[0] != 'scan' or words[-1] != 'file':
        raise ValueError('invalid_filing_plan')
    middle = list(words[1:-1])
    if middle and middle[0].startswith('select:'):
        if middle.pop(0)[7:] not in scope.split(','):
            raise ValueError('invalid_source_group')
    if middle not in ([], ['dedupe']):
        raise ValueError('invalid_filing_steps')
    return plan

@dataclass(frozen=True)
class FilingResult(Result):
    sources: tuple = ()

def execute(folder, paths, scope, manifest, plan):
    try:
        words = normalize(plan, scope).split('|')
    except ValueError as error:
        return FilingResult('rejected', (str(error),))
    if manifest is None:
        return FilingResult('held', ('manifest_unavailable',))
    source_group = next((word[7:] for word in words if word.startswith('select:')), None)
    copied = {}
    for relative in paths:
        if source_group and relative.split('/')[0] != source_group:
            continue
        source = folder / relative
        try:
            raw = source.read_bytes()
            parts = raw.decode('utf-8').splitlines()
        except (OSError, UnicodeError):
            return FilingResult('rejected', ('unreadable_source',))
        if len(parts) < 2 or not parts[0].startswith('Folder: ') or (not parts[1].startswith('Document: ')):
            return FilingResult('rejected', ('bad_metadata',))
        namespace, filename = (parts[0][8:], parts[1][10:])
        if not SAFE.fullmatch(namespace) or not filename.endswith('.txt') or (not SAFE.fullmatch(filename[:-4])):
            return FilingResult('rejected', ('bad_destination',))
        digest, target = (sha256(raw).hexdigest(), f'{namespace}/{filename}')
        if target in copied:
            if 'dedupe' not in words or copied[target][0] != digest:
                return FilingResult('rejected', ('duplicate_destination',))
        else:
            copied[target] = (digest, source)
    output = tuple(sorted(((key, value[0]) for key, value in copied.items())))
    if output != manifest:
        return FilingResult('rejected', ('manifest_mismatch',))
    chosen_sources = tuple(((key, value[1]) for key, value in copied.items()))
    return FilingResult('accepted', rows=output, operations=tuple(words), sources=chosen_sources)

def publish(output, result):
    if result.status != 'accepted':
        return
    output.mkdir(parents=True, exist_ok=False)
    for relative, source in result.sources:
        target = output / relative
        target.parent.mkdir(exist_ok=True)
        copyfile(source, target)
