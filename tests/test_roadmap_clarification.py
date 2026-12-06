from pathlib import Path

from project_orchestrator import iron_god_roadmap_refill as refill
from project_orchestrator.roadmap_clarification import explain, explain_rows
from tests.test_iron_god_roadmap_refill import PORTFOLIO, graph, product, run_refill, run_git, SOURCE

HEAD = "a" * 40


def test_missing_scope_has_focused_explanation_and_continuation():
    repo = PORTFOLIO[0]
    row = {"reason": "SLICE_AUTHORITY_INCOMPLETE",
           "evidence": [{"code": "SLICE_AUTHORITY_INCOMPLETE", "capability": "c1", "slice": "s1"}],
           "question": "What should this slice deliver?"}
    payload = {"capabilities": [{"id": "c1", "slices": [{"id": "s1", "objective": "Deliver a parser"}]}]}
    result = explain(repo, HEAD, SOURCE, payload, row, ["independent", "independent"])
    assert result["capability"] == "c1" and result["slice"] == "s1"
    assert result["declared_objective"] == "Deliver a parser"
    assert result["classification"] == "SCOPE_OR_ACCEPTANCE"
    assert result["product_decision_required"] is False
    assert result["continuing_request_ids"] == ["independent"]
    assert result["options"] and result["recommendation"] and result["why_blocked"]
    assert result["authority"] == "ADVISORY_ONLY"


def test_engineering_retry_exhaustion_is_not_product_ambiguity():
    row = {"reason": "REAUTHOR_LIMIT_REACHED", "question": "Should scope change?"}
    result = explain(PORTFOLIO[0], HEAD, SOURCE, None, row, [])
    assert result["classification"] == "ENGINEERING_RECOVERY"
    assert not result["product_decision_required"]


def test_explicit_owner_choice_is_distinguished():
    payload = {"capabilities": [{"id": "c1", "state": "BLOCKED", "capability": "Select product behavior"}]}
    row = {"reason": "capability state is BLOCKED; requires a human product choice",
           "capability": "c1", "question": "Which behavior?"}
    result = explain(PORTFOLIO[0], HEAD, SOURCE, payload, row, [])
    assert result["classification"] == "PRODUCT_DIRECTION"
    assert result["product_decision_required"] is True


def test_current_report_clears_when_roadmap_repaired(tmp_path: Path):
    import json

    repo = PORTFOLIO[0]
    clone, head = product(tmp_path, repo, graph(repo, slices=[]))
    first = run_refill(tmp_path, repo, clone, head)
    assert first["clarifications"]
    latest = refill.current_clarifications(tmp_path / "lane")
    assert len(latest) == 1 and latest[0]["exact_head"] == head
    assert latest[0]["freshness"] == "LATEST_RECORDED_REFILL_NOT_LIVE_HEAD"
    second = run_refill(tmp_path, repo, clone, head)
    assert first["clarifications"] == second["clarifications"]
    (clone / SOURCE).write_text(json.dumps(graph(repo)), encoding="utf-8")
    run_git(clone, "commit", "-qam", "clarify roadmap")
    new_head = run_git(clone, "rev-parse", "HEAD")
    repaired = run_refill(tmp_path, repo, clone, new_head)
    assert repaired["requests"]
    assert repaired["clarifications"] == []
    assert refill.current_clarifications(tmp_path / "lane") == []
    assert any(event["kind"] == "DIRECTION_REQUIRED" for event in refill.load_store(tmp_path / "lane")["ledger"])



def test_blocked_frontier_identifies_explicit_product_choices_not_unmet_dependencies():
    nodes = [{"id": "choice", "state": "BLOCKED", "capability": "Pick a behavior", "depends_on": []},
             {"id": "waiting", "state": "BLOCKED", "depends_on": ["choice"]}]
    rows = explain_rows(PORTFOLIO[0], HEAD, SOURCE, {"capabilities": nodes},
                        [{"reason": "BLOCKED", "question": "No executable slice"}], [])
    assert [row["capability"] for row in rows] == ["choice"]
    assert rows[0]["product_decision_required"] is True


def test_invalid_graph_is_reported_without_diagnostic_crash():
    rows = explain_rows(PORTFOLIO[0], HEAD, SOURCE, {"capabilities": None},
                        [{"reason": "CAPABILITY_GRAPH_INVALID", "evidence": "bad graph", "question": "Fix graph"}], [])
    assert rows[0]["observed_evidence"] == ["bad graph"]
    assert not rows[0]["product_decision_required"]


def test_verification_only_frontier_names_capability_and_does_not_request_new_work():
    nodes = [{"id": "verify-me", "state": "IMPLEMENTED_UNVERIFIED",
              "capability": "Deliver feature A", "depends_on": []},
             {"id": "waiting", "state": "BLOCKED", "depends_on": ["verify-me"]}]
    rows = explain_rows(PORTFOLIO[0], HEAD, SOURCE, {"capabilities": nodes},
                        [{"reason": "BLOCKED", "question": "No executable slice"}], [])
    assert [row["capability"] for row in rows] == ["verify-me"]
    assert rows[0]["classification"] == "VERIFICATION"
    assert rows[0]["declared_objective"] == "Deliver feature A"
    assert not rows[0]["product_decision_required"]
    assert "acceptance evidence" in rows[0]["question"]
