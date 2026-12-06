import hashlib

import pytest

import engineering.compare_verified_ci as ci
from project_orchestrator.process_experiments import activate, build_experiment

BASE, BASELINE, CANDIDATE = "a"*40, "b"*40, "c"*40
ENV = "e"*64


def blob(sha):
    return {"type": "blob", "mode": "100644", "sha": sha}


def test_reconstruct_tracked_input_digest_in_git_path_order():
    tree = {"tests/z.py": blob("b"*40), "tests/a.py": blob("a"*40),
            "pyproject.toml": blob("c"*40), "src/irrelevant.py": blob("d"*40)}
    raw = "".join(f"100644 blob {tree[p]['sha']}\t{p}\0"
                  for p in ("pyproject.toml", "tests/a.py", "tests/z.py")).encode()
    assert ci.input_digest(tree) == hashlib.sha256(raw).hexdigest()
    tree["tests/a.py"]["mode"] = "120000"
    with pytest.raises(ValueError, match="unsupported"):
        ci.input_digest(tree)


def test_inspect_binds_independent_tree_and_unchanged_harness(monkeypatch):
    tree = {"tests/a.py": blob("d"*40), **{p: blob("f"*40) for p in ci.HARNESS}}
    control = {p: dict(row) for p, row in tree.items()}
    replay = {"checkout_sha": "f"*40, "context": {"tracked_test_inputs_sha256": ci.input_digest(tree),
              "environment_metadata_complete": True, "environment_sha256": ENV}}
    monkeypatch.setattr(ci, "verify_ci_run", lambda *args: replay)
    monkeypatch.setattr(ci, "_tree", lambda _, sha: control if sha == BASE else tree)
    assert ci.inspect_run(None, None, 1, CANDIDATE, BASE)["comparison_eligible"]
    control["engineering/run_ci_shard.py"] = blob("1"*40)
    assert not ci.inspect_run(None, None, 1, CANDIDATE, BASE)["comparison_eligible"]
    replay["context"]["tracked_test_inputs_sha256"] = "0"*64
    with pytest.raises(ValueError, match="disagrees"):
        ci.inspect_run(None, None, 1, CANDIDATE, BASE)


def ref(run):
    return f"https://github.com/{ci.REPOSITORY}/actions/runs/{run}/attempts/1"


def inputs():
    proposal = {"repository": ci.REPOSITORY, "friction_type": "ci_latency", "evidence_refs": ["a","b"],
                "proposed_mechanism": "reduce CI work", "verification_plan": ["compare"],
                "safety_boundaries": ["no weakening checks"]}
    exp = activate(build_experiment(proposal, target_metrics=list(ci.METRICS),
                                     baseline_refs=[ref(i) for i in (1,2,3)]),
                   change_ref=f"https://github.com/{ci.REPOSITORY}/commit/{CANDIDATE}",
                   verification_refs=["review-reference"])
    req = {"schema_version": 1, "repository": ci.REPOSITORY, "base_sha": BASE,
           "baseline_head": BASELINE, "candidate_head": CANDIDATE,
           "pairs": [{"baseline": {"run_id": i, "attempt": 1},
                      "candidate": {"run_id": i+10, "attempt": 1}} for i in (1,2,3)]}
    return exp, req


class Transport:
    def get_json(self, path):
        assert path == f"{ci.ROOT}/compare/{BASE}...main"
        return {"base_commit": {"sha": BASE}, "merge_base_commit": {"sha": BASE},
                "status": "ahead", "behind_by": 0}


@pytest.fixture
def mock_native(monkeypatch):
    def inspect(transport, downloader, run, head, base, attempt):
        return {"comparison_eligible": True, "context": {"workload_sha256": "d"*64,
                "environment_sha256": ENV}, "evidence_ref": ref(run),
                "artifact_receipts": [{"id": run*100}]}
    def timings(transport, repo, ids, now=None):
        return {"observations": [{"run_id": i, "state": "MEASURED",
                "head_sha": BASELINE if i<10 else CANDIDATE, "evidence_ref": ref(i),
                "elapsed_seconds": 600 if i<10 else 300,
                "total_job_seconds": 1200 if i<10 else 1000} for i in ids]}
    monkeypatch.setattr(ci, "inspect_run", inspect)
    monkeypatch.setattr(ci, "collect_ci_latency_events", timings)
    return inspect


def test_preview_connects_real_measurement_contract_to_existing_evaluator(mock_native):
    exp, req = inputs()
    result = ci.preview_decision(Transport(), None, exp, req)
    assert result["authority"] == "PREVIEW_ONLY"
    assert result["comparison"]["matching"] == "NATIVE_CONTEXT_EQUAL_ONLY"
    assert result["comparison"]["metric_results"]["ci_elapsed_seconds"]["outcome"] == "IMPROVED"
    assert result["decision_preview"]["state"] == "INSUFFICIENT_DATA"
    assert result["safety"] == "UNKNOWN"
    assert exp["state"] == "ACTIVE"


def test_mismatch_blocks_comparison(monkeypatch, mock_native):
    def mismatch(*args):
        row = mock_native(*args)
        if args[2] == 11:
            row["context"]["environment_sha256"] = "f"*64
        return row
    monkeypatch.setattr(ci, "inspect_run", mismatch)
    exp, req = inputs()
    result = ci.preview_decision(Transport(), None, exp, req)
    assert result["comparison"] is None
    assert result["blockers"] == [{"reason": "OBSERVED_CONTEXT_MISMATCH"}]
    assert result["decision_preview"]["state"] == "INSUFFICIENT_DATA"


@pytest.mark.parametrize("kind", ["candidate", "baseline", "duplicate", "few", "metrics"])
def test_preview_rejects_unregistered_trial_design(kind):
    exp, req = inputs()
    if kind == "candidate":
        exp["change_ref"] = "different"
    elif kind == "baseline":
        exp["baseline_refs"] = ["wrong"]
    elif kind == "duplicate":
        req["pairs"][0]["candidate"]["run_id"] = 1
    elif kind == "few":
        req["pairs"].pop()
    else:
        exp["target_metrics"] = ["ci_elapsed_seconds"]
    with pytest.raises(ValueError):
        ci.preview_decision(None, None, exp, req)
