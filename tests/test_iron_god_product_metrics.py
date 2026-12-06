"""Timing reports must not mistake publication activity for independently accepted code."""
import json

import pytest

from project_orchestrator import iron_god_product_metrics as metrics


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def test_metrics_use_only_verified_exact_candidates_and_measured_cohort(tmp_path, monkeypatch):
    lane = tmp_path / "iron-god-products"
    repo = "jweter/core"
    publications = {}
    for pid, status, head, verified in (("a", "PASS", "b"*40, True), ("b", "FAIL", "c"*40, False)):
        packet = {"packet_id": pid, "repository": repo, "base_sha": "a"*40}
        timing = {"schema_version": 1, "clock": "monotonic_worker_wall", "elapsed_seconds": 90.0,
                  "stage_seconds": {"implementation": 30.0, "targeted_checks": 20.0},
                  "stage_calls": {"implementation": 1, "targeted_checks": 2}}
        write(lane / "packets" / f"{pid}.json", packet)
        write(lane / "handbacks" / f"{pid}.json", {"packet_id": pid, "repository": repo,
              "head_sha": head, "status": status, "stage_measurements": timing})
        write(lane / "reports" / f"{pid}-verification.json", {"passed": verified, "head_sha": head})
        publications[pid] = {"state": "BLOCKED", "repository": repo, "head_sha": head}
    publications["external"] = {**publications["a"], "verified_by": "a",
                                "state": "MERGED", "external_merge_revalidated": True}
    write(lane / "publications.json", {"items": publications})
    monkeypatch.setattr(metrics.backlog, "load_backlog", lambda _: ([], {}))
    monkeypatch.setattr(metrics.backlog, "load_state", lambda _: {"items": {}})
    report = metrics.compute(tmp_path, tmp_path)
    assert report["accepted_slices"] == 1  # blocked publication still had genuine local acceptance
    assert report["merged_pull_requests"] == 0
    assert report["worker_minutes_per_accepted_slice"] == 3
    stages = report["worker_stage_measurements"]
    assert stages["measured_turns"] == 2 and stages["verified_accepted_measured_turns"] == 1
    assert stages["unattributed_seconds"] == 80
    assert stages["stages"]["targeted_checks"] == {"seconds": 40, "calls": 4}
    write(lane / "handbacks/old.json", {"status": "PASS"})
    report = metrics.compute(tmp_path, tmp_path)
    assert report["worker_minutes_per_accepted_slice"] is None
    assert report["worker_stage_measurements"]["unmeasured_turns"] == 1


@pytest.mark.parametrize("change", [
    {"elapsed_seconds": -1}, {"elapsed_seconds": float("nan")}, {"elapsed_seconds": True},
    {"elapsed_seconds": 10**500},
    {"elapsed_seconds": 1}, {"stage_calls": {"implementation": 0}},
    {"stage_seconds": {"fake": 10}}, {"clock": "wall_clock"}, {"schema_version": 99},
])
def test_invalid_stage_evidence_is_unknown_not_zero(change):
    packet = {"packet_id": "p", "repository": "jweter/core"}
    timing = {"schema_version": 1, "clock": "monotonic_worker_wall", "elapsed_seconds": 12,
              "stage_seconds": {"implementation": 10}, "stage_calls": {"implementation": 1}}
    assert metrics._timings({**packet, "stage_measurements": {**timing, **change}}, packet) is None

def test_no_instrumented_turns_are_unknown_not_zero_elapsed(tmp_path, monkeypatch):
    write(tmp_path / "iron-god-products" / "handbacks" / "old.json", {"status": "PASS"})
    monkeypatch.setattr(metrics.backlog, "load_backlog", lambda _: ([], {}))
    monkeypatch.setattr(metrics.backlog, "load_state", lambda _: {"items": {}})
    report = metrics.compute(tmp_path, tmp_path)
    assert report["worker_stage_measurements"]["measured_turns"] == 0
    assert report["worker_stage_measurements"]["total_measured_seconds"] is None
    assert report["worker_stage_measurements"]["unattributed_seconds"] is None
    assert report["worker_minutes_per_accepted_slice"] is None

@pytest.mark.parametrize("kind", ["godot", "cpp"])
@pytest.mark.parametrize("defect", [None, "bad_head", "bad_base", "bad_request", "bad_repo", "missing_job",
                                   "bad_status", "bad_preflight", "bad_check", "missing_check", "external",
                                   "different_branch", "no_approval", "wrong_job_id"])
def test_native_local_acceptance_uses_exact_job_and_independent_report(tmp_path, kind, defect):
    from project_orchestrator import iron_god_cpp_lane as cpp
    from project_orchestrator import iron_god_gdscript_lane as godot

    lane = tmp_path / "iron-god-products"
    repo, base, head, branch, ident = "jweter/Project-Everward", "a"*40, "b"*40, "ig/native", "EW-1"
    request = {"id": ident, "repository": repo, "exact_head": base, "owner_approved": True,
               "route": {"builder": "LOCAL"}, "capability_level": 1, kind if kind == "cpp" else "gdscript": {}}
    if kind == "godot":
        path = godot.job_path(lane, request)
        names = ["parse", "independent_test", "canonical_preflight"]
    else:
        path = cpp._job_file(lane, ident)
        names = ["scope", "configure", "build", "test", "clean_tree", "canonical_preflight"]
    verifier = kind + "-" + path.stem
    publication = {"state": "MERGED", "repository": repo, "branch": branch, "head_sha": head,
                   "verified_by": verifier}
    if kind == "godot":
        publication.update(lane="godot", source_request_id=ident, base_sha=base)
    result = {"request": ident, "status": "BUILT_AND_VERIFIED", "base": base, "head": head,
              "branch": branch, "preflight": {"ok": True, "head_sha": head}}
    job = {"id": ident, "repository": repo, "base": base, "request": request,
           "state": "PUBLISHED", "verifier": verifier, "result": result}
    report = {"passed": True, "base_sha": base, "head_sha": head, "branch": branch,
              "checks": [{"name": name, "ok": True} for name in names]}
    if defect == "bad_head":
        report["head_sha"] = "c"*40
    elif defect == "bad_base":
        result["base"] = "c"*40
    elif defect == "bad_request":
        result["request"] = "other"
    elif defect == "bad_repo":
        request["repository"] = "other/repo"
    elif defect == "bad_status":
        job["state"] = "BUILT"
    elif defect == "bad_preflight":
        result["preflight"]["head_sha"] = "c"*40
    elif defect == "bad_check":
        report["checks"][0]["ok"] = False
    elif defect == "missing_check":
        report["checks"].pop()
    elif defect == "external":
        publication["external_merge_observed"] = {"head_sha": head}
    elif defect == "different_branch":
        result["branch"] = "other"
    elif defect == "no_approval":
        request["owner_approved"] = False
    elif defect == "wrong_job_id":
        job["id"] = "other"
    if defect != "missing_job":
        write(path, job)
    if kind == "cpp":
        write(path.with_suffix(".request.json"), request)
    else:
        write(lane / "packets" / f"{verifier}.json",
              {"packet_id": verifier, "repository": repo, "branch": branch, "base_sha": base,
               "slice": {"id": ident, "gdscript": {}}})
    write(lane / "reports" / f"{verifier}-verification.json", report)
    assert metrics._accepted_packets(lane, {verifier: publication}) == (
        {verifier} if defect is None else set())
