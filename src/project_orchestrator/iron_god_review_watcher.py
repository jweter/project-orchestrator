"""Review watcher.

Given an already-observed review status string, decides the
publication state transition it implies, composing the publication
state machine (iron_god_publication_state_machine.py). Performs no
network call or GitHub API query itself -- obtaining the actual
review status is the GitHub adapter's job (iron_god_github_adapter.py,
not yet implemented).
"""

from __future__ import annotations

from .iron_god_publication_job import PublicationJob
from .iron_god_github_adapter import GitHubPublicationAdapter
from .local_first_state import LocalFirstState, LocalStateError
from .iron_god_publication_state_machine import transition

KNOWN_REVIEW_STATUSES = frozenset(
    {"pending", "approved", "changes_requested", "dismissed"}
)


class UnknownReviewStatusError(RuntimeError):
    """Raised when an unrecognized review status string is observed."""


def interpret_review_status(job: PublicationJob, review_status: str) -> PublicationJob:
    """Return a new PublicationJob reflecting what `review_status` implies.

    "pending" leaves the job unchanged. "approved" transitions to
    MERGE_READY. "changes_requested"/"dismissed" both transition to
    REVIEW_CHANGES_REQUIRED. An unrecognized status raises rather than
    guessing. Any transition still goes through the state machine, so
    calling this when the job is not actually in REVIEW_PENDING raises
    IllegalTransitionError rather than silently succeeding.
    """
    if review_status not in KNOWN_REVIEW_STATUSES:
        raise UnknownReviewStatusError(f"unrecognized review status: {review_status!r}")

    if review_status == "pending":
        return job
    if review_status == "approved":
        return transition(job, "MERGE_READY")
    return transition(job, "REVIEW_CHANGES_REQUIRED")

def observe_review_and_persist(
    store: LocalFirstState, job: PublicationJob, adapter: GitHubPublicationAdapter,
) -> str:
    """Persist advisory readiness, never merge authority.

    Use the same durable journal revision fence as the CI watcher. The
    caller supplies the verified publication contract; final merge must
    independently re-observe all evidence. Uncertain review is a hold.
    """
    snapshot = store.snapshot()
    rows = [row for row in snapshot["publications"] if row["milestone_id"] == job.milestone_id]
    milestones = [row for row in snapshot["milestones"] if row["milestone_id"] == job.milestone_id]
    if len(rows) != 1 or len(milestones) != 1:
        raise LocalStateError("PUBLICATION_IDENTITY_UNAVAILABLE")
    row, milestone = rows[0], milestones[0]
    if (row["repository"] != job.repository or milestone["repository"] != job.repository
            or milestone["accepted_sha"] != job.accepted_sha
            or row["state"] != job.current_state
            or job.current_state not in {"REVIEW_PENDING", "MERGE_READY"}):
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
    fence = dict(milestone_id=job.milestone_id, expected_state=job.current_state,
                 expected_changed_at=row["changed_at"], expected_repository=job.repository,
                 expected_accepted_sha=job.accepted_sha, expected_event_id=max(revisions))
    try:
        observed = adapter.get_review_status(job)
    except Exception:
        observed = "error"
    if not isinstance(observed, str) or observed not in KNOWN_REVIEW_STATUSES:
        observed = "error"
    if observed == "approved":
        try:
            ci = adapter.get_ci_status(job)
        except Exception:
            ci = "error"
        if not isinstance(ci, str) or ci not in {"success", "failure", "cancelled", "pending", "error"}:
            ci = "error"
        if ci != "success":
            store.transition_publication(
                **fence, next_state="CI_FAILED" if ci in {"failure", "cancelled"} else "CI_PENDING",
                detail=f"CI_OBSERVATION:{ci}", ci_observation=True,
            )
            return "ci_" + ci
    store.transition_publication(
        **fence, next_state="MERGE_READY" if observed == "approved" else "REVIEW_PENDING",
        detail=f"REVIEW_OBSERVATION:{observed}", review_observation=True,
    )
    return observed
