"""Prove that a candidate cannot match an independent path-and-hash manifest."""

from hashlib import sha256

from filing_reuse.cache import destination, SourceChanged
from hybrid_study.documents import FilingResult, execute, normalize


def verify_rival(folder, paths, scope, manifest, plan):
    """Check a practice rival, returning its verifier result and an optional negative proof.

    Only pure, single-group filing actions enter the short path. Every selected
    input must be present at its declared destination with its exact hash. A
    contradiction on the very first document suffices to disprove this action.
    When the witness matches, the ordinary full verifier runs to completion in
    this same traversal. Accepted outputs still contain every checked source.
    """
    def legacy():
        return execute(folder, paths, scope, manifest, plan), None

    try:
        ops = normalize(plan, scope).split("|")
    except ValueError:
        return legacy()
    if manifest is None or len(ops) != 3 or not ops[1].startswith("select:"):
        return legacy()
    group = ops[1][7:]
    expected = dict(manifest)
    if len(expected) != len(manifest):
        return legacy()
    selected = {}
    for relative in paths:
        if relative.partition("/")[0] != group:
            continue
        path = folder / relative
        try:
            raw = path.read_bytes()
        except OSError:
            return legacy()
        target, issue = destination(raw)
        if issue:
            return legacy()
        actual_hash = sha256(raw).hexdigest()
        if not selected and expected.get(target) != actual_hash:
            proof = {"plan":plan, "source":relative, "target":target, "observed_sha256":actual_hash,
                     "expected_sha256":expected.get(target),
                     "reason":"hash_mismatch" if target in expected else "unexpected_destination"}
            return FilingResult("rejected", ("manifest_mismatch",)), proof
        if target in selected:
            return FilingResult("rejected", ("duplicate_destination",)), None
        selected[target] = (actual_hash, path)
    rows = tuple(sorted((name, checked[0]) for name, checked in selected.items()))
    if rows != manifest:
        return FilingResult("rejected", ("manifest_mismatch",)), None
    sources = tuple((name, checked[1]) for name, checked in selected.items())
    return FilingResult("accepted", rows=rows, operations=tuple(ops), sources=sources), None


def check_proofs(proofs, source_manifest, target_manifest):
    """Bind logged counterexamples to the inputs hashed by the ordinary receipt pass.

    The source hash binds the exact bytes from which verify_rival parsed the
    target. An independent replayer can also re-read and parse those bytes.
    """
    physical = dict(source_manifest)
    expected = dict(target_manifest)
    for proof in proofs:
        observed = proof["observed_sha256"]
        target = proof["target"]
        desired = expected.get(target)
        group = proof["source"].partition("/")[0]
        if (proof["plan"] != f"scan|select:{group}|file"
                or physical.get(proof["source"]) != observed or desired != proof["expected_sha256"]
                or desired == observed
                or proof["reason"] != ("hash_mismatch" if target in expected else "unexpected_destination")):
            raise SourceChanged("The receipt no longer supports the observed counterexample")
