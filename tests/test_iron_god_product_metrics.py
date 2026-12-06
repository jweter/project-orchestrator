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
