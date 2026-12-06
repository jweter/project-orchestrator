"""Measure fresh, exact-head local main-suite trials; no release authority.

Trial elapsed time includes clone provisioning, collection, execution and
verification. Keep the normal FULL updater sequential until qualification
and a reviewed activation change. No cached PASS can replace native tests.
"""
from __future__ import annotations

import argparse
import hashlib
from importlib import metadata
import json
import math
import os
from pathlib import Path
import platform
import re
from statistics import median
import shutil
import stat
import subprocess
import sys
import time

from engineering import local_preflight_qualification as q
from engineering.ci_experiment_context import digest
from engineering.local_preflight_config import QUALIFIED_CONFIG
from project_orchestrator.execution_runtime import NativeWindowsRuntime, RuntimeRequest
from project_orchestrator.state_io import atomic_json

COUNTS = (2, 4, 8, 12, 16, 19, 20)
REPETITIONS = 3
CONTEXT_PATHS = (
    "tests", "pyproject.toml", "conftest.py", "pytest.ini", "setup.cfg", "tox.ini",
    "engineering/run_ci_shard.py", "engineering/local_preflight_qualification.py",
    "engineering/local_preflight_benchmark.py", "engineering/preflight.py",
    "engineering/fixtures/ci-timing-profile.json", "engineering/ci_experiment_context.py",
    "src/project_orchestrator/windows_process_job.py", "src/project_orchestrator/execution_runtime.py",
)


def context_sha256(root):
    tree = subprocess.check_output(["git", "ls-tree", "-r", "-z", "HEAD", "--", *CONTEXT_PATHS],
                                   cwd=root, timeout=20)
    if not tree:
        raise ValueError("missing qualification inputs")
    packages = sorted({(dist.metadata["Name"].lower(), dist.version)
                       for dist in metadata.distributions() if dist.metadata.get("Name")})
    return digest({"tracked_inputs": hashlib.sha256(tree).hexdigest(),
                   "python": sys.version, "platform": platform.platform(),
                   "processor": platform.processor(), "cpus": os.cpu_count(),
                   "packages": packages})


def native_command(root, head, argv, scratch, timeout, config):
    """Select the reviewed mode before launch, or retain the original native command.

    No failed parallel run can fall back to an apparent successful update.
    """
    if config is None or os.name != "nt":
        return argv
    if (not isinstance(config, dict) or config.get("workers") not in COUNTS
            or any(not isinstance(config.get(key), str) or not re.fullmatch(r"[a-f0-9]{64}", config[key])
                   for key in ("context_sha256", "outcomes_sha256"))
            or not isinstance(config.get("evidence_ref"), str) or not config["evidence_ref"]
            or timeout <= 15
            or argv[1:4] != ["-m", "pytest", "-q"]
            or argv[4:5] != ["--basetemp"]
            or argv[6:] != [f"--ignore={path}" for path in q.IGNORES]):
        return argv
    try:
        q.validate_checkout(root, head)
        if context_sha256(root) != config["context_sha256"]:
            return argv
        ram, _ = q._resources([root, scratch.parent])
        if q.worker_limit(os.cpu_count(), ram) < config["workers"]:
            return argv
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return argv
    return [sys.executable, "-m", "engineering.local_preflight_benchmark", "--native-trial",
            "--head", head, "--scratch", str(scratch), "--count", str(config["workers"]),
            "--timeout", str(timeout - 10), "--expected-context", config["context_sha256"],
            "--expected-outcomes", config["outcomes_sha256"]]


def select_configuration(pairs):
    """Select a repeatably faster count using matched, freshly measured pairs."""
    if not pairs:
        return {"state": "NO_QUALIFIED_CONFIGURATION", "workers": 1, "comparisons": []}
    keys = ("head_sha", "context_sha256", "collection_sha256", "profile_sha256",
            "scope_sha256", "outcomes_sha256", "test_count")
    identity = None
    comparisons = []
    seen = set()
    for count, trials in sorted(pairs.items()):
        if count not in COUNTS or len(trials) != REPETITIONS:
            raise ValueError("three matched pairs required per supported worker count")
        baseline, candidate = [], []
        for left, right in trials:
            for row, workers, times in ((left, 1, baseline), (right, count, candidate)):
                trial_id = row.get("trial_id")
                # Compare the candidate including all preparation overhead to
                # the one-shard test process itself, excluding baseline clone
                # and independent collection costs. This is conservative.
                seconds = row.get("single_worker_seconds" if workers == 1 else "end_to_end_seconds")
                if (not isinstance(trial_id, str) or not trial_id or trial_id in seen
                        or row.get("state") != "MAIN_SUITE_QUALIFIED"
                        or row.get("authority") != "BENCHMARK_ONLY_NOT_RELEASE_EVIDENCE"
                        or row.get("workers") != workers
                        or type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0):
                    raise ValueError("invalid or reused qualified trial")
                observed = tuple(row.get(key) for key in keys)
                if any(value is None for value in observed) or observed != (identity or observed):
                    raise ValueError("matched trial identity mismatch")
                identity = observed
                resources = row.get("resource_minima", {})
                ram, disk = resources.get("available_ram_gib"), resources.get("free_disk_gib")
                if (type(ram) not in (int, float) or not math.isfinite(ram) or ram < q.RAM_RESERVE_GIB
                        or type(disk) not in (int, float) or not math.isfinite(disk) or disk < q.DISK_RESERVE_GIB):
                    raise ValueError("trial did not preserve resource reserves")
                seen.add(trial_id)
                times.append(seconds)
        ratios = [b / c for b, c in zip(baseline, candidate)]
        # Every paired observation must improve by at least 5%; reject unstable
        # candidate timings (range > 25% of median).
        stable = max(candidate) - min(candidate) <= 0.25 * median(candidate)
        accepted = stable and min(ratios) >= 1 / 0.95
        comparisons.append({"workers": count, "baseline_seconds": baseline,
                            "candidate_seconds": candidate, "median_seconds": median(candidate),
                            "median_speedup": median(ratios), "stable": stable, "qualified": accepted,
                            "baseline_measure": "ONE_SHARD_PROCESS_ONLY",
                            "candidate_measure": "END_TO_END"})
    eligible = [row for row in comparisons if row["qualified"]]
    winner = min(eligible, key=lambda row: (row["median_seconds"], row["workers"])) if eligible else None
    return {"state": "CONFIGURATION_PROPOSED" if winner else "NO_QUALIFIED_CONFIGURATION",
            "workers": winner["workers"] if winner else 1,
            "comparisons": comparisons, "context": dict(zip(keys, identity)),
            "authority": "BENCHMARK_ONLY_NOT_RELEASE_EVIDENCE"}


def run_trial(head, count, scratch, timeout_seconds, *, progress=print):
    """Provision disposable independent clones from the exact local source."""
    if type(count) is not int or count not in (1, *COUNTS):
        raise ValueError("unsupported worker count")
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 3600:
        raise ValueError("invalid bounded trial deadline")
    root = q.validate_checkout(q.ROOT, head)
    context = context_sha256(root)
    scratch = scratch.resolve()
    if not q._disjoint([root, scratch]):
        raise ValueError("trial scratch must be outside source checkout")
    ram, disk = q._resources([root, scratch.parent])
    if count > q.worker_limit(os.cpu_count(), ram):
        raise RuntimeError("QUALIFICATION_WORKER_LIMIT")
    scratch.mkdir(exist_ok=False)
    clones = scratch / "c"
    clones.mkdir()
    started = time.monotonic()
    deadline = started + timeout_seconds
    roots = [clones / "r", *(clones / f"w{i}" for i in range(count))]
    minima = {"available_ram_gib": ram, "free_disk_gib": disk}

    def guard():
        if time.monotonic() >= deadline:
            raise RuntimeError("QUALIFICATION_DEADLINE")
        current_ram, current_disk = q._resources([root, scratch])
        minima["available_ram_gib"] = min(minima["available_ram_gib"], current_ram)
        minima["free_disk_gib"] = min(minima["free_disk_gib"], current_disk)
    try:
        for path in roots:
            guard()
            # --no-local prohibits hardlinks/alternates even when source and
            # destination share a volume. Clone only from this local checkout.
            result = NativeWindowsRuntime().execute_supervised(
                RuntimeRequest(("git", "clone", "--no-local", "--depth", "1", "--no-tags",
                                "--", str(root), str(path)), scratch,
                               timeout_seconds=max(1, int(deadline - time.monotonic()))), guard)
            if result.returncode:
                raise RuntimeError("QUALIFICATION_CLONE_FAILED")
            q.validate_checkout(path, head)
        result = q.qualify(roots[0], roots[1:], scratch / "e", head,
                           max(1, int(deadline - time.monotonic())), progress=progress)
        guard()
        # Remove only clones this trial created. Evidence and private logs stay.
        def remove_readonly(function, path, exc):
            # Git pack files are intentionally read-only on Windows. Only
            # retry removal of regular files inside our own clone directory.
            owned = Path(path)
            info = owned.lstat()
            if (not isinstance(exc, PermissionError) or not stat.S_ISREG(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or clones.resolve() not in owned.resolve().parents):
                raise exc
            owned.chmod(info.st_mode | stat.S_IWRITE)
            function(path)

        shutil.rmtree(clones, onexc=remove_readonly)
        guard()
        q.validate_checkout(root, head)
        if context_sha256(root) != context:
            raise ValueError("qualification context changed during trial")
        result.update(trial_id=scratch.name, context_sha256=context,
                      end_to_end_seconds=round(time.monotonic() - started, 3))
        for key, value in minima.items():
            result["resource_minima"][key] = min(value, result["resource_minima"][key])
        with (scratch / "trial.json").open("x", encoding="utf-8") as out:
            json.dump(result, out, indent=2, sort_keys=True)
        return result
    except BaseException:
        # Keep failure evidence and disposable clone paths for inspection.
        # Never remove unrelated folders, reset a release, or synthesize PASS.
        progress(f"Trial failed; private diagnostics retained in {scratch}")
        raise


def run_series(head, counts, scratch, timeout_seconds, *, budget_seconds, progress=print):
    if not counts or len(set(counts)) != len(counts) or any(c not in COUNTS for c in counts):
        raise ValueError("distinct supported candidate counts required")
    if type(budget_seconds) is not int or not 1 <= budget_seconds <= 21600:
        raise ValueError("explicit series budget of at most six hours required")
    deadline = time.monotonic() + budget_seconds
    scratch = scratch.resolve()
    if not q._disjoint([q.ROOT.resolve(), scratch]):
        raise ValueError("series scratch must be outside source checkout")
    scratch.mkdir(exist_ok=False)
    pairs = {}
    skipped = []
    completed = {}
    current = None

    def journal(status, reason=None):
        atomic_json(scratch / "series-progress.json", {
            "status": status, "head_sha": head, "requested_counts": list(counts),
            "completed_pairs": dict(completed), "skipped_counts": list(skipped),
            "current_trial": current, "reason": reason,
            "authority": "BENCHMARK_ONLY_NOT_RELEASE_EVIDENCE",
            "activation_authorized": False,
        })

    journal("RUNNING")
    try:
        for count in counts:
            ram, disk = q._resources([q.ROOT, scratch])
            limit = q.worker_limit(os.cpu_count(), ram)
            if count > limit:
                skipped.append({"workers": count, "reason": "RESOURCE_ADMISSION_LIMIT",
                                "estimated_limit": limit, "available_ram_gib": ram,
                                "free_disk_gib": disk})
                progress(f"Candidate {count} not admitted (current resource limit {limit})")
                journal("RUNNING")
                continue
            pairs[count] = []
            for i in range(REPETITIONS):
                arms = (1, count) if i % 2 == 0 else (count, 1)
                results = {}
                for arm in arms:
                    current = {"candidate": count, "pair": i + 1, "workers": arm}
                    journal("RUNNING")
                    progress(f"Candidate {count}, pair {i + 1}/{REPETITIONS}, running {arm} workers")
                    remaining = int(deadline - time.monotonic())
                    if remaining < 1:
                        raise RuntimeError("QUALIFICATION_SERIES_BUDGET_EXHAUSTED")
                    results[arm] = run_trial(head, arm, scratch / f"n{count}p{i}w{arm}",
                                             min(timeout_seconds, remaining), progress=progress)
                pairs[count].append((results[1], results[count]))
                completed[str(count)] = len(pairs[count])
                current = None
                journal("RUNNING")
        result = select_configuration(pairs)
        result.update(requested_counts=list(counts), skipped_counts=skipped,
                      measured_counts=list(pairs), activation_authorized=False,
                      authority="BENCHMARK_ONLY_NOT_RELEASE_EVIDENCE")
        with (scratch / "selection.json").open("x", encoding="utf-8") as out:
            json.dump(result, out, indent=2, sort_keys=True)
    except BaseException as exc:
        # Preserve matched-pair progress even if the next trial is not safe.
        # A failed or interrupted series never publishes a selection.
        journal("INCOMPLETE", type(exc).__name__)
        raise
    journal("COMPLETE_WITH_SKIPS" if skipped else "COMPLETE")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--head", required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--count", type=int, action="append", required=True)
    parser.add_argument("--timeout", type=int, default=3600)
    parser.add_argument("--budget", type=int)
    parser.add_argument("--native-trial", action="store_true")
    parser.add_argument("--expected-context")
    parser.add_argument("--expected-outcomes")
    parser.add_argument("--quiescent-session-verified", action="store_true",
                        help="Operator/agent has confirmed no active updater or development workload")
    args = parser.parse_args()
    def progress(msg):
        print(msg, flush=True)
    if args.native_trial:
        config = QUALIFIED_CONFIG
        if (config is None or args.count != [config["workers"]]
                or args.expected_context != config["context_sha256"]
                or args.expected_outcomes != config["outcomes_sha256"]
                or context_sha256(q.ROOT) != args.expected_context):
            parser.error("reviewed native qualification does not match")
        result = run_trial(args.head, args.count[0], args.scratch, args.timeout, progress=progress)
        if (result["context_sha256"] != args.expected_context
                or result["outcomes_sha256"] != args.expected_outcomes):
            raise RuntimeError("NATIVE_PARALLEL_OUTCOME_OR_CONTEXT_DRIFT")
    else:
        if not args.quiescent_session_verified or args.budget is None:
            parser.error("verify quiescence and fixture isolation; supply a bounded budget")
        result = run_series(args.head, args.count, args.scratch, args.timeout,
                            budget_seconds=args.budget, progress=progress)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
