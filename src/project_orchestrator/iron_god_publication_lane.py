"""One-active-PR-per-repo controller (roadmap section 11).

By default only one publication per repository may be actively
publishing at a time. Given a repository's known PublicationJobs,
decides which single job (if any) is allowed to proceed, and which
must remain queued. Pure decision logic over already-known job
records -- no GitHub or network operation is performed.
"""

from __future__ import annotations

from dataclasses import dataclass

from .iron_god_publication_job import PUBLICATION_STATES, TERMINAL_STATES, PublicationJob

IN_FLIGHT_STATES = frozenset(
    {
        "PUSHING",
        "BRANCH_PUBLISHED",
        "PR_OPEN",
        "CI_PENDING",
        "REVIEW_PENDING",
        "MERGE_READY",
    }
)


class MultipleActivePublicationsError(RuntimeError):
    """Raised when more than one job for the same repository is already
    in-flight -- this must never happen and signals a bug elsewhere,
    not something this function silently resolves."""


class PublicationLaneIdentityError(MultipleActivePublicationsError):
    """Ambiguous durable job identity; no publication may be selected."""


@dataclass(frozen=True)
class PublicationLaneDecision:
    repository: str
    active_publication_id: str | None
    queued_publication_ids: tuple[str, ...]


def decide_active_publication(
    repository: str,
    jobs: tuple[PublicationJob, ...],
) -> PublicationLaneDecision:
    """Decide which job (if any) may actively publish for `repository`.

    If a job for `repository` is already in-flight, it remains active
    and every other non-terminal job for that repository is queued. If
    none is in-flight, the earliest-listed READY_TO_PUBLISH job (by
    input order) becomes active and the rest stay queued. Jobs for
    other repositories are ignored; terminal jobs are excluded
    entirely from both results.
    """
    if not isinstance(repository, str) or not repository.strip() or repository != repository.strip():
        raise PublicationLaneIdentityError("invalid repository identity")
    # GitHub repository names are case-insensitive. Do not allow aliases
    # to create an independent publication lane for the same repository.
    matching = []
    ids: set[str] = set()
    branches: set[str] = set()
    for job in jobs:
        if not isinstance(job.repository, str) or not job.repository.strip() or job.repository != job.repository.strip():
            raise PublicationLaneIdentityError("invalid job repository identity")
        if job.repository.casefold() != repository.casefold():
            continue
        if (not isinstance(job.current_state, str) or job.current_state not in PUBLICATION_STATES
                or not isinstance(job.publication_id, str) or not job.publication_id.strip()
                or not isinstance(job.publication_branch, str) or not job.publication_branch.strip()):
            raise PublicationLaneIdentityError("invalid publication record identity")
        if job.publication_id in ids:
            raise PublicationLaneIdentityError("duplicate publication ID")
        ids.add(job.publication_id)
        if job.current_state in TERMINAL_STATES:
            continue
        # Branches differing only by case may alias on Windows.
        branch = job.publication_branch.casefold()
        if branch in branches:
            raise PublicationLaneIdentityError("duplicate active or queued publication branch")
        branches.add(branch)
        matching.append(job)
    repo_jobs = matching

    in_flight = [job for job in repo_jobs if job.current_state in IN_FLIGHT_STATES]
    if len(in_flight) > 1:
        raise MultipleActivePublicationsError(
            f"{len(in_flight)} jobs are simultaneously in-flight for "
            f"{repository!r}: {[job.publication_id for job in in_flight]}"
        )

    if in_flight:
        active = in_flight[0]
    else:
        ready = [job for job in repo_jobs if job.current_state == "READY_TO_PUBLISH"]
        active = ready[0] if ready else None

    if active is None:
        queued = tuple(job.publication_id for job in repo_jobs)
        return PublicationLaneDecision(
            repository=repository,
            active_publication_id=None,
            queued_publication_ids=queued,
        )

    queued = tuple(
        job.publication_id
        for job in repo_jobs
        if job.publication_id != active.publication_id
    )
    return PublicationLaneDecision(
        repository=repository,
        active_publication_id=active.publication_id,
        queued_publication_ids=queued,
    )
