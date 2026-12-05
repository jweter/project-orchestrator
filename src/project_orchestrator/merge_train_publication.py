"""One-step, recoverable stack publication transaction for the existing controller.

This is an adapter contract, not a new publication queue or a live GitHub
transport. An adapter must implement expected-identity writes or refuse.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from .iron_god_portfolio_merger import PORTFOLIO_REPOS
from .merge_train_executor import StagedCandidate
from .merge_train_reconciliation import _git, _raw, prove

_SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class Target:
    repository: str
    default_branch: str
    parent_branch: str
    child_branch: str
    staged: StagedCandidate


@dataclass(frozen=True)
class RemoteState:
    repository: str
    parent: int
    child: int
    default_branch: str
    parent_branch: str
    child_branch: str
    parent_head: str
    parent_merge: str
    main_head: str
    branch_head: str
    pr_head: str
    pr_base: str
    parent_merged_to_default: bool
    child_open_draft: bool
    same_repository: bool


class PublicationPort(Protocol):
    """Use the existing authorized controller, its lease and exact-head guards.

    Both write methods must refuse unless their expected snapshot is still
    current under the existing publication authority. A normal fast-forward
    is the only branch update allowed. No force, delete, promotion, merge,
    auto-merge or protection change. If expected-identity retargeting cannot
    be guaranteed by the transport, it must refuse rather than approximate.
    """

    def observe(self, target: Target) -> RemoteState: ...

    def fast_forward(self, target: Target, expected: RemoteState) -> None: ...

    def retarget(self, target: Target, expected: RemoteState) -> None: ...


@dataclass(frozen=True)
class PublicationResult:
    state: str
    attempted: str | None = None
    observed: RemoteState | None = None
    error_class: str | None = None


def classify(target: Target, state: RemoteState) -> str:
    """Classify live observations; never use a saved phase as remote truth."""
    proof = target.staged.proof
    if (
        target.repository not in PORTFOLIO_REPOS
        or len({target.default_branch, target.parent_branch, target.child_branch}) != 3
        or not all((target.default_branch, target.parent_branch, target.child_branch))
        or proof.parent <= 0 or proof.child <= 0 or proof.parent == proof.child
        or not all(_SHA.fullmatch(sha) for sha in (
            proof.parent_head, proof.parent_merge, proof.main_head, proof.child_head,
            target.staged.commit, state.branch_head, state.pr_head,
        ))
        or target.staged.commit == proof.child_head
        or not (
            state.same_repository is True
            and state.parent_merged_to_default is True
            and state.child_open_draft is True
        )
        or (
            state.repository, state.parent, state.child, state.default_branch,
            state.parent_branch, state.child_branch, state.parent_head,
            state.parent_merge, state.main_head,
        ) != (
            target.repository, proof.parent, proof.child, target.default_branch,
            target.parent_branch, target.child_branch, proof.parent_head,
            proof.parent_merge, proof.main_head,
        )
    ):
        return "BLOCK_IDENTITY_OR_SCOPE_DRIFT"

    if state.branch_head == proof.child_head and state.pr_head == proof.child_head:
        if state.pr_base == target.parent_branch:
            return "FAST_FORWARD_REQUIRED"
        return "BLOCK_UNEXPECTED_BASE"
    if state.branch_head == target.staged.commit:
        if state.pr_head == proof.child_head and state.pr_base == target.parent_branch:
            return "WAIT_PR_METADATA"
        if state.pr_head == target.staged.commit:
            if state.pr_base == target.parent_branch:
                return "RETARGET_REQUIRED"
            if state.pr_base == target.default_branch:
                return "PUBLISHED_REQUIRES_FRESH_GATES"
            return "BLOCK_UNEXPECTED_BASE"
    return "BLOCK_UNEXPECTED_HEAD"


def verify_staging(repo: Path, target: Target) -> None:
    """Recompute the exact proof; reject a forged staged ref or tree."""
    staged = target.staged
    p = staged.proof
    if _git(repo, "rev-parse", "--is-bare-repository").strip() != b"true":
        raise ValueError("publication requires dedicated bare clone")
    remote = _git(repo, "remote", "get-url", "origin").decode().strip()
    if remote.removesuffix(".git").lower() != f"https://github.com/{target.repository}".lower():
        raise ValueError("staging origin differs from publication repository")
    for branch in (target.default_branch, target.parent_branch, target.child_branch):
        _git(repo, "check-ref-format", "refs/heads/" + branch)
    if not _SHA.fullmatch(staged.commit):
        raise ValueError("invalid candidate commit")
    expected_ref = f"refs/merge-train/candidates/{p.child}/{p.child_head}/{p.main_head}"
    if staged.staging_ref != expected_ref:
        raise ValueError("unexpected staging ref")
    if _git(repo, "rev-parse", "--verify", expected_ref).decode().strip() != staged.commit:
        raise ValueError("staged candidate changed")
    if prove(repo, parent=p.parent, child=p.child, parent_head=p.parent_head,
             parent_merge=p.parent_merge, child_head=p.child_head, main_head=p.main_head) != p:
        raise ValueError("reconciliation proof changed")
    if _git(repo, "rev-list", "--parents", "-n", "1", staged.commit).decode().split() != [
        staged.commit, p.child_head, p.main_head,
    ]:
        raise ValueError("candidate ancestry changed")
    if _git(repo, "rev-parse", staged.commit + "^{tree}").decode().strip() != p.candidate_tree:
        raise ValueError("candidate tree changed")
    if hashlib.sha256(_raw(repo, p.main_head, staged.commit)).hexdigest() != p.delta_sha256:
        raise ValueError("candidate delta changed")


def advance(repo: Path, target: Target, port: PublicationPort, *,
            authority: Callable[[Target, str], bool]) -> PublicationResult:
    """At most one guarded write; recover interrupted transport by observing again.

    Authority is supplied by the existing controller and must verify owner
    control, execution grant, active lane/lease, repository scope and action.
    An accepted candidate is not a preflight or review receipt.
    """
    try:
        observed = port.observe(target)
        action = classify(target, observed)
        if action not in {"FAST_FORWARD_REQUIRED", "RETARGET_REQUIRED"}:
            return PublicationResult(action, observed=observed)
        if authority(target, action) is not True:
            return PublicationResult("BLOCK_AUTHORITY", observed=observed)
        verify_staging(repo, target)
        if port.observe(target) != observed:
            return PublicationResult("REOBSERVE_REQUIRED", observed=observed)
        if authority(target, action) is not True:
            return PublicationResult("BLOCK_AUTHORITY", observed=observed)
    except Exception as exc:
        return PublicationResult("BLOCK_OBSERVATION_OR_PROOF", error_class=type(exc).__name__)
    try:
        if action == "FAST_FORWARD_REQUIRED":
            port.fast_forward(target, observed)
        else:
            port.retarget(target, observed)
        after = port.observe(target)
        state = classify(target, after)
        # A write response alone is never completion evidence. If the same
        # phase is still visible, stop rather than blindly repeating writes.
        if state == action:
            state = "REOBSERVE_REQUIRED"
        return PublicationResult(state, attempted=action, observed=after)
    except Exception as exc:
        return PublicationResult("REOBSERVE_REQUIRED", attempted=action,
                                 error_class=type(exc).__name__)
