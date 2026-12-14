import json,pytest
from pathlib import Path
from project_orchestrator.runtime_leases import RuntimeLeasePool

CAP={"native-windows":2}

def test_corrupt_state_is_quarantined_and_reinitialized(tmp_path):
    state=tmp_path/"leases.json"; state.write_text("{broken",encoding="utf-8")
    result=RuntimeLeasePool.recover_invalid_state(CAP,state,fingerprint=lambda p:f"p:{p}",pid_alive=lambda p:False)
    assert result["status"]=="RECOVERED"
    assert Path(result["quarantine"]).read_text(encoding="utf-8")=="{broken"
    assert json.loads(state.read_text(encoding="utf-8"))["leases"]==[]
    audit=state.with_suffix(".json.recovery.jsonl")
    assert "RUNTIME_LEASE_STATE_QUARANTINED" in audit.read_text(encoding="utf-8")

def test_recovery_refuses_to_displace_plausible_live_owner(tmp_path):
    state=tmp_path/"leases.json"
    live={"runtime_id":"unknown","worker_id":"w","owner_pid":77,"owner_fingerprint":"p:77",
          "lease_id":"lease","acquired_at":1,"heartbeat_at":1}
    state.write_text(json.dumps({"schema_version":2,"leases":[live]}),encoding="utf-8")
    with pytest.raises(RuntimeError,match="RUNTIME_LEASE_RECOVERY_LIVE_OWNER"):
        RuntimeLeasePool.recover_invalid_state(CAP,state,fingerprint=lambda p:f"p:{p}",pid_alive=lambda p:True)
    assert state.exists()
    assert not list(tmp_path.glob("*.quarantine-*"))

def test_valid_state_is_not_quarantined(tmp_path):
    state=tmp_path/"leases.json"
    state.write_text(json.dumps({"schema_version":2,"leases":[]}),encoding="utf-8")
    result=RuntimeLeasePool.recover_invalid_state(CAP,state,fingerprint=lambda p:f"p:{p}",pid_alive=lambda p:False)
    assert result["status"]=="VALID"
    assert not list(tmp_path.glob("*.quarantine-*"))

@pytest.mark.parametrize("alive,actual", [(None,None),(True,None),(None,"other")])
def test_invalid_state_with_unknown_owner_is_preserved(tmp_path,alive,actual):
    state=tmp_path/"leases.json"
    row={"runtime_id":"unknown","worker_id":"w","owner_pid":77,"owner_fingerprint":"p:77",
         "lease_id":"lease","acquired_at":1,"heartbeat_at":1}
    state.write_text(json.dumps({"schema_version":2,"leases":[row]}),encoding="utf-8")
    before=state.read_bytes()
    with pytest.raises(RuntimeError,match="RUNTIME_LEASE_RECOVERY_LIVE_OWNER"):
        RuntimeLeasePool.recover_invalid_state(CAP,state,
            fingerprint=lambda p:actual if p==77 else f"p:{p}",
            pid_alive=lambda p:alive if p==77 else True)
    assert state.read_bytes()==before

@pytest.mark.parametrize("pid", [True, 7.5, "7", None, 0])
def test_invalid_owner_identity_is_not_proof_of_death(tmp_path, pid):
    state = tmp_path / "leases.json"
    row = {"runtime_id":"unknown","worker_id":"w","owner_pid":pid,
           "owner_fingerprint":"p:7","lease_id":"l","acquired_at":1,"heartbeat_at":1}
    state.write_text(json.dumps({"schema_version":2,"leases":[row]}))
    before = state.read_bytes()
    with pytest.raises(RuntimeError,match="RUNTIME_LEASE_RECOVERY_LIVE_OWNER"):
        RuntimeLeasePool.recover_invalid_state(CAP,state,
            fingerprint=lambda p:f"p:{p}",pid_alive=lambda p:False)
    assert state.read_bytes() == before
