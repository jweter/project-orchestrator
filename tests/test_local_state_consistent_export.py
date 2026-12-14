"""IG-016: compatibility exports must reflect one committed SQLite snapshot."""
from __future__ import annotations

import json
import sqlite3

import pytest

from tests.owner_authority import grant_owner_authority

from project_orchestrator.local_state import LocalStateStore
from project_orchestrator.local_state_recovery import export_snapshot


@pytest.mark.parametrize("transition", ["claim", "release"])
def test_export_is_consistent_during_concurrent_lease_transition(
    tmp_path, monkeypatch, transition
):
    owner = tmp_path / "owner.json"
    owner.write_text('{"enabled": false}', encoding="utf-8")
    grant_owner_authority(owner.parent)
    store = LocalStateStore(tmp_path / "state.sqlite", owner_state_path=owner)
    store.initialize()
    if transition == "release":
        store.claim_lease("voice", "worker", "fp", lease_id="token")
    before = store.snapshot()
    connect = sqlite3.connect
    changes = []

    def racing_connect(database, *args, **kwargs):
        db = connect(database, *args, **kwargs)
        if "mode=ro" in str(database):
            def trace(statement):
                if statement == "SELECT * FROM leases ORDER BY resource" and not changes:
                    changes.append(transition)
                    if transition == "claim":
                        store.claim_lease("voice", "worker", "fp", lease_id="token")
                    else:
                        store.release_lease("voice", "token", "fp")
            db.set_trace_callback(trace)
        return db

    monkeypatch.setattr(sqlite3, "connect", racing_connect)
    target = tmp_path / "compatibility.json"
    result = export_snapshot(store, target)
    assert changes == [transition]
    assert result["status"] == "EXPORTED"
    assert json.loads(target.read_text(encoding="utf-8")) == before
    assert result["events"] == len(before["events"])
    assert result["leases"] == len(before["leases"])
    after = store.snapshot()
    assert len(after["events"]) == len(before["events"]) + 1
    assert len(after["leases"]) == (1 if transition == "claim" else 0)
