"""IG-040: durable publication metadata, separate from acceptance authority."""
from dataclasses import replace
import sqlite3

import pytest

from project_orchestrator.iron_god_publication_job import PublicationJob
from project_orchestrator.local_first_state import LocalFirstState, LocalStateError


def job(ident="one"):
    return PublicationJob(
        publication_id="PUB-" + ident, repository="jweter/VoiceStudio",
        milestone_id=ident, accepted_sha="a" * 40, parent_accepted_sha=None,
        github_base_sha="b" * 40, verification_receipt_ref="c" * 64,
        product_reality_receipt_ref=None, required_ci=("test",),
        required_review_policy="one-approval",
        publication_branch="iron-god/publication/PUB-" + ident,
        current_state="READY_TO_PUBLISH",
    )


def accept(store, item):
    store.record_accepted_milestone(repository=item.repository,
        milestone_id=item.milestone_id, accepted_sha=item.accepted_sha,
        verification_sha256=item.verification_receipt_ref, product_reality="NOT_REQUIRED")


@pytest.fixture
def store(tmp_path):
    return LocalFirstState(tmp_path / "db.sqlite")


def test_v2_upgrade_preserves_unbound_queue(store):
    accept(store, job())
    before = store.snapshot()
    with sqlite3.connect(store.path) as db:
        db.execute("DROP TABLE publication_contracts")
        db.execute("PRAGMA user_version=2")
    reopened = LocalFirstState(store.path)
    assert reopened.snapshot() == before
    with pytest.raises(LocalStateError, match="UNBOUND"):
        reopened.publication_job("one")
    assert reopened.bind_publication_contract(job())
    assert LocalFirstState(store.path).publication_job("one") == job()


def test_binding_is_idempotent_and_preserves_acceptance(store):
    accept(store, job())
    before = store.snapshot()
    assert store.bind_publication_contract(job())
    after = store.snapshot()
    assert not store.bind_publication_contract(job())
    assert store.snapshot() == after
    assert before["milestones"] == after["milestones"]
    assert before["publications"] == after["publications"]
    with pytest.raises(LocalStateError, match="IDENTITY_CONFLICT"):
        store.bind_publication_contract(replace(job(), required_ci=("other",)))


@pytest.mark.parametrize("changes", [
    {"repository": "jweter/Other"}, {"accepted_sha": "e" * 40},
    {"verification_receipt_ref": "e" * 64}, {"product_reality_receipt_ref": "receipt"},
    {"parent_accepted_sha": "e" * 40}, {"current_state": "MERGED"},
    {"github_base_sha": "0" * 40}, {"publication_branch": "main"},
])
def test_inconsistent_contract_cannot_be_bound(store, changes):
    accept(store, job())
    before = store.snapshot()
    with pytest.raises(LocalStateError):
        store.bind_publication_contract(replace(job(), **changes))
    assert store.snapshot() == before


def test_projection_uses_durable_state_and_retry_history(store):
    accept(store, job())
    store.bind_publication_contract(job())
    store.transition_publication(milestone_id="one", expected_state="READY", next_state="PUSHING")
    store.defer_transport_failure(milestone_id="one", detail="offline")
    observed = LocalFirstState(store.path).publication_job("one")
    assert observed.current_state == "PUBLICATION_DEFERRED"
    assert observed.last_error == "offline"
    assert len(observed.retry_history) == 1
    assert observed.retry_history[0].error == "offline"
    assert observed.accepted_sha == job().accepted_sha


def test_no_retroactive_binding_after_dispatch(store):
    accept(store, job())
    store.transition_publication(milestone_id="one", expected_state="READY", next_state="PUSHING")
    with pytest.raises(LocalStateError, match="NOT_READY"):
        store.bind_publication_contract(job())


def test_binding_and_journal_roll_back_together(store):
    accept(store, job())
    with sqlite3.connect(store.path) as db:
        db.execute("CREATE TRIGGER deny_binding BEFORE INSERT ON journal "
                   "BEGIN SELECT RAISE(ABORT,'fixture'); END")
    with pytest.raises(sqlite3.DatabaseError):
        store.bind_publication_contract(job())
    with pytest.raises(LocalStateError, match="UNBOUND"):
        store.publication_job("one")


def test_corrupt_metadata_cannot_project(store):
    accept(store, job())
    store.bind_publication_contract(job())
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE publication_contracts SET contract_json='{}'")
    with pytest.raises(LocalStateError, match="UNVERIFIED"):
        store.publication_job("one")
