"""Fail-closed bridge from the one-shot reservation to the normal product worker.

The existing backlog, packet, active record and runtime lease remain authoritative.
No new scheduler, grant or automatic release of ambiguous ownership.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def pending(state: dict) -> dict[str, str]:
    """Unsettled recovery ownership, including the CAS-before-packet crash window."""
    from . import iron_god_backlog as backlog

    result = {}
    for ident, row in state["items"].items():
        if not isinstance(row, dict):
            raise ValueError("RECOVERY_BACKLOG_ROW_INVALID")
        receipt = row.get("engineering_recovery_reservation")
        outcome = row.get("outcome")
        if outcome == backlog.ENGINEERING_RECOVERY_RESERVED or (
                receipt is not None and outcome == "DISPATCHED"):
            if (not isinstance(receipt, dict) or receipt.get("item_id") != ident
                    or not isinstance(receipt.get("packet_id"), str)
                    or not receipt["packet_id"] or not isinstance(row.get("packets"), list)
                    or not row["packets"] or row["packets"][-1] != receipt["packet_id"]
                    or receipt.get("stage") not in {"RESERVED_BEFORE_LAUNCH", "DISPATCH_RECORDED"}):
                raise ValueError("RECOVERY_RESERVATION_UNVERIFIED")
            if receipt["packet_id"] in result.values():
                raise ValueError("RECOVERY_DUPLICATE_PACKET_OWNERSHIP")
            result[ident] = receipt["packet_id"]
    return result


def bind(packet: dict, claim: dict, *, generation: int, supervisor_id: str) -> dict:
    """Bind a verified reservation to the exact packet before persistence."""
    from copy import deepcopy

    receipt = claim["receipt"]
    build = claim["candidate_build"]
    if (claim.get("status") != "RECOVERY_RESERVATION_RECORDED"
            or claim.get("worker_launched") is not False
            or claim.get("ordinary_attempt_budget_reset") is not False
            or receipt.get("stage") != "RESERVED_BEFORE_LAUNCH"
            or packet.get("packet_id") != receipt.get("packet_id")
            or packet.get("base_sha") != receipt.get("base_sha")
            or packet.get("repository") != receipt.get("repository")
            or packet.get("slice", {}).get("id") != receipt.get("item_id")
            or digest(build) != receipt.get("candidate_build_sha256")
            or type(generation) is not int or generation < 0
            or not isinstance(supervisor_id, str) or not supervisor_id):
        raise ValueError("RECOVERY_LAUNCH_BINDING_MISMATCH")
    result = deepcopy(packet)
    result["slice"]["build"] = deepcopy(build)
    result["engineering_recovery"] = {
        "schema_version": 1, "receipt_sha256": digest(receipt),
        "lease_id": receipt["lease_id"], "release_sha": receipt["release_sha"],
        "generation": generation, "supervisor_instance_id": supervisor_id,
        "candidate_plan_sha256": receipt["candidate_plan_sha256"],
    }
    return result


def verify(lane_root: Path, packet: dict, *, release_sha: str | None) -> dict | None:
    """Read the exact durable packet/claim and active launch record, or refuse.

    Returns None only for an ordinary packet with no associated recovery claim.
    Mutable receipt stage/latest_outcome are excluded from the original hash
    only by reconstructing the exact reserved stage.
    """
    from . import iron_god_backlog as backlog

    marker = packet.get("engineering_recovery")
    state = backlog.load_state(lane_root)
    pid = packet.get("packet_id")
    sl = packet.get("slice") or {}
    matching = [row for row in state["items"].values() if isinstance(row, dict)
                and isinstance(row.get("engineering_recovery_reservation"), dict)
                and row["engineering_recovery_reservation"].get("packet_id") == pid]
    if not matching and "engineering_recovery" not in packet:
        return None
    if (len(matching) != 1 or not isinstance(marker, dict)
            or type(marker.get("schema_version")) is not int or marker["schema_version"] != 1
            or not isinstance(pid, str) or not re.fullmatch(r"PRODUCT-[A-Z0-9-]+-\d{8}T\d{6}Z", pid)):
        raise ValueError("RECOVERY_WORKER_RECEIPT_MISSING_OR_AMBIGUOUS")
    row = matching[0]
    receipt = row["engineering_recovery_reservation"]
    original = {**receipt, "stage": "RESERVED_BEFORE_LAUNCH"}
    original.pop("latest_outcome", None)
    if (row.get("outcome") not in {backlog.ENGINEERING_RECOVERY_RESERVED, "DISPATCHED"}
            or receipt.get("stage") not in {"RESERVED_BEFORE_LAUNCH", "DISPATCH_RECORDED"}
            or pending(state).get(sl.get("id")) != pid
            or marker.get("receipt_sha256") != digest(original)
            or receipt.get("repository") != packet.get("repository")
            or receipt.get("item_id") != sl.get("id")
            or receipt.get("base_sha") != packet.get("base_sha")
            or receipt.get("candidate_build_sha256") != digest(sl.get("build"))
            or receipt.get("candidate_plan_sha256") != marker.get("candidate_plan_sha256")
            or receipt.get("lease_id") != marker.get("lease_id")
            or receipt.get("release_sha") != marker.get("release_sha")
            or receipt.get("release_sha") != release_sha
            or type(marker.get("generation")) is not int
            or not isinstance(marker.get("supervisor_instance_id"), str)
            or not marker["supervisor_instance_id"]):
        raise ValueError("RECOVERY_WORKER_RECEIPT_MISMATCH")
    active = json.loads((lane_root / "active.json").read_text(encoding="utf-8"))
    if (not isinstance(active, dict) or active.get("packet_id") != pid
            or active.get("task_id") != sl.get("id")
            or active.get("repository") != packet.get("repository")
            or active.get("base_sha") != packet.get("base_sha")
            or active.get("branch") != packet.get("branch")
            or active.get("worktree") != packet.get("worktree")
            or active.get("lease_id") != receipt.get("lease_id")
            or active.get("recovery_packet_sha256") != digest(packet)
            or active.get("launch_state") not in {"SPAWN_UNCONFIRMED", "SPAWN_CONFIRMED"}):
        raise ValueError("RECOVERY_ACTIVE_LAUNCH_MISMATCH")
    return marker
