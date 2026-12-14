from __future__ import annotations

from dataclasses import replace

import pytest

from project_orchestrator.iron_god_ci_watcher import (
    UnknownCIStatusError,
    interpret_ci_status,
    observe_ci_and_persist,
)
from project_orchestrator.iron_god_publication_state_machine import (
    IllegalTransitionError,
)
from project_orchestrator.iron_god_publication_job import validate_publication_job
from project_orchestrator.local_first_state import LocalFirstState, LocalStateError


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
    job = _job("CI_PENDING")
    result = interpret_ci_status(job, "pending")
    assert result.current_state == "CI_PENDING"


def test_success_transitions_to_review_pending():
    job = _job("CI_PENDING")
    result = interpret_ci_status(job, "success")
    assert result.current_state == "REVIEW_PENDING"


@pytest.mark.parametrize("status", ["failure", "error", "cancelled"])
def test_failure_like_statuses_transition_to_ci_failed(status):
    job = _job("CI_PENDING")
    result = interpret_ci_status(job, status)
    assert result.current_state == "CI_FAILED"


def test_unknown_status_raises():
    job = _job("CI_PENDING")
    with pytest.raises(UnknownCIStatusError):
        interpret_ci_status(job, "weird_status")


def test_calling_when_not_in_ci_pending_propagates_illegal_transition():
    job = _job("READY_TO_PUBLISH")
    with pytest.raises(IllegalTransitionError):
        interpret_ci_status(job, "success")

def _durable_job(tmp_path, state="CI_PENDING"):
    store = LocalFirstState(tmp_path / "queue.sqlite")
    job = replace(_job("READY_TO_PUBLISH"), repository="jweter/VoiceStudio",
                  github_base_sha="b"*40, verification_receipt_ref="f"*64)
    store.record_accepted_milestone(repository=job.repository, milestone_id=job.milestone_id,
        accepted_sha=job.accepted_sha, verification_sha256="f"*64, product_reality="NOT_REQUIRED")
    store.bind_publication_contract(job)
    for current, target in zip(("READY","PUSHING","PR_OPEN","CI_PENDING","REVIEW_PENDING"),
                               ("PUSHING","PR_OPEN","CI_PENDING","REVIEW_PENDING","MERGE_READY")):
        store.transition_publication(milestone_id=job.milestone_id, expected_state=current,next_state=target)
        if target == state:
            break
    return store, store.publication_job(job.milestone_id)


class Observer:
    def __init__(self, status):
        self.status = status
    def get_ci_status(self, job):
        return self.status


@pytest.mark.parametrize("start,status,target", [
    ("CI_PENDING","success","REVIEW_PENDING"),
    ("CI_PENDING","failure","CI_FAILED"),
    ("CI_PENDING","error","CI_PENDING"),
    ("MERGE_READY","pending","CI_PENDING"),
    ("MERGE_READY","error","CI_PENDING"),
    ("MERGE_READY","cancelled","CI_FAILED"),
    ("MERGE_READY","success","MERGE_READY"),
    ("REVIEW_PENDING","failure","CI_FAILED"),
])
def test_observer_persists_state_without_changing_acceptance(tmp_path,start,status,target):
    store,job = _durable_job(tmp_path,start)
    before = store.snapshot()["milestones"]
    assert observe_ci_and_persist(store,job,Observer(status)) == status
    reopened = LocalFirstState(store.path).snapshot()
    assert reopened["publications"][0]["state"] == target
    assert reopened["milestones"] == before


def test_stale_candidate_does_not_query_transport(tmp_path):
    store,job = _durable_job(tmp_path)
    class NoRead:
        def get_ci_status(self, job):
            pytest.fail("wrong candidate must not query transport")
    with pytest.raises(LocalStateError,match="IDENTITY_CHANGED"):
        observe_ci_and_persist(store,replace(job,accepted_sha="b"*40),NoRead())


def test_concurrent_state_aba_rejects_stale_success(tmp_path):
    store,job = _durable_job(tmp_path)
    class Racing:
        def get_ci_status(self, job):
            store.transition_publication(milestone_id=job.milestone_id,
                expected_state="CI_PENDING",next_state="REVIEW_PENDING")
            store.transition_publication(milestone_id=job.milestone_id,
                expected_state="REVIEW_PENDING",next_state="CI_PENDING")
            return "success"
    with pytest.raises(LocalStateError,match="STATE_CHANGED"):
        observe_ci_and_persist(store,job,Racing())
    assert store.snapshot()["publications"][0]["state"] == "CI_PENDING"


def test_transport_error_revokes_readiness_without_inventing_ci_failure(tmp_path):
    store,job = _durable_job(tmp_path,"MERGE_READY")
    class Unavailable:
        def get_ci_status(self, job):
            raise OSError("fixture transport unavailable")
    assert observe_ci_and_persist(store,job,Unavailable()) == "error"
    assert store.snapshot()["publications"][0]["state"] == "CI_PENDING"

@pytest.mark.parametrize("newer", ["pending", "error"])
def test_newer_unchanged_observation_fences_older_success_even_at_same_time(tmp_path, monkeypatch, newer):
    from project_orchestrator import local_first_state as local

    monkeypatch.setattr(local, "_utc", lambda: "2026-01-01T00:00:00+00:00")
    store, job = _durable_job(tmp_path)
    before = store.snapshot()

    class Older:
        def get_ci_status(self, job):
            assert observe_ci_and_persist(LocalFirstState(store.path), job, Observer(newer)) == newer
            return "success"

    with pytest.raises(LocalStateError, match="STATE_CHANGED"):
        observe_ci_and_persist(store, job, Older())
    after = store.snapshot()
    assert after["publications"][0]["state"] == "CI_PENDING"
    assert after["publications"][0]["changed_at"] == before["publications"][0]["changed_at"]
    assert after["journal"][-1]["event_type"] == "PUBLICATION_CI_OBSERVED"
    assert after["journal"][-1]["detail"] == f"CI_OBSERVATION:{newer}"
    assert after["milestones"] == before["milestones"]
    assert observe_ci_and_persist(store, store.publication_job(job.milestone_id), Observer("success")) == "success"


def test_ordinary_same_state_transition_still_rejected(tmp_path):
    store, job = _durable_job(tmp_path)
    with pytest.raises(LocalStateError, match="INVALID_PUBLICATION_TRANSITION"):
        store.transition_publication(milestone_id=job.milestone_id,
                                     expected_state="CI_PENDING", next_state="CI_PENDING")
