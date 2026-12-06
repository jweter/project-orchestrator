import json
from pathlib import Path

import pytest

from project_orchestrator import fix_it_routing as routing
from project_orchestrator import activation_capability, planning_dispatch
from scripts.capability_slice_contract import derive_slice, derive_slices

HEAD = "a" * 40
REPO = routing.REPO


def graph():
    payload = json.loads((Path(__file__).resolve().parents[1] /
                          routing.GRAPH).read_text(encoding="utf-8"))
    payload["capabilities"][0]["state"] = "VERIFIED_COMPLETE"
    payload["capabilities"][0]["verification"] = ["fixture-only predecessor proof"]
    payload["roadmap"].remove(payload["capabilities"][0]["id"])
    payload["authority"] = {"source": routing.GRAPH, "exact_head": HEAD}
    return payload


def task(payload):
    return derive_slices(payload, repository=REPO, exact_head=HEAD)["slices"][0]


class Transport:
    def __init__(self, ids=(1, 2, 3)):
        self.ids = ids

    def get_json(self, path):
        assert path == f"/repos/{REPO}/actions/workflows/ci.yml/runs?event=pull_request&status=success&per_page=3"
        return {"workflow_runs": [{"id": n} for n in self.ids]}


@pytest.fixture
def verified(monkeypatch):
    def collect(transport, repo, ids):
        assert repo == REPO
        return {"friction_events": [
            {"repository": repo, "friction_type": "ci_latency",
             "evidence_state": "VERIFIED", "evidence_ref": f"run-{n}"}
            for n in ids]}
    monkeypatch.setattr(routing, "collect_ci_latency_events", collect)
    monkeypatch.setattr(routing.UrllibGitHubTransport, "from_environment",
                        lambda: Transport())


def test_only_declared_current_scope_is_admitted(verified):
    payload = graph()
    item = task(payload)
    assert routing.candidate_blocker(item, payload, REPO, HEAD) is None
    assert item["allowed_paths"] == [routing.PROFILE]
    assert routing.candidate_blocker({**item, "allowed_paths": [".github/"]},
                                     payload, REPO, HEAD) == "FIX_IT_SCOPE_OR_AUTHORITY_UNVERIFIED"
    assert routing.candidate_blocker(item, payload, REPO, "b"*40) == "FIX_IT_SCOPE_OR_AUTHORITY_UNVERIFIED"
    payload["authority"]["source"] = "not-approved.json"
    assert routing.candidate_blocker(item, payload, REPO, HEAD) == "FIX_IT_SCOPE_OR_AUTHORITY_UNVERIFIED"


def test_recurrence_cannot_be_fabricated_by_repeated_run_ids(verified):
    payload = graph()
    assert routing.candidate_blocker(task(payload), payload, REPO, HEAD,
                                     transport=Transport((1, 1))) == "FIX_IT_INSUFFICIENT_RECURRENCE"


def test_unverified_and_unavailable_evidence_fails_closed(monkeypatch, verified):
    payload = graph()
    item = task(payload)
    monkeypatch.setattr(routing, "collect_ci_latency_events", lambda *a: {"friction_events": []})
    assert routing.candidate_blocker(item, payload, REPO, HEAD) == "FIX_IT_INSUFFICIENT_RECURRENCE"
    class Broken:
        def get_json(self, path):
            raise OSError("offline")
    assert routing.candidate_blocker(item, payload, REPO, HEAD,
                                     transport=Broken()) == "FIX_IT_EVIDENCE_UNAVAILABLE"


def test_ordinary_work_does_not_query_github():
    assert routing.candidate_blocker({"slice_id": "ordinary"}, {}, REPO, HEAD,
                                     transport=object()) is None


def test_graph_predecessor_remains_required():
    payload = json.loads((Path(__file__).resolve().parents[1] /
                          routing.GRAPH).read_text(encoding="utf-8"))
    assert derive_slices(payload, repository=REPO, exact_head=HEAD)["slices"][0]["slice_id"] != routing.SLICE


def test_existing_single_and_parallel_planners_route_without_new_grant(tmp_path, monkeypatch, verified):
    payload = graph()
    path = tmp_path / "capability-graphs" / "jweter__project-orchestrator.json"
    path.parent.mkdir()
    path.write_text(json.dumps(payload), encoding="utf-8")
    activation = {"products": {"iron-god": {"repositories": {REPO: HEAD}}}}
    def batch(conflict=lambda *a: None):
        return planning_dispatch.ready_task_batch(
            tmp_path, activation, "iron-god", 19,
            derive_slices_fn=derive_slices, conflict_check_fn=conflict)
    expected = task(payload)
    assert batch() == [(REPO, HEAD, expected)]
    assert activation_capability.load_execution_slice(tmp_path, REPO, HEAD,
                                                       derive_fn=derive_slice) == expected
    assert batch(lambda *a: {"grant_id": "owned"}) == []
    monkeypatch.setattr(routing, "collect_ci_latency_events", lambda *a: {"friction_events": []})
    assert batch() == []
    with pytest.raises(RuntimeError, match="FIX_IT_INSUFFICIENT_RECURRENCE"):
        activation_capability.load_execution_slice(tmp_path, REPO, HEAD, derive_fn=derive_slice)
    assert not (tmp_path / "hands-off-execution-grants").exists()
    assert not (tmp_path / "hands-off-grant-lifecycle.json").exists()
