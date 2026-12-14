"""Decision-only post-merge synchronization of the local publication queue.

The local accepted commit, GitHub merge commit, and current default branch
are distinct identities. The caller must establish these using authenticated
remote observations and the protected local accepted Git object. This module
does not fetch, push, merge or authorize any action.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .iron_god_publication_job import PublicationJob


class PostMergeSyncError(RuntimeError):
    """The remote merge or its exact observed identity is not established."""


@dataclass(frozen=True)
class PostMergeSyncResult:
    repository: str
    new_released_sha: str
    rebased_queued_jobs: tuple[PublicationJob, ...]
    reconciliation_required_ids: tuple[str, ...] = ()


def _exact_sha(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 40
        and value != "0" * 40
        and all(ch in "0123456789abcdef" for ch in value)
    )


def synchronize_after_merge(
    merged_job: PublicationJob,
    queued_jobs: tuple[PublicationJob, ...],
    *,
    observed_remote_merged_sha: str,
    observed_remote_default_sha: str,
    verified_accepted_tree_sha: str,
    observed_remote_merged_tree_sha: str,
) -> PostMergeSyncResult:
    """Propose the next queue base only when merge and lineage agree.

    A squash can have a different commit identity but must have the same
    complete tree as the verified accepted commit. A changed remote default
    branch, unrelated queued parent or conflicting base requires separate
    reconciliation and verification, never a blind base rewrite.
    """
    if merged_job.current_state != "MERGED":
        raise PostMergeSyncError(
            "synchronize_after_merge requires a MERGED job, got "
            f"{merged_job.current_state!r}"
        )
    if not all(_exact_sha(value) for value in (
        merged_job.accepted_sha, merged_job.github_base_sha,
        observed_remote_merged_sha, observed_remote_default_sha,
        verified_accepted_tree_sha, observed_remote_merged_tree_sha,
    )):
        raise PostMergeSyncError("REMOTE_MERGED_SHA_UNVERIFIED")
    if observed_remote_merged_sha != observed_remote_default_sha:
        raise PostMergeSyncError("REMOTE_DEFAULT_BRANCH_MOVED")
    if observed_remote_merged_sha == merged_job.github_base_sha:
        raise PostMergeSyncError("REMOTE_RELEASE_NOT_ADVANCED")
    if verified_accepted_tree_sha != observed_remote_merged_tree_sha:
        raise PostMergeSyncError("REMOTE_MERGE_TREE_MISMATCH")
    if not isinstance(merged_job.repository, str) or not merged_job.repository.strip():
        raise PostMergeSyncError("INVALID_REPOSITORY_IDENTITY")

    seen: set[str] = set()
    candidates: list[PublicationJob] = []
    for job in queued_jobs:
        if not isinstance(job.repository, str) or not job.repository.strip():
            raise PostMergeSyncError("INVALID_REPOSITORY_IDENTITY")
        if job.repository.casefold() != merged_job.repository.casefold():
            continue
        if not isinstance(job.publication_id, str) or not job.publication_id.strip():
            raise PostMergeSyncError("INVALID_PUBLICATION_IDENTITY")
        if job.publication_id in seen:
            raise PostMergeSyncError("DUPLICATE_PUBLICATION_IDENTITY")
        seen.add(job.publication_id)
        if job.publication_id == merged_job.publication_id:
            if job != merged_job:
                raise PostMergeSyncError("CONFLICTING_MERGED_JOB_IDENTITY")
            continue
        if job.current_state in {
            "READY_TO_PUBLISH", "PUBLICATION_DEFERRED", "MANUAL_POLICY_GATE",
        }:
            candidates.append(job)

    successors = [
        job for job in candidates
        if job.parent_accepted_sha == merged_job.accepted_sha
    ]
    rebased: tuple[PublicationJob, ...] = ()
    if len(successors) == 1:
        successor = successors[0]
        if (_exact_sha(successor.accepted_sha)
                and successor.accepted_sha != merged_job.accepted_sha
                and successor.github_base_sha in (
                    None, merged_job.github_base_sha, observed_remote_merged_sha,
                )):
            rebased = (replace(successor, github_base_sha=observed_remote_merged_sha),)
    updated_ids = {job.publication_id for job in rebased}
    return PostMergeSyncResult(
        repository=merged_job.repository,
        new_released_sha=observed_remote_merged_sha,
        rebased_queued_jobs=rebased,
        reconciliation_required_ids=tuple(
            job.publication_id for job in candidates
            if job.publication_id not in updated_ids
        ),
    )
