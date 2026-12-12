"""Publish only a committed, still-authorized intent on a single local filesystem."""

import csv
import json
import os
import sys

from .domains import terminal
from .legacy import v1, v11
from .ledger import event


def switch(source, target):
    if os.name == "nt":
        source.rename(target)  # Windows refuses existing destinations.
    elif sys.platform.startswith("linux"):
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        if not hasattr(libc, "renameat2") or libc.renameat2(
            -100, os.fsencode(source), -100, os.fsencode(target), 1
        ):
            raise OSError("no-replace rename unavailable or refused")
    else:
        raise OSError("atomic no-replace operation unavailable")


def identity(path):
    stat = path.stat()
    return str(stat.st_dev), str(stat.st_ino)


def intact(target, digest):
    try:
        v1._safe_node(target.parent)
        return target.exists() and v1._fingerprint(target) == digest
    except (ValueError, OSError):
        return False


def finish(host, log, report):
    store = log.store
    d, b, name, task = (report[k] for k in ("domain", "business", "delivery", "task_id"))
    row = store.db.execute("SELECT temp,device,inode FROM b_intents WHERE delivery=?", (name,)).fetchone()
    entry = store.db.execute(
        "SELECT body FROM events WHERE business=? AND kind='intent' AND identity=?",
        (b, report["effect_id"]),
    ).fetchone()
    if (
        not row
        or not entry
        or json.loads(entry[0])["data"] != dict(report=report, temp=row[0], file=list(row[1:]))
    ):
        return "publication_recovery_needed"
    source = host._source(d, name)
    target = host._outputs(d, name)[1]
    temp = host.stage / d / row[0]
    digest = report["output_sha256"]
    try:
        for parent in (
            host.stage,
            temp.parent,
            host.outbox,
            target.parent,
            host.inbox,
            source.parent,
            temp,
            target,
        ):
            v1._safe_node(parent)
        if target.exists():
            if temp.exists() or identity(target) != row[1:] or not intact(target, digest):
                return "publication_recovery_needed"
        else:
            if not intact(temp, digest) or identity(temp) != row[1:]:
                return "publication_recovery_needed"
            log.authorize(b, "verify")
            if not terminal(d, source, temp) or v1._fingerprint(source) != report["input_sha256"]:
                return "independent_proof_invalidated"
            scope = report["decision"].get("scope_selection")
            if (
                scope
                and scope["evidence"]
                != v11.context(host.root, b, name, report["input_sha256"])["evidence"]
            ):
                return "scope_evidence_changed"
            used = report["decision"].get("used_card")
            if (
                used
                and store.db.execute(
                    "SELECT 1 FROM b_holds WHERE business=? AND card_id=?", (b, used)
                ).fetchone()
            ):
                return "card_suspended_before_publication"
            if (
                host.proof_current is not None
                and host.proof_current(
                    task, report["input_sha256"], report["independent_evidence"]["sha256"], digest
                )
                is not True
            ):
                return "independent_proof_invalidated"
            log.authorize(b, "publish")
            switch(temp, target)
            host.hook("switched")
        if not intact(target, digest) or identity(target) != row[1:]:
            return "publication_recovery_needed"
    except PermissionError:
        return "not_authorized"
    except (OSError, ValueError, csv.Error):
        return "publication_recovery_needed"
    with store.write(store.revision):
        event(store, b, "confirmed", task, {"effect": report["effect_id"], "sha256": digest})
        store.db.execute("UPDATE v1_deliveries SET phase='finished' WHERE delivery=?", (name,))
    host.hook("confirmed")
    return None
