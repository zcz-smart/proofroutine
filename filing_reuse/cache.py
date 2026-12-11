"""Reuse one practice delivery's checked source evidence until the receipt is sealed."""

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path

from hybrid_study.documents import FilingResult, SAFE, normalize
from online_study.run import packed


class SourceChanged(OSError):
    """The current delivery no longer matches the evidence used for its receipt."""


if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    import msvcrt

    _open_handle = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    _open_handle.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                             wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    _open_handle.restype = wintypes.HANDLE
    _invalid_handle = ctypes.c_void_p(-1).value
    _close_handle = ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle
    _close_handle.argtypes = (wintypes.HANDLE,)
    _close_handle.restype = wintypes.BOOL


def protected_reader(path):
    if os.name != "nt":
        return path.open("rb")
    # Other readers (including the live publish/copy operation) are allowed,
    # writers and delete/replace are excluded while this input handle is open.
    handle = _open_handle(str(path), 0x80000000, 1, None, 3, 0x80, None)
    if handle == _invalid_handle:
        error = ctypes.get_last_error()
        if error in (32, 33):
            raise SourceChanged(f"Inbox file is open for modification: {path.name}")
        raise ctypes.WinError(error)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        _close_handle(handle)
        raise
    return os.fdopen(fd, "rb")


def revision(stat):
    base = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    # Python 3.12 on Windows can report creation time for path.stat().st_ctime
    # and change time for fstat(). Mandatory share mode already excludes writes.
    return base if os.name == "nt" else (*base, stat.st_ctime_ns)


@dataclass
class CheckedSource:
    stream: object
    revision: tuple
    digest: str
    target: str | None
    issue: str | None
    json_bytes: bytes | None


def destination(raw):
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeError:
        return None, "unreadable_source"
    if len(lines) < 2 or not lines[0].startswith("Folder: ") or not lines[1].startswith("Document: "):
        return None, "bad_metadata"
    namespace, name = lines[0][8:], lines[1][10:]
    if not SAFE.fullmatch(namespace) or not name.endswith(".txt") or not SAFE.fullmatch(name[:-4]):
        return None, "bad_destination"
    return namespace + "/" + name, None


class TaskFiles:
    """One task only. Cache facts about files, never candidate verdicts."""

    def __init__(self, folder, paths, *, reuse, metered=True):
        self.folder = Path(folder)
        self.paths = tuple(paths)
        self.documents = set(self.paths)
        self.reuse = reuse
        self.metered = metered
        self.stage = "route"
        self.cache = {}
        self.closed = False
        self.counts = {f"{stage}_{metric}": 0 for stage in ("route","cross","provenance","guard","meta")
                       for metric in ("reads","bytes_read","hashes","bytes_hashed","hits")}
        self.counts["receipt_hashes"] = 0
        self.admitted = tuple(self._tree()) if reuse else ()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def close(self):
        for evidence in self.cache.values():
            evidence.stream.close()
        self.cache.clear()
        self.closed = True

    def _read(self, stream, stage):
        raw = stream.read()
        if self.metered:
            self.counts[f"{stage}_reads"] += 1
            self.counts[f"{stage}_bytes_read"] += len(raw)
        return raw

    def _hash(self, raw, stage):
        if self.metered:
            self.counts[f"{stage}_hashes"] += 1
            self.counts[f"{stage}_bytes_hashed"] += len(raw)
        return sha256(raw).hexdigest()

    def _entry(self, rel, stage):
        if self.closed:
            raise RuntimeError("Practice delivery is closed")
        path = self.folder / rel
        if rel in self.cache:
            item = self.cache[rel]
            if os.name != "nt" and revision(path.stat()) != item.revision:
                raise SourceChanged(f"Input changed during practice: {rel}")
            if self.metered:
                self.counts[f"{stage}_hits"] += 1
            return item
        stream = protected_reader(path) if self.reuse else path.open("rb")
        keep = False
        try:
            before = revision(os.fstat(stream.fileno())) if self.reuse else ()
            raw = self._read(stream, stage)
            target, issue = destination(raw) if rel in self.documents and (self.reuse or stage != "provenance") else (None,None)
            # An uncached full attempt rejects malformed metadata before hashing. A source
            # identity still hashes every byte, including malformed and unselected inputs.
            digest = self._hash(raw, stage) if self.reuse or stage == "provenance" or (not issue and stage != "meta") else ""
            evidence = CheckedSource(stream, before, digest, target, issue, raw if rel not in self.documents else None)
            if self.reuse:
                if os.name != "nt" and before != revision(os.fstat(stream.fileno())):
                    raise SourceChanged(f"Input changed while reading: {rel}")
                self.cache[rel] = evidence
                keep = True
            return evidence
        finally:
            if not keep:
                stream.close()

    def load_json(self, name):
        if name not in ("intake.json","manifest.json"):
            raise ValueError("Unknown intake metadata")
        return json.loads(self._entry(name, "meta").json_bytes.decode("utf-8"))

    def execute(self, scope, manifest, plan):
        try:
            ops = normalize(plan, scope).split("|")
        except ValueError as error:
            return FilingResult("rejected", (str(error),))
        if manifest is None:
            return FilingResult("held", ("manifest_unavailable",))
        group = next((op[7:] for op in ops if op.startswith("select:")), None)
        selected = {}
        for relative in self.paths:
            if group and relative.split("/")[0] != group:
                continue
            try:
                item = self._entry(relative, self.stage)
            except SourceChanged:
                raise
            except OSError:
                return FilingResult("rejected", ("unreadable_source",))
            if item.issue:
                return FilingResult("rejected", (item.issue,))
            if item.target in selected:
                if "dedupe" not in ops or selected[item.target][0] != item.digest:
                    return FilingResult("rejected", ("duplicate_destination",))
            else:
                selected[item.target] = (item.digest, self.folder / relative)
        rows = tuple(sorted((name, value[0]) for name, value in selected.items()))
        if rows != manifest:
            return FilingResult("rejected", ("manifest_mismatch",))
        sources = tuple((name, value[1]) for name,value in selected.items())
        return FilingResult("accepted", rows=rows, operations=tuple(ops), sources=sources)

    def _tree(self):
        return {p.relative_to(self.folder).as_posix(): p for p in self.folder.rglob("*") if p.is_file()}

    def _verify(self, tree):
        if len(tree) != len(self.admitted) or set(tree) != set(self.cache):
            raise SourceChanged("Files appeared or disappeared while learning")
        for relative,path in tree.items():
            item = self.cache[relative]
            if revision(path.stat()) != item.revision:
                raise SourceChanged(f"Input changed before receipt: {relative}")
            if os.name != "nt":
                # An ordinary reader on POSIX cannot exclude uncooperative writers.
                # Check the live bytes even when a writer preserved size and timestamps.
                with path.open("rb") as reader:
                    if self._hash(self._read(reader, "guard"), "guard") != item.digest:
                        raise SourceChanged(f"Input changed before receipt: {relative}")

    def assert_current(self):
        if self.closed:
            raise RuntimeError("Practice delivery is closed")
        if self.reuse:
            self._verify(self._tree())

    def receipt_digest(self):
        """Seal stable source identity. Raises SourceChanged before a learner can record."""
        if self.closed:
            raise RuntimeError("Practice delivery is closed")
        try:
            return self._digest_tree()
        except SourceChanged:
            raise
        except OSError as error:
            raise SourceChanged("Delivery could not be verified when sealing its receipt") from error

    def _digest_tree(self):
        names = self.admitted if self.reuse else self._tree()
        if self.reuse and {p for p in names if len(Path(p).parts)==2 and Path(p).match("*.txt")} != self.documents:
            raise SourceChanged("Input documents differ from the admitted menu")
        pairs = sorted((rel,self._entry(rel, "provenance").digest) for rel in names)
        result = sha256(packed(pairs).encode()).hexdigest()
        if self.reuse:
            self.assert_current()
        if self.metered:
            self.counts["receipt_hashes"] += 1
        return result
