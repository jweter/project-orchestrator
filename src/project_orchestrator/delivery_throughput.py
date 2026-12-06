"""Fail-closed verified-delivery accounting for one supervisor incarnation.

A running process, claimed grant, or new candidate head is NOT a merge.
Only explicit terminal verification quality can count as delivery.
This observer never releases a grant, starts a worker or changes authority.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

_DELIVERED = {"MERGED_VERIFIED", "PRODUCT_REALITY_VERIFIED"}


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _stamp(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else None
    except ValueError:
        return None


def _within(moment: datetime | None, started: datetime | None, current: datetime) -> bool:
    return moment is not None and started is not None and started <= moment <= current


def _safe_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,160}", value) is not None


def _sha(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None and value != "0" * 40


def product_lane_deliveries(state_root: Path, started: datetime | None, current: datetime) -> list[dict]:
    """Correlate current-run native product lane receipts, separately from legacy grants.

    Read-only accounting. Missing or conflicting local evidence never becomes
    delivery credit or a qualification/owner grant. External reconciliation
    is excluded even if it completed the roadmap slice.
    """
    root = state_root / "iron-god-products"
    pubs = _read(root / "publications.json").get("items")
    rows = _read(root / "backlog-state.json").get("items")
    if not isinstance(pubs, dict) or not isinstance(rows, dict) or started is None:
        return []
    accepted = []
    seen = set()
    for packet_id, item in sorted(pubs.items()):
        if (not _safe_id(packet_id) or not isinstance(item, dict)
                or item.get("state") != "MERGED" or item.get("external_merge_observed")
                or item.get("external_merge_revalidated")):
            continue
        receipt = item.get("autonomous_delivery_receipt")
        pr = item.get("pr")
        if not isinstance(receipt, dict) or not isinstance(pr, dict):
            continue
        repo, head, merge = item.get("repository"), item.get("head_sha"), item.get("merged_sha")
        base, ident, verifier = receipt.get("base_sha"), receipt.get("slice_id"), receipt.get("verification_id")
        number, merged_at = pr.get("number"), item.get("merged_at_utc")
        if (not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
                or not all(_sha(v) for v in (head, merge, base)) or head == base or merge == base
                or type(number) is not int or number <= 0 or not _safe_id(ident) or not _safe_id(verifier)
                or receipt != {"packet_id": packet_id, "repository": repo, "slice_id": ident,
                               "base_sha": base, "head_sha": head, "merge_sha": merge,
                               "pr_number": number, "verification_id": str(item.get("verified_by") or packet_id),
                               "merged_at_utc": merged_at, "source": "EXACT_HEAD_AUTONOMOUS_MERGE"}
                or not _within(_stamp(merged_at), started, current)):
            continue
        packet = _read(root / "packets" / f"{packet_id}.json")
        spec = packet.get("slice")
        verify = _read(root / "reports" / f"{verifier}-verification.json")
        row = rows.get(ident)
        if (packet.get("packet_id") != packet_id or packet.get("repository") != repo
                or packet.get("base_sha") != base or not isinstance(spec, dict) or spec.get("id") != ident
                or verify.get("head_sha") != head or verify.get("passed") is not True
                or not isinstance(row, dict) or row.get("outcome") != "MERGED"
                or row.get("external_merge_revalidated") or row.get("terminal_outcome_conflict")
                or not isinstance(row.get("packets"), list) or not row["packets"]
                or row["packets"][-1] != packet_id
                or (repo, number) in seen):
            continue
        seen.add((repo, number))
        accepted.append(dict(receipt))
    return accepted


def assess_delivery_throughput(
    state_root: Path,
    authorized_products: list[str],
    pool_snapshot: dict,
    *,
    now: datetime | None = None,
    stall_after_seconds: int = 1800,
) -> dict:
    """Assess current-generation evidence without treating historical grants as progress."""
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        raise ValueError("current time must be timezone-aware")
    if stall_after_seconds < 1:
        raise ValueError("stall_after_seconds must be positive")

    identity = _read(state_root / "supervisor-process-instance.json")
    started = _stamp(identity.get("started_at_utc"))
    elapsed = (
        max(0.0, (current - started).total_seconds())
        if started is not None and started <= current
        else None
    )
    raw = _read(state_root / "hands-off-grant-lifecycle.json")
    grants = raw.get("grants", {})
    if not isinstance(grants, dict):
        grants = {}

    candidate_count = 0
    verified_count = 0
    merged_count = 0
    reality_count = 0
    verified_ids = []
    for grant_id, record in grants.items():
        if not isinstance(record, dict) or record.get("state") != "COMPLETED":
            continue
        finished = _stamp(
            record.get("execution_finished_at") or record.get("finished_at")
        )
        base = record.get("exact_head")
        head = record.get("head_sha")
        if (
            _within(finished, started, current)
            and isinstance(base, str)
            and isinstance(head, str)
            and len(base) == len(head) == 40
            and head != base
        ):
            candidate_count += 1
        quality = record.get("outcome_quality")
        if not isinstance(quality, str) or quality not in _DELIVERED:
            continue
        # A delivery counts when it was verified, not when its worker finished: a merge verified after a
        # supervisor restart is this run's delivery. Older records without the stamp keep the finish time.
        verified_at = _stamp(
            record.get("product_reality_verified_at")
            if quality == "PRODUCT_REALITY_VERIFIED"
            else None
        ) or _stamp(record.get("merged_verified_at")) or finished
        if not _within(verified_at, started, current):
            continue
        verified_count += 1
        merged_count += 1
        if quality == "PRODUCT_REALITY_VERIFIED":
            reality_count += 1
        verified_ids.append(str(grant_id))

    product_receipts = product_lane_deliveries(state_root, started, current)
    executing = pool_snapshot.get("executing_total")
    if type(executing) is not int or executing < 0:
        executing = 0  # malformed telemetry does not grant execution authority
    if not authorized_products:
        status = "NO_AUTHORIZED_WORK"
    elif elapsed is None:
        status = "START_TIME_UNVERIFIED"
    elif verified_count > 0:
        status = "VERIFIED_DELIVERY"
    elif elapsed >= stall_after_seconds:
        status = "VERIFIED_DELIVERY_STALLED"
    else:
        status = "AWAITING_FIRST_VERIFIED_DELIVERY"

    return {
        "schema_version": 1,
        "status": status,
        "verified_deliveries": verified_count,
        "merged_verified": merged_count,
        "product_reality_verified": reality_count,
        "candidate_heads": candidate_count,
        "current_execution_workers": executing,
        "authorized_products": sorted(set(authorized_products)),
        "supervisor_started_at_utc": started.isoformat() if started else None,
        "seconds_since_start": elapsed,
        "stall_after_seconds": stall_after_seconds,
        "verified_grant_ids": verified_ids[-10:],
        "product_lane_verified_deliveries": len(product_receipts),
        "product_lane_cycle_status": ("AUTONOMOUS_MERGE_RECEIPT_PRESENT" if product_receipts
                                      else "NO_CURRENT_RUN_AUTONOMOUS_MERGE_RECEIPT"),
        "product_lane_verified_receipts": product_receipts[-10:],
        "product_lane_measurement_basis": "local-exact-head-publication-packet-verification-and-backlog-receipts",
        "product_lane_execution_authorized": False,
        "measurement_basis": "current-supervisor-instance-terminal-grant-evidence",
        "execution_authorized": False,
    }
