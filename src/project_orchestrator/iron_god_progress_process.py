"""Outer process-tree fence for roadmap progress workers.

The existing progress ledger owns the launch. This module only retains the
kernel handles for that launch in the current supervisor. A durable zero-active
receipt survives restart; a missing handle is never proof of an empty tree.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

from .state_io import atomic_json
from .windows_process_job import CREATE_SUSPENDED, KillOnCloseJob, resume_suspended_process

_OWNED: dict[Path, tuple[dict, Any, Any]] = {}


def _read(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("PROGRESS_PROCESS_RECORD_INVALID")
    return data


def launch(argv: list[str], worktree: Path, result: Path, *,
           check: Callable[[], None], **kwargs: Any) -> int:
    """Attach the newly created suspended root before permitting any execution."""
    result = result.resolve()
    intent = _read(result.with_suffix(".launch.json"))
    if (not isinstance(intent.get("launch_id"), str)
            or not re.fullmatch(r"[0-9a-f]{32}", intent["launch_id"])
            or intent.get("worktree") != str(worktree.resolve())
            or not isinstance(intent.get("head"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", intent["head"])):
        raise RuntimeError("PROGRESS_PROCESS_INTENT_INVALID")
    fence = result.with_suffix(".fence.json")
    if fence.exists() or result in _OWNED:
        raise RuntimeError("PROGRESS_PROCESS_ALREADY_FENCED")
    # Persist the requirement before creating any process. On an interruption
    # before attachment, absence of a handle still cannot authorize reuse.
    atomic_json(fence, {**intent, "state": "REQUIRED"})
    try:
        check()
        job = KillOnCloseJob()
    except Exception:
        # No Popen call has taken place.
        atomic_json(fence, {**intent, "state": "DRAINED", "active_processes": 0, "aborted": True})
        raise
    proc = None
    attached = False
    try:
        flags = kwargs.pop("creationflags", 0)
        proc = subprocess.Popen(argv, **kwargs, creationflags=flags | CREATE_SUSPENDED)
        job.attach(proc)
        attached = True
        _OWNED[result] = (intent, job, proc)
        check()
        resume_suspended_process(proc)
        return proc.pid
    except BaseException:
        if attached:
            # Keep the owned handle even if resume was ambiguous. The next
            # harvest may prove zero; do not drop a live tree on exception.
            atomic_json(fence, {**intent, "state": "REQUIRED", "termination_requested": True})
            job.terminate()
        else:
            try:
                if proc is not None:
                    proc.kill()  # owned, never resumed
                    proc.wait(timeout=5)
                    atomic_json(fence, {**intent, "state": "DRAINED", "active_processes": 0, "aborted": True})
            finally:
                job.close()
        raise


def drained(result: Path, launch_id: str | None, head: str, *,
            overdue: bool, has_result: bool) -> str:
    """Return LEGACY, DRAINED, ABORTED, ACTIVE or UNKNOWN.

    DRAINED and ABORTED prove zero; ABORTED cannot authorize publication.

    The owned handle is retained across turns, including failed termination
    and query calls. Never enumerate PIDs or terminate unrelated processes.
    """
    try:
        result = result.resolve()
        fence = result.with_suffix(".fence.json")
        if not fence.exists():
            return "UNKNOWN" if result in _OWNED else "LEGACY"
        record = _read(fence)
        if (not launch_id or record.get("launch_id") != launch_id or record.get("head") != head):
            return "UNKNOWN"
        if record.get("state") == "DRAINED" and type(record.get("active_processes")) is int and record["active_processes"] == 0:
            return "ABORTED" if record.get("aborted") is True else "DRAINED"
        entry = _OWNED.get(result)
        if not entry or record.get("state") != "REQUIRED":
            return "UNKNOWN"
        intent, job, proc = entry
        if any(record.get(key) != intent.get(key) for key in ("launch_id", "head", "worktree")):
            return "UNKNOWN"
        active = job.active_processes()
        aborted = record.get("termination_requested") is True
        if active:
            if overdue or proc.poll() is not None:
                aborted = True
                atomic_json(fence, {**intent, "state": "REQUIRED", "termination_requested": True})
                job.terminate()
                # TerminateJobObject can return before all processes exit.
                active = job.active_processes()
            if active:
                return "ACTIVE"
        # Persist proof before dropping the handle or allowing lease reuse.
        atomic_json(fence, {**intent, "state": "DRAINED", "active_processes": 0, "aborted": aborted})
        job.close()
        _OWNED.pop(result, None)
        return "ABORTED" if aborted else "DRAINED"
    except (OSError, ValueError, RuntimeError, TypeError):
        return "UNKNOWN"
