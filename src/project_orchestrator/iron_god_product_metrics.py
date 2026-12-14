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
from datetime import datetime, timedelta, timezone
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


def _native_acceptance(lane: Path, verifier: str, publication: dict, report: dict) -> bool:
    """Native lanes retain job and request evidence rather than Python handbacks."""
    from . import iron_god_cpp_lane as cpp
    from . import iron_god_gdscript_lane as godot

    head, repo, branch = publication.get("head_sha"), publication.get("repository"), publication.get("branch")
    if (publication.get("verified_by") != verifier or not isinstance(repo, str)
            or not isinstance(branch, str) or not branch
            or not isinstance(report, dict) or report.get("passed") is not True
            or report.get("head_sha") != head or not _sha(head)):
        return False
    base = report.get("base_sha")
    if not _sha(base) or base == head:
        return False
    if verifier.startswith("godot-") and publication.get("lane") == "godot":
        ident = publication.get("source_request_id")
        if not _safe_id(ident) or publication.get("base_sha") != base:
            return False
        path = godot.job_path(lane, {"repository": repo, "id": ident})
        if verifier != "godot-" + path.stem:
            return False
        job = _json(path, {})
        if not isinstance(job, dict) or job.get("repository") != repo or job.get("base") != base:
            return False
        request = job.get("request")
        packet = _json(lane / "packets" / f"{verifier}.json", {})
        if (not isinstance(request, dict) or not godot.eligible(request, repository=repo, base=base)
                or not isinstance(packet, dict) or packet.get("packet_id") != verifier
                or packet.get("repository") != repo or packet.get("base_sha") != base
                or packet.get("branch") != branch or not isinstance(packet.get("slice"), dict)
                or packet["slice"].get("id") != ident
                or packet["slice"].get("gdscript") != request.get("gdscript")):
            return False
        required = {"parse", "independent_test", "canonical_preflight"}
    elif verifier.startswith("cpp-") and publication.get("lane") in (None, "cpp"):
        # Older C++ publication records have no lane field or Python packet.
        # Derive the job filename from the exact request identity, never follow
        # arbitrary filesystem paths stored in the job.
        stem = verifier.removeprefix("cpp-")
        if not re.fullmatch(r"[a-z0-9_]{1,64}", stem):
            return False
        path = cpp.jobs_dir(lane) / f"{stem}.json"
        job = _json(path, {})
        request = _json(path.with_suffix(".request.json"), {})
        if not isinstance(job, dict) or not isinstance(request, dict):
            return False
        ident = request.get("id")
        if (not _safe_id(ident) or cpp._job_file(lane, ident) != path or cpp.classify(request) is None
                or request.get("owner_approved") is not True or request.get("exact_head") != base
                or job.get("verifier") != verifier or report.get("branch") != branch):
            return False
        required = {"scope", "configure", "build", "test", "clean_tree", "canonical_preflight"}
    else:
        return False
    if (not isinstance(request, dict) or request.get("id") != ident
            or request.get("repository") != repo or job.get("id") != ident
            or job.get("state") != "PUBLISHED"):
        return False
    result, checks = job.get("result"), report.get("checks")
    if (not isinstance(result, dict) or result.get("status") != "BUILT_AND_VERIFIED"
            or result.get("request") != ident or result.get("base") != base
            or result.get("head") != head or result.get("branch") != branch
            or not isinstance(result.get("preflight"), dict)
            or result["preflight"].get("ok") is not True or result["preflight"].get("head_sha") != head
            or not isinstance(checks, list) or len(checks) != len(required)
            or any(not isinstance(check, dict) or check.get("ok") is not True
                   or not isinstance(check.get("name"), str) for check in checks)):
        return False
    return {check["name"] for check in checks} == required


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
        if publication.get("lane") in ("godot", "cpp") or verifier.startswith(("godot-", "cpp-")):
            if _native_acceptance(lane, verifier, publication, report):
                accepted.add(verifier)
            continue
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

def _measured_cohort(measured: dict[str, dict], accepted: set[str],
                     observed_turns: int) -> dict[str, Any]:
    """Descriptive costs of measured turns only, including unsuccessful work.

    Not a time-window delivery rate, CPU time, or a capacity qualification.
    Never estimate missing historical durations or divide by unmeasured accepts.
    """
    measured_accepted = len(accepted.intersection(measured))
    seconds = sum(t["elapsed_seconds"] for t in measured.values())
    return {
        "observed_turns": observed_turns,
        "measured_turns": len(measured),
        "unmeasured_turns": observed_turns - len(measured),
        "coverage_fraction": len(measured) / observed_turns if observed_turns else None,
        "verified_accepted_measured_turns": measured_accepted,
        "measured_turns_without_verified_acceptance": len(measured) - measured_accepted,
        "total_measured_worker_seconds": round(seconds, 3) if measured else None,
        "worker_minutes_per_measured_accepted_slice": (
            round(seconds / 60 / measured_accepted, 3)
            if measured_accepted and seconds > 0 else None),
        "accepted_measured_slices_per_worker_hour": (
            round(measured_accepted * 3600 / seconds, 3)
            if measured and seconds > 0 else None),
    }


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _window_observations(lane: Path, publications: dict, accepted: set[str],
                         publication_evidence_complete: bool, end: datetime) -> dict:
    """A bounded historical observation, not verified usable-product throughput.

    Legacy verification and release timestamps do not prove local acceptance,
    product usability, zero interventions, or continuous observation coverage.
    """
    start = end - timedelta(days=7)
    verified: dict[tuple[str, str], datetime] = {}
    releases: dict[tuple[str, str], datetime] = {}
    missing_verified = missing_release = 0
    for packet_id, row in publications.items():
        verifier = row.get("verified_by") or packet_id
        repo, head = row.get("repository"), row.get("head_sha")
        if not isinstance(repo, str) or not repo or not _sha(head):
            if isinstance(verifier, str) and verifier in accepted:
                missing_verified += 1
            if row.get("state") == "MERGED":
                missing_release += 1
            continue
        if (isinstance(verifier, str) and verifier in accepted
                and not row.get("external_merge_observed") and not row.get("external_merge_revalidated")
                and verifier in _accepted_packets(lane, {packet_id: row})):
            report = _json(lane / "reports" / f"{verifier}-verification.json", {})
            stamp = _timestamp(report.get("verified_at_utc")) if isinstance(report, dict) else None
            if stamp is None or stamp > end:
                missing_verified += 1
            else:
                key = (repo.casefold(), head)
                verified[key] = min(stamp, verified.get(key, stamp))
        if row.get("state") == "MERGED":
            stamp = _timestamp(row.get("merged_at_utc"))
            merge = row.get("merged_sha")
            if stamp is None or stamp > end or not _sha(merge):
                missing_release += 1
            else:
                key = (repo.casefold(), merge)
                releases[key] = min(stamp, releases.get(key, stamp))
    return {
        "window_start_utc": start.isoformat(),
        "window_end_utc_exclusive": end.isoformat(),
        "basis": "retained_legacy_evidence_observations_not_production_throughput",
        "publication_inventory_structurally_complete": publication_evidence_complete,
        "verified_candidate_observations_in_window": (
            sum(start <= stamp < end for stamp in verified.values())
            if publication_evidence_complete else None),
        "recorded_release_observations_in_window": (
            sum(start <= stamp < end for stamp in releases.values())
            if publication_evidence_complete else None),
        "verification_rows_without_usable_timestamp": missing_verified,
        "release_rows_without_usable_identity_or_timestamp": missing_release,
        "continuous_window_coverage_proven": False,
        "usable_accepted_milestones_per_week": None,
        "verified_roadmap_capabilities_per_week": None,
        "productive_utilization": None,
        "owner_interventions": None,
        "activation_authorized": False,
    }


def compute(state_root: Path, release_repo: Path, *, window_end: datetime | None = None) -> dict[str, Any]:
    end = window_end if window_end is not None else datetime.now(timezone.utc)
    if not isinstance(end, datetime) or end.tzinfo is None or end.utcoffset() is None:
        raise ValueError("window_end requires timezone-aware datetime")
    end = end.astimezone(timezone.utc)
    lane = Path(state_root) / "iron-god-products"
    turns, repairs = Counter(), Counter()
    measured: dict[str, dict] = {}
    measured_by_repo: dict[str, dict[str, dict]] = {}
    observed_by_repo: Counter = Counter()
    unidentified_turns = 0
    unreadable_handbacks = 0
    stage_totals: Counter = Counter()
    stage_calls: Counter = Counter()
    for path in sorted((lane / "handbacks").glob("*.json")):
        handback = _json(path, None)
        if not isinstance(handback, dict):
            unreadable_handbacks += 1
            continue
        turns[turn_class(handback)] += 1
        if handback.get("repaired"):
            repairs["passed" if handback.get("status") == "PASS" else "failed"] += 1
        packet = _json(lane / "packets" / f"{path.stem}.json", {})
        identified = (isinstance(packet, dict)
                      and _safe_id(path.stem)
                      and packet.get("packet_id") == handback.get("packet_id") == path.stem
                      and isinstance(packet.get("repository"), str)
                      and bool(packet["repository"].strip())
                      and packet["repository"] == handback.get("repository"))
        if identified:
            repo = packet["repository"]
            observed_by_repo[repo] += 1
        else:
            unidentified_turns += 1
        timing = _timings(handback, packet) if identified else None
        if timing is not None:
            measured[path.stem] = timing
            measured_by_repo.setdefault(repo, {})[path.stem] = timing
            stage_totals.update(timing["stage_seconds"])
            stage_calls.update(timing["stage_calls"])
    raw = _json(lane / "publications.json", None)
    rows = raw.get("items") if isinstance(raw, dict) else None
    publications = ({k: v for k, v in rows.items() if _safe_id(k) and isinstance(v, dict)
                     and isinstance(v.get("state"), str)
                     and (v.get("lane") is None or isinstance(v["lane"], str))}
                    if isinstance(rows, dict) else {})
    publication_evidence_complete = isinstance(rows, dict) and len(rows) == len(publications)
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
    def cohort(rows: dict[str, dict], count: int) -> dict[str, Any]:
        result = _measured_cohort(rows, accepted, count)
        if not publication_evidence_complete:
            for key in ("verified_accepted_measured_turns", "measured_turns_without_verified_acceptance",
                        "worker_minutes_per_measured_accepted_slice", "accepted_measured_slices_per_worker_hour"):
                result[key] = None
        return result

    stage_report = {stage: {"seconds": round(stage_totals[stage], 3), "calls": stage_calls[stage]}
                    for stage in sorted(stage_totals, key=lambda key: (-stage_totals[key], key))}
    return {
        "window_observations": _window_observations(lane, publications, accepted,
                                                     publication_evidence_complete, end),
        "unreadable_handbacks": unreadable_handbacks,
        "turns": total_turns,
        "turn_outcomes": dict(turns),
        "duplicate_planning_failures": turns["duplicate_plan"],
        "worker_repairs": dict(repairs),
        "accepted_slices": len(accepted),
        "accepted_native_slices": sum(verifier.startswith(("godot-", "cpp-")) for verifier in accepted),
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
                                              if publication_evidence_complete and not unreadable_handbacks
                                              and seconds > 0 and measured_accepted and len(measured) == total_turns
                                              and measured_accepted == len(accepted) else None),
        "measured_worker_cohort": {
            "basis": "measured_python_worker_wall_time_including_unsuccessful_turns_not_delivery_throughput",
            **cohort(measured, total_turns),
            "verified_accepted_without_measurement": (len(accepted - measured.keys())
                                                       if publication_evidence_complete else None),
            "unidentified_turns": unidentified_turns,
            "publication_evidence_complete": publication_evidence_complete,
            "by_repository": {repo: cohort(measured_by_repo.get(repo, {}), count)
                              for repo, count in sorted(observed_by_repo.items())},
            "activation_authorized": False,
        },
        "worker_stage_measurements": {
            "basis": "historical_measured_worker_wall_time_only_not_capacity_qualification",
            "measured_turns": len(measured), "unmeasured_turns": total_turns - len(measured),
            "verified_accepted_measured_turns": measured_accepted if publication_evidence_complete else None,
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
