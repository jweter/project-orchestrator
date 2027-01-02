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
