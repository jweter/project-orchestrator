"""Durable one-shot claims are additional charged attempts, not normal retries."""
import copy
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import json

import pytest

from project_orchestrator import iron_god_backlog as backlog
from project_orchestrator import iron_god_recovery_reservation as reservation
from scripts import iron_god_lineage_recovery as recovery

BASE = "a"*40
RELEASE = "b"*40
LEASE = "c"*32
IDENT = "RM-recovery"
NEW = "PRODUCT-TEST-20261207T130000Z"
OLD = ["PRODUCT-TEST-20261207T100000Z", "PRODUCT-TEST-20261207T110000Z",
       "PRODUCT-TEST-20261207T120000Z"]
OUTCOME = "FAIL: BACKLOG_SLICE_INVALID: PLAN_EXAMPLES_INSUFFICIENT: 9 usable"


@pytest.fixture
def world(tmp_path, monkeypatch):
    item = {"id": IDENT, "repository": "jweter/test", "status": "approved",
            "assignee": "iron-god", "origin": "roadmap-derived", "level": 1,
            "interfaces": ["pkg/f.py"], "depends_on": [], "tests": ["tests/test_f.py"],
            "build": {"function_name": "f", "module_path": "pkg/f.py"}}
    items = [item]
    state = {"schema_version": 1, "items": {IDENT: {"packets": OLD[:], "attempts": 3,
                                                   "outcome": OUTCOME}}}
    def write():
        backlog.state_path(tmp_path).write_text(json.dumps(state), encoding="utf-8")
    state["items"][IDENT]["engineering_failure_packets"] = {
        p: "INVALID_ADMITTED_PLAN" for p in OLD}
    write()
    plan = {"module_path": "pkg/f.py", "examples": ["verified"]}
    proof = {"status": "LINEAGE_PLAN_RECOVERY_CANDIDATE_ONLY", "item_id": IDENT,
             "repository": item["repository"], "admitted_item_sha256": recovery._digest(item),
             "history_sha256": recovery._digest(state["items"]),
             "base_sha": BASE, "attempt_count": 3, "current_remote_head_verified": True,
             "dispatch_authorized": False, "attempt_budget_reset": False,
             "packet_proofs": [{"validator_revision": RELEASE}],
             "candidate_plan": plan, "candidate_plan_sha256": recovery._digest(plan),
             "candidate_build": {"module_path": "pkg/f.py", "examples": ["raw cases"]}}
    monkeypatch.setattr(reservation.refill, "admitted_items", lambda *_: copy.deepcopy(items))
    monkeypatch.setattr(recovery, "verify", lambda *_: copy.deepcopy(proof))
    monkeypatch.setattr(recovery, "_remote_main", lambda *_: BASE)
    monkeypatch.setattr(recovery.original, "_git", lambda _tree, *args: BASE if args[0]=="rev-parse" else "")
    def claim(**kw):
        args = dict(approved=items, max_level=1, packet_id=NEW, release_sha=RELEASE, lease_id=LEASE,
                    owner_and_lease_current=lambda: True, current_owned_paths=lambda: set())
        args.update(kw)
        return reservation.reserve_verified_plan(tmp_path, tmp_path, item, **args)
    return tmp_path, state, item, items, proof, write, claim


def test_one_shot_durable_claim_retains_every_packet_and_is_not_a_worker_launch(world):
    root, state, item, items, proof, _, claim = world
    assert backlog.exclusion(item, state, items=items, done=set(), max_level=1)[0] == "ENGINEERING_RECOVERY_REQUIRED"
    assert backlog.next_item(items, state, item["repository"], max_level=1) is None
    result = claim()
    row = backlog.load_state(root)["items"][IDENT]
    assert row["packets"] == OLD + [NEW] and row["attempts"] == 4
    assert row["outcome"] == backlog.ENGINEERING_RECOVERY_RESERVED
    assert row["engineering_failure_packets"] == state["items"][IDENT]["engineering_failure_packets"]
    assert row["engineering_recovery_reservation"] == result["receipt"]
    assert not result["worker_launched"] and not result["ordinary_attempt_budget_reset"]
    assert result["receipt"]["prior_attempt_count"] == 3
    with pytest.raises(ValueError):
        claim(packet_id="PRODUCT-TEST-20261207T140000Z")
    assert backlog.load_state(root)["items"][IDENT] == row
    backlog.record_item(root, IDENT, packet_id=OLD[0], outcome=OUTCOME)
    backlog.record_block(root, IDENT, outcome="BLOCKED_CONFLICT: stale report")
    assert backlog.load_state(root)["items"][IDENT] == row
    backlog.record_item(root, IDENT, packet_id=NEW, outcome="DISPATCHED")
    backlog.record_item(root, IDENT, packet_id=NEW, outcome="FAIL: SLICE_TESTS_FAILED")
    backlog.record_item(root, IDENT, packet_id=NEW, outcome="DISPATCHED")
    final = backlog.load_state(root)["items"][IDENT]
    assert final["attempts"] == 4 and final["outcome"] == "FAIL: SLICE_TESTS_FAILED"
    assert final["engineering_recovery_reservation"]["stage"] == "OUTCOME_RECORDED"
    assert backlog.plan_recovery_exclusion(item, backlog.load_state(root), items=items, max_level=1)


@pytest.mark.parametrize("fault", ["owner", "lease", "release", "changed_history", "owned", "active",
                                  "dependency", "level", "unknown_owner", "changed_candidate"])
def test_refuses_without_spending_attempt(world, fault):
    root, state, item, items, proof, write, claim = world
    kwargs = {}
    if fault == "owner":
        calls = iter([True, False])
        kwargs["owner_and_lease_current"] = lambda: next(calls)
    elif fault == "lease":
        kwargs["lease_id"] = "invalid"
    elif fault == "release":
        kwargs["release_sha"] = "d"*40
    elif fault == "changed_history":
        proof["history_sha256"] = "0"*64
    elif fault == "owned":
        kwargs["current_owned_paths"] = lambda: {"pkg/f.py"}
    elif fault == "active":
        (root/"active.json").write_text("{}", encoding="utf-8")
    elif fault == "dependency":
        item["depends_on"] = ["uncompleted"]
        proof["admitted_item_sha256"] = recovery._digest(item)
    elif fault == "level":
        kwargs["max_level"] = 0
    elif fault == "unknown_owner":
        state["items"]["other"] = {"packets": ["other"], "outcome": "DISPATCHED", "attempts": 1}
        write()
    else:
        proof["candidate_plan"]["examples"] = ["changed"]
    before = backlog.state_path(root).read_bytes()
    with pytest.raises(ValueError):
        claim(**kwargs)
    assert backlog.state_path(root).read_bytes() == before

def test_two_contending_claims_can_record_only_one_reservation(world, monkeypatch):
    root, _, _, _, proof, _, claim = world
    barrier = Barrier(2)
    def simultaneous(*args):
        barrier.wait(timeout=10)
        return copy.deepcopy(proof)
    monkeypatch.setattr(recovery, "verify", simultaneous)
    def run(pid):
        try:
            return claim(packet_id=pid)["status"]
        except ValueError:
            return "REFUSED"
    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(run, [NEW, "PRODUCT-TEST-20261207T140000Z"]))
    assert sorted(outcomes) == ["RECOVERY_RESERVATION_RECORDED", "REFUSED"]
    row = backlog.load_state(root)["items"][IDENT]
    assert row["attempts"] == 4 and len(row["packets"]) == 4


def test_environment_refund_does_not_restore_one_shot_permission(world):
    root, _, item, items, _, _, claim = world
    claim()
    backlog.record_item(root, IDENT, packet_id=NEW, outcome="ENVIRONMENT_FAILURE: EXECUTION_AUTHORITY_REVOKED")
    state = backlog.load_state(root)
    assert state["items"][IDENT]["attempts"] == 3  # existing owner refund policy
    assert state["items"][IDENT]["packets"] == OLD + [NEW]
    assert state["items"][IDENT]["engineering_recovery_reservation"]["stage"] == "OUTCOME_RECORDED"
    assert backlog.plan_recovery_exclusion(item, state, items=items, max_level=1)

def test_packet_binding_and_live_worker_gate(world):
    from project_orchestrator import iron_god_recovery_launch as launch
    root, _, item, _, _, _, claim = world
    result = claim()
    packet = {"packet_id": NEW, "repository": item["repository"], "base_sha": BASE,
              "branch": "iron-god/test/turn", "worktree": str(root / "worktree"),
              "slice": {"id": IDENT, "build": item["build"]}}
    bound = launch.bind(packet, result, generation=17, supervisor_id="supervisor")
    assert bound["slice"]["build"] == result["candidate_build"]
    assert packet["slice"]["build"] == item["build"]
    assert launch.pending(backlog.load_state(root)) == {IDENT: NEW}
    active = {"packet_id": NEW, "task_id": IDENT, "repository": item["repository"],
              "base_sha": BASE, "branch": packet["branch"], "worktree": packet["worktree"],
              "lease_id": LEASE, "launch_state": "SPAWN_UNCONFIRMED",
              "recovery_packet_sha256": launch.digest(bound)}
    (root/"active.json").write_text(json.dumps(active), encoding="utf-8")
    assert launch.verify(root, bound, release_sha=RELEASE) == bound["engineering_recovery"]
    backlog.record_item(root, IDENT, packet_id=NEW, outcome="DISPATCHED")
    active["launch_state"] = "SPAWN_CONFIRMED"
    (root/"active.json").write_text(json.dumps(active), encoding="utf-8")
    assert launch.verify(root, bound, release_sha=RELEASE) == bound["engineering_recovery"]
    for field in ("base_sha", "repository", "branch", "worktree"):
        bad = {**bound, field: "changed"}
        with pytest.raises(ValueError):
            launch.verify(root, bad, release_sha=RELEASE)
    with pytest.raises(ValueError):
        launch.verify(root, bound, release_sha="d"*40)
    stripped = {k: v for k, v in bound.items() if k != "engineering_recovery"}
    with pytest.raises(ValueError):
        launch.verify(root, stripped, release_sha=RELEASE)
    bad = copy.deepcopy(bound)
    bad["slice"]["build"]["examples"] = ["other"]
    with pytest.raises(ValueError):
        launch.verify(root, bad, release_sha=RELEASE)
    (root/"active.json").unlink()
    with pytest.raises(OSError):
        launch.verify(root, bound, release_sha=RELEASE)
    assert launch.pending(backlog.load_state(root)) == {IDENT: NEW}
    backlog.record_item(root, IDENT, packet_id=NEW, outcome="FAIL: SLICE_TESTS_FAILED")
    assert launch.pending(backlog.load_state(root)) == {}
    with pytest.raises(ValueError):
        launch.verify(root, bound, release_sha=RELEASE)


def test_corrupt_recovery_record_cannot_disappear_from_pending(world):
    from project_orchestrator import iron_god_recovery_launch as launch
    root, _, _, _, _, _, claim = world
    claim()
    state = backlog.load_state(root)
    state["items"][IDENT].pop("engineering_recovery_reservation")
    with pytest.raises(ValueError):
        launch.pending(state)
