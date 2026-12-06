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

@pytest.mark.parametrize("mode", ["missing", "zero", "active", "denied", "alive_owner", "unknown_owner",
                                  "unattached", "wrong_name", "wrong_host", "no_fingerprint"])
def test_cross_restart_only_recovers_exact_attached_job_with_dead_owner(tmp_path, monkeypatch, mode):
    import socket
    result, record = intent(tmp_path)
    record.update(state="FENCED", owner={"host": socket.gethostname(), "pid": 123,
                                       "process_start_fingerprint": "windows:123456"},
                  job_name=fence._job_name(record["launch_id"]))
    if mode == "unattached":
        record["state"] = "REQUIRED"
    elif mode == "wrong_name":
        record["job_name"] += "other"
    elif mode == "wrong_host":
        record["owner"]["host"] = "other"
    elif mode == "no_fingerprint":
        record["owner"].pop("process_start_fingerprint")
    marker = result.with_suffix(".fence.json")
    marker.write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setattr(fence, "_OWNED", {})
    monkeypatch.setattr(fence, "worker_liveness", lambda _: {"alive_owner": "ALIVE", "unknown_owner": "UNKNOWN"}.get(mode, "DEAD"))
    calls = []
    class QueryJob:
        def active_processes(self):
            return 1 if mode == "active" else 0
        def close(self):
            calls.append("close")
    def query(name):
        calls.append(name)
        if mode == "denied":
            raise RuntimeError("access denied")
        return None if mode == "missing" else QueryJob()
    monkeypatch.setattr(fence.KillOnCloseJob, "open_for_query", query)
    job = {"branch": "progress/test", "stage": "VERIFYING", "result": str(result),
           "launch_id": record["launch_id"], "commit_sha": record["head"], "started_at": 0, "lease_id": "lease"}
    released = []
    outcome = progress.settle_verification(tmp_path, job, now=lambda: 100000, release=released.append)
    if mode in {"missing", "zero"}:
        assert outcome["reason"] == "PREFLIGHT_PROCESS_TREE_ABORTED" and released == ["lease"]
        assert json.loads(marker.read_text())["recovered_after_owner_exit"] is True
        assert job["stage"] == "FAILED"
    else:
        assert outcome["status"] == "VERIFYING" and released == []
    if mode in {"unattached", "wrong_name", "wrong_host", "no_fingerprint", "alive_owner", "unknown_owner"}:
        assert calls == []


@pytest.mark.skipif(os.name != "nt", reason="Windows named kernel job")
def test_named_job_disappears_after_disposable_supervisor_exit(tmp_path):
    result, record = intent(tmp_path)
    marker = tmp_path / "escaped-after-owner-exit.txt"
    code = ("import pathlib,time;"
            f"time.sleep(3);pathlib.Path({str(marker)!r}).write_text('escaped')")
    supervisor = ("from pathlib import Path;import sys,os;"
                  "from project_orchestrator.iron_god_progress_process import launch;"
                  f"launch([sys.executable,'-c',{code!r}],Path({str(tmp_path)!r}),Path({str(result)!r}),check=lambda:None);"
                  "os._exit(7)")
    process = subprocess.run([sys.executable, "-c", supervisor], timeout=10, capture_output=True, text=True)
    assert process.returncode == 7, process.stderr
    assert json.loads(result.with_suffix(".fence.json").read_text())["state"] == "FENCED"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status = fence.drained(result, record["launch_id"], record["head"], overdue=True, has_result=False)
        if status == "ABORTED":
            break
        time.sleep(.05)
    assert status == "ABORTED"
    time.sleep(3.1)
    assert not marker.exists()
