from __future__ import annotations

from dataclasses import replace

import pytest

from project_orchestrator.local_first_state import LocalFirstState, LocalStateError

from project_orchestrator.iron_god_publication_job import validate_publication_job
from project_orchestrator.iron_god_publication_state_machine import (
    IllegalTransitionError,
)
from project_orchestrator.iron_god_review_watcher import (
    UnknownReviewStatusError,
    interpret_review_status,
    observe_review_and_persist,
)


def _job(current_state: str):
    return validate_publication_job(
        dict(
            publication_id="PUB-001",
            repository="demo-repo",
            milestone_id="M-001",
            accepted_sha="a" * 40,
            parent_accepted_sha=None,
            github_base_sha=None,
            verification_receipt_ref="receipt-001",
            product_reality_receipt_ref=None,
            required_ci=("build",),
            required_review_policy="one-approval",
            publication_branch="iron-god/publication/PUB-001",
            current_state=current_state,
        )
    )


def test_pending_leaves_job_unchanged():
    job = _job("REVIEW_PENDING")
    result = interpret_review_status(job, "pending")
    assert result.current_state == "REVIEW_PENDING"


def test_approved_transitions_to_merge_ready():
    job = _job("REVIEW_PENDING")
    result = interpret_review_status(job, "approved")
    assert result.current_state == "MERGE_READY"


@pytest.mark.parametrize("status", ["changes_requested", "dismissed"])
def test_changes_needed_statuses_transition_to_review_changes_requested(status):
    job = _job("REVIEW_PENDING")
    result = interpret_review_status(job, status)
    assert result.current_state == "REVIEW_CHANGES_REQUIRED"


def test_unknown_status_raises():
    job = _job("REVIEW_PENDING")
    with pytest.raises(UnknownReviewStatusError):
        interpret_review_status(job, "weird_status")


def test_calling_when_not_in_review_pending_propagates_illegal_transition():
    job = _job("READY_TO_PUBLISH")
    with pytest.raises(IllegalTransitionError):
        interpret_review_status(job, "approved")



def _durable(tmp_path, state):
    store = LocalFirstState(tmp_path / "review.sqlite")
    job = replace(_job("READY_TO_PUBLISH"), repository="jweter/VoiceStudio",
                  github_base_sha="b"*40, verification_receipt_ref="f"*64)
    store.record_accepted_milestone(repository=job.repository, milestone_id=job.milestone_id,
        accepted_sha=job.accepted_sha, verification_sha256="f"*64, product_reality="NOT_REQUIRED")
    store.bind_publication_contract(job)
    states = ("READY", "PUSHING", "PR_OPEN", "CI_PENDING", "REVIEW_PENDING", "MERGE_READY")
    for previous, target in zip(states, states[1:]):
        store.transition_publication(milestone_id=job.milestone_id,
                                     expected_state=previous, next_state=target)
        if target == state:
            break
    return store, store.publication_job(job.milestone_id)


class Observer:
    def __init__(self, review, ci="success"):
        self.review, self.ci = review, ci

    def get_review_status(self, job):
        return self.review

    def get_ci_status(self, job):
        return self.ci


@pytest.mark.parametrize("start,review,ci,target,result", [
    ("REVIEW_PENDING","approved","success","MERGE_READY","approved"),
    ("MERGE_READY","pending","success","REVIEW_PENDING","pending"),
    ("MERGE_READY","dismissed","success","REVIEW_PENDING","dismissed"),
    ("MERGE_READY","changes_requested","success","REVIEW_PENDING","changes_requested"),
    ("MERGE_READY","unexpected","success","REVIEW_PENDING","error"),
    ("REVIEW_PENDING","approved","pending","CI_PENDING","ci_pending"),
    ("REVIEW_PENDING","approved","failure","CI_FAILED","ci_failure"),
    ("MERGE_READY","approved","error","CI_PENDING","ci_error"),
    ("MERGE_READY","approved","cancelled","CI_FAILED","ci_cancelled"),
])
def test_durable_review_state(tmp_path, start, review, ci, target, result):
    store, job = _durable(tmp_path, start)
    before = store.snapshot()["milestones"]
    assert observe_review_and_persist(store, job, Observer(review, ci)) == result
    after = LocalFirstState(store.path).snapshot()
    assert after["milestones"] == before
    assert after["publications"][0]["state"] == target


def test_concurrent_pending_observation_fences_stale_approval(tmp_path, monkeypatch):
    from project_orchestrator import local_first_state as local
    monkeypatch.setattr(local, "_utc", lambda: "2026-01-01T00:00:00+00:00")
    store, job = _durable(tmp_path, "REVIEW_PENDING")

    class Older(Observer):
        def get_review_status(self, job):
            assert observe_review_and_persist(LocalFirstState(store.path), job, Observer("pending")) == "pending"
            return "approved"

    with pytest.raises(LocalStateError, match="STATE_CHANGED"):
        observe_review_and_persist(store, job, Older("approved"))
    assert store.snapshot()["publications"][0]["state"] == "REVIEW_PENDING"
    assert store.snapshot()["journal"][-1]["event_type"] == "PUBLICATION_REVIEW_OBSERVED"


def test_wrong_identity_never_reads_remote(tmp_path):
    store, job = _durable(tmp_path, "REVIEW_PENDING")

    class NoRead:
        def get_review_status(self, job):
            pytest.fail("wrong identity must not query remote")

    with pytest.raises(LocalStateError, match="IDENTITY_CHANGED"):
        observe_review_and_persist(store, replace(job, accepted_sha="b"*40), NoRead())


def test_cannot_use_review_flag_to_bypass_ci_pending(tmp_path):
    store, job = _durable(tmp_path, "CI_PENDING")
    with pytest.raises(LocalStateError, match="INVALID_REVIEW_OBSERVATION"):
        store.transition_publication(milestone_id=job.milestone_id, expected_state="CI_PENDING",
            next_state="MERGE_READY", detail="REVIEW_OBSERVATION:approved", review_observation=True)
