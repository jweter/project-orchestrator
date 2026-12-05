"""Stage verified merge-train candidates locally; never push or retarget PRs."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .merge_train_reconciliation import Reconciliation, _git, _raw, observe_and_prove, prove


@dataclass(frozen=True)
class StagedCandidate:
    proof: Reconciliation
    commit: str
    staging_ref: str
    status: str = "LOCAL_CANDIDATE_REQUIRES_FRESH_GATES"


def _require_guard(guard: Callable[[], bool]) -> None:
    if guard() is not True:
        raise PermissionError("existing controller authority not verified")


def stage(repo: Path, evidence: Reconciliation, *, guard: Callable[[], bool],
          refresh: Callable[[], Reconciliation]) -> StagedCandidate:
    """Create a two-parent commit and atomically stage a private ref in a bare clone."""
    _require_guard(guard)
    if _git(repo, "rev-parse", "--is-bare-repository").strip() != b"true":
        raise ValueError("staging requires an isolated bare checkout")
    if refresh() != evidence:
        raise ValueError("live evidence changed before candidate construction")
    verified = prove(repo, parent=evidence.parent, child=evidence.child,
                     parent_head=evidence.parent_head, parent_merge=evidence.parent_merge,
                     child_head=evidence.child_head, main_head=evidence.main_head)
    if verified != evidence:
        raise ValueError("candidate proof mismatch")
    timestamp = max(int(_git(repo, "show", "-s", "--format=%ct", sha).strip())
                    for sha in (evidence.child_head, evidence.main_head))
    identity = {
        "GIT_AUTHOR_NAME": "Iron God Merge Train",
        "GIT_AUTHOR_EMAIL": "merge-train@example.invalid",
        "GIT_COMMITTER_NAME": "Iron God Merge Train",
        "GIT_COMMITTER_EMAIL": "merge-train@example.invalid",
        "GIT_AUTHOR_DATE": f"@{timestamp} +0000",
        "GIT_COMMITTER_DATE": f"@{timestamp} +0000",
    }
    message = (
        f"Reconcile stack child #{evidence.child} after parent #{evidence.parent}\n\n"
        f"Child head: {evidence.child_head}\n"
        f"Historical base: {evidence.historical_base}\n"
        f"Main head: {evidence.main_head}\n"
        f"Child delta SHA256: {evidence.delta_sha256}\n"
    ).encode()
    _require_guard(guard)
    commit = _git(repo, "commit-tree",
                  evidence.candidate_tree, "-p", evidence.child_head,
                  "-p", evidence.main_head, data=message, identity=identity).decode().strip()
    parents = _git(repo, "rev-list", "--parents", "-n", "1", commit).decode().split()
    if parents != [commit, evidence.child_head, evidence.main_head]:
        raise ValueError("candidate parent identity mismatch")
    if _git(repo, "rev-parse", commit + "^{tree}").decode().strip() != evidence.candidate_tree:
        raise ValueError("candidate tree mismatch")
    delta = _raw(repo, evidence.main_head, commit)
    if hashlib.sha256(delta).hexdigest() != evidence.delta_sha256:
        raise ValueError("candidate delta mismatch")
    _git(repo, "merge-base", "--is-ancestor", evidence.child_head, commit)
    _git(repo, "merge-base", "--is-ancestor", evidence.main_head, commit)
    if refresh() != evidence:
        raise ValueError("live evidence changed before local staging")
    ref = f"refs/merge-train/candidates/{evidence.child}/{evidence.child_head}/{evidence.main_head}"
    _require_guard(guard)
    # Git's create transaction is atomic: an existing ref cannot be replaced.
    # A repeat may reuse an already-staged identical candidate.
    from subprocess import CalledProcessError
    try:
        _git(repo, "update-ref", ref, commit, "0" * 40)
    except CalledProcessError:
        existing = _git(repo, "rev-parse", "--verify", ref).decode().strip()
        if existing != commit:
            raise ValueError("staging ref collision; existing work preserved") from None
    if _git(repo, "rev-parse", "--verify", ref).decode().strip() != commit:
        raise ValueError("staging ref changed")
    return StagedCandidate(evidence, commit, ref)


def stage_observed(repository: str, repo: Path, parent: int, child: int, *,
                   guard: Callable[[], bool]) -> StagedCandidate:
    """Use current GitHub evidence, not a user-supplied proof or cached head."""
    _require_guard(guard)
    if _git(repo, "rev-parse", "--is-bare-repository").strip() != b"true":
        raise ValueError("staging requires an isolated bare checkout")

    def refresh() -> Reconciliation:
        return observe_and_prove(repository, repo, parent, child)

    return stage(repo, refresh(), guard=guard, refresh=refresh)
