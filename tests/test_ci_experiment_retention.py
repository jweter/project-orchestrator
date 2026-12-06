from copy import deepcopy

import pytest

import engineering.ci_experiment_retention as retention
from engineering.ci_profile_experiment import PROFILE, ROOT
from tests.test_compare_verified_ci import inputs


class Transport:
    def __init__(self, req, packet):
        self.request = req
        self.pr = {"number": 100, "user": {"login": "author"}, "draft": False, "state": "open",
                   "head": {"sha": req["candidate_head"], "repo": {"full_name": retention.REPOSITORY}},
                   "base": {"ref": "main", "repo": {"full_name": retention.REPOSITORY}}}
        self.review = {"id": 200, "user": {"login": "reviewer", "type": "User"},
                       "state": "APPROVED", "commit_id": req["candidate_head"],
                       "body": packet["review_body"], "submitted_at": "2026-12-06T12:00:00Z"}
        self.reviews = [self.review]
        self.permission = {"permission": "write", "user": {"login": "reviewer"}}
        self.run_end = "2026-12-06T11:00:00Z"

    def get_json(self, path):
        if path == f"{ROOT}/pulls/100":
            return deepcopy(self.pr)
        if path == f"{ROOT}/pulls/100/reviews?per_page=100":
            return deepcopy(self.reviews)
        if path == f"{ROOT}/collaborators/reviewer/permission":
            return deepcopy(self.permission)
        if "/actions/runs/" in path:
            run = int(path.rsplit("/", 1)[-1])
            for pair in self.request["pairs"]:
                for name in ("baseline", "candidate"):
                    if pair[name]["run_id"] == run:
                        return {"id": run, "run_attempt": pair[name]["attempt"],
                                "head_sha": self.request[f"{name}_head"],
                                "status": "completed", "conclusion": "success",
                                "updated_at": self.run_end}
        raise AssertionError(path)


@pytest.fixture
def setup(monkeypatch):
    exp, req = inputs()
    exp["retention"] = {"mechanism": "balance using measured durations",
                        "scope": "repository", "applicability": {"path_prefixes": [PROFILE]}}
    preview = {"qualified_design": {"design_id": "fixed"}, "blockers": [],
               "comparison": {"state": "COMPARED", "matching": "NATIVE_CONTEXT_EQUAL_ONLY",
                              "metric_results": {metric: {"status": "MEASURED", "outcome": "IMPROVED"}
                                                 for metric in exp["target_metrics"]}},
               "evidence_refs": ["verified-run-1", "verified-run-2"]}
    monkeypatch.setattr(retention, "preview_profile_experiment", lambda *args, **kw: deepcopy(preview))
    store = {"schema_version": 1, "experiments": [exp]}
    rules = {"schema_version": 1, "rules": []}
    packet = retention.evidence_packet(None, None, exp, req)
    return Transport(req, packet), store, rules, req, preview


def prepare(setup):
    transport, store, rules, req, _ = setup
    return retention.prepare_retention(transport, None, store, rules,
                                       store["experiments"][0]["experiment_id"], req, 100, 200)


def test_prepares_existing_store_updates_without_mutating_inputs(setup):
    _, store, rules, _, _ = setup
    before = deepcopy((store, rules))
    result = prepare(setup)
    assert result["decision"]["state"] == "KEEP"
    assert result["rule"]["status"] == "VERIFIED_RETAINED"
    assert result["rule"]["authority"] == "ADVISORY_TO_SCHEDULER_NORMAL_GATES_REQUIRED"
    assert result["rule"]["applicability"] == {"path_prefixes": [PROFILE]}
    assert result["review_ref"] in result["rule"]["evidence_refs"]
    assert result["experiment_store"]["experiments"][0]["retained_rule_id"] == result["rule"]["rule_id"]
    assert result["retained_store"]["rules"] == [result["rule"]]
    assert result["expected_store_sha256"] == {"experiments": retention.digest(store),
                                               "retained": retention.digest(rules)}
    assert (store, rules) == before
    assert result["authority"] == "REVIEWED_STORE_UPDATE_PROPOSAL_ONLY"


def test_measured_regression_is_rejected_even_after_safety_approval(setup):
    t, store, rules, req, preview = setup
    preview["comparison"]["metric_results"]["ci_total_job_seconds"]["outcome"] = "DEGRADED"
    packet = retention.evidence_packet(None, None, store["experiments"][0], req)
    t.review["body"] = packet["review_body"]
    result = prepare(setup)
    assert result["decision"]["state"] == "REJECT"
    assert result["rule"] is None
    assert result["retained_store"] == rules


@pytest.mark.parametrize("kind", ["self", "bot", "permission", "head", "body", "old", "dismissed",
                                  "changes", "stale_evidence", "scope", "incomplete", "pr"])
def test_rejects_unverified_or_stale_safety_review(setup, kind):
    t, store, _, _, preview = setup
    if kind == "self":
        t.pr["user"]["login"] = "REVIEWER"
    elif kind == "bot":
        t.review["user"]["type"] = "Bot"
    elif kind == "permission":
        t.permission["permission"] = "read"
    elif kind == "head":
        t.review["commit_id"] = "f"*40
    elif kind == "body":
        t.review["body"] = "LGTM"
    elif kind == "old":
        t.run_end = "2026-12-06T12:00:01Z"
    elif kind == "dismissed":
        t.reviews.append({**t.review, "id": 201, "state": "DISMISSED",
                          "submitted_at": "2026-12-06T12:01:00Z"})
    elif kind == "changes":
        t.reviews.append({**t.review, "id": 201, "state": "CHANGES_REQUESTED",
                          "user": {"login": "other", "type": "User"}})
    elif kind == "stale_evidence":
        preview["evidence_refs"].append("different-artifact")
    elif kind == "scope":
        store["experiments"][0]["retention"]["scope"] = "portfolio"
    elif kind == "incomplete":
        preview["blockers"] = [{"reason": "MISSING"}]
    else:
        t.pr["head"]["sha"] = "f"*40
    with pytest.raises(ValueError):
        prepare(setup)


def test_rechecks_review_history_after_permission_and_trial_reads(setup, monkeypatch):
    t, *_ = setup
    original = t.get_json
    reads = 0
    def changed(path):
        nonlocal reads
        value = original(path)
        if path.endswith("/reviews?per_page=100"):
            reads += 1
            if reads == 2:
                value[0]["state"] = "DISMISSED"
        return value
    monkeypatch.setattr(t, "get_json", changed)
    with pytest.raises(ValueError, match="review history changed"):
        prepare(setup)



def test_no_retention_without_explicit_safety_invariants(setup):
    setup[1]["experiments"][0]["safety_invariants"] = []
    with pytest.raises(ValueError, match="explicit safety invariants"):
        prepare(setup)
