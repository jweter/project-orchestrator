"""Read-only Q1.1 evidence boundary for legacy roadmap continuation.

The caller supplies its existing durable store, admitted roadmap identities,
known PR numbers and exact released head. Neither a MERGED database row nor
an accepted local commit alone establishes legacy completion. No state is
discovered, created, mutated, or treated as execution authority here.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Mapping

from .iron_god_post_merge_sync import PostMergeSyncError, ReleaseSyncObserver
from .local_first_state import LocalFirstState, LocalStateError

_SHA = re.compile(r"[0-9a-f]{40}")


def confirmed_roadmap_publications(
    *,
    state: LocalFirstState,
    observer: ReleaseSyncObserver,
    repository: str,
    clone: Path,
    released_head: str,
    roadmap_ids: frozenset[str],
    pr_numbers: Mapping[str, int],
) -> frozenset[str]:
    """Return exact admitted IDs independently observed at the released tip.

    Deliberately narrow: historical releases and RELEASE_SYNCED jobs require
    their own reconciliation proof. The caller must not use this result to
    authorize a worker or block independent local-first acceptance.
    """
    if (not isinstance(released_head, str) or not _SHA.fullmatch(released_head)
            or released_head == "0" * 40):
        return frozenset()
    confirmed: set[str] = set()
    for ident in sorted(roadmap_ids):
        number = pr_numbers.get(ident)
        if type(number) is not int or number <= 0:
            continue
        try:
            job = state.publication_job(ident)
            if (job.repository != repository or job.milestone_id != ident
                    or job.current_state != "MERGED"):
                continue
            intent = state.acceptance_intent(ident)
            if (intent is None or intent["state"] != "COMMITTED"
                    or intent["repository"] != repository
                    or intent["accepted_sha"] != job.accepted_sha
                    or intent["verification_sha256"] != job.verification_receipt_ref):
                continue
            # The existing observer verifies the protected Git milestone,
            # same-repository PR/head, actual squash parent/tree and stable
            # remote default branch. A PR number is merely a lookup hint.
            evidence = observer.observe(clone, job, number, ())
            if (evidence.repository != repository
                    or evidence.new_released_sha != released_head):
                continue
            # Avoid promoting stale or changed durable evidence after I/O.
            if (state.publication_job(ident) == job
                    and state.acceptance_intent(ident) == intent):
                confirmed.add(ident)
        except (LocalStateError, PostMergeSyncError, sqlite3.Error, OSError):
            # Evidence unavailable is not evidence of completion.
            continue
    return frozenset(confirmed)
