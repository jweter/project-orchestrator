"""CI watcher.

Given an already-observed CI status string, decides the publication
state transition it implies, composing the publication state machine
(iron_god_publication_state_machine.py). Performs no network call or
GitHub API query itself -- obtaining the actual CI status is the
GitHub adapter's job (iron_god_github_adapter.py, not yet
implemented); this module only interprets an already-known status.
"""

from __future__ import annotations

from .iron_god_github_adapter import GitHubPublicationAdapter
from .local_first_state import LocalFirstState, LocalStateError
from .iron_god_publication_job import PublicationJob
from .iron_god_publication_state_machine import transition

KNOWN_CI_STATUSES = frozenset({"pending", "success", "failure", "error", "cancelled"})

_FAILURE_STATUSES = frozenset({"failure", "error", "cancelled"})


class UnknownCIStatusError(RuntimeError):
    """Raised when an unrecognized CI status string is observed."""


def interpret_ci_status(job: PublicationJob, ci_status: str) -> PublicationJob:
    """Return a new PublicationJob reflecting what `ci_status` implies.

    "pending" leaves the job unchanged. "success" transitions to
    REVIEW_PENDING. "failure"/"error"/"cancelled" all transition to
    CI_FAILED. An unrecognized status raises rather than guessing. Any
    transition still goes through the state machine, so calling this
    when the job is not actually in CI_PENDING raises
    IllegalTransitionError rather than silently succeeding.
    """
    if not isinstance(ci_status, str) or ci_status not in KNOWN_CI_STATUSES:
        raise UnknownCIStatusError(f"unrecognized CI status: {ci_status!r}")

    if ci_status == "pending":
        return job
    if ci_status == "success":
        return transition(job, "REVIEW_PENDING")
    return transition(job, "CI_FAILED")

_WATCH_STATES = frozenset({"CI_PENDING", "REVIEW_PENDING", "MERGE_READY"})


def observe_ci_and_persist(
    store: LocalFirstState, job: PublicationJob, adapter: GitHubPublicationAdapter,
) -> str:
    """Observe exact-head CI through the existing adapter and persist its result.

    This is a candidate-mode controller, not a publication executor. It does
    not push, merge or advance local acceptance. A transport or evidence
    error is uncertainty, not a confirmed failing test. Such uncertainty
    revokes previously observed readiness without fabricating a CI failure.
    """
    snapshot = store.snapshot()
    rows = [row for row in snapshot["publications"] if row["milestone_id"] == job.milestone_id]
    milestones = [row for row in snapshot["milestones"] if row["milestone_id"] == job.milestone_id]
    if len(rows) != 1 or len(milestones) != 1:
        raise LocalStateError("PUBLICATION_IDENTITY_UNAVAILABLE")
    row, milestone = rows[0], milestones[0]
    if (row["repository"] != job.repository or milestone["repository"] != job.repository
            or milestone["accepted_sha"] != job.accepted_sha
            or row["state"] != job.current_state or job.current_state not in _WATCH_STATES):
        raise LocalStateError("PUBLICATION_IDENTITY_CHANGED")
    # A caller cannot replace required CI, review policy or branch metadata
    # while preserving the same accepted SHA. Unbound legacy jobs must be
    # reconciled before remote observation. The journal fence below still
    # rejects a state change during either of these reads or remote I/O.
    if store.publication_job(job.milestone_id) != job:
        raise LocalStateError("PUBLICATION_CONTRACT_IDENTITY_CHANGED")
    revisions = [event["event_id"] for event in snapshot["journal"]
                 if event["milestone_id"] == job.milestone_id]
    if not revisions or any(type(value) is not int or value <= 0 for value in revisions):
        raise LocalStateError("PUBLICATION_IDENTITY_UNAVAILABLE")
    revision = max(revisions)
    try:
        observed = adapter.get_ci_status(job)
    except Exception:
        observed = "error"
    if not isinstance(observed, str) or observed not in KNOWN_CI_STATUSES:
        observed = "error"
    current = job.current_state
    if observed == "success":
        target = "REVIEW_PENDING" if current == "CI_PENDING" else current
    elif observed in ("failure", "cancelled"):
        target = "CI_FAILED"
    else:
        target = "CI_PENDING"
    # Journal identity is monotonic even when the clock repeats or rolls back.
    # Every observation (including a no-op) must atomically consume its revision.
    store.transition_publication(
        milestone_id=job.milestone_id, expected_state=current, next_state=target,
        detail=f"CI_OBSERVATION:{observed}", expected_changed_at=row["changed_at"],
        expected_repository=job.repository, expected_accepted_sha=job.accepted_sha,
        expected_event_id=revision, ci_observation=True,
    )
    return observed
