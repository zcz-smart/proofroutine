"""Filesystem filing adapter. The independent approval manifest is the operational verifier."""

from hashlib import sha256

from efficiency_study import documents as filing
from filing_reuse.witness import check_proofs, verify_rival
from hybrid_study.documents import BASE
from online_study.run import packed


class FilingAdapter:
    name = "filing"

    def open(self, source):
        return FilingTask(source)


class FilingTask:
    fallback = (BASE,)

    def __init__(self, source):
        self.source = source
        self.paths, self.observation = filing.observation(source)
        try:
            self.manifest = filing.load(source / "manifest.json")
        except (OSError, ValueError):
            self.manifest = None
        if not (isinstance(self.manifest, dict) and self.manifest and
                all(isinstance(digest, str) and len(digest) == 64 and
                    all(ch in "0123456789abcdef" for ch in digest) for digest in self.manifest.values())):
            self.manifest = None
        self.ready = self.manifest is not None
        self.expected = tuple(sorted(self.manifest.items())) if self.ready else None

    def probe(self, prior):
        return filing.probe(self.source, self.paths, prior, self.manifest)

    def execute(self, plan):
        return filing.execute(self.source, self.paths, self.observation.scope, self.expected, plan)

    def publish(self, destination, result):
        filing.commit(destination, result, self.expected)

    def verify(self, plan):
        result, proof = verify_rival(self.source, self.paths, self.observation.scope, self.expected, plan)
        return result.status, proof

    def seal(self, proofs):
        tree = filing.archive_manifest(self.source)
        check_proofs(proofs, tree, self.expected)
        return sha256(packed(tree).encode()).hexdigest()
