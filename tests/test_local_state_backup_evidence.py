"""IG-015: validate the actual sealed backup, not just a prior source observation."""
from __future__ import annotations

import sqlite3

import pytest

from tests.owner_authority import grant_owner_authority

from project_orchestrator import local_state_recovery as recovery
from project_orchestrator.local_state import LocalStateStore


@pytest.mark.parametrize("corruption", ["trigger", "lease"])
def test_backup_rejects_corruption_after_source_health_check(tmp_path, monkeypatch, corruption):
    owner = tmp_path / "owner.json"
    owner.write_text('{"enabled": false}', encoding="utf-8")
    grant_owner_authority(owner.parent)
    store = LocalStateStore(tmp_path / "state.sqlite", owner_state_path=owner)
    store.initialize()
    store.claim_lease("voice", "worker", "fingerprint", lease_id="token")
    original = recovery.health_check

    def health_then_corrupt(source):
        result = original(source)
        assert result["status"] == "HEALTHY"
        with sqlite3.connect(source.database) as db:
            if corruption == "trigger":
                db.execute("DROP TRIGGER events_immutable_update")
            else:
                db.execute("UPDATE leases SET owner_fingerprint='wrong'")
        return result

    monkeypatch.setattr(recovery, "health_check", health_then_corrupt)
    target = tmp_path / "checkpoint.sqlite"
    with pytest.raises(RuntimeError, match="backup .* verification failed"):
        recovery.online_backup(store, target)
    assert not target.exists()
    assert not list(tmp_path.glob(".checkpoint.sqlite.pending-*"))
