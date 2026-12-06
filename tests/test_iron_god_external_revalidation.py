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
