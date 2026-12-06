"""Measure fresh, exact-head local main-suite trials; no release authority.

Trial elapsed time includes clone provisioning, collection, execution and
verification. Keep the normal FULL updater sequential until qualification
and a reviewed activation change. No cached PASS can replace native tests.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
from statistics import median
import shutil
import sys
import time

from engineering import local_preflight_qualification as q
from project_orchestrator.execution_runtime import NativeWindowsRuntime, RuntimeRequest

COUNTS = (2, 4, 8, 12, 16, 19, 20)
REPETITIONS = 3


def select_configuration(pairs):
    """Select a repeatably faster count using matched, freshly measured pairs."""
    if not pairs:
        return {"state": "NO_QUALIFIED_CONFIGURATION", "workers": 1, "comparisons": []}
    keys = ("head_sha", "collection_sha256", "profile_sha256", "scope_sha256", "outcomes_sha256", "test_count")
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
                seconds = row.get("end_to_end_seconds")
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
                            "median_speedup": median(ratios), "stable": stable, "qualified": accepted})
    eligible = [row for row in comparisons if row["qualified"]]
    winner = min(eligible, key=lambda row: (row["median_seconds"], row["workers"])) if eligible else None
    return {"state": "CONFIGURATION_PROPOSED" if winner else "NO_QUALIFIED_CONFIGURATION",
            "workers": winner["workers"] if winner else 1,
            "comparisons": comparisons, "authority": "BENCHMARK_ONLY_NOT_RELEASE_EVIDENCE"}


def run_trial(head, count, scratch, timeout_seconds, *, progress=print):
    """Provision disposable independent clones from the exact local source."""
    if type(count) is not int or count not in (1, *COUNTS):
        raise ValueError("unsupported worker count")
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 3600:
        raise ValueError("invalid bounded trial deadline")
    root = q.validate_checkout(q.ROOT, head)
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
        shutil.rmtree(clones)
        guard()
        result.update(trial_id=scratch.name, end_to_end_seconds=round(time.monotonic() - started, 3))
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
    for count in counts:
        pairs[count] = []
        for i in range(REPETITIONS):
            arms = (1, count) if i % 2 == 0 else (count, 1)
            results = {}
            for arm in arms:
                progress(f"Candidate {count}, pair {i + 1}/{REPETITIONS}, running {arm} workers")
                remaining = int(deadline - time.monotonic())
                if remaining < 1:
                    raise RuntimeError("QUALIFICATION_SERIES_BUDGET_EXHAUSTED")
                results[arm] = run_trial(head, arm, scratch / f"n{count}p{i}w{arm}",
                                         min(timeout_seconds, remaining), progress=progress)
            pairs[count].append((results[1], results[count]))
    result = select_configuration(pairs)
    with (scratch / "selection.json").open("x", encoding="utf-8") as out:
        json.dump(result, out, indent=2, sort_keys=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--head", required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--count", type=int, action="append", required=True)
    parser.add_argument("--timeout", type=int, default=3600)
    parser.add_argument("--budget", type=int, required=True)
    parser.add_argument("--quiescent-session-verified", action="store_true",
                        help="Operator/agent has confirmed no active updater or development workload")
    args = parser.parse_args()
    if not args.quiescent_session_verified:
        parser.error("verify quiescence and fixture isolation before benchmarking")
    result = run_series(args.head, args.count, args.scratch, args.timeout,
                        budget_seconds=args.budget, progress=lambda msg: print(msg, flush=True))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
