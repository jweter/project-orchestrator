"""Combined candidate proof; no network or production authority."""
from dataclasses import replace

from project_orchestrator.iron_god_ci_watcher import observe_ci_and_persist
from project_orchestrator.iron_god_review_watcher import observe_review_and_persist
from project_orchestrator.iron_god_publication_job import PublicationJob
from project_orchestrator.local_first_state import LocalFirstState, LocalStateError

import pytest


def _prepare(tmp_path):
    store = LocalFirstState(tmp_path / "queue.sqlite")
    job = PublicationJob(
        publication_id="PUB-1", repository="jweter/VoiceStudio", milestone_id="M1",
        accepted_sha="a"*40, parent_accepted_sha=None, github_base_sha="b"*40,
        verification_receipt_ref="c"*64, product_reality_receipt_ref=None,
        required_ci=("test",), required_review_policy="one-approval",
        publication_branch="iron-god/publication/PUB-1", current_state="READY_TO_PUBLISH",
    )
    store.record_accepted_milestone(repository=job.repository, milestone_id=job.milestone_id,
        accepted_sha=job.accepted_sha, verification_sha256=job.verification_receipt_ref,
        product_reality="NOT_REQUIRED")
    store.bind_publication_contract(job)
    for start, end in (("READY","PUSHING"),("PUSHING","PR_OPEN"),("PR_OPEN","CI_PENDING")):
        store.transition_publication(milestone_id=job.milestone_id,
                                     expected_state=start, next_state=end)
    return store, job


class Observer:
    def __init__(self, ci="success", review="approved"):
        self.ci, self.review = ci, review

    def get_ci_status(self, job):
        return self.ci

    def get_review_status(self, job):
        return self.review


def test_bound_job_reopens_across_ci_and_review(tmp_path):
    store, initial = _prepare(tmp_path)
    accepted = store.snapshot()["milestones"]
    for operation, adapter, state in (
        (observe_ci_and_persist, Observer(), "REVIEW_PENDING"),
        (observe_review_and_persist, Observer(), "MERGE_READY"),
        (observe_review_and_persist, Observer(review="dismissed"), "REVIEW_PENDING"),
        (observe_review_and_persist, Observer(ci="pending"), "CI_PENDING"),
        (observe_ci_and_persist, Observer(), "REVIEW_PENDING"),
        (observe_review_and_persist, Observer(), "MERGE_READY"),
    ):
        store = LocalFirstState(store.path)
        job = store.publication_job(initial.milestone_id)
        operation(store, job, adapter)
        job = LocalFirstState(store.path).publication_job(initial.milestone_id)
        assert job.current_state == state
        assert job.accepted_sha == initial.accepted_sha
        assert job.required_ci == initial.required_ci
        assert store.snapshot()["milestones"] == accepted


def test_ci_revision_fences_overlapping_review_approval(tmp_path):
    store, initial = _prepare(tmp_path)
    observe_ci_and_persist(store, store.publication_job(initial.milestone_id), Observer())
    job = store.publication_job(initial.milestone_id)

    class Racing(Observer):
        def get_ci_status(self, observed):
            observe_ci_and_persist(LocalFirstState(store.path), observed, Observer(ci="pending"))
            return "success"

    with pytest.raises(LocalStateError, match="STATE_CHANGED"):
        observe_review_and_persist(store, job, Racing())
    assert LocalFirstState(store.path).publication_job(initial.milestone_id).current_state == "CI_PENDING"


def test_stale_projected_identity_rejected_before_transport(tmp_path):
    store, initial = _prepare(tmp_path)
    job = store.publication_job(initial.milestone_id)

    class NoRead:
        def get_ci_status(self, job):
            pytest.fail("stale identity must not contact transport")

    with pytest.raises(LocalStateError, match="IDENTITY_CHANGED"):
        observe_ci_and_persist(store, replace(job, accepted_sha="f"*40), NoRead())

@pytest.mark.parametrize("change", [
    {"required_ci": ("lookalike",)}, {"required_review_policy": "none"},
    {"publication_branch": "iron-god/publication/other"}, {"github_base_sha": "d"*40},
    {"verification_receipt_ref": "d"*64},
])
@pytest.mark.parametrize("watch", ["ci", "review"])
def test_same_sha_cannot_substitute_durable_policy(tmp_path, change, watch):
    store, initial = _prepare(tmp_path)
    if watch == "review":
        observe_ci_and_persist(store, store.publication_job(initial.milestone_id), Observer())
    job = store.publication_job(initial.milestone_id)

    class NoRead:
        def get_ci_status(self, job):
            pytest.fail("forged policy must not query CI")

        def get_review_status(self, job):
            pytest.fail("forged policy must not query review")

    operation = observe_ci_and_persist if watch == "ci" else observe_review_and_persist
    with pytest.raises(LocalStateError, match="CONTRACT_IDENTITY_CHANGED"):
        operation(store, replace(job, **change), NoRead())


def test_unbound_job_cannot_query_remote(tmp_path):
    store, initial = _prepare(tmp_path)
    job = store.publication_job(initial.milestone_id)
    import sqlite3
    with sqlite3.connect(store.path) as db:
        db.execute("DELETE FROM publication_contracts")

    class NoRead:
        def get_ci_status(self, job):
            pytest.fail("unbound job must not query remote")

    with pytest.raises(LocalStateError, match="UNBOUND"):
        observe_ci_and_persist(store, job, NoRead())

def _merged(tmp_path):
    store, initial = _prepare(tmp_path)
    observe_ci_and_persist(store, store.publication_job(initial.milestone_id), Observer())
    observe_review_and_persist(store, store.publication_job(initial.milestone_id), Observer())
    store.transition_publication(milestone_id=initial.milestone_id,
                                 expected_state="MERGE_READY", next_state="MERGED")
    return store, store.publication_job(initial.milestone_id)


class ReleaseObservation:
    def observe(self, clone, job, pr_number, queued):
        from project_orchestrator.iron_god_post_merge_sync import PostMergeSyncResult
        assert pr_number == 42 and not queued
        return PostMergeSyncResult(job.repository, "e"*40, ())


def test_release_observation_survives_reopen(tmp_path):
    import json
    from project_orchestrator.iron_god_post_merge_sync import observe_release_and_persist
    store, job = _merged(tmp_path)
    accepted = store.snapshot()["milestones"]
    assert observe_release_and_persist(store, tmp_path, job, 42, ReleaseObservation()) == "RELEASE_SYNCED"
    reopened = LocalFirstState(store.path)
    assert reopened.publication_job(job.milestone_id).current_state == "RELEASE_SYNCED"
    receipt = reopened.snapshot()["journal"][-1]
    assert receipt["event_type"] == "PUBLICATION_RELEASE_SYNCED"
    assert json.loads(receipt["detail"])["released_sha"] == "e"*40
    assert reopened.snapshot()["milestones"] == accepted


def _successor(store, job):
    store.record_accepted_milestone(repository=job.repository, milestone_id="M2",
        accepted_sha="d"*40, verification_sha256="f"*64, product_reality="NOT_REQUIRED")


def test_release_observation_preserves_queued_successor(tmp_path):
    import json
    from project_orchestrator.iron_god_post_merge_sync import observe_release_and_persist
    store, job = _merged(tmp_path)
    _successor(store, job)
    before = store.snapshot()
    assert observe_release_and_persist(store, tmp_path, job, 42, ReleaseObservation()) == "RECONCILIATION_REQUIRED"
    after = store.snapshot()
    assert before["milestones"] == after["milestones"]
    assert before["publications"] == after["publications"]
    assert json.loads(after["journal"][-1]["detail"])["reconciliation_required_milestones"] == ["M2"]
    assert observe_release_and_persist(store, tmp_path, job, 42, ReleaseObservation()) == "RECONCILIATION_REQUIRED"
    assert store.snapshot() == after


def test_concurrent_successor_fences_release_observation(tmp_path):
    from project_orchestrator.iron_god_post_merge_sync import observe_release_and_persist
    store, job = _merged(tmp_path)

    class Racing(ReleaseObservation):
        def observe(self, clone, job, pr_number, queued):
            _successor(LocalFirstState(store.path), job)
            return super().observe(clone, job, pr_number, queued)

    with pytest.raises(LocalStateError, match="PUBLICATION_STATE_CHANGED"):
        observe_release_and_persist(store, tmp_path, job, 42, Racing())
    assert store.publication_job(job.milestone_id).current_state == "MERGED"
    assert not any(row["event_type"] == "PUBLICATION_RELEASE_SYNCED" for row in store.snapshot()["journal"])


def test_unverified_release_does_not_mutate_state(tmp_path):
    from project_orchestrator.iron_god_post_merge_sync import observe_release_and_persist, PostMergeSyncError
    store, job = _merged(tmp_path)
    before = store.snapshot()

    class Failing(ReleaseObservation):
        def observe(self, *args):
            raise PostMergeSyncError("REMOTE_MERGE_TREE_MISMATCH")

    with pytest.raises(PostMergeSyncError):
        observe_release_and_persist(store, tmp_path, job, 42, Failing())
    assert store.snapshot() == before
