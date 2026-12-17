"""Regression for recovery after failed worker packets, not owner pauses or CI waits."""
from __future__ import annotations

import pytest

from project_orchestrator import iron_god_backlog as backlog
from project_orchestrator import iron_god_product_lane as lane


def item(ident, repo):
    return {"id": ident, "repository": repo, "status": "approved",
            "assignee": "iron-god", "level": 1, "depends_on": [], "interfaces": []}


def state(outcome="FAIL: SLICE_TESTS_FAILED", packet="PACKET-A"):
    return {"schema_version": 1, "items": {
        "A": {"outcome": outcome, "attempts": 1, "packets": [packet]},
    }}


def select(ledger, *, selected="repo-a", chosen=None, approved=None, busy=None, routable=None, plans=None):
    chosen = chosen if chosen is not None else {"repo-a": item("A", "repo-a"),
                                                 "repo-b": item("B", "repo-b")}
    approved = approved if approved is not None else list(chosen.values())
    return lane.choose_failed_worker_alternative(
        selected, ["repo-a", "repo-b"], busy or set(), chosen,
        approved, ledger, max_level=1, routable=routable, plans=plans,
    )


def test_failed_worker_prefers_other_approved_repository():
    result = select(state())
    assert result is not None
    repo, selected, packet = result
    assert (repo, selected["id"], packet) == ("repo-b", "B", "PACKET-A")


def test_owner_pause_environment_and_accepted_worker_are_not_code_failures():
    for outcome in ("ENVIRONMENT_FAILURE: WAITING_FOR_MEMORY",
                    "CANCELLED", "ACCEPTED_LOCAL", "MERGED", "DISPATCHED"):
        assert select(state(outcome)) is None


def test_blocked_or_unroutable_candidate_is_never_selected():
    assert select(state(), busy={"repo-b"}) is None
    assert select(state(), routable=lambda task: False) is None


def test_fallback_can_use_another_approved_item_in_same_repo():
    a, c = item("A", "repo-a"), item("C", "repo-a")
    assert select(state(), chosen={"repo-a": a}, approved=[a, c]) == (
        "repo-a", c, "PACKET-A"
    )


def test_unapproved_same_repo_item_is_not_an_alternative():
    a, c = item("A", "repo-a"), item("C", "repo-a")
    c["status"] = "proposed"
    assert select(state(), chosen={"repo-a": a}, approved=[a, c]) is None


def test_one_durable_diversion_per_failure_without_resetting_attempts(tmp_path):
    backlog.record_item(tmp_path, "A", packet_id="PACKET-A",
                        outcome="FAIL: SLICE_TESTS_FAILED")
    before = backlog.load_state(tmp_path)["items"]["A"]
    assert before["attempts"] == 1
    assert select(backlog.load_state(tmp_path)) is not None
    assert backlog.record_recovery_diversion(
        tmp_path, "A", failed_packet_id="PACKET-A",
        alternative_packet_id="PACKET-B", alternative_item_id="B"
    )
    assert not backlog.record_recovery_diversion(
        tmp_path, "A", failed_packet_id="PACKET-A",
        alternative_packet_id="PACKET-C", alternative_item_id="C"
    )
    after = backlog.load_state(tmp_path)
    assert after["items"]["A"]["attempts"] == 1
    assert after["items"]["A"]["recovery_alternative_packet"] == "PACKET-B"
    assert select(after) is None
    # A genuinely new failed worker packet merits another *bounded* detour.
    backlog.record_item(tmp_path, "A", packet_id="PACKET-C",
                        outcome="FAIL: SLICE_TESTS_FAILED")
    assert select(backlog.load_state(tmp_path)) is not None
    assert not backlog.record_recovery_diversion(
        tmp_path, "A", failed_packet_id="PACKET-A",
        alternative_packet_id="PACKET-D", alternative_item_id="B"
    )


def test_record_does_not_invent_an_event_or_reassign_itself(tmp_path):
    assert not backlog.record_recovery_diversion(
        tmp_path, "UNKNOWN", failed_packet_id="X",
        alternative_packet_id="Y", alternative_item_id="Z"
    )
    backlog.record_item(tmp_path, "A", packet_id="X", outcome="PASS")
    assert not backlog.record_recovery_diversion(
        tmp_path, "A", failed_packet_id="X",
        alternative_packet_id="Y", alternative_item_id="B"
    )
    backlog.record_item(tmp_path, "A", packet_id="Z", outcome="FAIL: NO_PROGRESS")
    assert not backlog.record_recovery_diversion(
        tmp_path, "A", failed_packet_id="Z",
        alternative_packet_id="Z", alternative_item_id="A"
    )


def _milestone(parent="M", repo="repo-a", created="2026-12-09"):
    return {"status": "ACTIVE", "parent_id": parent, "repository": repo,
            "roadmap_ref": "engineering/capability-graph.json#cap/slice",
            "created_at": created,
            "subtasks": [{"key": "t1", "depends_on": []},
                         {"key": "t2", "depends_on": ["t1"]}]}


def _child(plan, key, suffix=""):
    task = item(f"{plan['parent_id']}-{key}{suffix}", plan["repository"])
    task["roadmap_ref"] = f"{plan['roadmap_ref']}.{key}"
    return task


def _focus(plans, tasks, ledger=None, busy=None, routable=None):
    return lane.focused_milestone_candidate(
        plans, ["repo-a", "repo-b"], busy or set(), tasks, ledger or {},
        max_level=1, routable=routable,
    )


def test_focus_prefers_active_milestone_over_unrelated_backlog():
    plan = _milestone()
    child = _child(plan, "t1")
    assert _focus([plan], [item("A", "repo-a"), item("B", "repo-b"), child]) == ("repo-a", child)


def test_focus_respects_dependency_and_exact_child_identity():
    plan = _milestone()
    first, second = _child(plan, "t1"), _child(plan, "t2", "-r1")
    assert _focus([plan], [second]) is None
    ledger = {"items": {first["id"]: {"outcome": "MERGED"}}}
    assert _focus([plan], [first, second], ledger) == ("repo-a", second)
    wrong = {**second, "roadmap_ref": "other"}
    assert _focus([plan], [first, wrong], ledger) is None


def test_focus_falls_back_when_sibling_cannot_be_admitted():
    plan = _milestone()
    child = _child(plan, "t1")
    assert _focus([plan], [child], busy={"repo-a"}) is None
    assert _focus([plan], [child], routable=lambda _: False) is None
    assert _focus([plan], [{**child, "status": "proposed"}]) is None
    assert _focus([plan], [child], {"items": {child["id"]: {"outcome": "DISPATCHED"}}}) is None
    assert _focus([{**plan, "status": "DONE"}], [child]) is None


def test_focus_chooses_oldest_ready_milestone_not_oldest_blocked_one():
    old = _milestone("old", created="2026-12-01")
    new = _milestone("new", repo="repo-b", created="2026-12-09")
    first, second = _child(old, "t1"), _child(new, "t1")
    assert _focus([new, old], [second, first]) == ("repo-a", first)
    assert _focus([new, old], [second, first], busy={"repo-a"}) == ("repo-b", second)


def _recovery_world():
    plan = _milestone()
    plan["subtasks"].append({"key": "t3", "depends_on": []})
    failed = _child(plan, "t1")
    dependent = _child(plan, "t2")
    sibling = _child(plan, "t3")
    other = item("B", "repo-b")
    ledger = {"items": {failed["id"]: {"outcome": "FAIL: SLICE_TESTS_FAILED",
                                        "attempts": 1, "packets": ["PACKET-A"]}}}
    chosen = {"repo-a": failed, "repo-b": other}
    return plan, failed, dependent, sibling, other, ledger, chosen


def test_recovery_prefers_independent_sibling_of_same_milestone():
    plan, failed, dependent, sibling, other, ledger, chosen = _recovery_world()
    approved = [failed, dependent, other, sibling]
    assert select(ledger, chosen=chosen, approved=approved, plans=[plan]) == (
        "repo-a", sibling, "PACKET-A"
    )


def test_recovery_falls_back_when_sibling_not_ready_or_routable():
    plan, failed, dependent, sibling, other, ledger, chosen = _recovery_world()
    approved = [failed, dependent, other, sibling]
    assert select(ledger, chosen=chosen, approved=approved, plans=[plan],
                  routable=lambda task: task["id"] != sibling["id"]) == ("repo-b", other, "PACKET-A")
    assert select(ledger, chosen=chosen, approved=[failed, dependent, other],
                  plans=[plan]) == ("repo-b", other, "PACKET-A")


def test_recovery_does_not_count_failed_child_revision_as_independent_work():
    plan, failed, dependent, sibling, other, ledger, chosen = _recovery_world()
    revision = _child(plan, "t1", "-r1")
    assert select(ledger, chosen={"repo-a": failed}, approved=[failed, revision],
                  plans=[plan]) is None


def test_recovery_requires_exact_parent_membership():
    plan, failed, dependent, sibling, other, ledger, chosen = _recovery_world()
    failed["roadmap_ref"] = "unrelated"
    assert select(ledger, chosen=chosen, approved=[failed, sibling, other],
                  plans=[plan]) == ("repo-b", other, "PACKET-A")


def _context_plan():
    return {**_milestone(), "objective": "Deliver the shared feature",
            "slice_acceptance": ["Integrated feature passes native tests"],
            "planned_at_head": "a" * 40}


def test_worker_context_preserves_parent_and_exact_child_revision():
    plan = _context_plan()
    child = _child(plan, "t2", "-r1")
    context = lane.milestone_worker_context([plan], child, repository="repo-a", base="b" * 40)
    assert context == {
        "parent_id": "M", "child_id": "M-t2-r1", "child_key": "t2",
        "repository": "repo-a", "roadmap_ref": plan["roadmap_ref"],
        "parent_objective": plan["objective"], "parent_acceptance": plan["slice_acceptance"],
        "dependency_keys": ["t1"], "planned_at_head": "a" * 40, "dispatch_base": "b" * 40,
        "authority": "CONTEXT_ONLY",
    }
    plan["slice_acceptance"].append("later change")
    plan["subtasks"][1]["depends_on"].append("t3")
    assert context["parent_acceptance"] == ["Integrated feature passes native tests"]
    assert context["dependency_keys"] == ["t1"]


def test_worker_context_refuses_unrelated_or_ambiguous_parent():
    plan = _context_plan()
    child = _child(plan, "t1")
    for plans, task, repo in [
        ([plan], None, "repo-a"),
        ([plan], child, "repo-b"),
        ([plan], {**child, "roadmap_ref": "other"}, "repo-a"),
        ([{**plan, "status": "DONE"}], child, "repo-a"),
        ([plan, plan], child, "repo-a"),
        ([{**plan, "slice_acceptance": []}], child, "repo-a"),
    ]:
        assert lane.milestone_worker_context(plans, task, repository=repo, base="b" * 40) is None


def test_milestone_candidates_collect_ready_siblings_not_unrelated_plans():
    plan = _milestone()
    plan["subtasks"].append({"key": "t3", "depends_on": []})
    other = _milestone("Other", repo="repo-b", created="2026-12-10")
    first, dependent, sibling = (_child(plan, key) for key in ("t1", "t2", "t3"))
    tasks = [first, dependent, sibling, _child(other, "t1")]
    result = lane.focused_milestone_candidates(
        [other, plan], ["repo-a", "repo-b"], set(), tasks, {}, max_level=1
    )
    assert result == [("repo-a", first), ("repo-a", sibling)]
    assert _focus([plan], tasks) == result[0]


def test_focus_selects_canonical_latest_admitted_revision_not_first():
    plan = _milestone()
    original, revision = _child(plan, "t1"), _child(plan, "t1", "-r1")
    for tasks in ([original, revision], [revision, original]):
        assert _focus([plan], tasks) == ("repo-a", revision)
        assert _focus([plan], tasks,
                      {"items": {revision["id"]: {"outcome": "DISPATCHED"}}}) is None


def test_focus_skips_ambiguous_duplicate_latest_identity():
    plan = _milestone()
    child = _child(plan, "t1")
    assert _focus([plan], [child, dict(child)]) is None


def test_disjoint_milestone_batch_respects_existing_and_sibling_paths():
    plan = _milestone()
    first, overlap, second, unknown, reserved = (
        _child(plan, key) for key in ("t1", "t2", "t3", "t4", "t5")
    )
    first["interfaces"] = ["pkg/alpha.py"]
    overlap["interfaces"] = ["PKG\\ALPHA.py"]
    second["interfaces"] = ["pkg/beta.py"]
    reserved["interfaces"] = ["tests/reserved.py"]
    candidates = [("repo-a", task) for task in (first, overlap, second, unknown, reserved)]
    before = set(["TESTS/reserved.py"])
    assert lane.disjoint_milestone_candidates(candidates, reserved_paths=before, capacity=19) == [
        ("repo-a", first), ("repo-a", second)
    ]
    assert before == {"TESTS/reserved.py"}
    assert lane.disjoint_milestone_candidates(candidates, reserved_paths=set(), capacity=1) == [
        ("repo-a", first)
    ]
    assert lane.disjoint_milestone_candidates(candidates, reserved_paths=set(), capacity=0) == []


def test_disjoint_milestone_batch_refuses_ambiguous_held_scope():
    plan = _milestone()
    task = _child(plan, "t1")
    task["interfaces"] = ["pkg/core.py"]
    candidates = [("repo-a", task)]
    assert lane.disjoint_milestone_candidates(candidates, reserved_paths={"pkg./other.py"}, capacity=19) == []
    assert lane.disjoint_milestone_candidates(candidates, reserved_paths={"pkg/**"}, capacity=19) == []
    assert lane.disjoint_milestone_candidates(candidates, reserved_paths={"pkg/other.py"}, capacity=19) == candidates


def test_disjoint_milestone_batch_refuses_non_string_reservation():
    task = _child(_milestone(), "t1")
    task["interfaces"] = ["pkg/core.py"]
    assert lane.disjoint_milestone_candidates(
        [("repo-a", task)], reserved_paths={None}, capacity=19
    ) == []


def test_disjoint_milestone_batch_refuses_unknown_reservation_inventory():
    task = _child(_milestone(), "t1")
    task["interfaces"] = ["pkg/core.py"]
    candidates = [("repo-a", task)]
    for inventory in (None, "", "other", {}, {"pkg/other.py": True}, []):
        assert lane.disjoint_milestone_candidates(
            candidates, reserved_paths=inventory, capacity=19
        ) == []
    assert lane.disjoint_milestone_candidates(
        candidates, reserved_paths=set(), capacity=19
    ) == candidates


def test_disjoint_milestone_batch_refuses_unknown_or_unsafe_scope():
    plan = _milestone()
    for path in ("pkg/*.py", "../outside.py", "pkg/./a.py", "C:/outside.py", "pkg/a.py.",
                 "pkg/AUX.py", "pkg/NUL.txt", "pkg/COM1.py", "pkg/lpt9.log", "pkg/com¹.txt"):
        task = _child(plan, "t1")
        task["interfaces"] = [path]
        assert lane.disjoint_milestone_candidates(
            [("repo-a", task)], reserved_paths=set(), capacity=19
        ) == []

@pytest.mark.parametrize("kind", ["stale_approval", "spent", "missing", "duplicate"])
def test_recovery_rechecks_cross_repo_choice_against_canonical_backlog(kind):
    a, b, c = item("A", "repo-a"), item("B", "repo-b"), item("C", "repo-a")
    ledger = state()
    chosen = {"repo-a": a, "repo-b": b}
    canonical = [a, b, c]
    if kind == "stale_approval":
        canonical = [a, {**b, "status": "proposed"}, c]
    elif kind == "spent":
        ledger["items"]["B"] = {"outcome": "FAIL: SLICE_TESTS_FAILED",
                                "attempts": backlog.MAX_ITEM_ATTEMPTS}
    elif kind == "missing":
        canonical = [a, c]
    else:
        canonical = [a, b, dict(b), c]
    assert select(ledger, chosen=chosen, approved=canonical) == ("repo-a", c, "PACKET-A")
    assert select(ledger, chosen=chosen, approved=canonical[:-1]) is None


def test_recovery_uses_canonical_candidate_not_stale_selected_payload():
    a, b = item("A", "repo-a"), item("B", "repo-b")
    current = {**b, "interfaces": ["src/current.py"]}
    assert select(state(), chosen={"repo-a": a, "repo-b": b},
                  approved=[a, current]) == ("repo-b", current, "PACKET-A")
