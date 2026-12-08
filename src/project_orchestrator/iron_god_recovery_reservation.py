"""One-shot recovery reservation in the existing canonical backlog ledger.

This is an internal supervisor transaction, not a new scheduler, CLI command,
worker launcher or owner grant. Normal eligibility is unchanged.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from . import iron_god_backlog as backlog
from . import iron_god_roadmap_refill as refill
from .grant_lifecycle import acquire_lifecycle_lock, release_lifecycle_lock
from .state_io import atomic_json


def reserve_verified_plan(
    lane_root: Path, tree: Path, item: dict, *, approved: list[dict], max_level: int,
    packet_id: str, release_sha: str, lease_id: str,
    owner_and_lease_current: Callable[[], bool],
    current_owned_paths: Callable[[], set[str]],
) -> dict:
    """Recompute proof and CAS-reserve precisely one additional recovery turn.

    The caller must already hold the existing supervisor worker lease, check
    repository readiness, measured model/resources and owner authority, and
    persist the packet/active reservation before launch. An interrupted
    transaction after the CAS remains spent and owned; it never silently retries.
    This function cannot launch or publish anything.
    """
    from scripts import iron_god_lineage_recovery as recovery

    if (not isinstance(packet_id, str) or not recovery.original.PACKET.fullmatch(packet_id)
            or not isinstance(release_sha, str) or not recovery.original.SHA.fullmatch(release_sha)
            or release_sha == "0"*40 or not isinstance(lease_id, str)
            or not re.fullmatch(r"[0-9a-f]{32}", lease_id)):
        raise ValueError("RECOVERY_RESERVATION_IDENTITY_INVALID")
    if owner_and_lease_current() is not True:
        raise ValueError("RECOVERY_EXECUTION_AUTHORITY_UNVERIFIED")
    state = backlog.load_state(lane_root)
    if backlog.plan_recovery_exclusion(item, state, items=approved, max_level=max_level):
        raise ValueError("RECOVERY_RESERVATION_NOT_ELIGIBLE")
    proof = recovery.verify(lane_root, tree, item["id"])
    if (proof.get("status") != "LINEAGE_PLAN_RECOVERY_CANDIDATE_ONLY"
            or proof.get("item_id") != item["id"] or proof.get("repository") != item["repository"]
            or proof.get("admitted_item_sha256") != recovery._digest(item)
            or proof.get("current_remote_head_verified") is not True
            or proof.get("dispatch_authorized") is not False
            or proof.get("attempt_budget_reset") is not False
            or not proof.get("packet_proofs")
            or any(p.get("validator_revision") != release_sha for p in proof["packet_proofs"])
            or proof.get("candidate_plan_sha256") != recovery._digest(proof.get("candidate_plan"))
            or not isinstance(proof.get("candidate_build"), dict)):
        raise ValueError("RECOVERY_PROOF_RELEASE_OR_ITEM_MISMATCH")
    # Ownership is fetched freshly after the potentially slow historical audit.
    owned = current_owned_paths()
    if not isinstance(owned, set) or any(not isinstance(p, str) for p in owned):
        raise ValueError("RECOVERY_LIVE_OWNERSHIP_UNVERIFIED")
    if backlog.edit_files(item) & owned:
        raise ValueError("RECOVERY_LIVE_SCOPE_RESERVED")
    if (recovery._remote_main(tree) != proof["base_sha"]
            or recovery.original._git(tree, "rev-parse", "HEAD") != proof["base_sha"]
            or recovery.original._git(tree, "status", "--porcelain", "--untracked-files=all")):
        raise ValueError("RECOVERY_CURRENT_BASE_CHANGED")
    ident = item["id"]
    lineage = backlog.lineage_base(ident)
    lock = acquire_lifecycle_lock(backlog.state_path(lane_root))
    try:
        state = backlog.load_state(lane_root)
        history = recovery._lineage(state, ident)
        runtime_items = refill.admitted_items(lane_root)
        current = refill.revisions(lineage, runtime_items)
        current_approved = [i for i in approved if i.get("origin") != refill.ORIGIN] + runtime_items
        if (not current or current[-1] != item
                or recovery._digest(history) != proof["history_sha256"]
                or backlog.plan_recovery_exclusion(item, state, items=current_approved, max_level=max_level)
                or any(packet_id in row.get("packets", []) for row in state["items"].values())
                or (lane_root / "active.json").exists()
                or (lane_root / "packets" / (packet_id+".json")).exists()
                or (lane_root / "handbacks" / (packet_id+".json")).exists()):
            raise ValueError("RECOVERY_RESERVATION_CONTEXT_CHANGED")
        # No overlap with other in-flight work, even if it has the same assignee.
        known = {i["id"]: i for i in current_approved}
        for other_id, other in state["items"].items():
            if other.get("outcome") not in backlog.IN_FLIGHT:
                continue
            spec = known.get(other_id)
            if spec is None or (spec["repository"] == item["repository"]
                                and backlog.edit_files(spec) & backlog.edit_files(item)):
                raise ValueError("RECOVERY_INFLIGHT_SCOPE_UNVERIFIED")
        if owner_and_lease_current() is not True:
            raise ValueError("RECOVERY_EXECUTION_AUTHORITY_UNVERIFIED")
        row = state["items"][ident]
        if (type(row.get("attempts")) is not int or row["attempts"] != len(row.get("packets", []))
                or not row["packets"]):
            raise ValueError("RECOVERY_ATTEMPT_ACCOUNTING_UNVERIFIED")
        # Preserve the last legacy failure before appending the new packet.
        if "engineering_failure_packets" not in row:
            row["engineering_failure_packets"] = {row["packets"][-1]: "INVALID_ADMITTED_PLAN"}
        receipt = {
            "schema_version": 1, "packet_id": packet_id, "lineage": lineage,
            "item_id": ident, "repository": item["repository"], "release_sha": release_sha, "lease_id": lease_id,
            "base_sha": proof["base_sha"], "history_sha256": proof["history_sha256"],
            "candidate_plan_sha256": proof["candidate_plan_sha256"],
            "candidate_build_sha256": recovery._digest(proof["candidate_build"]),
            "proof_sha256": recovery._digest(proof),
            "prior_attempt_count": proof["attempt_count"],
            "stage": "RESERVED_BEFORE_LAUNCH", "reserved_at_utc": backlog._now(),
        }
        row["engineering_recovery_reservation"] = receipt
        row["packets"].append(packet_id)
        row["attempts"] += 1
        row.update(outcome=backlog.ENGINEERING_RECOVERY_RESERVED, updated_at_utc=receipt["reserved_at_utc"])
        atomic_json(backlog.state_path(lane_root), state)
        return {"status": "RECOVERY_RESERVATION_RECORDED", "receipt": receipt,
                "candidate_build": proof["candidate_build"],
                "worker_launched": False, "ordinary_attempt_budget_reset": False}
    finally:
        release_lifecycle_lock(lock)
