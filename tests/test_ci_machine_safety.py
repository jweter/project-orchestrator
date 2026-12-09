from copy import deepcopy
from datetime import datetime, timezone

import pytest

from engineering import ci_experiment_retention as retention
from engineering import ci_machine_safety as machine
from engineering.ci_experiment_context import digest
from tests.test_ci_experiment_retention import setup as human_setup  # noqa: F401

NOW = datetime(2026, 12, 6, 13, tzinfo=timezone.utc)


class Port:
    def __init__(self, base):
        self.base = base
        self.quiet = "2026-12-06T12:00:00+00:00"
        self.thread_rows = []
        self.review_reads = 0

    def main_sha(self, repo):
        assert repo == machine.REPOSITORY
        return self.base

    def quiet_since(self, repo, number, head, created):
        self.review_reads += 1
        return self.quiet

    def threads(self, repo, number):
        return deepcopy(self.thread_rows)


@pytest.fixture
def case(human_setup, monkeypatch):
    transport, store, rules, request, preview = human_setup
    exp = store["experiments"][0]
    exp["safety_invariants"] = list(machine.INVARIANTS)
    exp["retention"]["mechanism"] = machine.MECHANISM
    request["design_id"] = "fixed"
    preview["qualified_design"]["protocol"] = "PROFILE_ONLY_FOUR_RUNNER_V1"
    transport.pr["base"]["sha"] = request["base_sha"]
    transport.pr["created_at"] = "2026-12-06T10:00:00Z"
    port = Port(request["base_sha"])
    coverage = {"repository": machine.REPOSITORY, "commit_sha": request["candidate_head"],
                "pull_request": 100, "required_coverage_verified": True}
    monkeypatch.setattr(machine, "observe_required_coverage", lambda *a: deepcopy(coverage))
    return transport, store, rules, request, port, coverage, preview


def prepare(case):
    t, s, r, req, port, _, _ = case
    return retention.prepare_machine_retention(t, None, s, r,
        s["experiments"][0]["experiment_id"], req, 100, port=port, now=NOW)


def test_machine_proposal_needs_no_special_human_review(case):
    t, store, rules, _, port, _, _ = case
    t.reviews = []
    before = deepcopy((store, rules))
    result = prepare(case)
    assert result["decision"]["state"] == "KEEP"
    assert result["authority"] == "REVIEWED_STORE_UPDATE_PROPOSAL_ONLY"
    assert result["machine_safety"]["state"] == "MACHINE_SAFETY_VERIFIED"
    assert result["machine_safety"]["evidence_sha256"] == result["decision"]["fix_it_evidence_sha256"]
    assert result["rule"]["authority"] == "ADVISORY_TO_SCHEDULER_NORMAL_GATES_REQUIRED"
    assert result["expected_store_sha256"] == {"experiments": digest(store), "retained": digest(rules)}
    assert (store, rules) == before
    assert port.review_reads == 2
    assert result["experiment_store"]["experiments"][0]["machine_safety"] == result["machine_safety"]


@pytest.mark.parametrize("kind", ["invariant", "mechanism", "scope", "extra_applicability",
                                  "protocol", "design", "missing_review", "future_review",
                                  "unresolved", "coverage", "wrong_coverage_head", "base",
                                  "head", "draft", "closed", "rerun", "missing_trial"])
def test_machine_path_fails_closed(case, kind, monkeypatch):
    t, store, _, req, port, coverage, preview = case
    exp = store["experiments"][0]
    if kind == "invariant":
        exp["safety_invariants"].append("trust arbitrary safety claim")
    elif kind == "mechanism":
        exp["retention"]["mechanism"] = "disable tests"
    elif kind == "scope":
        exp["retention"]["scope"] = "portfolio"
    elif kind == "extra_applicability":
        exp["retention"]["applicability"]["failure_classes"] = ["anything"]
    elif kind == "protocol":
        preview["qualified_design"]["protocol"] = "unsupported"
    elif kind == "design":
        req["design_id"] = "different"
    elif kind == "missing_review":
        port.quiet = None
    elif kind == "future_review":
        port.quiet = "2026-12-06T13:00:01Z"
    elif kind == "unresolved":
        port.thread_rows = [{"id": "x", "resolved": False}]
    elif kind == "coverage":
        coverage["required_coverage_verified"] = False
    elif kind == "wrong_coverage_head":
        coverage["commit_sha"] = "f"*40
    elif kind == "base":
        port.base = "f"*40
    elif kind == "head":
        t.pr["head"]["sha"] = "f"*40
    elif kind == "draft":
        t.pr["draft"] = True
    elif kind == "closed":
        t.pr["state"] = "closed"
    elif kind == "rerun":
        original = t.get_json
        def changed(path):
            row = original(path)
            if "/actions/runs/" in path:
                row["run_attempt"] += 1
            return row
        monkeypatch.setattr(t, "get_json", changed)
    else:
        preview["blockers"] = [{"reason": "MISSING"}]
    with pytest.raises(ValueError):
        prepare(case)


def test_review_change_blocks_machine_proposal(case, monkeypatch):
    port = case[4]
    original = port.quiet_since
    def changed(*args):
        result = original(*args)
        return result if port.review_reads == 1 else None
    monkeypatch.setattr(port, "quiet_since", changed)
    with pytest.raises(ValueError, match="review changed"):
        prepare(case)


def test_machine_safety_does_not_override_measured_regression(case):
    preview = case[-1]
    preview["comparison"]["metric_results"]["ci_total_job_seconds"]["outcome"] = "DEGRADED"
    result = prepare(case)
    assert result["decision"]["state"] == "REJECT"
    assert result["rule"] is None



def test_required_coverage_change_blocks_proposal(case, monkeypatch):
    coverage = case[5]
    reads = 0

    def changed(*args):
        nonlocal reads
        reads += 1
        return {**coverage, "required_coverage_verified": reads == 1}

    monkeypatch.setattr(machine, "observe_required_coverage", changed)
    with pytest.raises(ValueError, match="required checks unverified"):
        prepare(case)

def test_recent_verified_review_is_sufficient_without_waiting(case):
    case[4].quiet = "2026-12-06T12:59:59Z"
    result = prepare(case)
    assert result["machine_safety"]["state"] == "MACHINE_SAFETY_VERIFIED"
    assert case[4].review_reads == 2
