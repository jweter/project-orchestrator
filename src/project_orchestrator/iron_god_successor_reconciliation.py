"""Read-only Q8 successor tree/ancestry evidence after an observed squash.

A matching candidate is not a new accepted milestone, publication contract,
verification receipt, or execution grant. The caller must reverify and
durably reconcile identities before publication. This module writes nothing.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from .iron_god_post_merge_sync import PostMergeSyncError, ReleaseSyncObserver
from .iron_god_publication_job import PublicationJob
from .iron_god_state_reconstruction import _git_read, _observe_refs
from .local_verification import VerificationError, VerificationPolicy, VerifiedPreflight, verify_preflight


@dataclass(frozen=True)
class SuccessorTreeEvidence:
    repository: str
    predecessor_milestone: str
    successor_milestone: str
    original_accepted_sha: str
    released_sha: str
    candidate_sha: str
    candidate_tree_sha: str
    requires_fresh_verification: bool = True
    can_publish: bool = False


def _sha(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{40}", value)) and value != "0" * 40


def observe_successor_tree(
    clone: Path,
    merged: PublicationJob,
    pr_number: int,
    successor: PublicationJob,
    candidate_sha: str,
    *,
    observer: ReleaseSyncObserver,
) -> SuccessorTreeEvidence:
    """Compare a proposed new commit to the protected original, without adopting it."""
    if (
        merged.repository != successor.repository
        or merged.publication_id == successor.publication_id
        or merged.milestone_id == successor.milestone_id
        or successor.current_state != "READY_TO_PUBLISH"
        or successor.parent_accepted_sha != merged.accepted_sha
        or successor.github_base_sha != merged.github_base_sha
        or not all(_sha(v) for v in (merged.accepted_sha, successor.accepted_sha,
                                     merged.github_base_sha, candidate_sha))
        or not isinstance(successor.milestone_id, str)
        or not isinstance(successor.publication_id, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", successor.milestone_id)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", successor.publication_id)
        or successor.publication_branch != "iron-god/publication/" + successor.publication_id
    ):
        raise PostMergeSyncError("SUCCESSOR_IDENTITY_UNVERIFIED")
    names = tuple("refs/iron-god/milestone/" + j.milestone_id for j in (merged, successor))

    def inspect():
        result = observer.observe(clone, merged, pr_number, (successor,))
        release = result.new_released_sha
        if (
            result.repository != merged.repository
            or result.rebased_queued_jobs
            or result.reconciliation_required_ids != (successor.publication_id,)
            or not _sha(release)
            or len({merged.accepted_sha, successor.accepted_sha, release, candidate_sha}) != 4
        ):
            raise PostMergeSyncError("SUCCESSOR_RELEASE_UNVERIFIED")
        if _observe_refs(clone, names) != (merged.accepted_sha, successor.accepted_sha):
            raise PostMergeSyncError("SUCCESSOR_PROTECTED_REFS_CHANGED")
        for sha in (release, candidate_sha):
            if _git_read(clone, "cat-file", "-t", sha) != "commit":
                raise PostMergeSyncError("SUCCESSOR_OBJECT_UNVERIFIED")
        for sha, parent in ((release, merged.github_base_sha),
                            (successor.accepted_sha, merged.accepted_sha),
                            (candidate_sha, release)):
            if _git_read(clone, "rev-list", "--parents", "-n", "1", sha).split() != [sha, parent]:
                raise PostMergeSyncError("SUCCESSOR_PARENT_MISMATCH")
        def tree(sha):
            return _git_read(clone, "rev-parse", sha + "^{tree}")

        if tree(release) != tree(merged.accepted_sha):
            raise PostMergeSyncError("SUCCESSOR_RELEASE_TREE_MISMATCH")
        candidate_tree = tree(candidate_sha)
        if not _sha(candidate_tree) or candidate_tree != tree(successor.accepted_sha):
            raise PostMergeSyncError("SUCCESSOR_TREE_MISMATCH")
        return release, candidate_tree

    try:
        evidence = inspect()
        if inspect() != evidence:
            raise PostMergeSyncError("SUCCESSOR_EVIDENCE_CHANGED")
    except PostMergeSyncError:
        raise
    except Exception as exc:
        raise PostMergeSyncError("SUCCESSOR_OBSERVATION_UNAVAILABLE") from exc
    return SuccessorTreeEvidence(
        merged.repository, merged.milestone_id, successor.milestone_id,
        successor.accepted_sha, evidence[0], candidate_sha, evidence[1],
    )


@dataclass(frozen=True)
class VerifiedSuccessorCandidate:
    """Reconciliation evidence only; never an adopted or publishable identity."""

    tree: SuccessorTreeEvidence
    preflight: VerifiedPreflight
    can_publish: bool = False


def verify_successor_candidate(
    clone: Path,
    merged: PublicationJob,
    pr_number: int,
    successor: PublicationJob,
    candidate_sha: str,
    *,
    observer: ReleaseSyncObserver,
    evidence_path: Path,
    policy: VerificationPolicy,
    owner_state_root: Path,
) -> VerifiedSuccessorCandidate:
    """Bind a fresh native receipt to a stable, observed successor candidate.

    The clone must be clean and checked out at the proposed commit. Neither
    the old receipt nor tree equality is evidence of an exact-head preflight.
    This function does not adopt a new identity, write refs or mutate SQLite.
    """
    if policy.repository != successor.repository:
        raise PostMergeSyncError("SUCCESSOR_POLICY_REPOSITORY_MISMATCH")

    before = observe_successor_tree(clone, merged, pr_number, successor,
                                    candidate_sha, observer=observer)

    def verify() -> VerifiedPreflight:
        try:
            return verify_preflight(repo=clone, expected_sha=candidate_sha,
                                    evidence_path=evidence_path, policy=policy,
                                    owner_state_root=owner_state_root)
        except VerificationError as exc:
            raise PostMergeSyncError(f"SUCCESSOR_PREFLIGHT_FAILED:{exc}") from exc

    receipt = verify()
    after = observe_successor_tree(clone, merged, pr_number, successor,
                                   candidate_sha, observer=observer)
    if before != after or verify() != receipt:
        raise PostMergeSyncError("SUCCESSOR_VERIFICATION_CHANGED")
    return VerifiedSuccessorCandidate(before, receipt)
