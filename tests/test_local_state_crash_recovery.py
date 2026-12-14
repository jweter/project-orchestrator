"""IG-013/Phase 1: real process-loss and stale-lease qualification.

All mutations are confined to a disposable shadow SQLite database.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from tests.owner_authority import grant_owner_authority

from project_orchestrator.local_state import LeaseConflict, LocalStateStore
from project_orchestrator.local_state_recovery import health_check


@pytest.fixture
def store(tmp_path: Path) -> LocalStateStore:
    owner = tmp_path / "owner.json"
    owner.write_text('{"enabled": false}', encoding="utf-8")
    grant_owner_authority(owner.parent)
    state = LocalStateStore(tmp_path / "state.sqlite", owner_state_path=owner)
    state.initialize()
    return state


# os._exit bypasses context managers, SQLite connection cleanup and rollback
# handlers. The parent must recover using the durable database alone.
_CHILD = """
import os
import sys
from pathlib import Path
from project_orchestrator.local_state import LocalStateStore

database, owner, operation, boundary = sys.argv[1:]
store = LocalStateStore(Path(database), owner_state_path=Path(owner))
if boundary != "committed":
    original = store._event
    def crash_at_journal(db, event_id, kind, subject, payload):
        if boundary == "after_journal":
            original(db, event_id, kind, subject, payload)
        os._exit(73)
    store._event = crash_at_journal
if operation == "claim":
    store.claim_lease("voice", "worker", "fp", lease_id="token")
else:
    assert store.release_lease("voice", "token", "fp")
os._exit(73)
"""


def _crash(store: LocalStateStore, operation: str, boundary: str) -> None:
    env = dict(os.environ)
    source = Path(__file__).resolve().parents[1] / "src"
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(source), env.get("PYTHONPATH", "")))
    )
    result = subprocess.run(
        [sys.executable, "-c", _CHILD, str(store.database),
         str(store.owner_state_path), operation, boundary],
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 73, result.stdout + result.stderr


@pytest.mark.parametrize("boundary", ["before_journal", "after_journal", "committed"])
def test_claim_survives_process_loss_atomically(store: LocalStateStore, boundary: str):
    _crash(store, "claim", boundary)
    reopened = LocalStateStore(store.database, owner_state_path=store.owner_state_path)
    snapshot = reopened.snapshot()
    if boundary == "committed":
        assert [row["lease_id"] for row in snapshot["leases"]] == ["token"]
        assert [row["event_id"] for row in snapshot["events"]] == ["lease-claimed:token"]
        with pytest.raises(LeaseConflict):
            reopened.claim_lease("voice", "other", "other-fp")
    else:
        assert snapshot["leases"] == []
        assert snapshot["events"] == []
        assert reopened.claim_lease("voice", "other", "other-fp")
    assert reopened.integrity_check()
    assert health_check(reopened)["status"] == "HEALTHY"


@pytest.mark.parametrize("boundary", ["before_journal", "after_journal", "committed"])
def test_release_survives_process_loss_atomically(store: LocalStateStore, boundary: str):
    store.claim_lease("voice", "worker", "fp", lease_id="token")
    _crash(store, "release", boundary)
    reopened = LocalStateStore(store.database, owner_state_path=store.owner_state_path)
    snapshot = reopened.snapshot()
    if boundary == "committed":
        assert snapshot["leases"] == []
        assert [row["event_id"] for row in snapshot["events"]] == [
            "lease-claimed:token", "lease-released:token",
        ]
        with pytest.raises(LeaseConflict, match="previously used"):
            reopened.claim_lease("voice", "other", "other-fp", lease_id="token")
        assert reopened.claim_lease("voice", "other", "other-fp")
    else:
        assert [row["lease_id"] for row in snapshot["leases"]] == ["token"]
        assert [row["event_id"] for row in snapshot["events"]] == ["lease-claimed:token"]
        with pytest.raises(LeaseConflict):
            reopened.claim_lease("voice", "other", "other-fp")
        assert reopened.release_lease("voice", "token", "fp")
    assert reopened.integrity_check()
    assert health_check(reopened)["status"] == "HEALTHY"


def test_stale_heartbeat_never_transfers_ownership(store: LocalStateStore):
    store.claim_lease("voice", "worker", "fp", lease_id="token")
    with sqlite3.connect(store.database) as db:
        db.execute(
            "UPDATE leases SET heartbeat_at=? WHERE lease_id=?",
            ("2000-01-01T00:00:00+00:00", "token"),
        )
    reopened = LocalStateStore(store.database, owner_state_path=store.owner_state_path)
    with pytest.raises(LeaseConflict):
        reopened.claim_lease("voice", "other", "other-fp")
    assert not reopened.release_lease("voice", "token", "other-fp")
    assert reopened.snapshot()["leases"][0]["lease_id"] == "token"
    assert reopened.release_lease("voice", "token", "fp")
    replacement = reopened.claim_lease("voice", "other", "other-fp")
    assert replacement != "token"
    assert not reopened.heartbeat("voice", "token", "fp")
    assert not reopened.release_lease("voice", "token", "fp")
    assert health_check(reopened)["status"] == "HEALTHY"
