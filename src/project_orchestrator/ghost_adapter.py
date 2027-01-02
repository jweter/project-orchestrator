"""Ghost CLI contract only. No production execution authority is granted."""
import json
import re
from pathlib import Path
from typing import BinaryIO

def build_argv(executable: Path, model: str, task: str) -> list[str]:
    if not executable.is_absolute() or executable.name.lower() not in {"ghost", "ghost.exe"}:
        raise ValueError("absolute Ghost executable required")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*(?::[A-Za-z0-9][A-Za-z0-9._-]*)?", model) or model.startswith(("anthropic:", "openai:")):
        raise ValueError("local Ollama model name required")
    if not task.strip() or task.lstrip().startswith("-") or "\x00" in task:
        raise ValueError("invalid task")
    return [str(executable), "--mode", "auto", "--json", "--model", "ollama:"+model, task]

def validate_result(stream: BinaryIO, returncode: int) -> str:
    """Validate bounded JSONL evidence; success is not independent acceptance."""
    session = None
    ended = False
    total = 0
    while True:
        line = stream.readline(65537)
        if not line:
            break
        total += len(line)
        if len(line) > 65536 or total > 4*1024*1024 or ended:
            raise ValueError("invalid event stream bounds or trailing event")
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("invalid Ghost event") from exc
        if not isinstance(event, dict) or not isinstance(event.get("session"), str) or not event["session"] or not isinstance(event.get("kind"), str):
            raise ValueError("invalid event identity")
        if session is None:
            if event["kind"] != "started":
                raise ValueError("missing start event")
            session = event["session"]
        if event["session"] != session:
            raise ValueError("mixed sessions")
        if event["kind"] == "ask":
            raise ValueError("permission request requires separate authorization")
        if event["kind"] == "ended":
            if event.get("ok") is not True:
                raise ValueError("Ghost reported failure")
            ended = True
    if not ended or returncode != 0 or session is None:
        raise ValueError("missing successful terminal evidence")
    return session

def verify_provenance(*, executable: Path, approved_executable: Path,
                      approved_sha256: str, model: str, approved_model: str,
                      workspace: Path, approved_workspace: Path,
                      expected_head: str) -> None:
    """Preflight only: approvals must originate from trusted controller state."""
    import hashlib
    import os
    import subprocess
    build_argv(executable, model, "provenance check")
    if model != approved_model:
        raise ValueError("model not approved")
    if not re.fullmatch(r"[0-9a-f]{64}", approved_sha256):
        raise ValueError("invalid approved digest")
    if not re.fullmatch(r"[0-9a-f]{40}", expected_head):
        raise ValueError("invalid expected head")
    try:
        if executable.resolve(strict=True) != approved_executable.resolve(strict=True):
            raise ValueError("executable path mismatch")
        if not executable.is_file():
            raise ValueError("not an executable file")
        with executable.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != approved_sha256:
                raise ValueError("executable digest mismatch")
        root = workspace.resolve(strict=True)
        if root != approved_workspace.resolve(strict=True):
            raise ValueError("workspace mismatch")
        env = {k:v for k,v in os.environ.items() if not k.upper().startswith("GIT_")}
        def git(*args):
            return subprocess.check_output(["git","-C",str(root),*args],
                env=env, text=True, stderr=subprocess.PIPE, timeout=10).strip()
        if Path(git("rev-parse","--show-toplevel")).resolve(strict=True) != root:
            raise ValueError("workspace is not repository root")
        if git("rev-parse","--verify","HEAD") != expected_head:
            raise ValueError("workspace head mismatch")
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("provenance unavailable") from exc
