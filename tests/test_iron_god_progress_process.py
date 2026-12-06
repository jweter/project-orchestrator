"""Owned-tree evidence must never be inferred from elapsed time or PID alone."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

from project_orchestrator import iron_god_progress_process as fence
from project_orchestrator import iron_god_roadmap_progress as progress


def intent(tmp_path):
    result = tmp_path / "result.json"
    record = {"launch_id": "a"*32, "head": "b"*40, "worktree": str(tmp_path.resolve())}
    result.with_suffix(".launch.json").write_text(json.dumps(record), encoding="utf-8")
    return result, record


@pytest.mark.parametrize("mode", ["active", "unknown", "drained", "wrong_nonce", "no_handle"])
def test_no_receipt_reconciliation(tmp_path, monkeypatch, mode):
    result, record = intent(tmp_path)
    marker = result.with_suffix(".fence.json")
    marker.write_text(json.dumps({**record, "state": "REQUIRED"}), encoding="utf-8")
    calls = []

    class Job:
        def active_processes(self):
            if mode == "unknown":
                raise OSError("query denied")
            return 1 if mode == "active" else 0

        def terminate(self):
            calls.append("terminate")

        def close(self):
            calls.append("close")

    class Process:
        def poll(self):
            return None

    registry = {} if mode == "no_handle" else {result.resolve(): (record, Job(), Process())}
    monkeypatch.setattr(fence, "_OWNED", registry)
    job = {"branch": "progress/test", "stage": "LAUNCH_UNCONFIRMED", "result": str(result),
           "launch_id": "c"*32 if mode == "wrong_nonce" else record["launch_id"],
           "commit_sha": record["head"], "started_at": 0, "lease_id": "lease"}
    released = []
    outcome = progress.settle_verification(tmp_path, job, now=lambda: 100000, release=released.append)
    if mode == "drained":
        assert outcome["reason"] == "PREFLIGHT_PROCESS_TREE_EXITED_WITHOUT_RESULT"
        assert released == ["lease"] and calls == ["close"]
        assert json.loads(marker.read_text())["state"] == "DRAINED"
        assert fence.drained(result, record["launch_id"], record["head"], overdue=True, has_result=False) == "DRAINED"
    else:
        assert outcome["status"] == "VERIFYING" and not released
        assert job["lease_id"] == "lease"
        assert calls == (["terminate"] if mode == "active" else [])


@pytest.mark.skipif(os.name != "nt", reason="Windows owned process tree")
def test_real_windows_crashed_parent_does_not_leave_descendant_or_reuse_lease(tmp_path):
    result, record = intent(tmp_path)
    marker = tmp_path / "escaped.txt"
    started = tmp_path / "started.txt"
    child = ("import pathlib,time;time.sleep(2);"
             f"pathlib.Path({str(marker)!r}).write_text('escaped')")
    parent = ("import subprocess,sys,pathlib,time;"
              f"subprocess.Popen([sys.executable,'-c',{child!r}]);"
              f"pathlib.Path({str(started)!r}).write_text('started');"
              "time.sleep(.15);sys.exit(3)")
    fence.launch([sys.executable, "-c", parent], tmp_path, result, check=lambda: None,
                 cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 5
    try:
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(.03)
        assert started.exists()
        while time.monotonic() < deadline:
            state = fence.drained(result, record["launch_id"], record["head"], overdue=False, has_result=False)
            if state in {"DRAINED", "ABORTED"}:
                break
            time.sleep(.03)
        assert state == "ABORTED"
        assert not result.exists()
        assert json.loads(result.with_suffix(".fence.json").read_text())["active_processes"] == 0
        time.sleep(2.1)
        assert not marker.exists()
    finally:
        owned = fence._OWNED.pop(result.resolve(), None)
        if owned:
            owned[1].close()

def test_forced_tree_shutdown_never_accepts_green_receipt(tmp_path, monkeypatch):
    result, record = intent(tmp_path)
    marker = result.with_suffix(".fence.json")
    marker.write_text(json.dumps({**record, "state": "REQUIRED"}), encoding="utf-8")
    result.write_text(json.dumps({"launch_id": record["launch_id"], "head": record["head"],
                                 "schema_version": 2, "terminal": True, "ok": True, "returncode": 0}),
                      encoding="utf-8")
    calls = []
    class Job:
        def active_processes(self):
            return 0 if "terminate" in calls else 1
        def terminate(self):
            calls.append("terminate")
        def close(self):
            calls.append("close")
    class Process:
        def poll(self):
            return 0
    monkeypatch.setattr(fence, "_OWNED", {result.resolve(): (record, Job(), Process())})
    job = {"branch": "progress/test", "stage": "VERIFYING", "result": str(result),
           "launch_id": record["launch_id"], "commit_sha": record["head"], "started_at": 0, "lease_id": "lease"}
    released = []
    outcome = progress.settle_verification(tmp_path, job, now=lambda: 100000, release=released.append)
    assert outcome["reason"] == "PREFLIGHT_PROCESS_TREE_ABORTED"
    assert released == ["lease"] and calls == ["terminate", "close"]
    assert job["stage"] == "FAILED"
    assert fence.drained(result, record["launch_id"], record["head"], overdue=True, has_result=True) == "ABORTED"
