"""Deterministic runner registry for Azathoth Foundry task dispatch."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Iterable, Mapping
import json, os, shutil, subprocess

@dataclass(frozen=True)
class RunnerManifest:
    runner_id: str
    capabilities: frozenset[str]
    max_concurrency: int = 1
    priority: int = 100
    enabled: bool = True

    def __post_init__(self):
        if not self.runner_id.strip():
            raise ValueError("runner_id required")
        if self.max_concurrency < 1:
            raise ValueError("max_concurrency must be positive")
        if not self.capabilities:
            raise ValueError("capabilities required")

class RunnerRegistry:
    """Select runners by explicit task requirements; never infer hidden capability."""

    def __init__(self, manifests: Iterable[RunnerManifest]):
        items=list(manifests)
        ids=[m.runner_id for m in items]
        if len(ids)!=len(set(ids)):
            raise ValueError("duplicate runner_id")
        self._manifests={m.runner_id:m for m in items}

    def eligible(self, requirements: Iterable[str], running: Mapping[str,int]|None=None)->list[RunnerManifest]:
        required=frozenset(requirements)
        if not required:
            raise ValueError("task runner requirements required")
        running=running or {}
        return sorted(
            (m for m in self._manifests.values()
             if m.enabled and required <= m.capabilities
             and running.get(m.runner_id,0) < m.max_concurrency),
            key=lambda m:(m.priority,m.runner_id),
        )

    def select(self, requirements: Iterable[str], running: Mapping[str,int]|None=None)->RunnerManifest:
        candidates=self.eligible(requirements,running)
        if not candidates:
            raise RuntimeError("NO_ELIGIBLE_RUNNER")
        return candidates[0]

def claude_code_healthy(timeout_seconds:int=10)->bool:
    """Check installed/authenticated CLI state without consuming a model turn."""
    if not shutil.which("claude"):
        return False
    try:
        probe=subprocess.run(
            ["claude","auth","status"],
            text=True,capture_output=True,timeout=timeout_seconds,check=False,
        )
    except (OSError,subprocess.TimeoutExpired):
        return False
    if probe.returncode != 0:
        return False
    try:
        status=json.loads(probe.stdout)
    except (TypeError,ValueError):
        return False
    return status.get("loggedIn") is True

def claude_code_authorized()->bool:
    """Claude is opt-in: authentication/health never grants spending authority."""
    return os.environ.get("AZATHOTH_ENABLE_CLAUDE","").strip().lower() in {"1","true","yes","on"}

def default_runner_registry(*,probe_external:bool=True)->RunnerRegistry:
    claude_enabled=claude_code_authorized() and claude_code_healthy() if probe_external else False
    return RunnerRegistry([
        # Multiple Aider workers may overlap Git/worktree/test/preflight stages.
        # Actual Ollama inference is still serialized by autonomous_slice_builder's
        # exclusive local Ollama lock, so this raises pipeline parallelism without
        # oversubscribing the scarce model server.
        RunnerManifest("aider-ollama",frozenset({"code","local","windows","offline"}),3,30),
        RunnerManifest("ghost-ollama",frozenset({"code","local","windows","ghost"}),1,40,False),
        RunnerManifest("codex",frozenset({"code","review"}),2,10,False),
        RunnerManifest("claude-code",frozenset({"code","review","local","windows","offline"}),3,20,claude_enabled),
    ])

DEFAULT_RUNNERS=default_runner_registry()
