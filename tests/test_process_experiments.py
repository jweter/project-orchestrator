from copy import deepcopy

import pytest

from project_orchestrator.process_experiments import activate, add_experiment, build_experiment, compare_matched_ci_trials, empty_store, evaluate, load_store, replace_experiment, write_store


def proposal():
    return {
        "repository": "jweter/project-orchestrator",
        "friction_type": "orchestration_control_failure",
        "evidence_refs": ["run-1", "run-2"],
        "proposed_mechanism": "repair recurring control failure",
        "verification_plan": ["reproduce", "test", "preflight", "CI"],
        "safety_boundaries": ["never weaken CI", "preserve Product Reality"],
    }


def test_build_requires_baseline_and_recurring_evidence():
    exp = build_experiment(proposal(), target_metrics=["failure_to_repair_seconds"], baseline_refs=["window-1"])
    assert exp["state"] == "BASELINE_READY"
    p = proposal(); p["evidence_refs"] = ["run-1"]
    with pytest.raises(ValueError, match="recurring"):
        build_experiment(p, target_metrics=["x"], baseline_refs=["window-1"])


def test_activation_requires_governed_change_and_verification_refs():
    exp = build_experiment(proposal(), target_metrics=["x"], baseline_refs=["baseline"])
    with pytest.raises(ValueError, match="verification_refs"):
        activate(exp, change_ref="pr-1", verification_refs=[])
    assert activate(exp, change_ref="pr-1", verification_refs=["preflight-green"])["state"] == "ACTIVE"


def test_keep_requires_measured_improvement_and_preserved_invariants():
    exp = activate(build_experiment(proposal(), target_metrics=["x"], baseline_refs=["baseline"]), change_ref="pr-1", verification_refs=["ci-green"])
    result = evaluate(exp, metric_results={"x": {"status": "MEASURED", "outcome": "IMPROVED"}}, post_change_refs=["window-2"], safety_invariants_passed=True)
    assert result["state"] == "KEEP"


def test_quality_regression_vetoes_improvement():
    exp = activate(build_experiment(proposal(), target_metrics=["x"], baseline_refs=["baseline"]), change_ref="pr-1", verification_refs=["ci-green"])
    result = evaluate(exp, metric_results={"x": {"status": "MEASURED", "outcome": "IMPROVED"}}, post_change_refs=["window-2"], safety_invariants_passed=False)
    assert result["state"] == "REJECT"


def test_unknown_and_missing_post_evidence_fail_closed():
    exp = activate(build_experiment(proposal(), target_metrics=["x"], baseline_refs=["baseline"]), change_ref="pr-1", verification_refs=["ci-green"])
    assert evaluate(exp, metric_results={"x": {"status": "UNKNOWN"}}, post_change_refs=["window-2"], safety_invariants_passed=True)["state"] == "INSUFFICIENT_DATA"
    assert evaluate(exp, metric_results={"x": {"status": "MEASURED", "outcome": "IMPROVED"}}, post_change_refs=[], safety_invariants_passed=True)["state"] == "INSUFFICIENT_DATA"


def test_merge_or_change_ref_alone_is_not_success():
    exp = activate(build_experiment(proposal(), target_metrics=["x"], baseline_refs=["baseline"]), change_ref="merged-pr-1", verification_refs=["ci-green"])
    result = evaluate(exp, metric_results={"x": {"status": "MEASURED", "outcome": "UNCHANGED"}}, post_change_refs=["window-2"], safety_invariants_passed=True)
    assert result["state"] == "REJECT"


def test_store_rejects_duplicate_experiment():
    exp = build_experiment(proposal(), target_metrics=["x"], baseline_refs=["baseline"])
    store = add_experiment(empty_store(), exp)
    with pytest.raises(ValueError, match="duplicate"):
        add_experiment(store, exp)



def test_store_round_trip_and_replace(tmp_path):
    path = tmp_path / "experiments.json"
    assert load_store(path) == empty_store()
    exp = build_experiment(proposal(), target_metrics=["x"], baseline_refs=["baseline"])
    store = add_experiment(empty_store(), exp)
    write_store(path, store)
    loaded = load_store(path)
    active = activate(exp, change_ref="pr-1", verification_refs=["ci-green"])
    replaced = replace_experiment(loaded, active)
    assert replaced["experiments"][0]["state"] == "ACTIVE"


def test_replace_rejects_unknown_experiment():
    exp = build_experiment(proposal(), target_metrics=["x"], baseline_refs=["baseline"])
    with pytest.raises(ValueError, match="unknown experiment_id"):
        replace_experiment(empty_store(), exp)


def test_build_carries_explicit_retention_contract():
    p = proposal()
    p["retention"] = {
        "mechanism": "reuse measured repair ordering",
        "applicability": {
            "path_prefixes": ["src/"],
            "failure_classes": ["QUALITY_FAILURE"],
        },
        "scope": "repository",
    }
    exp = build_experiment(p, target_metrics=["x"], baseline_refs=["baseline"])
    assert exp["retention"] == p["retention"]


def test_invalid_retention_contract_fails_closed():
    p = proposal()
    p["retention"] = {
        "mechanism": "reuse",
        "applicability": {},
        "scope": "repository",
    }
    with pytest.raises(ValueError, match="retention.applicability"):
        build_experiment(p, target_metrics=["x"], baseline_refs=["baseline"])


def matched_ci_evidence():
    repo = "jweter/project-orchestrator"
    def arm(run_id, head, elapsed, job):
        return {"state": "MEASURED", "head_sha": head, "run_id": run_id,
                "evidence_ref": f"https://github.com/{repo}/actions/runs/{run_id}/attempts/1",
                "workload_sha256": "c" * 64, "environment_sha256": "d" * 64,
                "elapsed_seconds": elapsed, "total_job_seconds": job}
    return {"schema_version": 1, "repository": repo, "baseline_head": "a" * 40,
            "candidate_head": "b" * 40,
            "pairs": [{"baseline": arm(i, "a" * 40, 600, 1200),
                       "candidate": arm(i + 10, "b" * 40, 300 + 10*i, 1100),
                       "match_evidence_ref": f"independent-match-{i}"} for i in range(1, 4)]}


def test_matched_ci_comparison_reports_paired_changes_without_accepting():
    result = compare_matched_ci_trials(matched_ci_evidence())
    assert result["state"] == "COMPARED"
    assert result["authority"] == "COMPARISON_ONLY"
    assert result["matching"] == "CALLER_ATTESTED"
    assert result["metric_results"]["ci_elapsed_seconds"]["candidate_median"] == 320
    assert result["metric_results"]["ci_elapsed_seconds"]["outcome"] == "IMPROVED"
    assert result["metric_results"]["ci_total_job_seconds"]["outcome"] == "IMPROVED"
    assert len(result["evidence_refs"]) == 9


def test_ci_comparison_surfaces_cost_regression_even_with_faster_wall_time():
    data = matched_ci_evidence()
    data["pairs"][0]["candidate"]["total_job_seconds"] = 1300
    metrics = compare_matched_ci_trials(data)["metric_results"]
    assert metrics["ci_elapsed_seconds"]["outcome"] == "IMPROVED"
    assert metrics["ci_total_job_seconds"]["outcome"] == "DEGRADED"
    # Existing acceptance logic still vetoes a measured regression.
    exp = activate(build_experiment(proposal(), target_metrics=list(metrics), baseline_refs=["baseline"]),
                   change_ref="pr-1", verification_refs=["verified"])
    assert evaluate(exp, metric_results=metrics, post_change_refs=["candidate"],
                    safety_invariants_passed=True)["state"] == "REJECT"


def test_ci_comparison_needs_three_pairs_and_consistent_improvement():
    data = matched_ci_evidence()
    few = deepcopy(data)
    few["pairs"].pop()
    result = compare_matched_ci_trials(few)
    assert result["state"] == "INSUFFICIENT_DATA"
    assert all(row["status"] == "UNKNOWN" for row in result["metric_results"].values())
    data["pairs"][0]["candidate"]["elapsed_seconds"] = 590
    assert compare_matched_ci_trials(data)["metric_results"]["ci_elapsed_seconds"]["outcome"] == "UNCHANGED"


@pytest.mark.parametrize("field,value", [
    ("head_sha", "f" * 40), ("state", "UNKNOWN"), ("run_id", 1),
    ("evidence_ref", "https://github.com/other/repo/actions/runs/11/attempts/1"),
    ("workload_sha256", "e" * 64), ("environment_sha256", "e" * 64),
    ("elapsed_seconds", 0), ("elapsed_seconds", float("nan")),
    ("total_job_seconds", True),
])
def test_ci_comparison_rejects_unmatched_or_invalid_trials(field, value):
    data = matched_ci_evidence()
    data["pairs"][0]["candidate"][field] = value
    with pytest.raises(ValueError):
        compare_matched_ci_trials(data)


def test_ci_comparison_rejects_missing_match_reference_and_mixed_contexts():
    data = matched_ci_evidence()
    del data["pairs"][0]["match_evidence_ref"]
    with pytest.raises(ValueError, match="matching evidence"):
        compare_matched_ci_trials(data)
    data = matched_ci_evidence()
    for arm in ("baseline", "candidate"):
        data["pairs"][0][arm]["environment_sha256"] = "e" * 64
    with pytest.raises(ValueError, match="mixed comparison"):
        compare_matched_ci_trials(data)


@pytest.mark.parametrize("seconds,outcome", [
    (95, "UNCHANGED"), (105, "UNCHANGED"), (94.999, "IMPROVED"), (105.001, "DEGRADED"),
])
def test_ci_comparison_respects_exact_tolerance_boundary(seconds, outcome):
    data = matched_ci_evidence()
    for pair in data["pairs"]:
        pair["baseline"]["elapsed_seconds"] = 100
        pair["candidate"]["elapsed_seconds"] = seconds
    assert compare_matched_ci_trials(data)["metric_results"]["ci_elapsed_seconds"]["outcome"] == outcome
