"""The candidate verifier cannot reset history, rewrite the oracle or grant dispatch."""
import copy
import json

import pytest

from scripts import iron_god_lineage_recovery as recovery

BASE = "a"*40
REPO = "jweter/example"
IDENT = "RM-example"
PIDS = ["PRODUCT-EXAMPLE-20261207T110357Z", "PRODUCT-EXAMPLE-20261207T120357Z"]
SUMMARY = "BACKLOG_SLICE_INVALID: PLAN_EXAMPLES_INSUFFICIENT: 9 usable"


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    root = tmp_path / "lane"
    tree = tmp_path / "product"
    tree.mkdir()
    for folder in ("packets", "handbacks"):
        (root / folder).mkdir(parents=True)
    examples = [{"call": f"f({v!r})", "expected": v, "why": "original"} for v in (" x ", "y", "z", "a", "b")]
    examples += copy.deepcopy(examples[:4])
    auth = {"authority": "engineering/capability-graph.json", "exact_head": BASE,
            "capability": "cap", "slice": "sl", "declared_capability_level": 1, "route": "LOCAL"}
    item = {"id": IDENT, "repository": REPO, "status": "approved", "assignee": "iron-god",
            "level": 1, "origin": "roadmap-derived", "authorization": auth,
            "roadmap_ref": "engineering/capability-graph.json#cap/sl",
            "interfaces": ["pkg/f.py"], "tests": ["tests/test_f.py"],
            "build": {"module_path": "pkg/f.py", "function_name": "f", "signature": "def f(x):",
                      "examples": examples}}
    state = {"items": {IDENT: {"packets": PIDS[:], "attempts": 2, "outcome": "FAIL: "+SUMMARY,
                               "engineering_failure_packets": {pid: "INVALID_ADMITTED_PLAN" for pid in PIDS}}}}
    graph = {"repository": REPO}
    declared = {"allowed_paths": ["pkg/f.py", "tests/test_f.py"], "forbidden_paths": [],
                "acceptance_examples": [{"call": "f('  x  ')", "expected": "  x  ", "why": "owner"},
                                        *copy.deepcopy(examples[1:5])]}
    def records():
        for pid in PIDS:
            (root / "packets" / (pid+".json")).write_text(json.dumps(
                {"packet_id": pid, "repository": REPO, "base_sha": BASE, "slice": item}), encoding="utf-8")
            (root / "handbacks" / (pid+".json")).write_text(json.dumps(
                {"packet_id": pid, "summary": SUMMARY, "status": "FAIL"}), encoding="utf-8")
    records()
    monkeypatch.setattr(recovery.backlog, "load_state", lambda *_: copy.deepcopy(state))
    monkeypatch.setattr(recovery.refill, "admitted_items", lambda *_: [copy.deepcopy(item)])
    monkeypatch.setattr(recovery, "_graph", lambda *_: (graph, declared))
    monkeypatch.setattr(recovery, "_remote_main", lambda *_: BASE)
    monkeypatch.setattr(recovery.original, "_git", lambda _tree, *args: BASE if args[0] == "rev-parse" else "")
    monkeypatch.setattr(recovery, "_attempt", lambda _root, pid: {
        "item_id": IDENT, "repository": REPO, "base_sha": BASE, "outcome": "FAIL: "+SUMMARY})
    def audit(p, h, _tree):
        return {"packet_id": p.stem, "packet_sha256": recovery.original._digest(p.read_bytes()),
                "handback_sha256": recovery.original._digest(h.read_bytes())}
    monkeypatch.setattr(recovery.original, "audit", audit)
    def validate(plan, *_):
        unique = {}
        for row in plan["examples"]:
            key, value = recovery._pair(row["call"], repr(row["expected"]))
            unique.setdefault(key, {"call": row["call"], "expected": repr(row["expected"])})
        return {"module_path": "pkg/f.py", "test_path": "tests/test_f.py", "examples": list(unique.values())}
    monkeypatch.setattr(recovery.worker, "validate_plan", validate)
    return root, tree, state, item, declared, records


def test_all_history_and_exact_graph_examples_preserved(scenario):
    root, tree, state, item, _, _ = scenario
    before = copy.deepcopy((state, item))
    files = {p: p.read_bytes() for p in root.rglob("*.json")}
    result = recovery.verify(root, tree, IDENT)
    assert result["attempt_count"] == 2
    assert result["original_distinct_examples"] == 5
    assert result["restored_graph_examples"] == 1
    assert result["candidate_distinct_examples"] == 6
    assert not result["dispatch_authorized"] and not result["attempt_budget_reset"]
    assert not result["full_native_preflight_passed"]
    assert (state, item) == before
    assert {p: p.read_bytes() for p in root.rglob("*.json")} == files


@pytest.mark.parametrize("fault", ["extra_history", "duplicate_packet", "inflight", "owner_conflict",
                                  "forbidden", "remote_moved", "missing_record", "sqlite_mismatch",
                                  "candidate_drops_case"])
def test_candidate_refused_on_unproved_context(scenario, monkeypatch, fault):
    root, tree, state, item, declared, _ = scenario
    if fault == "extra_history":
        state["items"][IDENT+"-r8"] = {"packets": []}
    elif fault == "duplicate_packet":
        state["items"][IDENT]["packets"] = [PIDS[0]]*2
    elif fault == "inflight":
        state["items"][IDENT]["outcome"] = "DISPATCHED"
    elif fault == "owner_conflict":
        declared["acceptance_examples"][1]["expected"] = "contradiction"
    elif fault == "forbidden":
        declared["forbidden_paths"] = ["pkg/**"]
    elif fault == "remote_moved":
        monkeypatch.setattr(recovery, "_remote_main", lambda *_: "b"*40)
    elif fault == "missing_record":
        (root/"handbacks"/(PIDS[0]+".json")).unlink()
    elif fault == "sqlite_mismatch":
        monkeypatch.setattr(recovery, "_attempt", lambda *_: None)
    else:
        validate = recovery.worker.validate_plan
        def bad(*args):
            result = validate(*args)
            result["examples"].pop()
            return result
        monkeypatch.setattr(recovery.worker, "validate_plan", bad)
    with pytest.raises((ValueError, OSError)):
        recovery.verify(root, tree, IDENT)


def test_changed_ledger_during_verification_fails_closed(scenario, monkeypatch):
    root, tree, state, _, _, _ = scenario
    remote = recovery._remote_main
    calls = 0
    def changed(*args):
        nonlocal calls
        calls += 1
        if calls > 1:
            return "b"*40
        return remote(*args)
    monkeypatch.setattr(recovery, "_remote_main", changed)
    with pytest.raises(ValueError, match="RECOVERY_CONTEXT_CHANGED"):
        recovery.verify(root, tree, IDENT)

@pytest.mark.parametrize("fault", [None, "contradiction", "target"])
def test_earlier_revision_cases_cannot_be_erased(scenario, monkeypatch, fault):
    root, tree, state, item, _, _ = scenario
    earlier = copy.deepcopy(item)
    latest = copy.deepcopy(item)
    latest["id"] = IDENT+"-r1"
    # A distinct original case appears only in the first revision.
    earlier["build"]["examples"].append({"call": "f('historical')", "expected": "historical", "why": "earlier"})
    if fault == "contradiction":
        earlier["build"]["examples"][1]["expected"] = "different"
    if fault == "target":
        earlier["build"]["module_path"] = "pkg/other.py"
    state["items"][IDENT]["packets"] = [PIDS[0]]
    state["items"][IDENT]["attempts"] = 1
    state["items"][IDENT+"-r1"] = {"packets": [PIDS[1]], "attempts": 1, "outcome": "FAIL: "+SUMMARY,
                                 "engineering_failure_packets": {PIDS[1]: "INVALID_ADMITTED_PLAN"}}
    for pid, revision in zip(PIDS, (earlier, latest), strict=True):
        p = root / "packets" / (pid+".json")
        data = json.loads(p.read_text(encoding="utf-8"))
        data["slice"] = revision
        p.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(recovery.refill, "admitted_items", lambda *_: copy.deepcopy([earlier, latest]))
    monkeypatch.setattr(recovery, "_attempt", lambda _root, pid: {
        "item_id": IDENT if pid == PIDS[0] else IDENT+"-r1", "repository": REPO,
        "base_sha": BASE, "outcome": "FAIL: "+SUMMARY})
    if fault:
        with pytest.raises(ValueError, match="RECOVERY_HISTORICAL_"):
            recovery.verify(root, tree, latest["id"])
    else:
        result = recovery.verify(root, tree, latest["id"])
        assert result["original_distinct_examples"] == 6
        assert result["candidate_distinct_examples"] == 7
        assert any(row["expected"] == "'historical'" for row in result["candidate_plan"]["examples"])
