import json,pytest
from project_orchestrator.runtime_leases import RuntimeLeasePool

CAP={"native-windows":2}

@pytest.mark.parametrize("content",["{broken","[]",json.dumps({"schema_version":99,"leases":[]}),json.dumps({"schema_version":2})])
def test_existing_invalid_authority_state_fails_closed(tmp_path,content):
    state=tmp_path/"leases.json"; state.write_text(content,encoding="utf-8")
    with pytest.raises(RuntimeError,match="RUNTIME_LEASE_STATE_INVALID"):
        RuntimeLeasePool(CAP,state,lambda pid:f"p:{pid}",lambda pid:True)

def test_malformed_lease_fails_closed(tmp_path):
    state=tmp_path/"leases.json"
    state.write_text(json.dumps({"schema_version":2,"leases":[{"runtime_id":"native-windows"}]}),encoding="utf-8")
    with pytest.raises(RuntimeError,match="RUNTIME_LEASE_STATE_INVALID"):
        RuntimeLeasePool(CAP,state,lambda pid:f"p:{pid}",lambda pid:True)

def test_unknown_runtime_fails_closed(tmp_path):
    state=tmp_path/"leases.json"
    lease={"runtime_id":"unknown","worker_id":"w","owner_pid":7,"owner_fingerprint":"p:7","lease_id":"l","acquired_at":1,"heartbeat_at":1}
    state.write_text(json.dumps({"schema_version":2,"leases":[lease]}),encoding="utf-8")
    with pytest.raises(RuntimeError,match="RUNTIME_LEASE_STATE_INVALID"):
        RuntimeLeasePool(CAP,state,lambda pid:f"p:{pid}",lambda pid:True)

def test_duplicate_worker_fails_closed(tmp_path):
    state=tmp_path/"leases.json"
    lease={"runtime_id":"native-windows","worker_id":"w","owner_pid":7,"owner_fingerprint":"p:7","lease_id":"l","acquired_at":1,"heartbeat_at":1}
    state.write_text(json.dumps({"schema_version":2,"leases":[lease,dict(lease,lease_id="l2")]}),encoding="utf-8")
    with pytest.raises(RuntimeError,match="RUNTIME_LEASE_STATE_INVALID"):
        RuntimeLeasePool(CAP,state,lambda pid:f"p:{pid}",lambda pid:True)

@pytest.mark.parametrize("field,value", [
    ("owner_pid", True), ("owner_pid", 7.5), ("owner_pid", "7"),
    ("owner_pid", 2**40), ("owner_fingerprint", 42), ("worker_id", " "),
    ("lease_id", []), ("runtime_id", []), ("acquired_at", "1"),
    ("acquired_at", float("nan")), ("heartbeat_at", float("inf")),
    ("heartbeat_at", -1), ("heartbeat_at", True),
])
def test_malformed_authority_does_not_coerce_or_report_capacity(tmp_path, field, value):
    state = tmp_path / "leases.json"
    row = {"runtime_id":"native-windows","worker_id":"w","owner_pid":7,
           "owner_fingerprint":"p:7","lease_id":"l","acquired_at":1,"heartbeat_at":1}
    row[field] = value
    state.write_text(json.dumps({"schema_version":2,"leases":[row]}))
    before = state.read_bytes()
    with pytest.raises(RuntimeError,match="RUNTIME_LEASE_STATE_INVALID"):
        RuntimeLeasePool(CAP,state,lambda p:f"p:{p}",lambda p:True)
    assert state.read_bytes() == before


def test_duplicate_tokens_across_workers_fail_closed(tmp_path):
    state = tmp_path / "leases.json"
    row = {"runtime_id":"native-windows","worker_id":"w","owner_pid":7,
           "owner_fingerprint":"p:7","lease_id":"l","acquired_at":1,"heartbeat_at":1}
    state.write_text(json.dumps({"schema_version":2,"leases":[row,dict(row,worker_id="w2")]}))
    with pytest.raises(RuntimeError,match="RUNTIME_LEASE_STATE_INVALID"):
        RuntimeLeasePool(CAP,state,lambda p:f"p:{p}",lambda p:True)


@pytest.mark.parametrize("capacity", [True, 1.5, "2", None, 0])
def test_invalid_capacity_configuration_is_refused(capacity):
    with pytest.raises(ValueError):
        RuntimeLeasePool({"native-windows":capacity})


@pytest.mark.parametrize("pid", [True, 7.5, "7", 0, -1, 2**40])
def test_invalid_owner_pid_cannot_acquire_or_probe(pid):
    pool = RuntimeLeasePool(CAP, fingerprint=lambda p:pytest.fail("unexpected probe"),
                            pid_alive=lambda p:pytest.fail("unexpected probe"))
    with pytest.raises(RuntimeError,match="RUNTIME_OWNER_FINGERPRINT_UNAVAILABLE"):
        pool.acquire("native-windows","worker",owner_pid=pid)
    assert pool.snapshot()["leases"] == []


def test_failed_single_lease_persist_restores_in_memory_authority(monkeypatch):
    pool = RuntimeLeasePool(CAP, fingerprint=lambda p:f"p:{p}",pid_alive=lambda p:True)
    def fail():
        raise OSError("fixture write failure")
    monkeypatch.setattr(pool,"_persist",fail)
    with pytest.raises(OSError):
        pool.acquire("native-windows","worker",owner_pid=7)
    assert pool.snapshot()["leases"] == []
