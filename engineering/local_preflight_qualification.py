"""Read-only qualification harness for full native main-suite parallelism.

Use disposable independent same-head clones. Never emit GREEN FULL release
evidence, alter an installed release, or launch from the normal updater.
The five separate controller/resident proof files remain in native preflight.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from threading import Event, Lock
import time

from engineering.ci_experiment_context import digest
from engineering.run_ci_shard import load_profile, partition, verify
from project_orchestrator.execution_runtime import NativeWindowsRuntime, RuntimeRequest
from project_orchestrator.iron_god_worktree_cleanup import _free_ram_gib

ROOT = Path(__file__).resolve().parents[1]
PROFILE = "engineering/fixtures/ci-timing-profile.json"
SPLIT = frozenset({"tests/test_iron_god_product_lane.py"})
IGNORES = (
    "tests/test_iron_god_complete_loop_proof.py",
    "tests/test_iron_god_orchestration_caller.py",
    "tests/test_iron_god_orchestration_caller_product_reality_blocking.py",
    "tests/test_iron_god_worker_authorization_boundary.py",
    "tests/test_rdi001_resident_dispatch_e2e_proof.py",
)
MAX_WORKERS = 20
RAM_RESERVE_GIB = 2.0
INITIAL_WORKER_RAM_GIB = 0.5
DISK_RESERVE_GIB = 5.0


def _git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True, timeout=20).strip()


def validate_checkout(root, head):
    root = root.resolve(strict=True)
    if (Path(_git(root, "rev-parse", "--show-toplevel")).resolve() != root
            or Path(_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
            != root / ".git"
            or not (root / ".git").is_dir()
            or _git(root, "rev-parse", "HEAD") != head
            or _git(root, "status", "--porcelain", "--untracked-files=all")):
        raise ValueError("qualification requires a clean independent exact-head clone")
    return root


def worker_limit(cpu_count, available_ram_gib):
    """Conservative admission estimate, not a measured optimal worker count."""
    if (type(cpu_count) is not int or cpu_count < 1 or available_ram_gib is None
            or not 0 <= available_ram_gib < float("inf")):
        return 0
    return max(0, min(MAX_WORKERS, cpu_count,
                      int((available_ram_gib - RAM_RESERVE_GIB) / INITIAL_WORKER_RAM_GIB)))


def _disjoint(paths):
    return all(left != right and left not in right.parents and right not in left.parents
               for i, left in enumerate(paths) for right in paths[i + 1:])


def _resources(paths):
    ram = _free_ram_gib()
    disk = min(shutil.disk_usage(path).free / 2**30 for path in paths)
    if ram is None or ram < RAM_RESERVE_GIB or disk < DISK_RESERVE_GIB:
        raise RuntimeError("QUALIFICATION_RESOURCE_RESERVE_UNAVAILABLE")
    return ram, disk


def outcome_digest(receipts, ids):
    outcomes = {}
    for path in sorted(receipts.glob("shard-*.json")):
        row = json.loads(path.read_text(encoding="utf-8"))
        observed = row.get("outcomes")
        if not isinstance(observed, dict) or set(observed) != set(row["selected"]):
            raise ValueError("missing per-case outcomes")
        for node, events in observed.items():
            if (node in outcomes or not isinstance(events, list) or not events
                    or any(not isinstance(event, list) or len(event) != 3
                           or event[0] not in {"setup", "call", "teardown"}
                           or event[1] not in {"passed", "skipped", "failed"}
                           or type(event[2]) is not bool for event in events)):
                raise ValueError("invalid per-case outcome")
            outcomes[node] = events
    if set(outcomes) != set(ids):
        raise ValueError("incomplete outcome evidence")
    return digest(outcomes)


def qualify(reference, workers, scratch, head, timeout_seconds, *, progress=print):
    """Run the same main-suite scope on isolated clones, with fresh exact coverage.

    The caller must arrange a quiescent qualification session and audit the
    suite for machine-global fixtures before scaling. No promotion authority.
    """
    if os.name != "nt":
        raise RuntimeError("Windows qualification required")
    if (not isinstance(head, str) or not re.fullmatch(r"[a-f0-9]{40}", head)
            or type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 3600
            or not 1 <= len(workers) <= MAX_WORKERS):
        raise ValueError("invalid exact head, worker count or bounded deadline")
    validate_checkout(ROOT, head)
    reference = validate_checkout(reference, head)
    workers = [validate_checkout(path, head) for path in workers]
    scratch = scratch.resolve()
    roots = [reference, *workers]
    if not _disjoint([*roots, scratch]) or not _disjoint([ROOT.resolve(), scratch]):
        raise ValueError("reference, workers and fresh scratch must be disjoint")
    ram, disk = _resources([*roots, scratch.parent])
    limit = worker_limit(os.cpu_count(), ram)
    if len(workers) > limit:
        raise RuntimeError(f"QUALIFICATION_WORKER_LIMIT:{limit}")
    profile_path = reference / PROFILE
    profile = load_profile(profile_path)
    if not profile:
        raise ValueError("measured assignment profile required")
    for path in workers:
        if (path / PROFILE).read_bytes() != profile_path.read_bytes():
            raise ValueError("worker assignment profile differs")
    scratch.mkdir(exist_ok=False)
    started = time.monotonic()
    deadline = started + timeout_seconds
    cancelled = Event()
    lock = Lock()
    resource_minima = {"available_ram_gib": ram, "free_disk_gib": disk}
    # Each child has its own temp directory and owned Windows process tree.
    # The supervisor's existing Job Object fence cancels descendants on failure.
    def check():
        if cancelled.is_set() or time.monotonic() >= deadline:
            raise RuntimeError("QUALIFICATION_CANCELLED_OR_DEADLINE")
        with lock:
            ram_now, disk_now = _resources([*roots, scratch])
            resource_minima["available_ram_gib"] = min(resource_minima["available_ram_gib"], ram_now)
            resource_minima["free_disk_gib"] = min(resource_minima["free_disk_gib"], disk_now)

    def execute(root, name, args):
        check()
        local = scratch / name
        local.mkdir()
        tmp = local / "tmp"
        tmp.mkdir()
        env = {"PYTHONPATH": str(root / "src"), "TEMP": str(tmp), "TMP": str(tmp),
               "PYTHONUNBUFFERED": "1"}
        command = (sys.executable, "-m", "engineering.run_ci_shard", *args,
                   "--basetemp", str(local / "pytest"), *(f"--ignore={p}" for p in IGNORES))
        result = NativeWindowsRuntime().execute_supervised(
            RuntimeRequest(command, root, env, max(1, int(deadline - time.monotonic()))),
            check, interval=1.0)
        # Private diagnostic streams, never print raw test output or secrets.
        (local / "stdout.log").write_text(result.stdout, encoding="utf-8")
        (local / "stderr.log").write_text(result.stderr, encoding="utf-8")
        if result.returncode:
            raise RuntimeError(f"QUALIFICATION_CHECK_FAILED:{name}:{result.returncode}")

    receipts = scratch / "receipts"
    receipts.mkdir()
    collection = scratch / "reference.json"
    progress("Collecting independent native main-suite reference")
    execute(reference, "reference", ("collect-reference", "--output", str(collection)))
    ids = json.loads(collection.read_text(encoding="utf-8"))
    if (not isinstance(ids, list) or not ids or any(not isinstance(node, str) for node in ids)
            or ids != sorted(set(ids))):
        raise ValueError("invalid independent reference collection")
    assigned = partition(ids, len(workers), profile, split_modules=SPLIT)
    progress(f"Collected {len(ids)} tests; launching {len(workers)} isolated shards")
    completed_cases = 0
    worker_elapsed = {}

    def shard(index):
        try:
            worker_started = time.monotonic()
            execute(workers[index], f"w{index}", (
                "run", "--count", str(len(workers)), "--index", str(index),
                "--receipt", str(receipts / f"shard-{index}.json"),
                "--profile", str(workers[index] / PROFILE), "--capture-outcomes",
                *(flag for module in sorted(SPLIT) for flag in ("--split-module", module))))
            return index, time.monotonic() - worker_started
        except BaseException:
            cancelled.set()
            raise

    with ThreadPoolExecutor(max_workers=len(workers)) as pool:
        futures = [pool.submit(shard, index) for index in range(len(workers))]
        try:
            for finished, future in enumerate(as_completed(futures), 1):
                index, seconds = future.result()
                worker_elapsed[index] = seconds
                completed_cases += len(assigned[index])
                progress(f"Shard {index} exited successfully; "
                         f"{finished}/{len(workers)} shards, "
                         f"{completed_cases}/{len(ids)} assigned cases pending aggregate verification, "
                         f"{time.monotonic() - started:.1f}s elapsed")
        except BaseException:
            cancelled.set()
            for future in futures:
                future.cancel()
            raise
    check()
    total = verify(receipts, len(workers), profile, split_modules=SPLIT, expected_collection=ids)
    for path in roots:
        validate_checkout(path, head)
    check()
    result = {"schema_version": 1, "state": "MAIN_SUITE_QUALIFIED",
              "authority": "BENCHMARK_ONLY_NOT_RELEASE_EVIDENCE", "head_sha": head,
              "workers": len(workers), "test_count": total,
              "collection_sha256": digest(ids), "profile_sha256": digest(profile),
              "outcomes_sha256": outcome_digest(receipts, ids),
              "scope_sha256": digest({"ignore": IGNORES, "split": sorted(SPLIT)}),
              "elapsed_seconds": round(time.monotonic() - started, 3),
              "resource_minima": resource_minima,
              "initial_worker_limit": limit, "separate_native_proofs_run": False,
              "worker_elapsed_seconds": [round(worker_elapsed[i], 3) for i in range(len(workers))],
              "single_worker_seconds": round(worker_elapsed[0], 3) if len(workers) == 1 else None}
    with (scratch / "qualification.json").open("x", encoding="utf-8") as out:
        json.dump(result, out, indent=2, sort_keys=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--head", required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--worker", type=Path, action="append", required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=3600)
    args = parser.parse_args()
    result = qualify(args.reference, args.worker, args.scratch, args.head, args.timeout,
                     progress=lambda msg: print(msg, flush=True))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
