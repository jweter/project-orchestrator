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
