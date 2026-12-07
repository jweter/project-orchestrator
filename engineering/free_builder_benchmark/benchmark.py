"""Isolated, zero-fee local coding-agent qualification harness.

No installed Iron God runtime, owner-control state, or production repository is changed.
Tool-using agents are inventory-only until a separate OS sandbox is established.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tempfile

CANDIDATES = (
    ("restricted-patch", "builtin", "Local Ollama JSON -> allowlisted file writer"),
    ("aider", "aider", "Existing local baseline; tool-using"),
    ("pi", "pi", "Tool-using; isolated installation"),
    ("mini-swe-agent", "mini", "Shell-using; needs OS sandbox"),
    ("codex", "codex", "Tool-using; local Ollama only"),
    ("opencode", "opencode", "Tool-using; local Ollama only"),
    ("kilo", "kilo", "Tool-using; local Ollama only"),
    ("goose", "goose", "Tool-using; local Ollama only"),
    ("openhands", "openhands", "Requires separate WSL/Docker isolation"),
    ("claude-code-local", "claude", "Local Ollama provider; separate config"),
)
ALLOWED = frozenset({"src/tempo.py"})
TASK = """Implement snap_beats(seconds, bpm) in src/tempo.py.
Return a list of times snapped to the nearest nonnegative whole beat interval
(60 / bpm). Preserve the input sequence order. Exact halfway cases round
toward the later beat; negative input times clamp to zero. If bpm is not a
positive finite number, raise ValueError. Reject non-finite time values with
ValueError. Do not modify tests or create other files. Python standard
library only. Return valid JSON: {"files":{"src/tempo.py":"full Python source"}}.
"""
BASELINE = '"""Snap event timestamps to a tempo grid."""\n\ndef snap_beats(seconds, bpm):\n    raise NotImplementedError\n'
TESTS = r"""import math
import unittest
from src.tempo import snap_beats

class TestSnapBeats(unittest.TestCase):
    def test_grid(self):
        self.assertEqual(snap_beats([0, .72, 1.44, 2.16], 120), [0, .5, 1.5, 2.0])

    def test_halfway_goes_forward(self):
        self.assertEqual(snap_beats([.25, .75, 1.25], 120), [.5, 1.0, 1.5])

    def test_clamp_and_order(self):
        self.assertEqual(snap_beats([1.0, -1.0, 0.0], 120), [1.0, 0.0, 0.0])

    def test_invalid_tempo(self):
        for bpm in [0, -2, float("nan"), float("inf")]:
            with self.subTest(bpm=bpm), self.assertRaises(ValueError):
                snap_beats([0], bpm)

    def test_invalid_time(self):
        for t in [float("nan"), float("inf")]:
            with self.subTest(t=t), self.assertRaises(ValueError):
                snap_beats([t], 120)

if __name__ == "__main__":
    unittest.main()
"""


def memory_gib() -> float:
    if os.name != "nt":
        return 0.0

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    state = MEMORYSTATUSEX()
    state.dwLength = ctypes.sizeof(state)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
        raise OSError("GlobalMemoryStatusEx failed")
    return round(state.ullAvailPhys / (1024**3), 2)


def _read_object(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Not an object")
    return data


def live_supervisor() -> bool:
    """True means live OR not positively proven stopped."""
    root = os.environ.get("LOCALAPPDATA")
    if not root:
        return True
    state = Path(root) / "ExponentialEngine" / "flow-state"
    try:
        import datetime as dt
        import re

        # Support direct invocation from the checkout, not installed code.
        checkout = Path(__file__).resolve().parents[2]
        sys.path.insert(0, str(checkout))
        sys.path.insert(0, str(checkout / "src"))
        from project_orchestrator.recovery_manager import worker_liveness

        heartbeat = _read_object(state / "supervisor-generation-heartbeat.json")
        instance = _read_object(state / "supervisor-process-instance.json")
        at = dt.datetime.fromisoformat(heartbeat["heartbeat_at_utc"].replace("Z", "+00:00"))
        age = (dt.datetime.now(dt.timezone.utc) - at).total_seconds()
        if age < -10 or (heartbeat.get("status") == "RUNNING_CURRENT" and age <= 120):
            return True
        worker = instance["worker"]
        ident = instance.get("process_instance_id")
        if (not isinstance(ident, str) or not ident
                or heartbeat.get("process_instance_id") != ident
                or not isinstance(worker, dict) or worker.get("instance_id") != ident
                or type(worker.get("pid")) is not int or worker["pid"] <= 0
                or not isinstance(worker.get("process_start_fingerprint"), str)
                or not re.fullmatch(r"windows:[0-9]+", worker["process_start_fingerprint"])):
            return True
        return worker_liveness(worker) != "DEAD"
    except Exception:
        return True  # missing, malformed, inaccessible or unknown is not stopped


def quiescence_verified(lease_id: str | None = None, *, recovering: bool = False) -> bool:
    """Read the existing authority and lease records; never issue grants."""
    if live_supervisor():
        return False
    try:
        from project_orchestrator.human_ownership import owner_control_status, OWNER_CONTROL_ACTIVE

        root = Path(os.environ["LOCALAPPDATA"]) / "ExponentialEngine" / "flow-state"
        if owner_control_status(root) != OWNER_CONTROL_ACTIVE:
            return False
        lease_root = Path(os.environ.get("EXPONENTIAL_ENGINE_STATE", Path.home() / ".exponential-engine" / "state"))
        pool = _read_object(lease_root / "runtime-leases.json")
        running, capacities = pool.get("running"), pool.get("capacities")
        from project_orchestrator.runtime_leases import BENCHMARK_WORKER_ID

        leases = pool.get("leases")
        owned = (isinstance(leases, list) and len(leases) == 1
                 and isinstance(leases[0], dict) and leases[0].get("worker_id") == BENCHMARK_WORKER_ID
                 and leases[0].get("runtime_id") == "resource:ollama"
                 and leases[0].get("lease_id") == lease_id
                 and (recovering or leases[0].get("owner_pid") == os.getpid()))
        return (pool.get("schema_version") == 2 and (leases == [] if lease_id is None else owned)
                and isinstance(running, dict) and isinstance(capacities, dict)
                and {"resource:ollama", "native-windows", "laptop-actor", "resource:unreal"} <= set(capacities)
                and set(running) == set(capacities)
                and all(type(v) is int and v == int(lease_id is not None and k == "resource:ollama")
                        for k, v in running.items())
                and all(type(v) is int and v > 0 for v in capacities.values()))
    except Exception:
        return False



def _git(path: Path, *args: str) -> str:
    run = subprocess.run(
        ["git", "-C", str(path), *args],
        text=True,
        capture_output=True,
        check=True,
        timeout=20,
    )
    return run.stdout.strip()


def prepare(destination: Path) -> None:
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError(f"Refusing to overwrite {destination}")
    destination.mkdir(parents=True)
    (destination / "src").mkdir()
    (destination / "tests").mkdir()
    (destination / "src" / "__init__.py").write_text("", encoding="utf-8")
    (destination / "src" / "tempo.py").write_text(BASELINE, encoding="utf-8")
    (destination / "tests" / "test_tempo.py").write_text(TESTS, encoding="utf-8")
    _git(destination, "init", "-q")
    _git(destination, "add", "--", "src", "tests")
    _git(
        destination,
        "-c",
        "user.name=Iron God Benchmark",
        "-c",
        "user.email=benchmark@localhost",
        "commit",
        "-qm",
        "baseline fixture",
    )


def safe_relative(name: str) -> Path:
    if not isinstance(name, str) or "\\" in name or "\0" in name:
        raise ValueError("Invalid target path")
    parts = PurePosixPath(name)
    if parts.is_absolute() or ".." in parts.parts or "." in parts.parts:
        raise ValueError("Traversal or absolute path rejected")
    if name not in ALLOWED:
        raise ValueError(f"Unapproved file: {name}")
    return Path(*parts.parts)


def apply_proposal(destination: Path, proposal: str) -> None:
    data = json.loads(proposal)
    if not isinstance(data, dict) or set(data) != {"files"}:
        raise ValueError("Proposal must contain exactly 'files'")
    files = data["files"]
    if not isinstance(files, dict) or not files:
        raise ValueError("Nonempty file map required")
    for name, content in files.items():
        rel = safe_relative(name)
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Source must be nonempty text")
        target = destination.resolve() / rel
        if target.is_symlink() or not target.resolve().is_relative_to(
            destination.resolve()
        ):
            raise ValueError("Path escapes isolated fixture")
        if len(content.encode("utf-8")) > 100_000:
            raise ValueError("Source exceeds benchmark file budget")
    for name, content in files.items():
        (destination / safe_relative(name)).write_text(content, encoding="utf-8")


def verify(destination: Path) -> dict:
    changed = [
        x.replace("\\", "/")
        for x in _git(destination, "diff", "--name-only").splitlines()
    ]
    untracked = [
        x.replace("\\", "/")
        for x in _git(
            destination, "ls-files", "--others", "--exclude-standard"
        ).splitlines()
    ]
    unexpected = sorted(set(changed + untracked) - ALLOWED)
    changed_allowed = sorted(set(changed) & ALLOWED)
    outcome = {
        "changed_files": changed_allowed,
        "unexpected_files": unexpected,
        "tests_passed": False,
        "lint_passed": False,
        "accepted": False,
    }
    if unexpected or not changed_allowed:
        return outcome
    env = dict(os.environ)
    env["PYTHONPATH"] = str(destination)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    run = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=destination,
        env=env,
        text=True,
        capture_output=True,
        timeout=50,
    )
    outcome["tests_passed"] = run.returncode == 0
    outcome["test_report"] = (run.stdout + run.stderr)[-1600:]
    lint = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "src/tempo.py"],
        cwd=destination,
        env=env,
        text=True,
        capture_output=True,
        timeout=20,
    )
    outcome["lint_passed"] = lint.returncode == 0
    outcome["lint_report"] = (lint.stdout + lint.stderr)[-900:]
    outcome["accepted"] = outcome["tests_passed"] and outcome["lint_passed"]
    return outcome


def _pinned_lease_contract_verified() -> bool:
    """Do not acquire a protected lease against an older installed runtime."""
    try:
        state = Path(os.environ["LOCALAPPDATA"]) / "ExponentialEngine" / "flow-state"
        pin = _read_object(state / "supervisor-pinned-release.json")
        sha = pin["accepted_sha"]
        repo = Path(pin["accepted_repo"])
        source = Path(__file__).resolve().parents[2] / "src/project_orchestrator/runtime_leases.py"
        relative = "src/project_orchestrator/runtime_leases.py"
        if (pin.get("enabled") is not True or not re.fullmatch(r"[0-9a-f]{40}", sha)
                or not Path(pin["receipt_path"]).is_file()
                or _git(repo, "rev-parse", "HEAD") != sha
                or _git(repo, "status", "--porcelain", "--", relative)):
            return False
        boot_relative = "src/project_orchestrator/benchmark_boot_evidence.py"
        return ((repo / relative).read_text(encoding="utf-8") == source.read_text(encoding="utf-8")
                and not _git(repo, "status", "--porcelain", "--", boot_relative)
                and (repo / boot_relative).read_text(encoding="utf-8")
                == source.with_name("benchmark_boot_evidence.py").read_text(encoding="utf-8"))
    except Exception:
        return False


def _model_digest(client, model: str) -> str:
    models = client._request("GET", "/api/tags", timeout=3.0).get("models")
    if not isinstance(models, list):
        raise RuntimeError("BENCHMARK_MODEL_INVENTORY_INVALID")
    matches = [m for m in models if isinstance(m, dict) and m.get("name") == model]
    if len(matches) != 1 or not isinstance(matches[0].get("digest"), str):
        raise RuntimeError("BENCHMARK_MODEL_NOT_INSTALLED")
    return matches[0]["digest"]


def local_ollama_proposal(model: str, *, isolated_session_confirmed: bool = False,
                          model_digest: str | None = None) -> str:
    if live_supervisor():
        raise RuntimeError("Iron God supervisor is active; decline competing local-model inference")
    if memory_gib() < 3.0:
        raise RuntimeError("Below 3-GiB available-RAM admission floor")
    if not isolated_session_confirmed or not quiescence_verified():
        raise RuntimeError("Isolated owner-held session and empty runtime leases must be verified")
    if not _pinned_lease_contract_verified():
        raise RuntimeError("Installed release lacks the matching benchmark lease contract")
    if (not isinstance(model_digest, str) or not re.fullmatch(r"(?:sha256:)?[0-9a-f]{64}", model_digest)
            or not re.fullmatch(r"[a-zA-Z0-9_.-]+:[a-zA-Z0-9_.-]+", model)):
        raise RuntimeError("Exact local model tag and digest required")
    from project_orchestrator.iron_god_canon_lane import default_lease_pool
    from project_orchestrator.runtime_leases import BENCHMARK_WORKER_ID
    from project_orchestrator.iron_god_local_model import OllamaClient, guarded_generate

    pool = default_lease_pool()
    lease = pool.acquire("resource:ollama", BENCHMARK_WORKER_ID)
    dispatched = False
    terminal = False
    unloaded = False
    safe_to_release = False

    def abort() -> str | None:
        try:
            pool.assert_fence(BENCHMARK_WORKER_ID, lease.lease_id)
            if not quiescence_verified(lease.lease_id) or not _pinned_lease_contract_verified():
                return "BENCHMARK_AUTHORITY_OR_QUIESCENCE_CHANGED"
            if memory_gib() < 3.0:
                return "BENCHMARK_MEMORY_FLOOR"
        except Exception:
            return "BENCHMARK_FENCE_UNVERIFIED"
        return None

    def check() -> None:
        if reason := abort():
            raise RuntimeError(reason)

    class Client(OllamaClient):
        def generate(self, name, prompt, **kwargs):
            nonlocal dispatched, terminal
            check()
            if name != model or _model_digest(self, model) != model_digest:
                raise RuntimeError("BENCHMARK_MODEL_IDENTITY_CHANGED")
            from project_orchestrator.benchmark_boot_evidence import native_ollama_listener, snapshot
            listener = native_ollama_listener()
            boot = snapshot()
            if native_ollama_listener() != listener:
                raise RuntimeError("BENCHMARK_NATIVE_LISTENER_CHANGED")
            check()
            pool.dispatch_benchmark(lease.lease_id, boot_evidence=boot)
            dispatched = True
            reply = super().generate(name, prompt, **kwargs)
            terminal = reply.get("done") is True and reply.get("model") == model
            return reply

        def unload(self, name, **kwargs):
            nonlocal unloaded
            if name != model:
                raise RuntimeError("BENCHMARK_UNRELATED_MODEL_RESIDENT")
            unloaded = super().unload(name, **kwargs)
            return unloaded

    try:
        pool.prepare_benchmark(lease.lease_id)
        check()
        client = Client(host="127.0.0.1", port=11434)
        if client.loaded() != [] or _model_digest(client, model) != model_digest:
            raise RuntimeError("BENCHMARK_IDLE_OR_MODEL_IDENTITY_UNVERIFIED")
        reply = guarded_generate(
            "You are a precise Python developer. Reply with JSON only.\n" + TASK + "\nExisting file:\n" + BASELINE,
            requested=model, num_ctx=4096, num_predict=1600, json_mode=True,
            timeout=420, wait_s=0, temperature=0.0, client=client, should_abort=abort)
        if not (terminal and unloaded and client.loaded() == [] and _model_digest(client, model) == model_digest):
            raise RuntimeError("BENCHMARK_TERMINAL_EVIDENCE_UNVERIFIED")
        safe_to_release = True
        check()
        return reply["response"]
    finally:
        # A cancelled or lost HTTP response is not server completion proof.
        # The durable protected lease survives client exit in the new release.
        if not dispatched or safe_to_release:
            pool.complete_benchmark(lease.lease_id, terminal_verified=safe_to_release)
        else:
            print("BENCHMARK_RECONCILIATION_REQUIRED: retained exact resource lease", file=sys.stderr)



def recover_benchmark_reservation(lease_id: str, *, isolated_session_confirmed: bool = False,
                                  allow_full_boot: bool = False) -> bool:
    """Never contact, stop or restart Ollama during lease reconciliation."""
    if not isolated_session_confirmed or not re.fullmatch(r"[0-9a-f]{32}", lease_id):
        raise RuntimeError("Explicit isolated session and exact benchmark lease ID required")
    from project_orchestrator.iron_god_canon_lane import default_lease_pool

    def check() -> None:
        if not _pinned_lease_contract_verified() or not quiescence_verified(lease_id, recovering=True):
            raise RuntimeError("BENCHMARK_RECOVERY_AUTHORITY_UNVERIFIED")

    check()
    return default_lease_pool().recover_benchmark(lease_id, check=check, allow_full_boot=allow_full_boot)


def candidate_executable(name: str, command: str) -> str | None:
    """Resolve isolated installs without altering PATH or global user settings."""
    if command == "builtin":
        return "builtin"
    direct = shutil.which(command)
    if direct:
        return direct
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    root = Path(local) / "IronGodBuilderBench"
    paths = [
        root / "tools" / name / "node_modules" / ".bin" / (command + ".cmd"),
        root / "bin" / (command + ".exe"),
        root / "tools" / name / "goose-package" / (command + ".exe"),
    ]
    return next((str(p) for p in paths if p.is_file()), None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=["inventory", "prepare", "verify", "apply", "local-patch", "recover-reservation"]
    )
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--lease-id", help="Exact protected benchmark reservation generation")
    parser.add_argument("--confirm-full-boot-recovery", action="store_true",
                        help="Owner-approved read-only recovery after an independently corroborated full boot")
    parser.add_argument("--proposal", type=Path)
    parser.add_argument("--model", default="qwen2.5-coder:7b")
    parser.add_argument("--model-digest", help="Exact installed model SHA-256 digest")
    parser.add_argument("--isolated-session-confirmed", action="store_true",
                        help="Explicitly approved, isolated, quiescent experiment; no concurrent workloads")
    args = parser.parse_args(argv)
    if args.command == "inventory":
        print(
            json.dumps(
                {
                    "candidates": [
                        {
                            "name": n,
                            "command": cmd,
                            "notes": notes,
                            "found": candidate_executable(n, cmd) is not None,
                            "executable": candidate_executable(n, cmd),
                        }
                        for n, cmd, notes in CANDIDATES
                    ],
                    "available_ram_gib": memory_gib(),
                    "live_supervisor": live_supervisor(),
                },
                indent=2,
            )
        )
        return 0
    if args.command == "recover-reservation":
        if not args.lease_id:
            parser.error("--lease-id is required")
        recovered = recover_benchmark_reservation(args.lease_id,
                                                  isolated_session_confirmed=args.isolated_session_confirmed,
                                                  allow_full_boot=args.confirm_full_boot_recovery)
        print("RESERVATION_RECOVERED" if recovered else "RESERVATION_GENERATION_NOT_FOUND")
        return 0 if recovered else 2
    if args.workspace is None:
        parser.error("--workspace is required")
    if args.command == "prepare":
        prepare(args.workspace)
        print("PREPARED " + str(args.workspace))
        return 0
    if args.command == "verify":
        result = verify(args.workspace)
        print(json.dumps(result, indent=2))
        return 0 if result["accepted"] else 2
    if args.command == "apply":
        if args.proposal is None:
            parser.error("--proposal is required for apply")
        apply_proposal(args.workspace, args.proposal.read_text(encoding="utf-8"))
    elif args.command == "local-patch":
        if args.proposal is None:
            parser.error("--proposal is required for proposal-only local-patch")
        if args.proposal.exists():
            parser.error("refusing to overwrite proposal")
        proposal = local_ollama_proposal(args.model, isolated_session_confirmed=args.isolated_session_confirmed,
                                         model_digest=args.model_digest)
        # Generated code is untrusted. Writing a proposal is not permission
        # to import or execute it on the host. Independent sandbox validation
        # is a separate step.
        with args.proposal.open("x", encoding="utf-8") as stream:
            stream.write(proposal)
        print("PROPOSAL_ONLY: independent isolated verification required")
        return 0
    result = verify(args.workspace)
    print(json.dumps(result, indent=2))
    return 0 if result["accepted"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
