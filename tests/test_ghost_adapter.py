import io
from pathlib import Path
import pytest
from project_orchestrator.ghost_adapter import build_argv, validate_result
from project_orchestrator.runner_registry import default_runner_registry

def test_command_is_local_and_never_auto_approves(tmp_path):
    exe = tmp_path / "ghost.exe"
    assert build_argv(exe, "qwen3:8b", "fix test") == [
        str(exe), "--mode", "auto", "--json", "--model", "ollama:qwen3:8b", "fix test"]
    for model in ("anthropic:claude", "", "--yes", "qwen3;bad"):
        with pytest.raises(ValueError):
            build_argv(exe, model, "fix test")
    with pytest.raises(ValueError):
        build_argv(exe, "qwen3:8b", "--yes")

def test_terminal_event_required():
    good = b'{"session":"s","kind":"started"}\n{"session":"s","kind":"ended","ok":true}\n'
    assert validate_result(io.BytesIO(good), 0) == "s"
    for data, rc in [(good,1),(good.splitlines()[0],0),(good.replace(b"true",b"false"),0),
                     (good.replace(b'"session":"s","kind":"ended"',b'"session":"x","kind":"ended"'),0),
                     (b"x"*65537,0),(good+b"{}\n",0)]:
        with pytest.raises(ValueError):
            validate_result(io.BytesIO(data),rc)

def test_ghost_not_selectable():
    with pytest.raises(RuntimeError,match="NO_ELIGIBLE_RUNNER"):
        default_runner_registry(probe_external=False).select({"ghost"})

def test_direct_dispatch_is_blocked(tmp_path):
    from scripts.autonomous_slice_builder import run_builder
    with pytest.raises(RuntimeError,match="GHOST_ACTIVATION_GATES_UNVERIFIED"):
        run_builder(tmp_path,"fix test","ghost-ollama")

def test_permission_request_is_not_success():
    data = b'{"session":"s","kind":"started"}\n{"session":"s","kind":"ask"}\n{"session":"s","kind":"ended","ok":true}\n'
    with pytest.raises(ValueError,match="permission"):
        validate_result(io.BytesIO(data),0)
