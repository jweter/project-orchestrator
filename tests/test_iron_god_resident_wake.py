"""Exercise the resident wake path with a real child and the durable handback."""

from concurrent.futures import Future
import json
from pathlib import Path
import subprocess
import sys
from threading import Event

import pytest

from project_orchestrator import iron_god_resident_wake as resident_wake
from project_orchestrator import supervisor_runtime
from project_orchestrator.parallel_worker_pool import ParallelWorkerPool, WorkerSlot


@pytest.fixture
def wake(monkeypatch):
    monkeypatch.setattr(resident_wake, "_wake", None)
    return resident_wake.enable()


def test_child_exit_wakes_after_persisting_handback(tmp_path, wake):
    handback = tmp_path / "handbacks" / "test.json"
    child = subprocess.Popen([
        sys.executable, "-c",
        "import sys; from pathlib import Path; "
        "from scripts.iron_god_canon_worker import _write; "
        "_write(Path(sys.argv[1]), {'status': 'BLOCKED'}); sys.exit(3)",
        str(handback),
    ], cwd=Path(__file__).resolve().parents[1])
    pool = ParallelWorkerPool()
    try:
        resident_wake.observe_child_exit(child)
        assert wake.wait(10)
        assert supervisor_runtime.wait_for_completion_or_reclaim(
            pool, 300, tmp_path, wake=wake, owner_status_fn=lambda _: "AUTHORIZED",
        ) == "RESIDENT_STATE_CHANGED"
        assert child.returncode == 3
        assert json.loads(handback.read_text(encoding="utf-8")) == {"status": "BLOCKED"}
        assert not wake.is_set()
    finally:
        pool.shutdown()
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)


def test_reclaim_wins_when_child_notification_is_already_pending(tmp_path, wake):
    wake.set()
    pool = ParallelWorkerPool()
    try:
        assert supervisor_runtime.wait_for_completion_or_reclaim(
            pool, 300, tmp_path, wake=wake, owner_status_fn=lambda _: "OWNER_CONTROL_ACTIVE",
        ) == "OWNER_RECLAIMED"
    finally:
        pool.shutdown()


def test_completed_future_is_observed_even_if_wake_was_lost(tmp_path):
    future = Future()

    class Executor:
        def __init__(self, **_kwargs):
            pass

        def submit(self, *_args, **_kwargs):
            return future

    pool = ParallelWorkerPool(executor_factory=Executor)
    wake = Event()
    pool.wake_on_completion(wake.set)
    slot = WorkerSlot("iron-god", 1)
    pool.submit(slot, lambda: "receipt")
    future.set_result("receipt")
    assert wake.is_set()
    wake.clear()
    assert supervisor_runtime.wait_for_completion_or_reclaim(
        pool, 300, tmp_path, wake=wake, poll_seconds=0.001, owner_status_fn=lambda _: "AUTHORIZED",
    ) == "COMPLETED"
    assert pool.harvest() == {slot.worker_id: "receipt"}


def test_no_hint_returns_to_normal_reconciliation_deadline(tmp_path, wake):
    ticks = iter([0.0, 0.999, 1.0])
    pool = ParallelWorkerPool()
    try:
        assert supervisor_runtime.wait_for_completion_or_reclaim(
            pool, 1, tmp_path, wake=wake, clock=lambda: next(ticks), owner_status_fn=lambda _: "AUTHORIZED",
        ) == "TIMEOUT"
    finally:
        pool.shutdown()


def test_canon_acceptance_asks_for_another_pass_after_persistence(tmp_path, monkeypatch, wake):
    from project_orchestrator import iron_god_canon_lane
    from project_orchestrator.state_io import atomic_json

    monkeypatch.setattr(iron_god_canon_lane, "load_policy", lambda _root: {"policy": "fixture"})
    state = tmp_path / "state"
    receipt = state / "accepted.json"

    def advance(*_args, **_kwargs):
        assert not wake.is_set()
        atomic_json(receipt, {"head": "a" * 40})
        return {"status": "ACCEPTED_LOCAL"}

    assert supervisor_runtime.commissioning_products(
        state, tmp_path, [], supervisor={}, release_sha="a" * 40, advance=advance,
    ) == []
    assert wake.is_set()
    assert json.loads(receipt.read_text(encoding="utf-8"))["head"] == "a" * 40



def test_commit_ready_wakes_before_worker_exits_and_does_not_spin(tmp_path, wake):
    from project_orchestrator import iron_god_product_slots as slots
    from project_orchestrator.state_io import atomic_json

    root = tmp_path / "iron-god-products"
    base = "a" * 40
    head = "b" * 40
    child = subprocess.Popen([
        sys.executable, "-c",
        "import sys,time,os; from pathlib import Path; "
        "from project_orchestrator.iron_god_product_slots import mark_verification_ready; "
        "mark_verification_ready(Path(sys.argv[1]), "
        "{'packet_id':'packet-1','base_sha':'a'*40,'branch':'work','development_slot':{'lease_id':'lease'}}, "
        "'b'*40, os.getpid()); time.sleep(30)",
        str(root),
    ], cwd=Path(__file__).resolve().parents[1])
    pool = ParallelWorkerPool()
    hint = resident_wake.ProductCommitHint()
    try:
        atomic_json(root / "active.json", {
            "development_slot": True, "launch_state": "SPAWN_CONFIRMED",
            "packet_id": "packet-1", "base_sha": base, "branch": "work", "lease_id": "lease",
            "worker": {"pid": child.pid},
        })
        assert supervisor_runtime.wait_for_completion_or_reclaim(
            pool, 10, tmp_path, wake=wake, ready_hint=hint, poll_seconds=0.02,
            owner_status_fn=lambda _: "AUTHORIZED",
        ) == "RESIDENT_STATE_CHANGED"
        assert child.poll() is None  # native verification can still occupy this process
        assert slots.pending_verification_identity(root) == ("packet-1", head, "lease", child.pid)
        assert not hint(tmp_path)  # unchanged receipt does not spin the resident
        assert (root / "active.json").exists()  # the hint has no mutation authority
    finally:
        pool.shutdown()
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)


def test_commit_hint_rejects_bad_identity_and_owner_reclaim_wins(tmp_path, wake):
    from project_orchestrator import iron_god_product_slots as slots
    from project_orchestrator.state_io import atomic_json

    root = tmp_path / "iron-god-products"
    active = {"development_slot": True, "launch_state": "SPAWN_CONFIRMED", "packet_id": "p",
              "base_sha": "a" * 40, "branch": "work", "lease_id": "lease", "worker": {"pid": 7}}
    atomic_json(root / "active.json", active)
    receipt = {"packet_id": "p", "base_sha": "a" * 40, "branch": "work", "lease_id": "lease",
               "head_sha": "b" * 40, "pid": 8}
    path = root / "verification-ready" / "p.json"
    atomic_json(path, receipt)
    hint = resident_wake.ProductCommitHint()
    assert not hint(tmp_path)
    atomic_json(path, {**receipt, "pid": 7})
    assert slots.pending_verification_identity(root) is not None
    pool = ParallelWorkerPool()
    try:
        assert supervisor_runtime.wait_for_completion_or_reclaim(
            pool, 10, tmp_path, wake=wake, ready_hint=hint, poll_seconds=0.001,
            owner_status_fn=lambda _: "OWNER_CONTROL_ACTIVE",
        ) == "OWNER_RECLAIMED"
        assert hint(tmp_path)  # revoked authority did not consume the hint
    finally:
        pool.shutdown()


@pytest.mark.parametrize("status,hint,draining,expected", [
    ("DISPATCHED", True, False, True), ("DISPATCHED", False, False, False),
    ("WAITING_FOR_RUNTIME_LEASE", True, False, False), ("DISPATCHED", True, True, False),
    ("ACCEPTED_LOCAL", False, False, True),
])
def test_parallel_refill_wake_only_after_confirmed_dispatch(tmp_path, monkeypatch, wake, status, hint, draining, expected):
    from project_orchestrator import iron_god_canon_lane, iron_god_product_lane
    from project_orchestrator.state_io import atomic_json
    monkeypatch.setattr(iron_god_canon_lane, "load_policy", lambda _: {"policy": "fixture"})
    monkeypatch.setattr(iron_god_canon_lane, "advance_commissioning_lane", lambda *a, **kw: {"status": "IDLE_NO_READY_SLICE"})
    state = tmp_path / "state"
    persisted = state / "iron-god-products" / "lane-status.json"
    def advance(*args, **kwargs):
        assert not wake.is_set()
        result = {"status": status, "parallel_refill_hint": hint}
        atomic_json(persisted, result)
        return result
    monkeypatch.setattr(iron_god_product_lane, "advance_product_lane", advance)
    supervisor_runtime.commissioning_products(state, tmp_path, [], supervisor={}, release_sha="a" * 40, draining=draining)
    assert persisted.exists() and wake.is_set() is expected
    if expected:
        pool = ParallelWorkerPool()
        try:
            assert supervisor_runtime.wait_for_completion_or_reclaim(pool, 300, state, wake=wake,
                owner_status_fn=lambda _: "OWNER_CONTROL_ACTIVE") == "OWNER_RECLAIMED"
        finally:
            pool.shutdown()

def test_already_completed_worker_does_not_enter_sleep(tmp_path):
    class NoSleep(Event):
        def wait(self, timeout=None):
            pytest.fail("completion was already observable before sleeping")

    pool = ParallelWorkerPool()
    slot = WorkerSlot("iron-god", 1)
    try:
        pool.submit(slot, lambda: "done")
        assert pool.wait_for_completion(5)
        assert supervisor_runtime.wait_for_completion_or_reclaim(
            pool, 300, tmp_path, wake=NoSleep(),
            owner_status_fn=lambda _: "AUTHORIZED",
        ) == "COMPLETED"
        assert pool.harvest() == {slot.worker_id: "done"}
    finally:
        pool.shutdown()


def test_persisted_ready_hint_is_checked_before_sleep(tmp_path):
    class NoSleep(Event):
        def wait(self, timeout=None):
            pytest.fail("ready receipt should be observed without sleeping")

    pool = ParallelWorkerPool()
    try:
        assert supervisor_runtime.wait_for_completion_or_reclaim(
            pool, 300, tmp_path, wake=NoSleep(), ready_hint=lambda _: True,
            owner_status_fn=lambda _: "AUTHORIZED",
        ) == "RESIDENT_STATE_CHANGED"
    finally:
        pool.shutdown()


def test_reclaim_precedes_completion_without_wake_event(tmp_path):
    pool = ParallelWorkerPool()
    try:
        pool.submit(WorkerSlot("iron-god", 1), lambda: "done")
        assert pool.wait_for_completion(5)
        assert supervisor_runtime.wait_for_completion_or_reclaim(
            pool, 300, tmp_path,
            owner_status_fn=lambda _: "OWNER_CONTROL_ACTIVE",
        ) == "OWNER_RECLAIMED"
    finally:
        pool.shutdown()


def test_pending_wake_is_observed_even_at_zero_delay(tmp_path):
    pool = ParallelWorkerPool()
    wake = Event()
    wake.set()
    try:
        assert supervisor_runtime.wait_for_completion_or_reclaim(
            pool, 0, tmp_path, wake=wake,
            owner_status_fn=lambda _: "AUTHORIZED",
        ) == "RESIDENT_STATE_CHANGED"
        assert not wake.is_set()
    finally:
        pool.shutdown()
