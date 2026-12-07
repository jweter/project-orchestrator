from __future__ import annotations

import json
import os
import time

import pytest

from project_orchestrator import benchmark_boot_evidence as boot
from project_orchestrator.runtime_leases import BENCHMARK_WORKER_ID, RuntimeLeasePool


def old():
    return {"machine": "a"*64, "boot_id": "b"*32, "event_id": 10,
            "boot_type": 0, "boot_at": 100, "observed_at": 200}


def new():
    return {**old(), "boot_id": "c"*32, "event_id": 11, "boot_at": 300, "observed_at": 400}


@pytest.mark.parametrize("changed", [
    {}, {"machine": "d"*64}, {"boot_id": "b"*32}, {"event_id": 10},
    {"event_id": 9}, {"boot_type": 1}, {"boot_type": 2},
    {"boot_at": 201}, {"observed_at": 299}, {"boot_at": float("nan")},
    {"boot_id": "0"*32}, {"event_id": True},
])
def test_full_boot_requires_all_independent_evidence(changed):
    assert boot.proves_new_full_boot(old(), {**new(), **changed}, 250) is (not changed)


@pytest.mark.parametrize("case", ["no_permission", "same_boot", "missing", "unknown", "revoked", "full_boot"])
def test_lost_response_recovery_is_aborted_not_accepted(tmp_path, monkeypatch, case):
    live = {os.getpid()}
    pool = RuntimeLeasePool({"resource:ollama": 1}, tmp_path/"leases.json",
                            lambda pid: f"fp:{pid}", lambda pid: pid in live)
    lease = pool.acquire("resource:ollama", BENCHMARK_WORKER_ID)
    pool.prepare_benchmark(lease.lease_id)
    prior = old()
    prior["observed_at"] = time.time()-10
    pool.dispatch_benchmark(lease.lease_id, boot_evidence=None if case == "missing" else prior)
    record = pool._benchmark_record(lease)
    current = {**new(), "boot_at": record["dispatch_at"]+1, "observed_at": record["dispatch_at"]+2}
    if case == "same_boot":
        current["boot_id"] = prior["boot_id"]
    def snapshot():
        if case == "unknown":
            raise OSError("boot query unavailable")
        return current
    monkeypatch.setattr(boot, "snapshot", snapshot)
    live.clear()
    before = pool.state_path.read_bytes()
    calls = []
    def check():
        calls.append(True)
        if case == "revoked" and len(calls) == 2:
            raise RuntimeError("OWNER_REVOKED")
    if case == "full_boot":
        assert pool.recover_benchmark(lease.lease_id, check=check, allow_full_boot=True)
        assert pool.running("resource:ollama") == 0
        receipt = json.loads(pool._benchmark_record_path(lease).read_text())
        assert receipt["stage"] == "ABORTED_AFTER_FULL_BOOT"
        assert receipt["recovery_boot"] == current
    else:
        with pytest.raises((RuntimeError, OSError)):
            pool.recover_benchmark(lease.lease_id, check=check,
                                   allow_full_boot=case != "no_permission")
        assert pool.state_path.read_bytes() == before
        assert pool.running("resource:ollama") == 1


def test_dispatch_time_must_follow_original_probe():
    assert not boot.proves_new_full_boot(old(), new(), 199)
    assert not boot.proves_new_full_boot(old(), new(), None)
