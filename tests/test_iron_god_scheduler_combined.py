"""Candidate-only scheduler composition with durable resource leases."""
import json

import pytest

from project_orchestrator import planning_dispatch as planner
from project_orchestrator.iron_god_capacity_model import (
    WorkerOccupancy, compute_available_capacity,
)
from project_orchestrator.runtime_leases import RuntimeLeasePool


def test_blocked_repository_does_not_consume_refill_or_publication_capacity(tmp_path, monkeypatch):
    repos = ["jweter/knowledge-engine-" + suffix for suffix in ("ai", "core", "web")]
    ai, core, web = repos
    graph_root = tmp_path / "capability-graphs"
    graph_root.mkdir()
    for repo in repos:
        (graph_root / (repo.replace("/", "__") + ".json")).write_text("{}", encoding="utf-8")
    activation = {"products": {"knowledge-engine": {"repositories": dict.fromkeys(repos, "a"*40)}}}
    active = {}
    completed = set()
    state = tmp_path / "leases.json"
    limits = {"development": 2, "publication": 1}
    pool = RuntimeLeasePool(limits, state, lambda pid: f"proc:{pid}", lambda pid: True)
    publication = pool.acquire("publication", "publisher", owner_pid=77)
    monkeypatch.setattr(planner, "task_outcome_priority", lambda state, task: (0.0, 0, "code"))

    def derive(payload, *, repository, exact_head):
        return {"status": "READY", "slices": [
            {"repository": repository, "slice_id": f"s{n}", "task_class": "code",
             "allowed_paths": [f"src/{n}.py"]}
            for n in (1, 2, 3) if (repository, f"s{n}") not in completed
        ]}

    def conflict(state, repo, task):
        return {"held": True} if repo == core or (repo, task["slice_id"]) in active else None

    def refill(current):
        snapshot = current.snapshot()
        occupancy = tuple(WorkerOccupancy(row["worker_id"], row["runtime_id"])
                          for row in snapshot["leases"])
        capacity = compute_available_capacity(2, occupancy)
        assert capacity.excluded_publication_lane_workers == ("publisher",)
        selected = planner.ready_task_batch(
            tmp_path, activation, "knowledge-engine", capacity.available_development_slots,
            derive_slices_fn=derive, conflict_check_fn=conflict,
        )
        report = json.loads((tmp_path / "planner-decisions" / "knowledge-engine.json").read_text())
        assert report["selected_count"] == len(selected)
        assert all(not row["selected"] for row in report["excluded_candidates"])
        assert any(row["repository"] == core and row["reason"] == "ACTIVE_OWNERSHIP_OR_CONFLICT"
                   for row in report["excluded_candidates"])
        for repo, _, task in selected:
            key = (repo, task["slice_id"])
            assert key not in active and key not in completed
            active[key] = current.acquire("development", repo.replace("/", "__") + "-" + task["slice_id"],
                                          owner_pid=77)
        return selected

    first = refill(pool)
    assert [repo for repo, _, _ in first] == [ai, web]
    assert refill(pool) == []
    restarted = RuntimeLeasePool(limits, state, lambda pid: f"proc:{pid}", lambda pid: True)
    assert restarted.snapshot()["running"] == {"development": 2, "publication": 1}
    with pytest.raises(RuntimeError, match="RUNTIME_SATURATED"):
        restarted.acquire("development", "extra", owner_pid=77)
    finished = (first[0][0], first[0][2]["slice_id"])
    lease = active.pop(finished)
    assert restarted.release(lease.worker_id, lease.lease_id)
    completed.add(finished)
    assert len(refill(restarted)) == 1
    assert restarted.snapshot()["running"] == {"development": 2, "publication": 1}
    assert any(row["lease_id"] == publication.lease_id for row in restarted.snapshot()["leases"])
