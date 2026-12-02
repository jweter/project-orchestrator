import pytest
from pathlib import Path
from project_orchestrator.runtime_leases import RuntimeLeasePool
import scripts.autonomous_slice_builder as builder

def test_resource_fence_revocation_blocks_next_runtime_command(tmp_path,monkeypatch):
    fp=lambda pid:f"p:{pid}"
    pool=RuntimeLeasePool({"laptop-actor":2,"resource:ollama":1},tmp_path/"leases.json",fp,lambda pid:True)
    runtime=pool.acquire("laptop-actor","w",owner_pid=77)
    resource=pool.acquire("resource:ollama","w:resource:ollama",owner_pid=77)
    builder.ACTIVE_RUNTIME_FENCE=(pool,"w",runtime.lease_id)
    builder.ACTIVE_RESOURCE_FENCES=[("w:resource:ollama",resource.lease_id)]
    pool.release("w:resource:ollama")
    with pytest.raises(RuntimeError,match="FENCE_REJECTED"):
        builder.run(["never-runs"],tmp_path)
    builder.ACTIVE_RUNTIME_FENCE=None; builder.ACTIVE_RESOURCE_FENCES=[]

def test_resource_heartbeat_renews_authority(tmp_path):
    fp=lambda pid:f"p:{pid}"
    pool=RuntimeLeasePool({"laptop-actor":2,"resource:ollama":1},tmp_path/"leases.json",fp,lambda pid:True)
    resource=pool.acquire("resource:ollama","w:resource:ollama",owner_pid=77)
    renewed=pool.heartbeat("w:resource:ollama",resource.lease_id)
    assert renewed.lease_id==resource.lease_id
    assert renewed.heartbeat_at>=resource.heartbeat_at



@pytest.mark.parametrize("bad", ["omitted", "stale", "foreign_owner"])
def test_builder_rejects_incomplete_or_mixed_worker_fences(tmp_path, monkeypatch, bad):
    pool = RuntimeLeasePool({"laptop-actor": 1, "resource:ollama": 1},
                            tmp_path / "leases.json", lambda pid: f"p:{pid}", lambda pid: True)
    parent = pool.acquire("laptop-actor", "w", owner_pid=77)
    resource = pool.acquire("resource:ollama", "w:resource:ollama",
                            owner_pid=88 if bad == "foreign_owner" else 77)
    fences = [] if bad == "omitted" else [
        (resource.worker_id, "stale" if bad == "stale" else resource.lease_id)
    ]
    monkeypatch.setattr(builder, "ACTIVE_RUNTIME_FENCE", (pool, "w", parent.lease_id))
    monkeypatch.setattr(builder, "ACTIVE_RESOURCE_FENCES", fences)
    before = pool.state_path.read_bytes()
    with pytest.raises(RuntimeError, match="RESOURCE_FENCE_REJECTED"):
        builder.run(["never-runs"], tmp_path)
    assert pool.state_path.read_bytes() == before


def test_worker_heartbeat_rejects_old_generation_after_phase_exchange(tmp_path):
    pool = RuntimeLeasePool({"laptop-actor": 1, "resource:ollama": 1, "resource:unreal": 1},
                            tmp_path / "leases.json", lambda pid: f"p:{pid}", lambda pid: True)
    parent = pool.acquire("laptop-actor", "w", owner_pid=77)
    resource = pool.acquire("resource:ollama", "w:resource:ollama", owner_pid=77)
    new_parent, new_resources = pool.transition_resources(
        "w", parent.lease_id, {"resource:ollama": resource.lease_id}, ("resource:unreal",)
    )
    before = pool.state_path.read_bytes()
    with pytest.raises(RuntimeError, match="FENCE_REJECTED"):
        pool.heartbeat_worker("w", parent.lease_id, {resource.worker_id: resource.lease_id})
    assert pool.state_path.read_bytes() == before
    new = new_resources["resource:unreal"]
    pool.heartbeat_worker("w", new_parent.lease_id, {new.worker_id: new.lease_id})
    renewed = pool.assert_fence("w", new_parent.lease_id)
    renewed_resource = pool.assert_fence(new.worker_id, new.lease_id)
    assert renewed.heartbeat_at == renewed_resource.heartbeat_at
    assert renewed.heartbeat_at >= new_parent.heartbeat_at
