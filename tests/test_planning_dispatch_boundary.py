import inspect

import project_orchestrator.planning_dispatch as planning
import scripts.continuous_flow_supervisor as supervisor


def test_supervisor_selection_and_liveness_are_thin_adapters():
    for name in (
        "select_execution_target",
        "ready_task_batch",
        "productive_liveness",
        "product_convergence",
        "request_liveness_reacquire",
    ):
        source = inspect.getsource(getattr(supervisor, name))
        assert "_planning." in source


def test_planning_module_owns_selection_and_idle_defect_semantics():
    source = inspect.getsource(planning)
    assert "ALL_EXECUTION_LANES_COMPLETE" in source
    assert "NO_CONFLICT_FREE_READY_SLICE" in source
    assert "AUTHORIZED_NO_SLICE" in source
    assert "P1_LIVENESS_DEFECT" in source


def test_supervisor_no_longer_owns_planner_algorithms():
    source = inspect.getsource(supervisor)
    assert 'def task_outcome_priority(state_root: Path' not in source
    assert 'def runner_productivity_history(state_root: Path' not in source
    assert 'def slice_paths_conflict(left: dict' not in source


def test_product_repository_mapping_has_single_owner():
    assert supervisor.PRODUCT_BY_REPOSITORY is planning.PRODUCT_BY_REPOSITORY
    assert supervisor.product_for_repository("jweter/knowledge-engine-ai") == "knowledge-engine"



def _repository_batch(tmp_path, grants, limit, monkeypatch, blocked=(), priority=None):
    import json

    repos = ["jweter/knowledge-engine-" + name for name in ("ai", "core", "web")]
    graphs = tmp_path / "capability-graphs"
    graphs.mkdir(exist_ok=True)
    for repo in repos:
        (graphs / (repo.replace("/", "__") + ".json")).write_text("{}")
    (tmp_path / "hands-off-grant-lifecycle.json").write_text(json.dumps({"grants": grants}))
    activation = {"products": {"knowledge-engine": {"repositories": dict.fromkeys(repos, "a" * 40)}}}

    def derive(payload, *, repository, exact_head):
        return {"status": "READY", "slices": [
            {"repository": repository, "slice_id": f"s{n}", "task_class": "code",
             "allowed_paths": [f"src/{n}.py"]}
            for n in (1, 2, 3)
        ]}

    monkeypatch.setattr(planning, "task_outcome_priority", priority or (lambda state, task: (0.0, 0, "code")))
    return planning.ready_task_batch(
        tmp_path, activation, "knowledge-engine", limit, derive_slices_fn=derive,
        conflict_check_fn=lambda state, repo, task: {"grant_id": "held"} if repo in blocked else None,
    )


def test_parallel_batch_rotates_repositories_using_actual_claim_history(tmp_path, monkeypatch):
    ai, core, web = ["jweter/knowledge-engine-" + name for name in ("ai", "core", "web")]
    claims = {
        "a": {"repository": ai, "claimed_at": "2026-12-02T10:00:00Z"},
        "b": {"repository": core, "claimed_at": "2026-12-02T09:00:00Z"},
        "c": {"repository": web, "issued_at": "2026-12-02T11:00:00Z"},
    }
    for _ in range(2):  # planning itself must not consume fairness history
        assert [r for r, _, _ in _repository_batch(tmp_path, claims, 1, monkeypatch)] == [web]
    claims["c"]["claimed_at"] = "2026-12-02T11:00:00Z"
    assert [r for r, _, _ in _repository_batch(tmp_path, claims, 4, monkeypatch)] == [core, ai, web, core]


def test_parallel_batch_skips_owned_repository_without_wasting_capacity(tmp_path, monkeypatch):
    ai, core, web = ["jweter/knowledge-engine-" + name for name in ("ai", "core", "web")]
    selected = _repository_batch(tmp_path, {}, 4, monkeypatch, blocked=(core,))
    assert [r for r, _, _ in selected] == [ai, web, ai, web]
    assert _repository_batch(tmp_path, {}, 0, monkeypatch) == []

def test_parallel_batch_snapshots_priority_once_per_candidate(tmp_path, monkeypatch):
    calls = {}

    def priority(state, task):
        key = (task["repository"], task["slice_id"])
        calls[key] = calls.get(key, 0) + 1
        # Simulate evidence changing after the initial observation.
        return (0.0 if calls[key] == 1 else 10.0, 0, "code")

    selected = _repository_batch(tmp_path, {}, 4, monkeypatch, priority=priority)
    ai, core, web = ["jweter/knowledge-engine-" + name for name in ("ai", "core", "web")]
    assert [r for r, _, _ in selected] == [ai, core, web, ai]
    assert len(calls) == 9
    assert all(count == 1 for count in calls.values())
    import json
    report = json.loads((tmp_path / "planner-decisions" / "knowledge-engine.json").read_text())
    assert {row["priority_score"] for row in report["candidates"]} == {0.0}
    assert report["selected_count"] == 4
