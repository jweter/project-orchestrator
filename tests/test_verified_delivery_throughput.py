"""Only a terminal verified outcome may be counted as delivered code."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from project_orchestrator.delivery_throughput import assess_delivery_throughput


NOW = datetime(2026, 10, 24, 23, 0, tzinfo=UTC)
START = NOW - timedelta(minutes=44)


def record(tmp_path, grants, started=START):
    (tmp_path / "supervisor-process-instance.json").write_text(
        json.dumps(
            {
                "started_at_utc": started.isoformat(),
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "hands-off-grant-lifecycle.json").write_text(
        json.dumps(
            {
                "grants": grants,
            }
        ),
        encoding="utf-8",
    )


def assess(tmp_path):
    return assess_delivery_throughput(
        tmp_path,
        ["iron-god"],
        {"executing_total": 1},
        now=NOW,
    )


def test_running_workers_without_delivery_are_a_stall(tmp_path):
    record(
        tmp_path,
        {
            "a": {
                "state": "RUNNING",
                "last_heartbeat_at": NOW.isoformat(),
            }
        },
    )
    result = assess(tmp_path)
    assert result["status"] == "VERIFIED_DELIVERY_STALLED"
    assert result["verified_deliveries"] == 0
    assert result["current_execution_workers"] == 1
    assert result["execution_authorized"] is False


def test_committed_candidate_head_is_not_a_verified_merge(tmp_path):
    record(
        tmp_path,
        {
            "a": {
                "state": "COMPLETED",
                "exact_head": "a" * 40,
                "head_sha": "b" * 40,
                "finished_at": NOW.isoformat(),
                "result_status": "PR_OPEN",
            }
        },
    )
    result = assess(tmp_path)
    assert result["candidate_heads"] == 1
    assert result["verified_deliveries"] == 0
    assert result["status"] == "VERIFIED_DELIVERY_STALLED"


def test_verified_merge_counts_only_in_current_incarnation(tmp_path):
    record(
        tmp_path,
        {
            "old": {
                "state": "COMPLETED",
                "outcome_quality": "MERGED_VERIFIED",
                "finished_at": (START - timedelta(seconds=5)).isoformat(),
            },
            "nope": {
                "state": "FAILED",
                "outcome_quality": "MERGED_VERIFIED",
                "finished_at": NOW.isoformat(),
            },
            "current": {
                "state": "COMPLETED",
                "outcome_quality": "MERGED_VERIFIED",
                "finished_at": NOW.isoformat(),
            },
            "reality": {
                "state": "COMPLETED",
                "outcome_quality": "PRODUCT_REALITY_VERIFIED",
                "finished_at": NOW.isoformat(),
            },
        },
    )
    result = assess(tmp_path)
    assert result["status"] == "VERIFIED_DELIVERY"
    assert result["verified_deliveries"] == 2
    assert result["merged_verified"] == 2
    assert result["product_reality_verified"] == 1
    assert result["verified_grant_ids"] == ["current", "reality"]


def test_recent_engine_starts_do_not_immediately_count_as_failed(tmp_path):
    record(tmp_path, {}, started=NOW - timedelta(minutes=5))
    assert assess(tmp_path)["status"] == "AWAITING_FIRST_VERIFIED_DELIVERY"


def test_unknown_owner_generation_cannot_claim_a_verified_run(tmp_path):
    (tmp_path / "hands-off-grant-lifecycle.json").write_text(
        json.dumps(
            {
                "grants": {
                    "old": {
                        "state": "COMPLETED",
                        "outcome_quality": "MERGED_VERIFIED",
                        "finished_at": NOW.isoformat(),
                    }
                }
            }
        )
    )
    assert assess(tmp_path)["status"] == "START_TIME_UNVERIFIED"
    assert assess(tmp_path)["verified_deliveries"] == 0


def test_authority_absence_and_bad_timestamp_fail_closed(tmp_path):
    record(tmp_path, {})
    summary = assess_delivery_throughput(
        tmp_path,
        [],
        {},
        now=NOW,
    )
    assert summary["status"] == "NO_AUTHORIZED_WORK"
    assert summary["current_execution_workers"] == 0


def test_a_merge_verified_after_a_supervisor_restart_counts_for_the_new_run(tmp_path):
    """PR #586 review: the worker finished before the restart, the merge was verified after it."""
    record(tmp_path, {"a": {"state": "COMPLETED", "outcome_quality": "MERGED_VERIFIED",
                            "exact_head": "a" * 40, "head_sha": "b" * 40,
                            "finished_at": (START - timedelta(minutes=30)).isoformat(),
                            "merged_verified_at": (START + timedelta(minutes=5)).isoformat()}})
    result = assess(tmp_path)
    assert result["verified_deliveries"] == 1 and result["status"] != "VERIFIED_DELIVERY_STALLED"


def test_a_delivery_verified_before_this_run_is_not_counted_again(tmp_path):
    record(tmp_path, {"a": {"state": "COMPLETED", "outcome_quality": "MERGED_VERIFIED",
                            "exact_head": "a" * 40, "head_sha": "b" * 40,
                            "finished_at": (START - timedelta(minutes=30)).isoformat(),
                            "merged_verified_at": (START - timedelta(minutes=10)).isoformat()}})
    assert assess(tmp_path)["verified_deliveries"] == 0


def _write_product_evidence(tmp_path):
    root = tmp_path / "iron-god-products"
    (root / "packets").mkdir(parents=True)
    (root / "reports").mkdir()
    receipt = {"packet_id": "packet-1", "repository": "jweter/knowledge-engine-web",
               "slice_id": "slice-1", "base_sha": "a"*40, "head_sha": "b"*40, "merge_sha": "c"*40,
               "pr_number": 1, "verification_id": "packet-1", "merged_at_utc": NOW.isoformat(),
               "source": "EXACT_HEAD_AUTONOMOUS_MERGE"}
    item = {"state": "MERGED", "repository": receipt["repository"], "head_sha": receipt["head_sha"],
            "merged_sha": receipt["merge_sha"], "merged_at_utc": receipt["merged_at_utc"],
            "pr": {"number": 1}, "autonomous_delivery_receipt": receipt}
    packet = {"packet_id": "packet-1", "repository": receipt["repository"],
              "base_sha": receipt["base_sha"], "slice": {"id": "slice-1"}}
    row = {"outcome": "MERGED", "packets": ["packet-1"], "attempts": 1}
    verify = {"head_sha": receipt["head_sha"], "passed": True}
    def write():
        for path, value in ((root / "publications.json", {"items": {"packet-1": item}}),
                            (root / "backlog-state.json", {"items": {"slice-1": row}}),
                            (root / "packets/packet-1.json", packet),
                            (root / "reports/packet-1-verification.json", verify)):
            path.write_text(json.dumps(value), encoding="utf-8")
    write()
    return item, packet, row, verify, write


def test_product_lane_receipt_is_visible_separately_from_legacy_grants(tmp_path):
    record(tmp_path, {})
    _write_product_evidence(tmp_path)
    result = assess_delivery_throughput(tmp_path, [], {}, now=NOW)
    assert result["verified_deliveries"] == 0  # preserve legacy grant semantics
    assert result["product_lane_verified_deliveries"] == 1
    assert result["product_lane_cycle_status"] == "AUTONOMOUS_MERGE_RECEIPT_PRESENT"
    assert result["product_lane_verified_receipts"][0]["packet_id"] == "packet-1"
    assert not result["product_lane_execution_authorized"]


def test_product_lane_never_counts_ambiguous_or_external_receipts(tmp_path):
    record(tmp_path, {})
    item, packet, row, verify, write = _write_product_evidence(tmp_path)
    for obj, key, bad in (
        (item, "state", "AWAITING_CI"), (item, "external_merge_revalidated", True),
        (item, "merged_sha", "d"*40), (packet, "base_sha", "d"*40),
        (row, "outcome", "PR_BLOCKED"), (row, "packets", ["packet-new"]),
        (row, "external_merge_revalidated", {"proof": "external"}),
        (verify, "head_sha", "d"*40), (verify, "passed", False),
        (item, "merged_at_utc", (START-timedelta(seconds=1)).isoformat()),
    ):
        old = obj.get(key)
        obj[key] = bad
        write()
        assert assess(tmp_path)["product_lane_verified_deliveries"] == 0, key
        if old is None:
            del obj[key]
        else:
            obj[key] = old
    write()
    assert assess(tmp_path)["product_lane_verified_deliveries"] == 1
