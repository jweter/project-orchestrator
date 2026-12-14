"""IG-014: health must validate the lease journal in both directions."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.owner_authority import grant_owner_authority

from project_orchestrator.local_state import LocalStateStore
from project_orchestrator.local_state_recovery import health_check, online_backup


@pytest.fixture
def store(tmp_path: Path) -> LocalStateStore:
    owner = tmp_path / "owner.json"
    owner.write_text('{"enabled": false}', encoding="utf-8")
    grant_owner_authority(owner.parent)
    result = LocalStateStore(tmp_path / "state.sqlite", owner_state_path=owner)
    result.initialize()
    return result


def test_missing_live_lease_is_detected(store, tmp_path):
    store.claim_lease("voice", "worker", "fp", lease_id="token")
    with sqlite3.connect(store.database) as db:
        db.execute("DELETE FROM leases")
    result = health_check(store)
    assert result["status"] == "UNHEALTHY"
    assert "LEASE_CLAIM_EVIDENCE_INVALID" in result["reasons"]
    with pytest.raises(RuntimeError, match="not healthy"):
        online_backup(store, tmp_path / "bad.sqlite")


def test_released_lease_cannot_be_resurrected(store):
    store.claim_lease("voice", "worker", "fp", lease_id="token")
    with sqlite3.connect(store.database) as db:
        lease = db.execute("SELECT * FROM leases").fetchone()
    assert store.release_lease("voice", "token", "fp")
    with sqlite3.connect(store.database) as db:
        db.execute("INSERT INTO leases VALUES (?, ?, ?, ?, ?, ?)", lease)
    assert health_check(store)["status"] == "UNHEALTHY"


def test_orphan_release_is_detected(store):
    with sqlite3.connect(store.database) as db:
        db.execute(
            "INSERT INTO events(event_id,kind,subject,evidence_json,recorded_at) "
            "VALUES(?,?,?,?,?)",
            ("lease-released:unknown", "WORKER_RELEASED", "voice",
             '{"lease_id":"unknown","owner_id":"worker"}', "now"),
        )
    assert health_check(store)["status"] == "UNHEALTHY"


def test_valid_release_and_reclaim_history_is_healthy(store):
    store.claim_lease("voice", "first", "fp1", lease_id="one")
    assert store.release_lease("voice", "one", "fp1")
    store.claim_lease("voice", "second", "fp2", lease_id="two")
    store.claim_lease("everward", "third", "fp3", lease_id="three")
    assert health_check(store)["status"] == "HEALTHY"
