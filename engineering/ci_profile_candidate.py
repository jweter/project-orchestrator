"""Produce a timing-profile candidate from independent training and holdout runs.

Read-only; an offline test-work proxy is not a matched CI experiment or a grant.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
from fractions import Fraction
import json
from statistics import median

from engineering.ci_experiment_context import digest
from engineering.ci_profile_experiment import PROFILE, _blob, _descendant, _tree
from engineering.run_ci_shard import group_key, partition
from engineering.verify_ci_experiment import COUNT, ROOT, SPLIT, REPOSITORY, _time, verify_ci_run
from project_orchestrator.evidence_collector import UrllibArtifactDownloader
from project_orchestrator.github_evidence import UrllibGitHubTransport


def _modules(rows, *, empty=False):
    if not isinstance(rows, dict) or (not rows and not empty):
        raise ValueError("invalid timing modules")
    for name, row in rows.items():
        if (not isinstance(name, str) or not name or not isinstance(row, dict)
                or type(row.get("cases")) is not int or row["cases"] <= 0
                or type(row.get("milliseconds")) is not int or row["milliseconds"] < 0):
            raise ValueError("invalid timing module")
    return rows


def _measure(replay):
    if replay.get("state") != "REPLAY_VERIFIED" or replay.get("repository") != REPOSITORY:
        raise ValueError("native replay required")
    m = replay["measurements"]
    ids = m["collected"]
    if not isinstance(ids, list) or not all(isinstance(n, str) and n for n in ids) or len(set(ids)) != len(ids):
        raise ValueError("invalid collection")
    groups = Counter(group_key(n, SPLIT) for n in ids)
    modules = _modules(m["modules"])
    if groups != Counter({name: row["cases"] for name, row in modules.items()}):
        raise ValueError("timing coverage mismatch")
    start, end = _time(m["run_started_at"]), _time(m["run_completed_at"])
    if start >= end:
        raise ValueError("invalid run window")
    return ids, modules, start, end


def _fit(training):
    rates = {}
    for modules in training:
        for name, row in modules.items():
            rates.setdefault(name, []).append(Fraction(row["milliseconds"], row["cases"]))
    result = {}
    for name, values in sorted(rates.items()):
        if len(values) != len(training):
            continue
        cases = training[-1][name]["cases"]
        value = median(values) * cases
        ms = (value.numerator + value.denominator - 1) // value.denominator
        result[name] = {"cases": cases, "milliseconds": ms}
    return _modules(result)


def _loads(ids, actual, profile):
    shards = partition(ids, COUNT, profile, split_modules=SPLIT)
    if sorted(n for shard in shards for n in shard) != sorted(ids):
        raise ValueError("candidate does not preserve collection")
    return [sum(actual[g]["milliseconds"] for g in {group_key(n, SPLIT) for n in shard})
            for shard in shards]


def score_candidate(replays, current, *, now=None):
    if len(replays) != 3 or len({r["run_id"] for r in replays}) != 3:
        raise ValueError("two training runs and a distinct holdout run required")
    _modules(current, empty=True)
    measured = [_measure(r) for r in replays]
    as_of = now or datetime.now(timezone.utc)
    if (any(end > as_of or end < as_of - timedelta(days=7) for _, _, _, end in measured)
            or any(left[3] > right[2] for left, right in zip(measured, measured[1:]))):
        raise ValueError("runs must be recent, chronological and nonoverlapping")
    contexts = {r["context"].get("environment_sha256") for r in replays}
    if len(contexts) != 1 or None in contexts or any(
            r["context"].get("environment_metadata_complete") is not True for r in replays):
        return {"state": "INSUFFICIENT_COMPARABLE_ENVIRONMENT", "candidate": None,
                "authority": "PROPOSAL_ONLY"}
    candidate = _fit([row[1] for row in measured[:2]])
    ids, actual, _, _ = measured[-1]
    covered = sum(row["cases"] for name, row in actual.items() if name in candidate)
    old, new = _loads(ids, actual, current), _loads(ids, actual, candidate)
    improvement = (max(old) - max(new)) / max(old) * 100 if max(old) else 0
    # Exact integer comparison, not an optimistic fit or float threshold.
    eligible = (covered * 100 >= len(ids) * 90 and max(old) > 0
                and (max(old) - max(new)) * 100 > max(old) * 5
                and digest(candidate) != digest(current))
    provenance = [{"run_id": r["run_id"], "attempt": r["attempt"], "head_sha": r["head_sha"],
                   "base_sha": r["base_sha"], "checkout_sha": r["checkout_sha"],
                   "artifact_receipts": r["artifact_receipts"]} for r in replays]
    return {"state": "CANDIDATE_READY" if eligible else "NO_CANDIDATE",
            "authority": "PROPOSAL_ONLY", "classification": "OFFLINE_HOLDOUT_PROXY_NOT_WALL_TIME",
            "training_runs": provenance[:2], "holdout_run": provenance[-1],
            "holdout_test_count": len(ids), "covered_cases": covered,
            "current_loads_ms": old, "candidate_loads_ms": new,
            "holdout_proxy_improvement_percent": improvement,
            "current_profile_sha256": digest(current) if current else None,
            "candidate": {"schema": 1, "modules": candidate,
                          "source": {"training": provenance[:2], "holdout": provenance[-1]}}
                         if eligible else None}


def build_candidate(transport, downloader, base, specs, *, now=None):
    if len(specs) != 3 or len({row[0] for row in specs}) != 3:
        raise ValueError("three distinct exact run specifications required")
    tree = _tree(transport, base)
    current_data = json.loads(_blob(transport, base, tree, PROFILE))
    if current_data.get("schema") != 1:
        raise ValueError("invalid current profile schema")
    current = _modules(current_data.get("modules"), empty=True)
    if transport.get_json(f"{ROOT}/commits/main").get("sha") != base:
        raise ValueError("candidate base is not current main")
    replays = []
    for run, head, run_base, attempt in specs:
        _descendant(transport, run_base, base)
        replays.append(verify_ci_run(transport, downloader, run, head, run_base, attempt,
                                     include_measurements=True))
    result = score_candidate(replays, current, now=now)
    if transport.get_json(f"{ROOT}/commits/main").get("sha") != base:
        raise ValueError("main changed during candidate generation")
    return {**result, "base_sha": base, "allowed_path": PROFILE}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--run", nargs=4, action="append", required=True,
                        metavar=("ID", "HEAD", "BASE", "ATTEMPT"))
    args = parser.parse_args()
    transport = UrllibGitHubTransport.from_environment()
    specs = [(int(run), head, base, int(attempt)) for run, head, base, attempt in args.run]
    result = build_candidate(transport, UrllibArtifactDownloader(token=transport.token), args.base, specs)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
