"""Contract between two deliberately different milestone predicates.

``task_decomposer.ready_sibling_dag`` answers: which plan child may be AUTHORED as a new request (REQUEST_AUTHORABLE).
``product_lane.focused_milestone_candidate`` answers: which already ADMITTED child may be dispatched
(ADMITTED_DISPATCHABLE). One does not imply the other, so neither may gate the other. These tests pin the relation
observed on main so an integration cannot silently conflate them.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from project_orchestrator import iron_god_product_lane as lane
from project_orchestrator import iron_god_task_decomposer as td

REPO = "repo-a"
ROADMAP = "engineering/capability-graph.json#cap/slice"


def _plan(parent: str = "M") -> dict:
    def sub(key: str, deps: list[str]) -> dict:
        return {"key": key, "title": key, "depends_on": deps, "module_path": f"pkg/{key}.py", "function_name": key,
                "signature": f"def {key}() -> int:", "done_when": key, "acceptance_examples": []}

    return {"schema_version": 1, "status": "ACTIVE", "parent_id": parent, "repository": REPO, "roadmap_ref": ROADMAP,
            "capability": "cap", "slice": "slice", "objective": "o", "slice_acceptance": ["a"],
            "allowed_paths": ["pkg/**", "tests/**"], "forbidden_paths": [], "created_at": "2026-12-09",
            "planned_at_head": "a" * 40, "subtasks": [sub("t1", []), sub("t2", ["t1"])], "coverage": {},
            "residual": [], "oracle": "SELF_AUTHORED"}


def _child(ident: str) -> dict:
    key = ident.split("-")[1]
    return {"id": ident, "repository": REPO, "status": "approved", "assignee": "iron-god", "level": 1,
            "depends_on": [], "interfaces": [], "roadmap_ref": f"{ROADMAP}.{key}"}


def _both(tmp_path: Path, items: list[dict], ledger: dict):
    lane_root = tmp_path / "lane"
    td.atomic_json(td.plan_path(lane_root, "M"), _plan())
    (plan,) = td.ready_sibling_dag(lane_root, REPO, items, ledger)
    nodes = {n["key"]: n for n in plan["nodes"]}
    focused = lane.focused_milestone_candidate(td.load_plans(lane_root), [REPO], set(), items, ledger, max_level=1)
    return nodes, (focused[1]["id"] if focused else None)


def test_with_nothing_admitted_a_child_is_authorable_but_nothing_is_dispatchable(tmp_path):
    nodes, focused = _both(tmp_path, [], {})
    assert nodes["t1"]["ready"] and not nodes["t2"]["ready"] and focused is None


@pytest.mark.parametrize("row", [None, {"outcome": "PENDING", "attempts": 0}])
def test_an_admitted_child_with_no_live_packet_is_dispatchable_but_not_authorable(tmp_path, row):
    ledger = {"items": {"M-t1": row} if row else {}}
    nodes, focused = _both(tmp_path, [_child("M-t1")], ledger)
    assert focused == "M-t1"  # ADMITTED_DISPATCHABLE
    assert nodes["t1"]["ready"] is False  # NOT request-authorable: re-authoring would duplicate the admitted child
    # The projection cannot tell this from a live worker (status PENDING either way), so dispatch must keep using
    # backlog.exclusion and never infer a live packet from this label.
    assert nodes["t1"]["status"] == "PENDING"


def test_a_live_packet_is_neither_authorable_nor_dispatchable(tmp_path):
    ledger = {"items": {"M-t1": {"outcome": "DISPATCHED", "attempts": 1}}}
    nodes, focused = _both(tmp_path, [_child("M-t1")], ledger)
    assert nodes["t1"]["ready"] is False and focused is None


def test_a_blocked_dependency_blocks_both(tmp_path):
    nodes, focused = _both(tmp_path, [_child("M-t2")], {})  # t2 admitted but t1 is not done
    assert nodes["t2"]["ready"] is False and focused is None
    nodes, focused = _both(tmp_path, [_child("M-t1"), _child("M-t2")], {"items": {"M-t1": {"outcome": "MERGED"}}})
    assert nodes["t1"]["wait_reason"] == "DONE" and focused == "M-t2"  # dependency done: only the admitted t2 moves


def test_an_exhausted_old_revision_hands_over_to_the_latest_revision_in_both(tmp_path):
    items = [_child("M-t1"), _child("M-t1-r1")]
    nodes, focused = _both(tmp_path, items, {"items": {"M-t1": {"outcome": "FAIL", "attempts": 3}}})
    assert nodes["t1"]["latest_id"] == "M-t1-r1" and focused == "M-t1-r1"


_LEDGER = {"items": {"M-t1": {"outcome": "FAIL", "attempts": 1}}}  # old revision still has an attempt left


@pytest.mark.xfail(strict=True, reason=(
    "OBSERVED 2026-12-10 on main 15db6b19, ascending list order [t1, t1-r1]: the older revision still has attempts "
    "left, so focused_milestone_candidate returns the FIRST non-excluded item (M-t1) while the canonical latest child "
    "is M-t1-r1 (the projection's latest_id). If the rule is 'exact latest child identity', fix the product lane and "
    "delete this xfail (strict: it flips to a failure once fixed)."))
def test_focus_returns_the_exact_latest_child_in_ascending_order(tmp_path):
    nodes, focused = _both(tmp_path, [_child("M-t1"), _child("M-t1-r1")], _LEDGER)
    assert nodes["t1"]["latest_id"] == "M-t1-r1" and focused == "M-t1-r1"


@pytest.mark.xfail(strict=True, reason=(
    "OBSERVED 2026-12-10: 'latest revision' is the LAST ITEM IN LIST ORDER (roadmap_refill.revisions), not the highest "
    "-rN. With [t1-r1, t1] the projection reports latest_id=M-t1 while focus returns M-t1-r1, so the two disagree the "
    "other way. Harmless only while the backlog is always loaded in ascending revision order; a shared predicate "
    "should sort by revision number."))
def test_the_latest_revision_does_not_depend_on_list_order(tmp_path):
    nodes, focused = _both(tmp_path, [_child("M-t1-r1"), _child("M-t1")], _LEDGER)
    assert nodes["t1"]["latest_id"] == "M-t1-r1" and focused == "M-t1-r1"
