from datetime import datetime, timezone

import pytest

from project_orchestrator.self_improvement import (
    build_fix_it_ci_plan, build_self_improvement_proposals, collect_ci_experiment_trials, collect_ci_latency_events,
)


def memory():
    return {
        "schema_version": 1,
        "entries": [{
            "project": "portfolio",
            "repository": "jweter/project-orchestrator",
            "source_type": "governance",
            "source_ref": "project-orchestrator#29",
            "symptom": "branch orchestration wrote directly to main",
            "root_cause": "branch promotion path was established too late",
            "fix": "require branch before mutation",
            "verification": "later PRs followed branch-first promotion",
            "regression_protection": "branch-first repository mutation guard",
            "residual_risk": "connector permission is not authority",
            "evidence_state": "VERIFIED",
        }],
    }


def store():
    metrics = {
        key: {"status": "UNKNOWN"}
        for key in (
            "pr_creation_to_green_seconds","failure_to_repair_seconds","merge_cycle_seconds",
            "blocked_waiting_seconds","ci_failure_count","ci_repeat_failure_count",
            "preflight_failures_prevented_count","roadmap_slices_completed_count",
            "product_reality_debt_created_count","product_reality_debt_resolved_count",
            "cross_repo_incident_count","autonomous_intervention_count","jeremy_required_intervention_count",
        )
    }
    return {"schema_version": 1, "windows": []}


def event(ref, friction="branch_reconciliation_friction", state="VERIFIED"):
    return {
        "repository": "jweter/project-orchestrator",
        "friction_type": friction,
        "evidence_ref": ref,
        "summary": "stale valuable branches require repeated manual reconciliation",
        "evidence_state": state,
    }


def test_requires_recurrence_before_proposing_self_improvement():
    result = build_self_improvement_proposals(memory(), store(), [event("run-1")])
    assert result["proposal_count"] == 0


def test_recurring_verified_friction_produces_bounded_proposal():
    result = build_self_improvement_proposals(memory(), store(), [event("run-1"), event("run-2")])
    proposal = result["proposals"][0]
    assert proposal["friction_type"] == "branch_reconciliation_friction"
    assert proposal["recurrence_count"] == 2
    assert proposal["predicted_roi"] == "UNKNOWN"
    assert proposal["predicted_time_saved"] == "UNKNOWN"
    assert result["execution_authority"] == "PROPOSAL_ONLY"


def test_unverified_events_do_not_count():
    result = build_self_improvement_proposals(
        memory(), store(), [event("run-1"), event("run-2", state="UNVERIFIED")]
    )
    assert result["proposal_count"] == 0


def test_deduplicates_repeated_evidence_refs():
    result = build_self_improvement_proposals(memory(), store(), [event("run-1"), event("run-1")])
    assert result["proposal_count"] == 0


def test_rejects_unknown_friction_class():
    with pytest.raises(ValueError, match="unsupported friction_type"):
        build_self_improvement_proposals(memory(), store(), [event("x", friction="magic")])


def test_requires_minimum_recurrence_at_least_two():
    with pytest.raises(ValueError, match="minimum_recurrence"):
        build_self_improvement_proposals(memory(), store(), [], minimum_recurrence=1)


CI_REPO = "jweter/project-orchestrator"
NOW = datetime(2026, 12, 6, 5, tzinfo=timezone.utc)


class CiTransport:
    def __init__(self, *, run_changes=None, job_changes=None, incomplete=False):
        self.run_changes = run_changes or {}
        self.job_changes = job_changes or {}
        self.incomplete = incomplete
        self.paths = []

    def get_json(self, path):
        self.paths.append(path)
        run_id = int(path.split("/runs/")[1].split("/")[0])
        run = {"id": run_id, "repository": {"full_name": CI_REPO}, "name": "CI",
               "event": "pull_request", "status": "completed", "conclusion": "success",
               "head_sha": "a" * 40, "run_attempt": 2,
               "run_started_at": "2026-12-06T03:00:00Z", "updated_at": "2026-12-06T03:10:00Z"}
        run.update(self.run_changes)
        if "/jobs?" not in path:
            return run
        job = {"id": run_id * 100, "run_id": run_id, "run_attempt": 2,
               "head_sha": "a" * 40, "name": "test", "status": "completed", "conclusion": "success",
               "started_at": "2026-12-06T03:00:10Z", "completed_at": "2026-12-06T03:09:50Z"}
        job.update(self.job_changes)
        return {"total_count": 2 if self.incomplete else 1, "jobs": [job]}


def test_fix_it_observes_recurrence_and_builds_existing_governed_proposal():
    transport = CiTransport()
    result = build_fix_it_ci_plan(memory(), store(), transport, CI_REPO, [1, 2, 1], now=NOW)
    assert result["fix_it_stage"] == "DESIGN"
    assert result["execution_authority"] == "PROPOSAL_ONLY"
    proposal = result["proposals"][0]
    assert proposal["friction_type"] == "ci_latency"
    assert proposal["recurrence_count"] == 2
    assert proposal["predicted_time_saved"] == "UNKNOWN"
    assert all(row["elapsed_seconds"] == 600 and row["total_job_seconds"] == 580
               for row in result["ci_evidence"]["observations"])
    assert len(transport.paths) == 4
    assert transport.paths[1].endswith("/attempts/2/jobs?per_page=100")


@pytest.mark.parametrize("transport", [
    CiTransport(run_changes={"conclusion": "failure"}),
    CiTransport(run_changes={"repository": {"full_name": "other/repo"}}),
    CiTransport(run_changes={"updated_at": "2026-11-01T03:10:00Z"}),
    CiTransport(run_changes={"updated_at": "2026-12-07T03:10:00Z"}),
    CiTransport(run_changes={"run_started_at": "2026-12-06T03:00:00"}),
    CiTransport(job_changes={"head_sha": "b" * 40}),
    CiTransport(job_changes={"run_attempt": 1}),
    CiTransport(job_changes={"conclusion": "cancelled"}),
    CiTransport(incomplete=True),
])
def test_fix_it_does_not_promote_unverified_evidence(transport):
    result = build_fix_it_ci_plan(memory(), store(), transport, CI_REPO, [1, 2], now=NOW)
    assert result["fix_it_stage"] == "OBSERVE"
    assert result["proposal_count"] == 0
    assert all(row["state"] != "MEASURED" for row in result["ci_evidence"]["observations"])


def test_fix_it_deduplicates_and_does_not_propose_when_target_met():
    assert build_fix_it_ci_plan(memory(), store(), CiTransport(), CI_REPO, [1, 1], now=NOW)["proposal_count"] == 0
    result = build_fix_it_ci_plan(memory(), store(), CiTransport(), CI_REPO, [1, 2], target_seconds=600, now=NOW)
    assert result["proposal_count"] == 0
    assert all(row["state"] == "MEASURED" for row in result["ci_evidence"]["observations"])
    with pytest.raises(ValueError, match="outside"):
        collect_ci_latency_events(CiTransport(), "outside/repo", [1], now=NOW)


def trial_request():
    def arm(run_id):
        return {"run_id": run_id, "attempt": 2, "workload_sha256": "c" * 64,
                "environment_sha256": "d" * 64, "elapsed_seconds": 1, "total_job_seconds": 1}
    return {"schema_version": 1, "repository": CI_REPO, "baseline_head": "a" * 40,
            "candidate_head": "b" * 40,
            "pairs": [{"baseline": arm(i), "candidate": arm(i + 10),
                       "match_evidence_ref": f"match-{i}"} for i in range(1, 4)]}


class TrialTransport(CiTransport):
    def get_json(self, path):
        result = super().get_json(path)
        run_id = int(path.split("/runs/")[1].split("/")[0])
        head = ("b" if run_id > 10 else "a") * 40
        if "/jobs?" in path:
            result["jobs"][0]["head_sha"] = head
        else:
            result["head_sha"] = head
        return result


def test_trial_collection_uses_live_timings_not_supplied_numbers():
    transport = TrialTransport()
    result = collect_ci_experiment_trials(transport, trial_request(), now=NOW)
    assert result["state"] == "TIMINGS_COLLECTED"
    assert result["authority"] == "OBSERVATION_ONLY"
    assert result["matching"] == "CALLER_ATTESTED"
    assert result["measured_pair_count"] == 3
    assert not result["blockers"]
    assert len(transport.paths) == 12
    for pair in result["comparison_evidence"]["pairs"]:
        for name in ("baseline", "candidate"):
            assert pair[name]["elapsed_seconds"] == 600
            assert pair[name]["total_job_seconds"] == 580
            assert pair[name]["evidence_ref"].endswith("/attempts/2")


@pytest.mark.parametrize("kind", ["head", "attempt", "failed", "incomplete", "stale", "too_few"])
def test_trial_collection_never_emits_comparison_for_unverified_or_missing_pairs(kind):
    request = trial_request()
    transport = TrialTransport()
    if kind == "head":
        request["candidate_head"] = "f" * 40
    elif kind == "attempt":
        request["pairs"][0]["candidate"]["attempt"] = 1
    elif kind == "failed":
        transport = TrialTransport(job_changes={"conclusion": "failure"})
    elif kind == "incomplete":
        transport = TrialTransport(incomplete=True)
    elif kind == "stale":
        transport = TrialTransport(run_changes={"updated_at": "2026-11-01T03:10:00Z"})
    else:
        request["pairs"].pop()
    result = collect_ci_experiment_trials(transport, request, now=NOW)
    assert result["state"] == "INSUFFICIENT_DATA"
    assert result["comparison_evidence"] is None
    if kind != "too_few":
        assert result["blockers"]


@pytest.mark.parametrize("field,value", [("run_id", 1), ("attempt", True),
    ("workload_sha256", "f" * 64), ("environment_sha256", "invalid")])
def test_trial_collection_validates_all_specs_before_any_network_read(field, value):
    request = trial_request()
    request["pairs"][1]["candidate"][field] = value
    transport = TrialTransport()
    with pytest.raises(ValueError):
        collect_ci_experiment_trials(transport, request, now=NOW)
    assert transport.paths == []
