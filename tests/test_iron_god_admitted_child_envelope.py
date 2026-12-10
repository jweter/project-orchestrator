"""The edit envelope of a REAL admitted decomposed child, built through the drafter and admission code, not by hand.

A child request carries a glob in ``allowed_paths`` (``tests/**``), but admission only accepts a level-1 item whose
``tests`` is exactly one explicit ``test_*.py`` file, so the admitted item's envelope (``backlog.edit_files``) is always
explicit files. Anything that decides "may these siblings run together" must read the ITEM, never the request.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from project_orchestrator import iron_god_backlog as backlog
from project_orchestrator import iron_god_local_drafter as drafter
from project_orchestrator import iron_god_product_lane as lane
from project_orchestrator import iron_god_roadmap_refill as refill
from project_orchestrator import iron_god_task_decomposer as td

REPO = "jweter/demo"
HEAD = "a" * 40
ROADMAP = "engineering/capability-graph.json#cap/slice"


def _sub(key: str, module: str, fn: str, value: int) -> dict:
    return {"key": key, "title": key, "depends_on": [], "module_path": module, "function_name": fn,
            "signature": f"def {fn}(x: int) -> int:", "done_when": f"{fn} works",
            "acceptance_examples": [{"call": "{fn}(1)", "expected": value, "why": "basic"},
                                    {"call": "{fn}(2)", "expected": value * 2, "why": "double"}]}


def _admit_children(tmp_path: Path, test_paths: dict[str, str] | None = None) -> list[dict]:
    """Two independent children through request -> plan_to_draft -> draft_problems -> stamp; returns approved items."""
    plan = {"schema_version": 1, "status": "ACTIVE", "parent_id": "RM-demo-cap-slice-abcd1234", "repository": REPO,
            "roadmap_ref": ROADMAP, "capability": "cap", "slice": "slice", "objective": "o", "slice_acceptance": ["a"],
            "allowed_paths": ["pkg/**", "tests/**"], "forbidden_paths": [], "created_at": "2026-12-09",
            "planned_at_head": HEAD, "capability_level": 4, "coverage": {}, "residual": [], "oracle": "SELF_AUTHORED",
            "subtasks": [_sub("t1", "pkg/alpha.py", "alpha", 1), _sub("t2", "pkg/beta.py", "beta", 2)]}
    lane_root = tmp_path / "lane"
    td.atomic_json(td.plan_path(lane_root, plan["parent_id"]), plan)
    items = []
    for request in td.child_requests(lane_root, REPO, HEAD, [], {}):
        request["route"] = {"builder": refill.LOCAL}
        sub = next(s for s in plan["subtasks"] if s["key"] == request["decomposition"]["key"])
        fn = sub["function_name"]
        validated = {"function_name": fn, "module_path": sub["module_path"], "signature": sub["signature"],
                     "test_path": (test_paths or {}).get(sub["key"], f"tests/test_{fn}.py"),
                     "examples": [{"call": e["call"].replace("{fn}", fn), "expected": e["expected"], "why": e["why"]}
                                  for e in sub["acceptance_examples"]],
                     "acceptance_criteria": ["works"], "objective": "do it", "note": ""}
        draft = drafter.plan_to_draft(request, {"examples": []}, validated)
        assert refill.draft_problems(draft, request, items=[], reserved=set(), head=HEAD,
                                     changed_since=lambda _a, _b: set(), max_level=2) == []
        item = refill.stamp(draft, request, "engineering/capability-graph.json")
        assert backlog.item_problems(item) == []
        items.append((request, item))
    return items


def test_a_real_admitted_child_has_an_explicit_envelope_even_though_its_request_has_a_glob(tmp_path):
    pairs = _admit_children(tmp_path)
    assert len(pairs) == 2
    for request, item in pairs:
        assert "tests/**" in request["allowed_paths"]  # the REQUEST carries a glob
        files = backlog.edit_files(item)
        assert len(files) == 2 and not any(ch in path for path in files for ch in "*?[]")  # the ITEM never does
        assert {Path(p).name for p in files} == {Path(item["interfaces"][0]).name, Path(item["tests"][0]).name}
    envelopes = [backlog.edit_files(item) for _request, item in pairs]
    assert envelopes[0].isdisjoint(envelopes[1])


def test_admission_refuses_a_glob_as_the_approved_test_so_the_envelope_can_never_become_one(tmp_path):
    with pytest.raises(AssertionError):  # draft_problems is non-empty: APPROVED_TEST_PATH_UNVERIFIABLE
        _admit_children(tmp_path, {"t1": "tests/**"})


@pytest.mark.skipif(not hasattr(lane, "disjoint_milestone_candidates"), reason="needs #940 on main")
def test_real_siblings_are_batchable_and_a_shared_test_file_forces_one_at_a_time(tmp_path):
    pairs = _admit_children(tmp_path / "a")
    batch = lane.disjoint_milestone_candidates([(REPO, item) for _r, item in pairs], reserved_paths=set(), capacity=2)
    assert [it["id"] for _repo, it in batch] == [item["id"] for _r, item in pairs]
    one = lane.disjoint_milestone_candidates([(REPO, item) for _r, item in pairs], reserved_paths=set(), capacity=1)
    assert len(one) == 1
    shared = _admit_children(tmp_path / "b", {"t1": "tests/test_shared.py", "t2": "tests/test_shared.py"})
    clash = lane.disjoint_milestone_candidates([(REPO, item) for _r, item in shared], reserved_paths=set(), capacity=2)
    assert len(clash) == 1  # same approved test file: never run together
