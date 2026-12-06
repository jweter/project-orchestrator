"""External same-head reservation recovery is exact, conservative, and idempotent."""
import json
from types import SimpleNamespace

import pytest

from project_orchestrator import iron_god_backlog as backlog
from project_orchestrator import iron_god_product_lane as lane_module


HEAD, MERGE = "a"*40, "b"*40
MERGED_AT = "2026-01-02T00:00:00+00:00"
NOW = 1790000000
REPO, PACKET, SLICE = "jweter/knowledge-engine-ai", "packet-1", "slice-1"


@pytest.fixture
def world(tmp_path):
    lane = lane_module.ProductLane(tmp_path)
    lane.packets.mkdir(parents=True)
    lane.reports.mkdir(parents=True)
    (lane.packets / f"{PACKET}.json").write_text(json.dumps({
        "packet_id": PACKET, "repository": REPO, "slice": {"id": SLICE},
    }), encoding="utf-8")
    (lane.reports / f"{PACKET}-verification.json").write_text(json.dumps({
        "packet_id": PACKET, "head_sha": HEAD, "passed": True,
        "checks": [{"name": name, "ok": True} for name in (
            "candidate_commit_present", "candidate_descends_from_exact_base",
            "changed_paths_within_envelope", "fresh_verification_worktree", "builder_change_gates")],
        "worker_verification": [{"command": "python engineering/preflight.py", "ok": True, "returncode": 0}],
    }), encoding="utf-8")
    backlog.record_item(lane.root, SLICE, packet_id=PACKET, outcome="PR_BLOCKED")
    backlog.record_external_merge_observation(lane.root, SLICE, packet_id=PACKET)
    item = {"repository": REPO, "state": "BLOCKED", "head_sha": HEAD,
            "reason": backlog.EXTERNAL_MERGE_REVALIDATION_REQUIRED, "pr": {"number": 7},
            "external_merge_observed": {"head_sha": HEAD, "merge_sha": MERGE, "locally_verified_head": True}}
    pr = {"number": 7, "state": "MERGED", "baseRefName": "main", "headRefOid": HEAD,
          "mergeCommit": {"oid": MERGE}, "isDraft": False, "author": {"login": "jweter"},
          "createdAt": "2026-01-01T00:00:00Z", "mergedAt": MERGED_AT, "reviewDecision": "",
          "statusCheckRollup": [{"name": "Canonical preflight", "status": "COMPLETED", "conclusion": "SUCCESS"}]}
    github = SimpleNamespace(pull_request=lambda *_: pr, review_settled=lambda *_: True,
                             review_threads=lambda *_: [], merged_tree_matches_main=lambda *_: True,
                             merger=SimpleNamespace(ALLOWED_AUTHORS={"jweter"}, PASS_CONCLUSIONS={"SUCCESS", "SKIPPED"}))
    return lane, item, pr, github


def test_exact_reservation_is_recovered_without_another_attempt(world):
    lane, item, _, github = world
    assert lane_module.revalidate_same_head_external_merge(lane, github, PACKET, item, now=NOW)
    assert item["state"] == "MERGED" and item["external_merge_revalidated"]
    state = backlog.load_state(lane.root)["items"][SLICE]
    assert state["outcome"] == "MERGED" and state["attempts"] == 1
    assert state["packets"] == [PACKET]
    assert item["merged_at_utc"] == state["merged_at_utc"] == MERGED_AT
    assert item["external_revalidated_at_utc"] != MERGED_AT
    assert state["external_revalidated_at_utc"] != MERGED_AT
    assert backlog.record_revalidated_external_merge(lane.root, SLICE, packet_id=PACKET, head_sha=HEAD, merge_sha=MERGE, merged_at_utc=MERGED_AT)
    assert not backlog.record_revalidated_external_merge(lane.root, SLICE, packet_id=PACKET, head_sha="c"*40, merge_sha=MERGE, merged_at_utc=MERGED_AT)


@pytest.mark.parametrize("blocker", ["changed_head", "failed_ci", "missing_preflight", "review", "thread",
                                      "tree", "new_packet", "no_local_evidence", "remote_unavailable", "missing_time", "future_time"])
def test_recovery_refuses_unverified_or_newer_ownership(world, blocker):
    lane, item, pr, github = world
    if blocker == "changed_head":
        pr["headRefOid"] = "c"*40
    elif blocker == "failed_ci":
        pr["statusCheckRollup"].append({"name": "quality", "status": "COMPLETED", "conclusion": "FAILURE"})
    elif blocker == "missing_preflight":
        pr["statusCheckRollup"][0]["name"] = "other"
    elif blocker == "review":
        github.review_settled = lambda *_: False
    elif blocker == "thread":
        github.review_threads = lambda *_: [{"resolved": False}]
    elif blocker == "tree":
        github.merged_tree_matches_main = lambda *_: False
    elif blocker == "new_packet":
        backlog.record_item(lane.root, SLICE, packet_id="newer", outcome="DISPATCHED")
    elif blocker == "no_local_evidence":
        (lane.reports / f"{PACKET}-verification.json").unlink()
    elif blocker == "missing_time":
        pr.pop("mergedAt")
    elif blocker == "future_time":
        pr["mergedAt"] = "2099-01-01T00:00:00Z"
    elif blocker == "remote_unavailable":
        def unavailable(*_):
            raise OSError("offline")
        github.pull_request = unavailable
    before = backlog.load_state(lane.root)
    assert not lane_module.revalidate_same_head_external_merge(lane, github, PACKET, item, now=NOW)
    assert item["state"] == "BLOCKED"
    assert backlog.load_state(lane.root) == before

@pytest.fixture
def changed_world(world):
    from project_orchestrator import iron_god_external_acceptance as acceptance

    lane, item, pr, github = world
    lane.handbacks.mkdir()
    packet = {"packet_id": PACKET, "repository": REPO, "base_sha": "d"*40, "slice": {"id": SLICE}}
    handback = {"packet_id": PACKET, "repository": REPO, "head_sha": HEAD}
    (lane.packets / f"{PACKET}.json").write_text(json.dumps(packet), encoding="utf-8")
    (lane.handbacks / f"{PACKET}.json").write_text(json.dumps(handback), encoding="utf-8")
    head, current, release = "c"*40, "e"*40, "f"*40
    item["external_merge_observed"].update(head_sha=head, locally_verified_head=False)
    pr["headRefOid"] = head
    receipt = acceptance.make_receipt(
        {"status": "NATIVE_ACCEPTANCE_VERIFIED", "packet_id": PACKET, "repository": REPO, "slice_id": SLICE,
         "base_sha": packet["base_sha"], "reviewed_head_sha": head, "merge_sha": MERGE,
         "current_main_sha": current, "verified_checkout_sha": current,
         "native_preflight_verified": True, "repository_targeted_verified": True, "native_returncode": 0,
         "example_count": 4, "owner_examples_verified": 4, "reservation_released": False,
         "authority_mutated": False, "contract_sha256": "1"*64, "owner_test_source_sha256": "2"*64},
        packet, handback, item, release_sha=release, generation=1, supervisor_id="supervisor",
        now=lane_module.datetime.fromtimestamp(NOW-30, lane_module.UTC).isoformat(),
    )
    receipt["job_lease_id"] = "lease"
    item["external_native_job"] = {"state": "FINISHED", "lease_id": "lease", "release_sha": release,
                                   "current_main_sha": current, "input_sha256": receipt["input_sha256"],
                                   "owner_generation": 1, "supervisor_instance_id": "supervisor"}
    path = acceptance.receipt_path(lane, PACKET)
    path.write_text(json.dumps(receipt), encoding="utf-8")
    authority = lambda: SimpleNamespace(permitted=True, generation=1, supervisor_instance_id="supervisor")
    return lane, item, pr, github, receipt, path, authority, current, release


@pytest.mark.parametrize("blocker", [None, "receipt_missing", "wrong_release", "wrong_generation",
    "wrong_supervisor", "revoked", "stale", "main_moved", "wrong_packet", "wrong_contract",
    "not_full", "missing_examples", "changed_handback", "newer_packet", "ci", "review", "thread", "pr_moved",
    "revoked_at_commit", "wrong_job", "unharvested"])
def test_changed_head_requires_bound_native_and_fresh_remote_evidence(changed_world, blocker):
    lane, item, pr, github, receipt, path, authority, current, release = changed_world
    if blocker == "receipt_missing":
        path.unlink()
    elif blocker == "wrong_job":
        receipt["job_lease_id"] = "old"
    elif blocker == "unharvested":
        item["external_native_job"]["state"] = "RUNNING"
    elif blocker == "wrong_release":
        receipt["release_sha"] = "9"*40
    elif blocker == "wrong_generation":
        receipt["owner_generation"] = 2
    elif blocker == "wrong_supervisor":
        receipt["supervisor_instance_id"] = "other"
    elif blocker == "revoked":
        authority = lambda: SimpleNamespace(permitted=False)
    elif blocker == "stale":
        receipt["verified_at_utc"] = "2026-01-03T00:00:00+00:00"
    elif blocker == "main_moved":
        current = "8"*40
    elif blocker == "wrong_packet":
        receipt["packet_id"] = "different"
    elif blocker == "wrong_contract":
        receipt["contract_sha256"] = "not-a-digest"
    elif blocker == "not_full":
        receipt["native_returncode"] = 1
    elif blocker == "missing_examples":
        receipt["owner_examples_verified"] = 3
    elif blocker == "changed_handback":
        (lane.handbacks / f"{PACKET}.json").write_text("{}", encoding="utf-8")
    elif blocker == "newer_packet":
        backlog.record_item(lane.root, SLICE, packet_id="newer", outcome="DISPATCHED")
    elif blocker == "ci":
        pr["statusCheckRollup"][0]["conclusion"] = "FAILURE"
    elif blocker == "review":
        github.review_settled = lambda *_: False
    elif blocker == "thread":
        github.review_threads = lambda *_: [{"resolved": False}]
    elif blocker == "pr_moved":
        views = iter([pr, {**pr, "headRefOid": "8"*40}])
        github.pull_request = lambda *_: next(views)
    elif blocker == "revoked_at_commit":
        decisions = iter([authority(), SimpleNamespace(permitted=False)])
        authority = lambda: next(decisions)
    if path.exists():
        path.write_text(json.dumps(receipt), encoding="utf-8")
    before = backlog.load_state(lane.root)
    ok = lane_module.revalidate_changed_head_external_merge(
        lane, github, PACKET, item, release_sha=release, now=NOW, authority=authority, head_of=lambda _: current)
    assert ok is (blocker is None)
    if blocker is None:
        assert item["external_merge_revalidated"] is True and item["external_native_verified_main"] == current
        row = backlog.load_state(lane.root)["items"][SLICE]
        assert row["outcome"] == "MERGED" and row["attempts"] == 1
        assert row["external_merge_revalidated"]["head_sha"] == "c"*40
        assert row["merged_at_utc"] == MERGED_AT
    else:
        assert item["state"] == "BLOCKED" and backlog.load_state(lane.root) == before

def test_native_job_persists_intent_and_only_harvests_proven_dead_worker(changed_world):
    lane, item, _, _, _, _, authority, current, release = changed_world
    from project_orchestrator.runtime_leases import RuntimeLeasePool
    path = lane.packets / f"{PACKET}.json"
    packet = json.loads(path.read_text())
    packet["slice"]["level"] = 1
    path.write_text(json.dumps(packet))
    item.pop("external_native_job")
    lane_module._save_publications(lane, {PACKET: item})
    pool = RuntimeLeasePool({lane_module.WORKER_LEASE_RUNTIME: 1}, lane.root / "leases.json")
    identity = {"pid": 99, "host": "host", "process_start_fingerprint": "fp"}
    def spawn(*args):
        persisted = lane.publications()["items"][PACKET]["external_native_job"]
        assert persisted["state"] == "LAUNCH_UNCONFIRMED"
        assert persisted["lease_id"] == args[-1]
        return identity
    kwargs = dict(may_start=True, authority=authority, resources=lambda: {"admitted": True},
                  head_of=lambda _: current, spawn=spawn)
    started = lane_module.external_native_turn(lane, lane.root, release, pool, **kwargs)
    assert "STARTED" in started["status"]
    assert pool.running(lane_module.WORKER_LEASE_RUNTIME) == 1
    for state in ("ALIVE", "UNKNOWN"):
        result = lane_module.external_native_turn(lane, lane.root, release, pool, liveness=lambda _: state, **kwargs)
        assert "RUNNING_OR_UNCERTAIN" in result["status"]
        assert pool.running(lane_module.WORKER_LEASE_RUNTIME) == 1
    assert lane_module.external_native_turn(lane, lane.root, release, pool, liveness=lambda _: "DEAD", **kwargs) is None
    assert pool.running(lane_module.WORKER_LEASE_RUNTIME) == 0
    assert lane.publications()["items"][PACKET]["external_native_job"]["state"] == "FINISHED"
    assert lane_module.external_native_turn(lane, lane.root, release, pool, **kwargs) is None


def test_ambiguous_native_spawn_retains_lease_and_does_not_retry(changed_world):
    lane, item, _, _, _, _, authority, current, release = changed_world
    from project_orchestrator.runtime_leases import RuntimeLeasePool
    path = lane.packets / f"{PACKET}.json"
    packet = json.loads(path.read_text())
    packet["slice"]["level"] = 1
    path.write_text(json.dumps(packet))
    item.pop("external_native_job")
    lane_module._save_publications(lane, {PACKET: item})
    pool = RuntimeLeasePool({lane_module.WORKER_LEASE_RUNTIME: 1}, lane.root / "leases.json")
    def uncertain(*args):
        raise OSError("launch result lost")
    kwargs = dict(may_start=True, authority=authority, resources=lambda: {"admitted": True},
                  head_of=lambda _: current, spawn=uncertain)
    assert lane_module.external_native_turn(lane, lane.root, release, pool, **kwargs)
    assert lane_module.external_native_turn(lane, lane.root, release, pool, **kwargs)
    assert pool.running(lane_module.WORKER_LEASE_RUNTIME) == 1
    assert lane.publications()["items"][PACKET]["external_native_job"]["state"] == "LAUNCH_UNCONFIRMED"
