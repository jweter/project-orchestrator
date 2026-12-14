"""Decision-only post-merge synchronization of the local publication queue.

The local accepted commit, GitHub merge commit, and current default branch
are distinct identities. The caller must establish these using authenticated
remote observations and the protected local accepted Git object. This module
does not fetch, push, merge or authorize any action.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import re

from .iron_god_publication_job import PublicationJob
from .iron_god_publication_observer import GitHubPublicationObserver
from .iron_god_portfolio_merger import PORTFOLIO_REPOS
from .iron_god_state_reconstruction import _git_read
from .local_first_state import LocalFirstState, LocalStateError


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

class ReleaseSyncObserver(GitHubPublicationObserver):
    """Read authenticated merge evidence and the protected local commit.

    This proposes synchronization only. It never fetches, writes refs,
    updates the queue or grants publication authority.
    """

    def observe(self, clone: Path, job: PublicationJob, pr_number: int,
                queued_jobs: tuple[PublicationJob, ...]) -> PostMergeSyncResult:
        try:
            if (job.repository not in PORTFOLIO_REPOS or job.current_state != "MERGED"
                    or type(pr_number) is not int or pr_number <= 0
                    or not all(_exact_sha(v) for v in (job.accepted_sha, job.github_base_sha))
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", job.publication_id)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", job.milestone_id)
                    or job.publication_branch != "iron-god/publication/" + job.publication_id):
                raise PostMergeSyncError("RELEASE_IDENTITY_UNVERIFIED")
            root = f"repos/{job.repository}"
            pin = "refs/iron-god/milestone/" + job.milestone_id

            def local_tree() -> str:
                if Path(_git_read(clone, "rev-parse", "--show-toplevel")).resolve() != clone.resolve():
                    raise PostMergeSyncError("LOCAL_REPOSITORY_UNVERIFIED")
                if _git_read(clone, "remote", "get-url", "--all", "origin") not in {
                    f"https://github.com/{job.repository}", f"https://github.com/{job.repository}.git"
                }:
                    raise PostMergeSyncError("LOCAL_REPOSITORY_UNVERIFIED")
                # A symbolic ref resolving to the expected SHA is not an
                # immutable milestone pin. Check the exact ref and its kind.
                pin_record = _git_read(
                    clone, "for-each-ref", "--format=%(refname)|%(objectname)|%(symref)", pin,
                )
                if pin_record != f"{pin}|{job.accepted_sha}|":
                    raise PostMergeSyncError("LOCAL_MILESTONE_UNVERIFIED")
                if (_git_read(clone, "rev-parse", "--verify", pin) != job.accepted_sha
                        or _git_read(clone, "cat-file", "-t", job.accepted_sha) != "commit"):
                    raise PostMergeSyncError("LOCAL_MILESTONE_UNVERIFIED")
                return _git_read(clone, "rev-parse", job.accepted_sha + "^{tree}")

            def remote_evidence() -> tuple:
                meta = self._get(root)
                if (meta["full_name"] != job.repository or type(meta["id"]) is not int
                        or meta["id"] <= 0 or meta["default_branch"] != "main"):
                    raise PostMergeSyncError("REMOTE_REPOSITORY_UNVERIFIED")
                row = self._get(f"{root}/pulls/{pr_number}")
                sha = row["merge_commit_sha"]
                if (row["number"] != pr_number or row["merged"] is not True
                        or row["state"] != "closed" or row["draft"] is not False
                        or row["head"]["repo"]["id"] != meta["id"]
                        or row["base"]["repo"]["id"] != meta["id"]
                        or row["head"]["ref"] != job.publication_branch
                        or row["head"]["sha"] != job.accepted_sha
                        or row["base"]["ref"] != "main" or not _exact_sha(sha)):
                    raise PostMergeSyncError("REMOTE_PULL_UNVERIFIED")
                commit = self._get(f"{root}/commits/{sha}")
                # The project uses squash merges. The actual single parent,
                # not the mutable PR base snapshot, proves the released base.
                if (commit["sha"] != sha or not isinstance(commit["parents"], list)
                        or len(commit["parents"]) != 1
                        or commit["parents"][0]["sha"] != job.github_base_sha):
                    raise PostMergeSyncError("REMOTE_MERGE_PARENT_UNVERIFIED")
                tree = commit["commit"]["tree"]["sha"]
                tip = self._get(f"{root}/git/ref/heads/main")
                if tip["ref"] != "refs/heads/main" or tip["object"]["type"] != "commit":
                    raise PostMergeSyncError("REMOTE_DEFAULT_UNVERIFIED")
                return meta["id"], sha, tree, tip["object"]["sha"]

            tree = local_tree()
            before = remote_evidence()
            if remote_evidence() != before or local_tree() != tree:
                raise PostMergeSyncError("RELEASE_EVIDENCE_CHANGED")
            result = synchronize_after_merge(
                job, queued_jobs, observed_remote_merged_sha=before[1],
                observed_remote_default_sha=before[3], verified_accepted_tree_sha=tree,
                observed_remote_merged_tree_sha=before[2],
            )
            # A squash usually breaks commit ancestry for subsequent local
            # candidates. Do not treat a rewritten queue base as publishable.
            # Retain all proposed successors for explicit reconciliation.
            return replace(result, rebased_queued_jobs=(),
                           reconciliation_required_ids=(
                               result.reconciliation_required_ids
                               + tuple(j.publication_id for j in result.rebased_queued_jobs)
                           ))
        except PostMergeSyncError:
            raise
        except Exception as exc:
            raise PostMergeSyncError("RELEASE_OBSERVATION_UNAVAILABLE") from exc

def observe_release_and_persist(
    store: LocalFirstState, clone: Path, job: PublicationJob, pr_number: int,
    observer: ReleaseSyncObserver,
) -> str:
    """Record an authenticated release observation using a repository revision fence.

    No remote write or accepted-ref mutation. Outstanding queue entries are
    preserved for explicit reconciliation, even if the release itself is proven.
    """
    snapshot = store.snapshot()
    if job.current_state != "MERGED" or store.publication_job(job.milestone_id) != job:
        raise LocalStateError("PUBLICATION_CONTRACT_IDENTITY_CHANGED")
    ids = {row["milestone_id"] for row in snapshot["milestones"]
           if row["repository"].casefold() == job.repository.casefold()}
    revisions = [event["event_id"] for event in snapshot["journal"] if event["milestone_id"] in ids]
    if not revisions or any(type(value) is not int or value <= 0 for value in revisions):
        raise LocalStateError("PUBLICATION_IDENTITY_UNAVAILABLE")
    result = observer.observe(clone, job, pr_number, ())
    if result.repository != job.repository or result.rebased_queued_jobs:
        raise PostMergeSyncError("RELEASE_IDENTITY_UNVERIFIED")
    return store.record_release_observation(
        job, result.new_released_sha, expected_repository_event_id=max(revisions),
    )
