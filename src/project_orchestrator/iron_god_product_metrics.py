"""Meaningful product-lane metrics, computed from the lane's own evidence files.

A passing slice test, a passing repository preflight, a merged pull request and
a product feature that is actually used are different outcomes and are counted
separately. A merged change counts as product progress only when it came from
an approved roadmap backlog item and something in the product uses it: the
item changes existing product code (level >= 2), or a merged item that does
depends on it. Self-planned helpers are reported, never counted as progress.

    python -m project_orchestrator.iron_god_product_metrics [--state-root DIR] [--release-repo DIR]
"""

from __future__ import annotations

import argparse
import json
import math
import re
import os
from collections import Counter
from pathlib import Path
from typing import Any

from . import iron_god_backlog as backlog


def _json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def turn_class(handback: dict[str, Any]) -> str:
    """One failure class per turn, from the worker's own summary."""
    status, summary = handback.get("status", ""), str(handback.get("summary", ""))
    if status == "PASS":
        return "passed_repository_preflight"
    if "PLAN_ALREADY_ATTEMPTED" in summary:
        return "duplicate_plan"
    if summary.startswith(("PLAN_REJECTED", "BACKLOG_SLICE_INVALID")):
        return "plan_rejected"
    if summary == "SLICE_TESTS_FAILED":
        return "slice_checks_failed"
    if summary == "canonical preflight failed":
        return "repository_preflight_failed"
    if status == "REVIEW_REQUIRED":
        return "review_required"
    return "environment_or_other"


STAGES = {"planning", "implementation", "targeted_checks", "change_gates", "formatting",
          "native_preflight_including_environment", "example_rederivation"}


def _duration(value: Any) -> bool:
    return type(value) in (int, float) and 0 <= value <= 7 * 24 * 3600 and math.isfinite(value)


def _safe_id(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,160}", value) is not None


def _sha(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None and value != "0"*40


def _timings(handback: dict, packet: dict) -> dict | None:
    timing = handback.get("stage_measurements")
    if (not isinstance(timing, dict) or timing.get("schema_version") != 1
            or timing.get("clock") != "monotonic_worker_wall"
            or not _safe_id(packet.get("packet_id")) or packet.get("packet_id") != handback.get("packet_id")
            or not isinstance(packet.get("repository"), str) or packet["repository"] != handback.get("repository")):
        return None
    elapsed, stages, calls = timing.get("elapsed_seconds"), timing.get("stage_seconds"), timing.get("stage_calls")
    if (not _duration(elapsed) or not isinstance(stages, dict) or not isinstance(calls, dict)
            or set(stages) != set(calls) or not set(stages) <= STAGES
            or any(not _duration(value) for value in stages.values())
            or any(type(value) is not int or value < 1 for value in calls.values())
            or sum(stages.values()) > elapsed + 0.001):
        return None
    return timing


def _accepted_packets(lane: Path, publications: dict) -> set[str]:
    """Local acceptance is an independently verified exact candidate, not any publication state."""
    accepted = set()
    for packet_id, publication in publications.items():
        if (not _safe_id(packet_id) or not isinstance(publication, dict)
                or publication.get("external_merge_observed") or publication.get("external_merge_revalidated")):
            continue
        verifier, head = publication.get("verified_by") or packet_id, publication.get("head_sha")
        if not _safe_id(verifier) or not _sha(head):
            continue
        report = _json(lane / "reports" / f"{verifier}-verification.json", {})
        handback = _json(lane / "handbacks" / f"{verifier}.json", {})
        packet = _json(lane / "packets" / f"{verifier}.json", {})
        if (all(isinstance(row, dict) for row in (report, packet, handback))
                and report.get("passed") is True and report.get("head_sha") == head
                and handback.get("packet_id") == verifier and handback.get("head_sha") == head
                and handback.get("status") == "PASS" and packet.get("packet_id") == verifier
                and packet.get("repository") == handback.get("repository") == publication.get("repository")
                and isinstance(packet.get("repository"), str)
                and _sha(packet.get("base_sha")) and packet["base_sha"] != head):
            accepted.add(verifier)
    return accepted

def compute(state_root: Path, release_repo: Path) -> dict[str, Any]:
    lane = Path(state_root) / "iron-god-products"
    turns, repairs = Counter(), Counter()
    measured: dict[str, dict] = {}
    stage_totals: Counter = Counter()
    stage_calls: Counter = Counter()
    for path in sorted((lane / "handbacks").glob("*.json")):
        handback = _json(path, {})
        if not isinstance(handback, dict):
            continue
        turns[turn_class(handback)] += 1
        if handback.get("repaired"):
            repairs["passed" if handback.get("status") == "PASS" else "failed"] += 1
        packet = _json(lane / "packets" / f"{path.stem}.json", {})
        timing = _timings(handback, packet) if isinstance(packet, dict) else None
        if timing is not None and handback.get("packet_id") == path.stem:
            measured[path.stem] = timing
            stage_totals.update(timing["stage_seconds"])
            stage_calls.update(timing["stage_calls"])
    publications = _json(lane / "publications.json", {"items": {}}).get("items", {})
    states = Counter(item.get("state") for item in publications.values())
    external_merged = sum(1 for item in publications.values() if item.get("state") == "MERGED"
                          and (item.get("external_merge_revalidated") or item.get("external_merge_observed")))
    autonomous_merged = states.get("MERGED", 0) - external_merged
    items, rejected = backlog.load_backlog(release_repo)
    state = backlog.load_state(lane)
    merged = {item["id"]: item for item in items if state.get("items", {}).get(item["id"], {}).get("outcome")
              == "MERGED"}
    used = {i for i, item in merged.items() if item["level"] >= 2}
    used |= {dep for item in merged.values() if item["id"] in used for dep in item["depends_on"] if dep in merged}
    accepted = _accepted_packets(lane, publications)
    total_turns = sum(turns.values())
    measured_accepted = len(accepted.intersection(measured))
    seconds = sum(row["elapsed_seconds"] for row in measured.values())
    stage_report = {stage: {"seconds": round(stage_totals[stage], 3), "calls": stage_calls[stage]}
                    for stage in sorted(stage_totals, key=lambda key: (-stage_totals[key], key))}
    return {
        "turns": total_turns,
        "turn_outcomes": dict(turns),
        "duplicate_planning_failures": turns["duplicate_plan"],
        "worker_repairs": dict(repairs),
        "accepted_slices": len(accepted),
        "passing_repository_preflight": turns["passed_repository_preflight"],
        "pull_requests": dict(states),
        "merged_pull_requests": autonomous_merged,
        "externally_revalidated_pull_requests": external_merged,
        "backlog": {
            "approved_open": sum(1 for i in items if i["status"] == "approved" and i["id"] not in merged),
            "proposed": sum(1 for i in items if i["status"] == "proposed"),
            "rejected_as_malformed": len(rejected),
            "roadmap_items_completed": len(merged),
            "used_by_product": len(used),
        },
        "unlinked_merges_not_counted_as_progress": states.get("MERGED", 0) - len(merged),
        # Only report this portfolio-wide ratio when every recorded turn was
        # measured, and the numerator and verified denominator share a cohort.
        "worker_minutes_per_accepted_slice": (round(seconds / 60 / measured_accepted, 1)
                                              if measured_accepted and len(measured) == total_turns
                                              and measured_accepted == len(accepted) else None),
        "worker_stage_measurements": {
            "basis": "historical_measured_worker_wall_time_only_not_capacity_qualification",
            "measured_turns": len(measured), "unmeasured_turns": total_turns - len(measured),
            "verified_accepted_measured_turns": measured_accepted,
            "total_measured_seconds": round(seconds, 3) if measured else None,
            "unattributed_seconds": (round(max(0.0, seconds - sum(stage_totals.values())), 3)
                                     if measured else None),
            "stages": stage_report,
            "activation_authorized": False,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Iron God product-lane metrics")
    parser.add_argument("--state-root", type=Path,
                        default=Path(os.environ.get("LOCALAPPDATA", "")) / "ExponentialEngine" / "flow-state")
    parser.add_argument("--release-repo", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args(argv)
    print(json.dumps(compute(args.state_root, args.release_repo), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
