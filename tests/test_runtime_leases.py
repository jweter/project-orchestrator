import json
import os
import time
import subprocess
import sys
import pytest
from project_orchestrator.runtime_leases import RuntimeLeasePool

@pytest.mark.skipif(os.name!="nt",reason="Windows process liveness regression")
def test_windows_pid_liveness_detects_other_live_process():
    child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"])
    try:
        assert child.pid!=os.getpid()
        assert RuntimeLeasePool._default_pid_alive(child.pid)
        assert RuntimeLeasePool._default_fingerprint(child.pid)
    finally:
        child.terminate()
        child.wait(timeout=10)
    assert not RuntimeLeasePool._default_pid_alive(child.pid)


def test_runtime_lease_enforces_capacity_and_releases():
    pool=RuntimeLeasePool({"laptop-actor":1})
    lease=pool.acquire("laptop-actor","w1")
    assert lease.runtime_id=="laptop-actor"
    with pytest.raises(RuntimeError,match="RUNTIME_SATURATED"):
        pool.acquire("laptop-actor","w2")
    assert pool.release("w1")
    assert pool.acquire("laptop-actor","w2").worker_id=="w2"

def test_runtime_lease_rejects_unknown_runtime():
    pool=RuntimeLeasePool({"native-windows":2})
    with pytest.raises(RuntimeError,match="RUNTIME_CAPACITY_UNKNOWN"):
        pool.acquire("missing","w")

def test_runtime_lease_rejects_duplicate_worker():
    pool=RuntimeLeasePool({"native-windows":2})
    pool.acquire("native-windows","w")
    with pytest.raises(RuntimeError,match="RUNTIME_LEASE_ALREADY_HELD"):
        pool.acquire("native-windows","w")

def test_runtime_lease_snapshot_is_inspectable():
    pool=RuntimeLeasePool({"native-windows":2,"laptop-actor":1})
    pool.acquire("native-windows","w1")
    snap=pool.snapshot()
    assert snap["running"]=={"native-windows":1,"laptop-actor":0}
    assert len(snap["leases"])==1
    assert snap["leases"][0]["runtime_id"]=="native-windows"
    assert snap["leases"][0]["worker_id"]=="w1"
    assert snap["leases"][0]["owner_pid"]>0
    assert snap["leases"][0]["owner_fingerprint"]
    assert snap["leases"][0]["lease_id"]

def test_durable_lease_survives_pool_restart_when_owner_identity_matches(tmp_path):
    state=tmp_path/"leases.json"
    fp=lambda pid:f"proc:{pid}:start"
    alive=lambda pid:True
    first=RuntimeLeasePool({"laptop-actor":1},state,fp,alive)
    first.acquire("laptop-actor","w1",owner_pid=77)
    second=RuntimeLeasePool({"laptop-actor":1},state,fp,alive)
    assert second.running("laptop-actor")==1
    with pytest.raises(RuntimeError,match="RUNTIME_SATURATED"):
        second.acquire("laptop-actor","w2",owner_pid=88)

def test_restart_recovers_stale_lease_when_owner_died(tmp_path):
    state=tmp_path/"leases.json"
    fp=lambda pid:f"proc:{pid}:start"
    first=RuntimeLeasePool({"laptop-actor":1},state,fp,lambda pid:True)
    first.acquire("laptop-actor","w1",owner_pid=77)
    second=RuntimeLeasePool({"laptop-actor":1},state,fp,lambda pid:pid!=77)
    assert second.running("laptop-actor")==0
    assert second.acquire("laptop-actor","w2",owner_pid=88).worker_id=="w2"

def test_restart_recovers_pid_reuse_fingerprint_mismatch(tmp_path):
    state=tmp_path/"leases.json"
    first=RuntimeLeasePool({"laptop-actor":1},state,lambda pid:"old-start",lambda pid:True)
    first.acquire("laptop-actor","w1",owner_pid=77)
    second=RuntimeLeasePool({"laptop-actor":1},state,lambda pid:"new-start",lambda pid:True)
    assert second.running("laptop-actor")==0

def test_two_pools_cannot_double_allocate_same_durable_capacity(tmp_path):
    state=tmp_path/"leases.json"
    fp=lambda pid:f"proc:{pid}:start"
    alive=lambda pid:True
    a=RuntimeLeasePool({"laptop-actor":1},state,fp,alive)
    b=RuntimeLeasePool({"laptop-actor":1},state,fp,alive)
    a.acquire("laptop-actor","w1",owner_pid=77)
    with pytest.raises(RuntimeError,match="RUNTIME_SATURATED"):
        b.acquire("laptop-actor","w2",owner_pid=88)

def test_release_reloads_authoritative_state_before_write(tmp_path):
    state=tmp_path/"leases.json"
    fp=lambda pid:f"proc:{pid}:start"
    alive=lambda pid:True
    a=RuntimeLeasePool({"native-windows":2},state,fp,alive)
    b=RuntimeLeasePool({"native-windows":2},state,fp,alive)
    a.acquire("native-windows","w1",owner_pid=77)
    b.acquire("native-windows","w2",owner_pid=88)
    assert a.release("w1")
    final=RuntimeLeasePool({"native-windows":2},state,fp,alive)
    assert final.running("native-windows")==1
    assert final.snapshot()["leases"][0]["worker_id"]=="w2"

def test_stale_lock_from_dead_owner_is_reclaimed(tmp_path,monkeypatch):
    state=tmp_path/"leases.json"; lock=tmp_path/"leases.json.lock"
    lock.write_text('{"schema_version":1,"pid":77,"fingerprint":"old","token":"dead","acquired_at":1}\n')
    pool=RuntimeLeasePool({"native-windows":1},state,
        fingerprint=lambda pid:"self" if pid==os.getpid() else "old",
        pid_alive=lambda pid:pid==os.getpid())
    assert pool.acquire("native-windows","w").worker_id=="w"
    assert not lock.exists()

def test_stale_lock_reclaim_retries_transient_delete_denial(tmp_path,monkeypatch):
    state=tmp_path/"leases.json"; lock=tmp_path/"leases.json.lock"
    lock.write_text('{"schema_version":1,"pid":77,"fingerprint":"old","token":"dead","acquired_at":1}\n')
    path_type=type(lock)
    original_unlink=path_type.unlink
    attempts={"count":0}

    def flaky_unlink(self,*args,**kwargs):
        if self==lock and attempts["count"]<2:
            attempts["count"]+=1
            raise PermissionError(32,"sharing violation",str(self))
        return original_unlink(self,*args,**kwargs)

    monkeypatch.setattr(path_type,"unlink",flaky_unlink)
    pool=RuntimeLeasePool({"native-windows":1},state,
        fingerprint=lambda pid:"self" if pid==os.getpid() else "old",
        pid_alive=lambda pid:pid==os.getpid())
    assert pool.acquire("native-windows","w").worker_id=="w"
    assert attempts["count"]==2
    assert not lock.exists()

def test_pid_reuse_lock_fingerprint_mismatch_is_reclaimed(tmp_path):
    state=tmp_path/"leases.json"; lock=tmp_path/"leases.json.lock"
    lock.write_text('{"schema_version":1,"pid":77,"fingerprint":"old","token":"dead","acquired_at":1}\n')
    pool=RuntimeLeasePool({"native-windows":1},state,
        fingerprint=lambda pid:"self" if pid==os.getpid() else "new",
        pid_alive=lambda pid:True)
    assert pool.acquire("native-windows","w").worker_id=="w"

def test_live_lock_is_not_stolen(tmp_path):
    state=tmp_path/"leases.json"; lock=tmp_path/"leases.json.lock"
    lock.write_text('{"schema_version":1,"pid":77,"fingerprint":"same","token":"live","acquired_at":1}\n')
    pool=RuntimeLeasePool({"native-windows":1},state,
        fingerprint=lambda pid:"self" if pid==os.getpid() else "same",
        pid_alive=lambda pid:True)
    with pytest.raises(RuntimeError,match="RUNTIME_LEASE_LOCK_TIMEOUT"):
        with pool._locked(timeout=0.03): pass
    assert lock.exists()

def test_heartbeat_requires_current_lease_fencing_token(tmp_path):
    state=tmp_path/"leases.json"; fp=lambda pid:f"p:{pid}"
    pool=RuntimeLeasePool({"native-windows":1},state,fp,lambda pid:True)
    lease=pool.acquire("native-windows","w",owner_pid=77)
    with pytest.raises(RuntimeError,match="FENCE_REJECTED"):
        pool.heartbeat("w","superseded")
    renewed=pool.heartbeat("w",lease.lease_id)
    assert renewed.heartbeat_at>=lease.heartbeat_at
    assert renewed.lease_id==lease.lease_id

def test_superseded_worker_cannot_cross_execution_fence(tmp_path):
    state=tmp_path/"leases.json"; fp=lambda pid:f"p:{pid}"
    pool=RuntimeLeasePool({"native-windows":1},state,fp,lambda pid:True)
    old=pool.acquire("native-windows","w",owner_pid=77)
    pool.release("w")
    current=pool.acquire("native-windows","w",owner_pid=88)
    with pytest.raises(RuntimeError,match="FENCE_REJECTED"):
        pool.assert_fence("w",old.lease_id)
    assert pool.assert_fence("w",current.lease_id)==current



def test_aged_same_process_lock_without_thread_evidence_is_not_reclaimed(tmp_path):
    state=tmp_path/"leases.json"; lock=tmp_path/"leases.json.lock"
    fp=lambda pid:"self"
    lock.write_text(json.dumps({
        "schema_version":1,
        "pid":os.getpid(),
        "fingerprint":"self",
        "token":"orphan",
        "acquired_at":time.time()-60,
    })+"\n")
    pool=RuntimeLeasePool({"native-windows":1},state,fp,lambda pid:True)
    before=lock.read_bytes()
    with pytest.raises(RuntimeError,match="RUNTIME_LEASE_LOCK_TIMEOUT"):
        with pool._locked(timeout=0.03): pass
    assert lock.read_bytes()==before


def test_stale_generation_cannot_release_replacement_lease(tmp_path):
    state=tmp_path/"leases.json"
    fp=lambda pid:f"p:{pid}"
    pool=RuntimeLeasePool({"native-windows":1},state,fp,lambda pid:True)
    old=pool.acquire("native-windows","worker",owner_pid=101)
    assert pool.release("worker",old.lease_id) is True
    replacement=pool.acquire("native-windows","worker",owner_pid=202)

    assert pool.release("worker",old.lease_id) is False
    assert pool.assert_fence("worker",replacement.lease_id).lease_id == replacement.lease_id



def test_atomic_resource_transition_rotates_fences_and_survives_reload(tmp_path):
    caps = {"native-windows": 1, "resource:ollama": 1, "resource:unreal": 1}
    state = tmp_path / "leases.json"
    fp = lambda pid: f"p:{pid}"
    pool = RuntimeLeasePool(caps, state, fp, lambda pid: True)
    parent = pool.acquire("native-windows", "w", owner_pid=77)
    old = pool.acquire("resource:ollama", "w:resource:ollama", owner_pid=77)
    replacement, resources = pool.transition_resources(
        "w", parent.lease_id, {"resource:ollama": old.lease_id}, ("resource:unreal",)
    )
    assert replacement.worker_id == parent.worker_id
    assert replacement.lease_id != parent.lease_id
    assert not pool.release("w", parent.lease_id)
    assert not pool.release(old.worker_id, old.lease_id)
    second = RuntimeLeasePool(caps, state, fp, lambda pid: True)
    assert second.assert_fence("w", replacement.lease_id) == replacement
    assert second.assert_fence("w:resource:unreal", resources["resource:unreal"].lease_id)
    assert second.snapshot()["running"] == {
        "native-windows": 1, "resource:ollama": 0, "resource:unreal": 1,
    }
    with pytest.raises(RuntimeError, match="FENCE_REJECTED"):
        second.transition_resources("w", parent.lease_id, {}, ())


def test_atomic_transition_denial_preserves_all_leases(tmp_path):
    caps = {"native-windows": 1, "resource:ollama": 1, "resource:unreal": 1}
    state = tmp_path / "leases.json"
    pool = RuntimeLeasePool(caps, state, lambda pid: f"p:{pid}", lambda pid: True)
    parent = pool.acquire("native-windows", "w", owner_pid=77)
    old = pool.acquire("resource:ollama", "w:resource:ollama", owner_pid=77)
    pool.acquire("resource:unreal", "other:resource:unreal", owner_pid=88)
    before = state.read_bytes()
    for tokens, requested, error in [
        ({}, (), "RESOURCE_FENCE_REJECTED"),
        ({"resource:ollama": "stale"}, (), "RESOURCE_FENCE_REJECTED"),
        ({"resource:ollama": old.lease_id}, ("resource:unreal",), "RUNTIME_SATURATED"),
        ({"resource:ollama": old.lease_id}, ("native-windows",), "RUNTIME_CAPACITY_UNKNOWN"),
    ]:
        with pytest.raises(RuntimeError, match=error):
            pool.transition_resources("w", parent.lease_id, tokens, requested)
        assert state.read_bytes() == before
        assert pool.assert_fence(old.worker_id, old.lease_id) == old


def test_atomic_transition_requires_durable_lock(tmp_path):
    pool = RuntimeLeasePool({"native-windows": 1})
    parent = pool.acquire("native-windows", "w")
    with pytest.raises(RuntimeError, match="REQUIRES_DURABLE_STATE"):
        pool.transition_resources("w", parent.lease_id, {}, ())



@pytest.mark.parametrize("death", ["dead", "pid_reuse"])
def test_transition_recovers_stale_resource_owner_on_success(tmp_path, death):
    caps = {"native-windows": 1, "resource:ollama": 1, "resource:unreal": 1}
    state = tmp_path / "leases.json"
    dead = set()
    generations = {}
    fp = lambda pid: f"p:{pid}:{generations.get(pid, 0)}"
    alive = lambda pid: pid not in dead
    pool = RuntimeLeasePool(caps, state, fp, alive)
    parent = pool.acquire("native-windows", "w", owner_pid=77)
    old = pool.acquire("resource:ollama", "w:resource:ollama", owner_pid=77)
    stale = pool.acquire("resource:unreal", "other:resource:unreal", owner_pid=88)
    if death == "dead":
        dead.add(88)
    else:
        generations[88] = 1
    replacement, resources = pool.transition_resources(
        "w", parent.lease_id, {"resource:ollama": old.lease_id}, ("resource:unreal",)
    )
    assert pool.assert_fence("w", replacement.lease_id) == replacement
    assert pool.running("resource:unreal") == 1
    assert not pool.release(stale.worker_id, stale.lease_id)
    reopened = RuntimeLeasePool(caps, state, fp, alive)
    assert reopened.assert_fence("w:resource:unreal", resources["resource:unreal"].lease_id)
    assert reopened.running("resource:unreal") == 1


def test_denied_transition_does_not_persist_staged_stale_recovery(tmp_path):
    caps = {"native-windows": 1, "resource:ollama": 1, "resource:unreal": 1}
    state = tmp_path / "leases.json"
    dead = set()
    pool = RuntimeLeasePool(caps, state, lambda pid: f"p:{pid}", lambda pid: pid not in dead)
    parent = pool.acquire("native-windows", "w", owner_pid=77)
    pool.acquire("resource:ollama", "dead:resource:ollama", owner_pid=88)
    pool.acquire("resource:unreal", "live:resource:unreal", owner_pid=99)
    dead.add(88)
    before = state.read_bytes()
    with pytest.raises(RuntimeError, match="RUNTIME_SATURATED:resource:unreal"):
        pool.transition_resources(
            "w", parent.lease_id, {}, ("resource:ollama", "resource:unreal")
        )
    assert state.read_bytes() == before
    assert pool.assert_fence("w", parent.lease_id) == parent
    assert pool.running("resource:ollama") == 1



def test_release_worker_is_atomic_and_rejects_superseded_generation(tmp_path):
    caps = {"native-windows": 1, "resource:ollama": 1, "resource:unreal": 1}
    state = tmp_path / "leases.json"
    pool = RuntimeLeasePool(caps, state, lambda pid: f"p:{pid}", lambda pid: True)
    parent = pool.acquire("native-windows", "w", owner_pid=77)
    old = pool.acquire("resource:ollama", "w:resource:ollama", owner_pid=77)
    new_parent, resources = pool.transition_resources(
        "w", parent.lease_id, {"resource:ollama": old.lease_id}, ("resource:unreal",)
    )
    new = resources["resource:unreal"]
    before = state.read_bytes()
    assert not pool.release_worker("w", parent.lease_id, {old.worker_id: old.lease_id})
    assert not pool.release_worker("w", new_parent.lease_id, {})
    assert state.read_bytes() == before
    assert pool.release_worker("w", new_parent.lease_id, {new.worker_id: new.lease_id})
    assert pool.snapshot()["leases"] == []
    assert RuntimeLeasePool(caps, state, lambda pid: f"p:{pid}", lambda pid: True).snapshot()["leases"] == []


def test_release_worker_rejects_mixed_owner_without_partial_cleanup(tmp_path):
    pool = RuntimeLeasePool({"native-windows": 1, "resource:ollama": 1},
                            tmp_path / "leases.json", lambda pid: f"p:{pid}", lambda pid: True)
    parent = pool.acquire("native-windows", "w", owner_pid=77)
    resource = pool.acquire("resource:ollama", "w:resource:ollama", owner_pid=88)
    before = pool.state_path.read_bytes()
    assert not pool.release_worker("w", parent.lease_id, {resource.worker_id: resource.lease_id})
    assert pool.state_path.read_bytes() == before



def test_release_worker_rolls_back_failed_persistence_and_can_retry(tmp_path, monkeypatch):
    caps = {"native-windows": 1, "resource:ollama": 1}
    state = tmp_path / "leases.json"
    fingerprint = lambda pid: f"p:{pid}"
    alive = lambda pid: True
    pool = RuntimeLeasePool(caps, state, fingerprint, alive)
    parent = pool.acquire("native-windows", "w", owner_pid=77)
    resource = pool.acquire("resource:ollama", "w:resource:ollama", owner_pid=77)
    fences = {resource.worker_id: resource.lease_id}
    before = state.read_bytes()
    snapshot = pool.snapshot()

    def fail_persist():
        raise OSError("injected persistence failure")

    with monkeypatch.context() as patch:
        patch.setattr(pool, "_persist", fail_persist)
        with pytest.raises(OSError, match="injected persistence failure"):
            pool.release_worker("w", parent.lease_id, fences)
        assert pool.snapshot() == snapshot
        assert state.read_bytes() == before

    reopened = RuntimeLeasePool(caps, state, fingerprint, alive)
    assert reopened.snapshot() == snapshot
    assert pool.release_worker("w", parent.lease_id, fences)
    assert RuntimeLeasePool(caps, state, fingerprint, alive).snapshot()["leases"] == []



def test_stale_recovery_cannot_overwrite_newer_phase_generation(tmp_path):
    caps = {"native-windows": 2, "resource:ollama": 1, "resource:unreal": 1}
    state = tmp_path / "leases.json"
    dead = set()
    fingerprint = lambda pid: f"p:{pid}"
    alive = lambda pid: pid not in dead
    supervisor = RuntimeLeasePool(caps, state, fingerprint, alive)
    parent = supervisor.acquire("native-windows", "w", owner_pid=77)
    resource = supervisor.acquire("resource:ollama", "w:resource:ollama", owner_pid=77)
    supervisor.acquire("native-windows", "orphan", owner_pid=88)
    child = RuntimeLeasePool(caps, state, fingerprint, alive)
    replacement, resources = child.transition_resources(
        "w", parent.lease_id, {"resource:ollama": resource.lease_id}, ("resource:unreal",),
    )
    dead.add(88)
    assert supervisor.recover_stale() == ["orphan"]
    reopened = RuntimeLeasePool(caps, state, fingerprint, alive)
    assert reopened.assert_fence("w", replacement.lease_id)
    new = resources["resource:unreal"]
    assert reopened.assert_fence(new.worker_id, new.lease_id)
    assert reopened.running("resource:ollama") == 0
    assert reopened.running("native-windows") == 1


def test_failed_stale_recovery_persistence_keeps_original_state(tmp_path, monkeypatch):
    state = tmp_path / "leases.json"
    dead = set()
    pool = RuntimeLeasePool({"native-windows": 2}, state,
                            lambda pid: f"p:{pid}", lambda pid: pid not in dead)
    pool.acquire("native-windows", "orphan", owner_pid=88)
    before = state.read_bytes()
    snapshot = pool.snapshot()
    dead.add(88)

    def fail():
        raise OSError("injected recovery failure")

    with monkeypatch.context() as patch:
        patch.setattr(pool, "_persist", fail)
        with pytest.raises(OSError, match="injected recovery failure"):
            pool.recover_stale()
        assert pool.snapshot() == snapshot
        assert state.read_bytes() == before
    assert pool.recover_stale() == ["orphan"]
    assert not pool.snapshot()["leases"]


def test_atomic_worker_admission_and_release(tmp_path):
    state = tmp_path / "leases.json"
    caps = {"native-windows": 2, "resource:ollama": 1, "resource:unreal": 1}
    pool = RuntimeLeasePool(caps, state)
    parent, resources = pool.acquire_worker("native-windows", "w", ("resource:ollama", "resource:unreal"))
    fences = {lease.worker_id: lease.lease_id for lease in resources.values()}
    second = RuntimeLeasePool(caps, state)
    assert second.assert_fence("w", parent.lease_id) == parent
    assert second.snapshot()["running"] == {rid: 1 for rid in caps}
    second.heartbeat_worker("w", parent.lease_id, fences)
    assert second.release_worker("w", parent.lease_id, fences)
    assert not second.snapshot()["leases"]


def test_atomic_worker_admission_denial_leaves_no_partial_resources(tmp_path):
    state = tmp_path / "leases.json"
    caps = {"native-windows": 2, "resource:ollama": 1, "resource:unreal": 1}
    pool = RuntimeLeasePool(caps, state)
    pool.acquire_worker("native-windows", "first", ("resource:unreal",))
    before = state.read_bytes()
    with pytest.raises(RuntimeError, match="RUNTIME_SATURATED:resource:unreal"):
        pool.acquire_worker("native-windows", "second", ("resource:ollama", "resource:unreal"))
    assert state.read_bytes() == before
    assert pool.running("resource:ollama") == 0
    pool.acquire_worker("native-windows", "third", ("resource:ollama",))


def test_atomic_worker_admission_rolls_back_on_persistence_failure(tmp_path, monkeypatch):
    state = tmp_path / "leases.json"
    pool = RuntimeLeasePool({"native-windows": 2, "resource:ollama": 1}, state)
    pool.acquire_worker("native-windows", "existing", ())
    before = state.read_bytes()
    snapshot = pool.snapshot()
    def fail():
        raise OSError("simulated storage failure")
    monkeypatch.setattr(pool, "_persist", fail)
    with pytest.raises(OSError):
        pool.acquire_worker("native-windows", "new", ("resource:ollama",))
    assert pool.snapshot() == snapshot
    assert state.read_bytes() == before


def test_atomic_worker_admission_rejects_orphan_child_and_duplicate_requests(tmp_path):
    pool = RuntimeLeasePool({"native-windows": 2, "resource:ollama": 2}, tmp_path / "leases.json")
    pool.acquire("resource:ollama", "w:resource:ollama")
    with pytest.raises(RuntimeError, match="RUNTIME_LEASE_ALREADY_HELD"):
        pool.acquire_worker("native-windows", "w", ())
    with pytest.raises(RuntimeError, match="RUNTIME_RESOURCE_DUPLICATE"):
        pool.acquire_worker("native-windows", "new", ("resource:ollama", "resource:ollama"))
    assert pool.running("native-windows") == 0


def test_atomic_worker_admission_two_pools_share_one_capacity(tmp_path):
    state = tmp_path / "leases.json"
    caps = {"native-windows": 2, "resource:ollama": 1}
    a = RuntimeLeasePool(caps, state)
    b = RuntimeLeasePool(caps, state)
    a.acquire_worker("native-windows", "a", ("resource:ollama",))
    before = state.read_bytes()
    with pytest.raises(RuntimeError, match="RUNTIME_SATURATED:resource:ollama"):
        b.acquire_worker("native-windows", "b", ("resource:ollama",))
    assert state.read_bytes() == before
    b.acquire_worker("native-windows", "c", ())
    assert b.running("native-windows") == 2


def test_atomic_admission_cannot_alias_parent_as_resource(tmp_path):
    pool = RuntimeLeasePool({"native-windows": 2}, tmp_path / "leases.json")
    with pytest.raises(RuntimeError, match="RUNTIME_RESOURCE_IDENTITY_INVALID"):
        pool.acquire_worker("native-windows", "w", ("native-windows",))
    assert not pool.snapshot()["leases"]

@pytest.mark.parametrize("alive,known_fp", [(None, True), (True, False), (None, False)])
def test_unknown_owner_identity_retains_worker_and_resource_capacity(tmp_path, alive, known_fp):
    caps = {"native-windows": 2, "resource:ollama": 1}
    state = tmp_path / "leases.json"
    first = RuntimeLeasePool(caps, state, lambda p: f"p:{p}", lambda p: True)
    parent, resources = first.acquire_worker("native-windows", "old", ("resource:ollama",), owner_pid=77)
    first.acquire_worker("native-windows", "new", (), owner_pid=88)
    def fp(pid):
        return f"p:{pid}" if pid != 77 or known_fp else None
    second = RuntimeLeasePool(caps, state, fp, lambda p: alive if p == 77 else True)
    before = state.read_bytes()
    assert second.recover_stale() == []
    with pytest.raises(RuntimeError, match="RUNTIME_LEASE_ALREADY_HELD"):
        second.acquire_worker("native-windows", "old", (), owner_pid=99)
    new_parent = next(x for x in second.snapshot()["leases"] if x["worker_id"]=="new")
    with pytest.raises(RuntimeError, match="RUNTIME_SATURATED"):
        second.transition_resources("new", new_parent["lease_id"], {}, ("resource:ollama",))
    with pytest.raises(RuntimeError, match="FENCE_REJECTED"):
        second.assert_fence("old", parent.lease_id)
    assert state.read_bytes() == before
    assert second.running("resource:ollama") == len(resources)


def test_unknown_lock_owner_is_not_reclaimed(tmp_path):
    state=tmp_path/"leases.json"; lock=tmp_path/"leases.json.lock"
    lock.write_text('{"schema_version":1,"pid":77,"fingerprint":"old","token":"uncertain","acquired_at":1}')
    pool=RuntimeLeasePool({"native-windows":1},state,
        fingerprint=lambda pid:"self" if pid==os.getpid() else None,
        pid_alive=lambda pid:True if pid==os.getpid() else None)
    before=lock.read_bytes()
    with pytest.raises(RuntimeError,match="RUNTIME_LEASE_LOCK_TIMEOUT"):
        with pool._locked(timeout=0.03): pass
    assert lock.read_bytes()==before

def test_benchmark_lease_survives_dead_client_and_all_recovery_paths(tmp_path):
    from project_orchestrator.runtime_leases import BENCHMARK_WORKER_ID
    caps = {"resource:ollama": 1, "native-windows": 2}
    live = {10, 20}
    state = tmp_path / "leases.json"
    pool = RuntimeLeasePool(caps, state, lambda pid: f"fp:{pid}", lambda pid: pid in live)
    benchmark = pool.acquire("resource:ollama", BENCHMARK_WORKER_ID, owner_pid=10)
    parent, _ = pool.acquire_worker("native-windows", "parent", (), owner_pid=20)
    live.remove(10)
    pool = RuntimeLeasePool(caps, state, lambda pid: f"fp:{pid}", lambda pid: pid in live)
    assert pool.recover_stale() == []
    for operation in (
        lambda: pool.acquire("resource:ollama", "production", owner_pid=20),
        lambda: pool.acquire_worker("native-windows", "production", ("resource:ollama",), owner_pid=20),
        lambda: pool.transition_resources("parent", parent.lease_id, {}, ("resource:ollama",)),
    ):
        with pytest.raises(RuntimeError, match="RUNTIME_SATURATED"):
            operation()
    assert pool.reconcile_owned_workers(set(), owner_pid=10) == []
    assert pool.running("resource:ollama") == 1
    assert not pool.release(BENCHMARK_WORKER_ID, "wrong-fence")
    assert not pool.release(BENCHMARK_WORKER_ID, benchmark.lease_id)
    with pytest.raises(RuntimeError, match="RECEIPT_UNVERIFIED"):
        pool.recover_benchmark(benchmark.lease_id, check=lambda: None)
    assert pool.running("resource:ollama") == 1

@pytest.mark.parametrize("stage", ["PREPARED", "DISPATCHED", "TERMINAL", "missing", "wrong_identity", "malformed"])
def test_benchmark_recovery_only_on_exact_safe_receipt_and_dead_owner(tmp_path, monkeypatch, stage):
    from project_orchestrator.runtime_leases import BENCHMARK_WORKER_ID
    caps = {"resource:ollama": 1}
    live = {os.getpid(), 20}
    state = tmp_path / "leases.json"
    pool = RuntimeLeasePool(caps, state, lambda pid: f"fp:{pid}", lambda pid: pid in live)
    lease = pool.acquire("resource:ollama", BENCHMARK_WORKER_ID)
    path = pool._benchmark_record_path(lease)
    if stage != "missing":
        pool.prepare_benchmark(lease.lease_id)
    if stage in {"DISPATCHED", "TERMINAL"}:
        pool.dispatch_benchmark(lease.lease_id)
    if stage == "TERMINAL":
        with monkeypatch.context() as m:
            def fail():
                raise OSError("lease store write failed after terminal receipt")
            m.setattr(pool, "_persist", fail)
            with pytest.raises(OSError):
                pool.complete_benchmark(lease.lease_id, terminal_verified=True)
        assert pool.running("resource:ollama") == 1
    if stage == "wrong_identity":
        record = json.loads(path.read_text())
        record["lease"]["lease_id"] = "0"*32
        path.write_text(json.dumps(record))
    elif stage == "malformed":
        path.write_text("not json")
    before = state.read_bytes()
    with pytest.raises(RuntimeError, match="OWNER_NOT_PROVEN_DEAD"):
        pool.recover_benchmark(lease.lease_id, check=lambda: None)
    live.remove(os.getpid())
    pool = RuntimeLeasePool(caps, state, lambda pid: f"fp:{pid}", lambda pid: pid in live)
    assert pool.recover_benchmark("0"*32, check=lambda: None) is False
    assert not pool.release(BENCHMARK_WORKER_ID)
    assert not pool.release(BENCHMARK_WORKER_ID, lease.lease_id)
    if stage in {"PREPARED", "TERMINAL"}:
        def revoked():
            raise RuntimeError("OWNER_REVOKED")
        with pytest.raises(RuntimeError, match="OWNER_REVOKED"):
            pool.recover_benchmark(lease.lease_id, check=revoked)
        assert state.read_bytes() == before
        assert pool.recover_benchmark(lease.lease_id, check=lambda: None)
        assert pool.running("resource:ollama") == 0
        assert path.exists()  # durable evidence retained
        assert pool.acquire("resource:ollama", "production", owner_pid=20)
        assert not pool.recover_benchmark(lease.lease_id, check=lambda: None)
    else:
        with pytest.raises(RuntimeError, match="TERMINAL_EVIDENCE_REQUIRED|RECEIPT_UNVERIFIED"):
            pool.recover_benchmark(lease.lease_id, check=lambda: None)
        assert state.read_bytes() == before


def test_benchmark_dispatch_is_durable_and_cannot_be_replayed(tmp_path):
    from project_orchestrator.runtime_leases import BENCHMARK_WORKER_ID
    pool = RuntimeLeasePool({"resource:ollama": 1}, tmp_path / "leases.json")
    lease = pool.acquire("resource:ollama", BENCHMARK_WORKER_ID)
    pool.prepare_benchmark(lease.lease_id)
    pool.dispatch_benchmark(lease.lease_id)
    assert pool._benchmark_record(lease)["stage"] == "DISPATCHED"
    with pytest.raises(RuntimeError, match="ALREADY_RECORDED"):
        pool.dispatch_benchmark(lease.lease_id)
    with pytest.raises(RuntimeError, match="TERMINAL_EVIDENCE_REQUIRED"):
        pool.complete_benchmark(lease.lease_id)
    pool.complete_benchmark(lease.lease_id, terminal_verified=True)
    assert pool._benchmark_record(lease)["stage"] == "TERMINAL"
    assert pool.running("resource:ollama") == 0

@pytest.mark.parametrize("dispatched", [False, True])
def test_real_client_exit_preserves_lease_until_proven_safe(tmp_path, dispatched):
    from pathlib import Path
    from project_orchestrator.runtime_leases import BENCHMARK_WORKER_ID
    state = tmp_path / "leases.json"
    code = (
        "import os, sys; from pathlib import Path; "
        "from project_orchestrator.runtime_leases import RuntimeLeasePool, BENCHMARK_WORKER_ID; "
        "p=RuntimeLeasePool({'resource:ollama':1},Path(sys.argv[1])); "
        "lease=p.acquire('resource:ollama',BENCHMARK_WORKER_ID); "
        "p.prepare_benchmark(lease.lease_id); "
        + ("p.dispatch_benchmark(lease.lease_id); " if dispatched else "")
        + "os._exit(7)"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(Path(__file__).resolve().parents[1] / "src"), env.get("PYTHONPATH", "")])
    result = subprocess.run([sys.executable, "-c", code, str(state)], env=env, timeout=20, capture_output=True)
    assert result.returncode == 7, result.stderr
    pool = RuntimeLeasePool({"resource:ollama": 1}, state)
    row = pool.snapshot()["leases"][0]
    assert row["worker_id"] == BENCHMARK_WORKER_ID
    assert pool.recover_stale() == []
    if dispatched:
        with pytest.raises(RuntimeError, match="TERMINAL_EVIDENCE_REQUIRED"):
            pool.recover_benchmark(row["lease_id"], check=lambda: None)
        assert pool.running("resource:ollama") == 1
    else:
        assert pool.recover_benchmark(row["lease_id"], check=lambda: None)
        assert pool.running("resource:ollama") == 0

def test_snapshot_observes_peer_phase_transition_without_mutating_authority(tmp_path):
    caps = {"native-windows": 19, "resource:ollama": 1, "resource:unreal": 1}
    state = tmp_path / "leases.json"
    observer = RuntimeLeasePool(caps, state)
    worker = RuntimeLeasePool(caps, state)
    parent, resources = worker.acquire_worker("native-windows", "worker", ("resource:ollama",))
    before = state.read_bytes()
    assert observer.snapshot()["running"] == {
        "native-windows": 1, "resource:ollama": 1, "resource:unreal": 0}
    assert state.read_bytes() == before
    new, resources = worker.transition_resources(
        "worker", parent.lease_id, {k: v.lease_id for k, v in resources.items()}, ("resource:unreal",))
    before = state.read_bytes()
    assert observer.snapshot()["running"] == {
        "native-windows": 1, "resource:ollama": 0, "resource:unreal": 1}
    assert state.read_bytes() == before
    assert worker.release_worker("worker", new.lease_id, {v.worker_id: v.lease_id for v in resources.values()})
    assert not observer.snapshot()["leases"]


def test_snapshot_refuses_corrupt_peer_state_not_empty_capacity(tmp_path):
    state = tmp_path / "leases.json"
    pool = RuntimeLeasePool({"native-windows": 1}, state)
    pool.acquire("native-windows", "worker")
    state.write_text("{broken", encoding="utf-8")
    with pytest.raises(RuntimeError, match="RUNTIME_LEASE_STATE_INVALID"):
        pool.snapshot()
    assert state.read_text(encoding="utf-8") == "{broken"


def test_nineteen_logical_workers_share_durable_phase_capacity(tmp_path):
    # Fixture-only capacities: no installed authority, real models, builds or
    # production lease changes. One coordinating observer is outside the pool.
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    caps = {"native-windows": 19, "resource:ollama": 1, "resource:unreal": 1}
    state = tmp_path / "leases.json"
    coordinator = RuntimeLeasePool(caps, state)
    barrier = Barrier(20)

    def admit(index):
        pool = RuntimeLeasePool(caps, state)
        ident = f"worker-{index}"
        barrier.wait(timeout=20)
        parent, resources = pool.acquire_worker("native-windows", ident, ())
        assert resources == {}
        return parent

    with ThreadPoolExecutor(max_workers=19) as executor:
        futures = [executor.submit(admit, index) for index in range(19)]
        barrier.wait(timeout=20)
        parents = [f.result(timeout=20) for f in futures]
    assert coordinator.snapshot()["running"]["native-windows"] == 19
    with pytest.raises(RuntimeError, match="RUNTIME_SATURATED:native-windows"):
        coordinator.acquire_worker("native-windows", "overflow", ())
    phase_owner = RuntimeLeasePool(caps, state)
    first, resources = phase_owner.transition_resources(
        parents[0].worker_id, parents[0].lease_id, {}, ("resource:ollama",))
    assert coordinator.snapshot()["running"]["resource:ollama"] == 1
    with pytest.raises(RuntimeError, match="RUNTIME_SATURATED:resource:ollama"):
        phase_owner.transition_resources(parents[1].worker_id, parents[1].lease_id, {}, ("resource:ollama",))
    first, resources = phase_owner.transition_resources(
        first.worker_id, first.lease_id, {k: v.lease_id for k, v in resources.items()}, ("resource:unreal",))
    second, inference = phase_owner.transition_resources(
        parents[1].worker_id, parents[1].lease_id, {}, ("resource:ollama",))
    assert coordinator.snapshot()["running"] == {
        "native-windows": 19, "resource:ollama": 1, "resource:unreal": 1}
    assert phase_owner.release_worker(first.worker_id, first.lease_id,
                                     {v.worker_id: v.lease_id for v in resources.values()})
    assert phase_owner.release_worker(second.worker_id, second.lease_id,
                                     {v.worker_id: v.lease_id for v in inference.values()})
    for parent in parents[2:]:
        assert phase_owner.release_worker(parent.worker_id, parent.lease_id, {})
    assert not coordinator.snapshot()["leases"]

def test_live_lock_release_retries_windows_sharing_violation(tmp_path, monkeypatch):
    state = tmp_path / "leases.json"
    lock = state.with_suffix(".json.lock")
    pool = RuntimeLeasePool({"native-windows": 1}, state)
    original_unlink = type(lock).unlink
    denied = []

    def flaky_unlink(path, *args, **kwargs):
        if path == lock and len(denied) < 2:
            denied.append(json.loads(path.read_text(encoding="utf-8"))["token"])
            raise PermissionError(32, "sharing violation", str(path))
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(type(lock), "unlink", flaky_unlink)
    assert pool.acquire("native-windows", "worker").worker_id == "worker"
    assert len(denied) == 2 and denied[0] == denied[1]
    assert not lock.exists()
    assert pool.snapshot()["running"]["native-windows"] == 1


def test_lock_acquire_retries_transient_exclusive_open_denial(tmp_path, monkeypatch):
    state = tmp_path / "leases.json"
    lock = state.with_suffix(".json.lock")
    pool = RuntimeLeasePool({"native-windows": 1}, state)
    original = os.open
    denied = []

    def sharing_violation(path, flags, *args, **kwargs):
        if str(path) == str(lock) and flags & os.O_EXCL and len(denied) < 2:
            denied.append(path)
            raise PermissionError(13, "simulated Windows sharing violation", path)
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", sharing_violation)
    lease = pool.acquire("native-windows", "worker")
    assert len(denied) == 2
    assert pool.assert_fence("worker", lease.lease_id) == lease
    assert not lock.exists()


def test_lock_acquire_persistent_denial_times_out_without_stealing(tmp_path, monkeypatch):
    state = tmp_path / "leases.json"
    lock = state.with_suffix(".json.lock")
    pool = RuntimeLeasePool({"native-windows": 1}, state)
    original = os.open
    now = [0.0]
    calls = []
    owner_payload = '{"token": "other-live-owner"}'
    lock.write_text(owner_payload, encoding="utf-8")

    def denied_open(path, flags, *args, **kwargs):
        if str(path) == str(lock) and flags & os.O_EXCL:
            calls.append(path)
            raise PermissionError(13, "simulated persistent denial", path)
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", denied_open)
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    with pytest.raises(RuntimeError, match="RUNTIME_LEASE_LOCK_TIMEOUT") as exc:
        with pool._locked(timeout=0.05):
            pytest.fail("denied lock must not be acquired")
    assert isinstance(exc.value.__cause__, PermissionError)
    assert len(calls) == 4
    assert lock.read_text(encoding="utf-8") == owner_payload
    assert not state.exists()


@pytest.mark.parametrize("short_write", [False, True])
def test_failed_lock_initialization_removes_only_its_own_incomplete_file(tmp_path, monkeypatch, short_write):
    state = tmp_path / "leases.json"
    lock = state.with_suffix(".json.lock")
    pool = RuntimeLeasePool({"native-windows": 1}, state)
    original = os.write
    calls = []

    def fail_once(fd, data):
        if not calls:
            calls.append(fd)
            if short_write:
                return original(fd, data[:1])
            raise OSError(28, "simulated disk full")
        return original(fd, data)

    with monkeypatch.context() as patch:
        patch.setattr(os, "write", fail_once)
        with pytest.raises(OSError, match="SHORT_WRITE|disk full"):
            pool.acquire("native-windows", "worker")
    assert not lock.exists()
    assert not state.exists()
    lease = pool.acquire("native-windows", "worker")
    assert pool.assert_fence("worker", lease.lease_id) == lease


def test_failed_lock_initialization_does_not_delete_replacement(tmp_path, monkeypatch):
    from pathlib import Path

    state = tmp_path / "leases.json"
    lock = state.with_suffix(".json.lock")
    pool = RuntimeLeasePool({"native-windows": 1}, state)
    original_stat = Path.stat
    replacement = tmp_path / "successor"
    replacement.write_text('{"token": "successor"}', encoding="utf-8")
    replacement_identity = replacement.stat()

    def observed_replacement(path, *args, **kwargs):
        if path == lock:
            return replacement_identity
        return original_stat(path, *args, **kwargs)

    def fail_write(fd, data):
        raise OSError(28, "simulated disk full")

    with monkeypatch.context() as patch:
        patch.setattr(os, "write", fail_write)
        patch.setattr(Path, "stat", observed_replacement)
        with pytest.raises(RuntimeError, match="RUNTIME_LEASE_LOCK_INIT_CLEANUP_UNVERIFIED"):
            pool.acquire("native-windows", "worker")
    assert lock.exists()  # uncertain ownership is preserved, not removed
    assert replacement.read_text(encoding="utf-8") == '{"token": "successor"}'



def test_packet_coding_lease_survives_generic_stale_and_owned_reconciliation(tmp_path):
    from project_orchestrator.runtime_leases import PACKET_CODING_PREFIX
    path = tmp_path / "leases.json"
    alive = {77: True, 88: True}
    caps = {"native-windows": 2, "resource:ollama": 2}
    pool = RuntimeLeasePool(caps, path, lambda p: f"start:{p}", lambda p: alive[p])
    key = PACKET_CODING_PREFIX + "packet"
    lease = pool.acquire("resource:ollama", key, owner_pid=77)
    assert not pool.release(key)
    assert pool.reconcile_owned_workers(set(), owner_pid=77) == []
    alive[77] = False
    new = RuntimeLeasePool(caps, path, lambda p: f"start:{p}", lambda p: alive[p])
    assert new.recover_stale() == []
    assert new.snapshot()["leases"] == [lease.__dict__]
    with pytest.raises(RuntimeError, match="RUNTIME_OLLAMA_COHORT_CONFLICT"):
        new.acquire_worker("native-windows", "legacy", ("resource:ollama",), owner_pid=88)
    parent, _ = new.acquire_worker("native-windows", "legacy", (), owner_pid=88)
    with pytest.raises(RuntimeError, match="RUNTIME_OLLAMA_COHORT_CONFLICT"):
        new.transition_resources("legacy", parent.lease_id, {}, ("resource:ollama",))
    assert new.release(key, lease.lease_id)
