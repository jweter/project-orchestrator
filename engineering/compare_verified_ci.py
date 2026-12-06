"""Read-only Fix_It comparison and decision preview from native CI evidence.

Only unchanged test inputs and the reviewed base's CI harness are eligible.
Independent safety/quality acceptance and persistence remain separate gates.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

from engineering.verify_ci_experiment import REPOSITORY, ROOT, verify_ci_run
from project_orchestrator.evidence_collector import UrllibArtifactDownloader
from project_orchestrator.github_evidence import UrllibGitHubTransport
from project_orchestrator.process_experiments import compare_matched_ci_trials, evaluate
from project_orchestrator.self_improvement import _utc, collect_ci_latency_events

INPUTS = frozenset({"tests", "pyproject.toml", "conftest.py", "pytest.ini", "setup.cfg", "tox.ini"})
HARNESS = frozenset({".github/workflows/ci.yml", "engineering/run_ci_shard.py",
                     "engineering/ci_experiment_context.py"})
METRICS = {"ci_elapsed_seconds", "ci_total_job_seconds"}


def _sha(value, length=40):
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None


def _tree(transport, commit):
    if not _sha(commit):
        raise ValueError("exact commit SHA required")
    row = transport.get_json(f"{ROOT}/commits/{commit}")
    tree = row.get("commit", {}).get("tree", {}).get("sha")
    if row.get("sha") != commit or not _sha(tree):
        raise ValueError("commit tree identity mismatch")
    payload = transport.get_json(f"{ROOT}/git/trees/{tree}?recursive=1")
    if payload.get("sha") != tree or payload.get("truncated") is not False or not isinstance(payload.get("tree"), list):
        raise ValueError("incomplete GitHub tree")
    result = {}
    for entry in payload["tree"]:
        path = entry.get("path")
        if (not isinstance(path, str) or not path or path in result
                or any(part in ("", ".", "..") for part in path.split("/"))
                or not _sha(entry.get("sha"))):
            raise ValueError("invalid tree entry")
        result[path] = entry
    return result


def input_digest(tree):
    """Reconstruct git ls-tree -r -z for the tracked test/config paths."""
    records = []
    for path, row in tree.items():
        if path not in INPUTS and not path.startswith("tests/"):
            continue
        if row.get("type") == "tree":
            continue
        mode, kind = row.get("mode"), row.get("type")
        if (kind != "blob" or mode not in {"100644", "100755"}
                or not _sha(row.get("sha")) or not path.isascii()
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in path)):
            raise ValueError("unsupported tracked test input entry")
        records.append((path.encode("utf-8"), f"{mode} {kind} {row['sha']}\t{path}\0".encode("utf-8")))
    if not records:
        raise ValueError("missing tracked test inputs")
    return hashlib.sha256(b"".join(record for _, record in sorted(records))).hexdigest()


def _harness(tree):
    result = {}
    for path in HARNESS:
        row = tree.get(path, {})
        if row.get("type") != "blob" or row.get("mode") not in {"100644", "100755"} or not _sha(row.get("sha")):
            raise ValueError("missing reviewed CI harness file")
        result[path] = (row["mode"], row["sha"])
    return result


def inspect_run(transport, downloader, run_id, head, base, attempt=1):
    replay = verify_ci_run(transport, downloader, run_id, head, base, attempt)
    actual = _tree(transport, replay["checkout_sha"])
    control = _tree(transport, base)
    observed = input_digest(actual)
    if observed != replay["context"]["tracked_test_inputs_sha256"]:
        raise ValueError("tracked test input digest disagrees with GitHub tree")
    # The supplied exact base is not itself proof of independent approval.
    actual_harness = _harness(actual)
    harness_matches = HARNESS <= control.keys() and actual_harness == _harness(control)
    inputs_match = observed == input_digest(control)
    context = replay["context"]
    return {**replay, "tracked_inputs_verified": True,
            "base_test_inputs_match": inputs_match, "base_harness_matches": harness_matches,
            "comparison_eligible": inputs_match and harness_matches
            and context.get("environment_metadata_complete") is True
            and _sha(context.get("environment_sha256"), 64),
            "authority": "OBSERVATION_ONLY"}


def preview_decision(transport, downloader, experiment, request, *, now=None,
                     expected_assignment_profiles=None, expected_trial_order=None):
    """Re-fetch evidence and use the existing decision function without writing stores.

    Matching means identical observed context, not identical CPU load or proof
    that production code cannot affect test semantics. Safety stays UNKNOWN:
    this command never manufactures independent approval.
    """
    if (experiment.get("repository") != REPOSITORY or experiment.get("friction_type") != "ci_latency"
            or experiment.get("state") not in {"ACTIVE", "MEASURING"}
            or set(experiment.get("target_metrics", [])) != METRICS):
        raise ValueError("active CI experiment with both metrics required")
    if request.get("schema_version") != 1 or request.get("repository") != REPOSITORY:
        raise ValueError("invalid experiment request")
    base, baseline, candidate = (request.get(key) for key in ("base_sha", "baseline_head", "candidate_head"))
    if not all(_sha(sha) for sha in (base, baseline, candidate)) or len({base, baseline, candidate}) != 3:
        raise ValueError("distinct exact base and arm heads required")
    if experiment.get("change_ref") != f"https://github.com/{REPOSITORY}/commit/{candidate}":
        raise ValueError("candidate does not match activated experiment")
    if expected_assignment_profiles is not None and (
            not isinstance(expected_assignment_profiles, dict)
            or set(expected_assignment_profiles) != {"baseline", "candidate"}
            or any(value is not None and not _sha(value, 64) for value in expected_assignment_profiles.values())):
        raise ValueError("invalid expected assignment profiles")
    pairs = request.get("pairs")
    if not isinstance(pairs, list) or not 3 <= len(pairs) <= 5:
        raise ValueError("three to five trial pairs required")
    ids, specs, baseline_refs = set(), [], set()
    for pair in pairs:
        arms = {}
        for name, head in (("baseline", baseline), ("candidate", candidate)):
            arm = pair[name]
            run, attempt = arm["run_id"], arm["attempt"]
            if type(run) is not int or run <= 0 or run in ids or type(attempt) is not int or attempt <= 0:
                raise ValueError("distinct positive run IDs and exact attempts required")
            ids.add(run)
            arms[name] = (run, head, attempt)
            if name == "baseline":
                baseline_refs.add(f"https://github.com/{REPOSITORY}/actions/runs/{run}/attempts/{attempt}")
        specs.append(arms)
    if set(experiment.get("baseline_refs", [])) != baseline_refs:
        raise ValueError("baseline trials do not match registered experiment")
    # The experiment must reference a base still on main's ancestry.
    ancestry = transport.get_json(f"{ROOT}/compare/{base}...main")
    if (ancestry.get("base_commit", {}).get("sha") != base
            or ancestry.get("merge_base_commit", {}).get("sha") != base
            or ancestry.get("status") not in {"identical", "ahead"}
            or ancestry.get("behind_by") != 0):
        raise ValueError("experiment base is not on main ancestry")
    if expected_trial_order is not None and (
            len(expected_trial_order) != len(specs)
            or any(order not in (["baseline", "candidate"], ["candidate", "baseline"])
                   for order in expected_trial_order)):
        raise ValueError("invalid expected trial order")
    evidence_pairs = []
    blockers = []
    refs = []
    observed = collect_ci_latency_events(transport, REPOSITORY, sorted(ids), now=now)
    timings = {row["run_id"]: row for row in observed["observations"]}
    for arms in specs:
        pair = {}
        artifacts = []
        for name, (run, head, attempt) in arms.items():
            replay = inspect_run(transport, downloader, run, head, base, attempt)
            refs.append(replay["evidence_ref"])
            if expected_assignment_profiles is not None and (
                    "assignment_profile_sha256" not in replay
                    or replay["assignment_profile_sha256"] != expected_assignment_profiles[name]):
                blockers.append({"run_id": run, "reason": "ASSIGNMENT_PROFILE_MISMATCH"})
                continue
            row = timings.get(run, {})
            if (not replay["comparison_eligible"] or row.get("state") != "MEASURED"
                    or row.get("head_sha") != head or row.get("evidence_ref") != replay["evidence_ref"]):
                blockers.append({"run_id": run, "reason": "CONTEXT_OR_TIMING_UNVERIFIED"})
                continue
            pair[name] = {**row, "workload_sha256": replay["context"]["workload_sha256"],
                          "environment_sha256": replay["context"]["environment_sha256"]}
            artifacts.extend(f"https://github.com/{REPOSITORY}/actions/runs/{run}/artifacts/{a['id']}"
                             for a in replay["artifact_receipts"])
        if len(pair) == 2:
            pair["match_evidence_ref"] = "native-replay:" + hashlib.sha256(
                json.dumps(sorted(artifacts)).encode()).hexdigest()
            evidence_pairs.append(pair)
            refs.extend(artifacts)
    if expected_trial_order is not None:
        # Use freshly retrieved run windows, not the request's claimed order.
        previous_end = None
        for arms, order in zip(specs, expected_trial_order):
            for name in order:
                run = arms[name][0]
                row = timings.get(run, {})
                try:
                    start, end = _utc(row.get("run_started_at")), _utc(row.get("run_completed_at"))
                    if start >= end or (previous_end is not None and start < previous_end):
                        raise ValueError("overlap or order mismatch")
                except (ValueError, TypeError):
                    blockers.append({"run_id": run, "reason": "TRIAL_ORDER_OR_WINDOW_UNVERIFIED"})
                    continue
                previous_end = end
    comparison = None
    if not blockers:
        contexts = {(arm["workload_sha256"], arm["environment_sha256"])
                    for pair in evidence_pairs for name in ("baseline", "candidate") for arm in (pair[name],)}
        if len(contexts) != 1:
            blockers.append({"reason": "OBSERVED_CONTEXT_MISMATCH"})
        else:
            comparison = compare_matched_ci_trials({"schema_version": 1, "repository": REPOSITORY,
                "baseline_head": baseline, "candidate_head": candidate, "pairs": evidence_pairs})
            comparison = {**comparison, "matching": "NATIVE_CONTEXT_EQUAL_ONLY"}
    # An independent reviewer must still establish safety and approve retention.
    decision = evaluate(experiment, metric_results=comparison["metric_results"] if comparison else {},
                        post_change_refs=refs, safety_invariants_passed=None)
    return {"authority": "PREVIEW_ONLY", "comparison": comparison, "blockers": blockers,
            "decision_preview": decision, "safety": "UNKNOWN", "evidence_refs": sorted(set(refs))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    inspect = sub.add_parser("inspect")
    inspect.add_argument("--run", type=int, required=True)
    inspect.add_argument("--head", required=True)
    inspect.add_argument("--base", required=True)
    inspect.add_argument("--attempt", type=int, default=1)
    preview = sub.add_parser("preview")
    preview.add_argument("experiment", type=Path)
    preview.add_argument("request", type=Path)
    args = parser.parse_args()
    transport = UrllibGitHubTransport.from_environment()
    downloader = UrllibArtifactDownloader(token=transport.token)
    if args.command == "inspect":
        result = inspect_run(transport, downloader, args.run, args.head, args.base, args.attempt)
    else:
        result = preview_decision(transport, downloader,
            json.loads(args.experiment.read_text(encoding="utf-8")),
            json.loads(args.request.read_text(encoding="utf-8")))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
