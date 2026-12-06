"""External merge acceptance uses immutable owner examples, not previous model guesses."""
from copy import deepcopy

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
