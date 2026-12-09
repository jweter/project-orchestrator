"""External merge acceptance uses immutable owner examples, not previous model guesses."""
from copy import deepcopy
from pathlib import Path

import pytest

from project_orchestrator import iron_god_external_acceptance as ea
from project_orchestrator.iron_god_roadmap_refill import item_id


@pytest.fixture
def world():
    repo, cap, ident = "jweter/knowledge-engine-core", "cap", "slice"
    module, test = "pkg/ratio.py", "tests/test_ratio.py"
    row = {"id": ident, "state": "PLANNED", "capability_level": 1,
           "allowed_paths": [module, test], "forbidden_paths": ["engineering/**"],
           "acceptance_examples": [
               {"call": "ratio([])", "expected": 0.0, "why": "empty"},
               {"call": "ratio(['Supports'])", "expected": 0.0, "why": "case sensitive"},
               {"call": "ratio(['supports', 'supports'])", "expected": 1.0, "why": "duplicates"},
           ]}
    graph = {"capabilities": [{"id": cap, "slices": [row]}]}
    packet = {"repository": repo, "slice": {"id": item_id(repo, cap, ident), "level": 1,
              "roadmap_ref": f"{ea.GRAPH}#{cap}/{ident}",
              "build": {"function_name": "ratio", "module_path": module,
                        "examples": [{"call": "ratio(['Supports'])", "expected": 1.0}]}}}
    handback = {"plan": {"function_name": "ratio", "module_path": module, "test_path": test}}
    return packet, handback, graph, deepcopy(graph), [module, test]


def test_owner_examples_override_old_model_guess_without_rewriting_contract(world):
    packet, handback, original, merged, paths = world
    merged["capabilities"][0]["slices"][0]["state"] = "VERIFIED_COMPLETE"
    result = ea.prepare(packet, handback, original, merged, paths)
    assert result["example_count"] == 3
    assert "ratio(*[['Supports']], **{}) == 0.0" in result["test_source"]
    assert "ratio(*[['Supports']], **{}) == 1.0" not in result["test_source"]
    compile(result["test_source"], "<owner tests>", "exec")
    assert packet["slice"]["build"]["examples"][0]["expected"] == 1.0


@pytest.mark.parametrize("defect", ["scope", "unrelated_file", "missing_test", "changed_contract",
                                    "wrong_slice", "wrong_function", "forbidden", "duplicate"])
def test_refuses_unsafe_or_changed_contract(world, defect):
    packet, handback, original, merged, paths = world
    if defect == "scope":
        for graph in (original, merged):
            graph["capabilities"][0]["slices"][0]["allowed_paths"] = ["pkg/**"]
    elif defect == "unrelated_file":
        paths.append("engineering/capability-graph.json")
    elif defect == "missing_test":
        paths.pop()
    elif defect == "changed_contract":
        merged["capabilities"][0]["slices"][0]["acceptance_examples"][1]["expected"] = 1.0
    elif defect == "wrong_slice":
        packet["slice"]["id"] = "wrong"
    elif defect == "wrong_function":
        handback["plan"]["function_name"] = "other"
    elif defect == "forbidden":
        for graph in (original, merged):
            graph["capabilities"][0]["slices"][0]["forbidden_paths"] = ["tests/**"]
    elif defect == "duplicate":
        for graph in (original, merged):
            graph["capabilities"].append(graph["capabilities"][0])
    with pytest.raises(ea.AcceptanceRefused):
        ea.prepare(packet, handback, original, merged, paths)


@pytest.mark.parametrize("call", ["ratio(__import__('os'))", "ratio(*[1])",
                                  "ratio(float('nan'))", "other([])", "ratio(x=1,x=2)"])
def test_invalid_owner_expression_cannot_be_executed(world, call):
    _, _, original, _, _ = world
    contract = original["capabilities"][0]["slices"][0]
    contract["acceptance_examples"][0]["call"] = call
    with pytest.raises(ea.AcceptanceRefused):
        ea.render_owner_tests(contract, function="ratio", module="pkg/ratio.py")

def test_templated_owner_examples_are_supported_without_weakening_identity(world):
    packet, handback, original, merged, paths = world
    for graph in (original, merged):
        rows = graph["capabilities"][0]["slices"][0]["acceptance_examples"]
        for row in rows:
            row["call"] = row["call"].replace("ratio(", "{fn}(", 1)
    result = ea.prepare(packet, handback, original, merged, paths)
    assert result["example_count"] == 3
    assert "ratio(*[['Supports']], **{}) == 0.0" in result["test_source"]


@pytest.mark.parametrize("failure", [None, "repo_tests", "skipped", "baseline", "wrong_command",
                                    "main_moved", "checkout_changed", "revoked", "source_changed"])
def test_native_acceptance_requires_complete_fresh_evidence(tmp_path, monkeypatch, failure):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    main = "c"*40
    initial = {"test_source": "def test_a(): pass\n", "test": "tests/test_ratio.py",
               "example_count": 3, "current_main_sha": main, "verified_checkout_sha": main,
               "remote_review_verified": False, "reservation_released": False, "authority_mutated": False}
    calls = {"audit": 0, "main": 0, "check": 0}
    def audit(*args, **kwargs):
        calls["audit"] += 1
        return {**initial, "verified_checkout_sha": "d"*40} if failure == "checkout_changed" and calls["audit"] == 2 else initial
    monkeypatch.setattr(ea, "audit", audit)
    def main_head(repo):
        calls["main"] += 1
        return "d"*40 if failure == "main_moved" and calls["main"] == 2 else main
    def check():
        calls["check"] += 1
        if failure == "revoked" and calls["check"] == 4:
            raise RuntimeError("EXECUTION_AUTHORITY_REVOKED")
    def targeted(tree, test, check, timeout):
        if test == initial["test"]:
            return {"ok": failure != "repo_tests", "returncode": int(failure == "repo_tests")}
        assert Path(test).read_text() == initial["test_source"]
        if failure == "source_changed":
            Path(test).write_text("changed")
        return {"ok": True, "returncode": 0,
                "output_tail": "2 passed, 1 skipped" if failure == "skipped" else "3 passed in 0.1s"}
    def preflight(tree, check, timeout):
        return {"ok": True, "returncode": 1 if failure == "baseline" else 0,
                "baseline_match": failure == "baseline",
                "command": "other" if failure == "wrong_command" else "python engineering/preflight.py"}
    kwargs = dict(main_head=main_head, check=check, targeted=targeted, preflight=preflight)
    if failure is None:
        result = ea.verify_native(checkout, scratch, {"repository": "jweter/core"}, {}, {}, **kwargs)
        assert result["status"] == "NATIVE_ACCEPTANCE_VERIFIED"
        assert result["owner_examples_verified"] == 3 and result["native_preflight_verified"]
        assert not result["remote_review_verified"] and not result["reservation_released"]
        assert "test_source" not in result
    else:
        with pytest.raises((ea.AcceptanceRefused, RuntimeError)):
            ea.verify_native(checkout, scratch, {"repository": "jweter/core"}, {}, {}, **kwargs)
    assert list(scratch.iterdir()) == []

@pytest.mark.parametrize("result,kind,rc,baseline", [
    ({"command": "prepare repository environment", "returncode": None, "environment": "FAILED"},
     "environment_preparation", None, False),
    ({"command": "probe Core fixture dependency", "returncode": None, "environment": "DEPENDENCY_BLOCKED"},
     "dependency_probe", None, False),
    ({"command": "python engineering/preflight.py", "returncode": 1, "baseline_match": True},
     "canonical_preflight", 1, True),
    ({"command": "untrusted command", "returncode": True}, "unknown", None, False),
    (None, "unknown", None, False),
])
def test_failure_diagnostic_classifies_without_granting_acceptance(result, kind, rc, baseline):
    exc = ea.NativeCheckRefused("EXACT_CURRENT_MAIN_PREFLIGHT_FAILED", result)
    assert isinstance(exc, ea.AcceptanceRefused)
    assert exc.diagnostic["command_kind"] == kind
    assert exc.diagnostic["returncode"] == rc
    assert exc.diagnostic["baseline_match"] is baseline
    assert "native_preflight_verified" not in exc.diagnostic


def test_failure_diagnostic_keeps_first_failure_and_omits_raw_payload():
    import json
    result = {"command": "python engineering/preflight.py", "returncode": 1,
              "failure_diagnostic": "ModuleNotFoundError: secret-value\nFAILED tests/test_one.py::test_case[private-data]",
              "output_tail": "AssertionError: another-secret"}
    report = ea.NativeCheckRefused("EXACT_CURRENT_MAIN_PREFLIGHT_FAILED", result).diagnostic
    assert report["failure_types"] == ["ModuleNotFoundError", "AssertionError"]
    assert report["failed_tests"] == ["tests/test_one.py::test_case"]
    assert "secret" not in json.dumps(report) and "private-data" not in json.dumps(report)
