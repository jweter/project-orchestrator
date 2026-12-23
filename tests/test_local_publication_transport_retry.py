"""IG-043/049: persistent deferral of confirmed pre-PR transport failures."""
from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from project_orchestrator import local_first_state as local
from project_orchestrator.iron_god_retry_policy import MAX_ATTEMPTS, next_retry_delay


@pytest.fixture
def queue(tmp_path, monkeypatch):
    now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    monkeypatch.setattr(local, "_utc", lambda: now[0].isoformat())
    store = local.LocalFirstState(tmp_path / "state.sqlite")
    return store, now


def accept(store, milestone):
    return store.record_accepted_milestone(
        repository="jweter/VoiceStudio", milestone_id=milestone,
        accepted_sha="a" * 40, verification_sha256="b" * 64,
        product_reality="NOT_REQUIRED",
    )


def push(store, milestone, expected="READY"):
    store.transition_publication(
        milestone_id=milestone, expected_state=expected, next_state="PUSHING",
    )


def fail(store, milestone):
    store.defer_transport_failure(milestone_id=milestone, detail="transport unavailable")


def test_outage_preserves_acceptance_and_releases_lane(queue):
    store, now = queue
    assert accept(store, "first")
    push(store, "first")
    fail(store, "first")
    reopened = local.LocalFirstState(store.path)
    assert accept(reopened, "second")
    push(reopened, "second")
    snap = reopened.snapshot()
    assert len(snap["milestones"]) == 2
    assert {p["milestone_id"]: p["state"] for p in snap["publications"]} == {
        "first": "DEFERRED", "second": "PUSHING",
    }
    assert [e["event_type"] for e in snap["journal"] if e["milestone_id"] == "first"] == [
        "MILESTONE_ACCEPTED", "PUBLICATION_QUEUED", "PUBLICATION_PUSHING",
        "PUBLICATION_DEFERRED", "PUBLICATION_TRANSPORT_FAILED",
    ]


def test_retry_deadline_survives_restart_and_clock_rollback(queue):
    store, now = queue
    accept(store, "first")
    push(store, "first")
    fail(store, "first")
    before = store.snapshot()
    start = now[0]
    for seconds in (-10, 0, 29):
        now[0] = start + timedelta(seconds=seconds)
        reopened = local.LocalFirstState(store.path)
        with pytest.raises(local.LocalStateError, match="RETRY_NOT_DUE"):
            push(reopened, "first", "DEFERRED")
        assert reopened.snapshot() == before
    now[0] = start + timedelta(seconds=30)
    push(local.LocalFirstState(store.path), "first", "DEFERRED")
    assert store.snapshot()["publications"][0]["state"] == "PUSHING"


def test_retry_budget_survives_all_reopens(queue):
    store, now = queue
    accept(store, "first")
    push(store, "first")
    for attempt in range(1, MAX_ATTEMPTS + 1):
        fail(store, "first")
        now[0] += timedelta(seconds=next_retry_delay(attempt))
        store = local.LocalFirstState(store.path)
        push(store, "first", "DEFERRED")
    fail(store, "first")
    now[0] += timedelta(days=1)
    before = store.snapshot()
    with pytest.raises(local.LocalStateError, match="RETRY_BUDGET_EXHAUSTED"):
        push(local.LocalFirstState(store.path), "first", "DEFERRED")
    assert store.snapshot() == before


def test_failed_journal_write_rolls_back_transport_deferral(queue):
    store, _ = queue
    accept(store, "first")
    push(store, "first")
    before = store.snapshot()
    with sqlite3.connect(store.path) as db:
        db.execute(
            "CREATE TRIGGER reject_transport BEFORE INSERT ON journal "
            "WHEN NEW.event_type='PUBLICATION_TRANSPORT_FAILED' "
            "BEGIN SELECT RAISE(ABORT, 'test failure'); END"
        )
    with pytest.raises(sqlite3.DatabaseError):
        fail(store, "first")
    assert store.snapshot() == before


def test_transport_deferral_cannot_release_already_open_pr(queue):
    store, _ = queue
    accept(store, "first")
    push(store, "first")
    store.transition_publication(
        milestone_id="first", expected_state="PUSHING", next_state="PR_OPEN",
    )
    before = store.snapshot()
    with pytest.raises(local.LocalStateError, match="STATE_CHANGED"):
        fail(store, "first")
    assert store.snapshot() == before


def test_inconsistent_failure_timestamp_refuses_retry(queue):
    store, now = queue
    accept(store, "first")
    push(store, "first")
    fail(store, "first")
    now[0] += timedelta(days=1)
    with sqlite3.connect(store.path) as db:
        db.execute(
            "UPDATE journal SET occurred_at='2000-01-01T00:00:00+00:00' "
            "WHERE event_type='PUBLICATION_TRANSPORT_FAILED'"
        )
    before = store.snapshot()
    with pytest.raises(local.LocalStateError, match="RETRY_EVIDENCE_INVALID"):
        push(store, "first", "DEFERRED")
    assert store.snapshot() == before


def test_unrelated_journal_tail_cannot_bypass_backoff(queue):
    store, _ = queue
    accept(store, "first")
    push(store, "first")
    fail(store, "first")
    with sqlite3.connect(store.path) as db:
        db.execute(
            "INSERT INTO journal(milestone_id,event_type,detail,occurred_at) "
            "SELECT milestone_id,'UNRELATED',detail,occurred_at FROM journal "
            "WHERE event_type='PUBLICATION_TRANSPORT_FAILED'"
        )
    before = store.snapshot()
    with pytest.raises(local.LocalStateError, match="PUBLICATION_RETRY_EVIDENCE_INVALID"):
        push(store, "first", "DEFERRED")
    assert store.snapshot() == before


def test_due_retry_has_one_winner_across_independent_stores(queue):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    store, now = queue
    accept(store, "first")
    push(store, "first")
    fail(store, "first")
    now[0] += timedelta(days=1)
    peer = local.LocalFirstState(store.path)
    gate = Barrier(2, timeout=10)
    before = store.snapshot()["journal"]

    def reserve(client):
        gate.wait()
        try:
            push(client, "first", "DEFERRED")
        except local.LocalStateError as exc:
            return str(exc)
        return "won"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, (store, peer)))
    assert sorted(results) == ["PUBLICATION_STATE_CHANGED", "won"]
    journal = peer.snapshot()["journal"]
    assert journal[:-1] == before
    assert journal[-1]["event_type"] == "PUBLICATION_PUSHING"


def test_retry_reservation_recovers_after_journal_abort(queue):
    store, now = queue
    accept(store, "first")
    push(store, "first")
    fail(store, "first")
    now[0] += timedelta(days=1)
    before = store.snapshot()
    with sqlite3.connect(store.path) as db:
        db.execute(
            "CREATE TRIGGER reject_retry BEFORE INSERT ON journal "
            "WHEN NEW.event_type='PUBLICATION_PUSHING' "
            "BEGIN SELECT RAISE(ABORT, 'retry fault'); END"
        )
    with pytest.raises(sqlite3.DatabaseError, match="retry fault"):
        push(store, "first", "DEFERRED")
    reopened = local.LocalFirstState(store.path)
    assert reopened.snapshot() == before
    with sqlite3.connect(store.path) as db:
        db.execute("DROP TRIGGER reject_retry")
    push(reopened, "first", "DEFERRED")
    journal = store.snapshot()["journal"]
    assert journal[:-1] == before["journal"]
    assert journal[-1]["event_type"] == "PUBLICATION_PUSHING"
