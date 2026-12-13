"""Durable product slots: one coding admission, independent preflight occupancy.

The resident supervisor is the sole writer of reservations. A worker may
publish a one-way receipt only after committing and finishing all model work.
We keep the original active.json format for recovery and older reservations.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable

from .state_io import atomic_json

DEVELOPMENT_SLOTS = 19
PREFLIGHT_WORKER = "iron-god-product-native-preflight"


def slot_limit(policy: dict) -> int:
    value = policy.get("development_slots", 1)
    if type(value) is not int or not 1 <= value <= DEVELOPMENT_SLOTS:
        raise ValueError("INVALID_PRODUCT_SLOT_LIMIT")
    return value


def _read(path: Path) -> dict | None:
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(result, dict) or not result:
        raise ValueError("PRODUCT_SLOT_STATE_UNVERIFIED")
    return result


def packet_key(packet_id: Any) -> str:
    if not isinstance(packet_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", packet_id):
        raise ValueError("PRODUCT_SLOT_PACKET_ID_INVALID")
    return packet_id


def verification_slots(root: Path) -> list[tuple[Path, dict]]:
    result = []
    try:
        paths = sorted((root / "verifying").iterdir())
    except FileNotFoundError:
        return result
    for path in paths:
        # atomic_json uses a sibling tempfile; only .json is a reservation.
        if path.suffix != ".json":
            continue
        row = _read(path)
        if row is None:  # another reader (e.g. dashboard) raced normal harvest
            continue
        if path.stem != packet_key(row.get("packet_id")) or not isinstance(row.get("repository"), str):
            raise ValueError("PRODUCT_VERIFICATION_SLOT_IDENTITY_MISMATCH")
        result.append((path, row))
    return result


def coding_count(root: Path) -> int:
    from . import iron_god_coding_slots as coding
    return int(_read(root / "active.json") is not None) + len(coding.records(root))


def active_count(root: Path) -> int:
    return coding_count(root) + len(verification_slots(root))


def owns_worktree(root: Path, packet_id: str) -> bool:
    """Unknown reservation state keeps the worktree."""
    try:
        from . import iron_god_coding_slots as coding
        active = _read(root / "active.json")
        return (active is not None and active.get("packet_id") == packet_id
                or any(row["packet_id"] == packet_id for _, row in coding.records(root))
                or any(row["packet_id"] == packet_id for _, row in verification_slots(root)))
    except (OSError, ValueError):
        return True


def ready_receipt(root: Path, packet_id: str) -> dict | None:
    return _read(root / "verification-ready" / (packet_key(packet_id) + ".json"))


def mark_verification_ready(root: Path, packet: dict, head: str, pid: int) -> None:
    packet_id = packet_key(packet["packet_id"])
    binding = packet["development_slot"]
    if not re.fullmatch(r"[0-9a-f]{40}", head) or head == packet["base_sha"]:
        raise ValueError("PRODUCT_VERIFICATION_HEAD_INVALID")
    atomic_json(root / "verification-ready" / (packet_id + ".json"), {
        "packet_id": packet_id, "base_sha": packet["base_sha"], "branch": packet["branch"],
        "lease_id": binding["lease_id"], "head_sha": head, "pid": pid,
    })


def matching_receipt(receipt: dict, reservation: dict) -> bool:
    worker = reservation.get("worker") or {}
    return (all(receipt.get(key) == reservation.get(key)
                for key in ("packet_id", "base_sha", "branch", "lease_id"))
            and type(receipt.get("pid")) is int and receipt["pid"] == worker.get("pid")
            and isinstance(receipt.get("head_sha"), str)
            and re.fullmatch(r"[0-9a-f]{40}", receipt["head_sha"]) is not None
            and receipt["head_sha"] != reservation["base_sha"])


def pending_verification_identities(root: Path) -> tuple[tuple[str, str, str, int], ...]:
    """Read all matching commit-ready hints, without granting mutation authority."""
    from . import iron_god_coding_slots as coding
    try:
        active = _read(root / "active.json")
        rows = ([active] if active else []) + [r for _, r in coding.records(root)]
        identities = []
        for row in rows:
            if row.get("development_slot") is not True or row.get("launch_state") != "SPAWN_CONFIRMED":
                continue
            packet = packet_key(row.get("packet_id"))
            receipt = ready_receipt(root, packet)
            if (receipt is not None and matching_receipt(receipt, row)
                    and isinstance(receipt.get("lease_id"), str) and receipt["lease_id"]):
                identities.append((packet, receipt["head_sha"], receipt["lease_id"], receipt["pid"]))
        return tuple(sorted(identities))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return ()  # normal reconciliation retains ambiguous ownership


def pending_verification_identity(root: Path) -> tuple[str, str, str, int] | None:
    """Compatibility reader for the original singleton hint."""
    identities = pending_verification_identities(root)
    return identities[0] if identities else None


def preflight_turn(pool: Any, *, pid: int, check: Callable[[], None],
                   admitted: Callable[[], bool], verify: Callable[[], Any],
                   wait: Callable[[float], None] = time.sleep) -> Any:
    """Wait without a model lease; only resource pressure or occupancy defers."""
    while True:
        check()
        if admitted():
            try:
                lease = pool.acquire("native-windows", PREFLIGHT_WORKER, owner_pid=pid)
            except RuntimeError as exc:
                if str(exc) not in {f"RUNTIME_LEASE_ALREADY_HELD:{PREFLIGHT_WORKER}",
                                    "RUNTIME_SATURATED:native-windows"}:
                    raise
            else:
                try:
                    check()
                    return verify()
                finally:
                    pool.release(PREFLIGHT_WORKER, lease.lease_id)
        wait(2.0)


def same_authority(decision: Any, proof: dict) -> bool:
    generation = getattr(decision, "generation", None)
    supervisor = getattr(decision, "supervisor_instance_id", None)
    return (getattr(decision, "permitted", False) is True
            and type(generation) is int and generation == proof.get("generation")
            and bool(supervisor) and supervisor == proof.get("supervisor_instance_id"))


def worker_reservation(root: Path, packet: dict) -> dict | None:
    """Check the immutable identity on either side of the atomic phase move."""
    pid = packet_key(packet["packet_id"])
    proof = packet["development_slot"]
    if "lease_worker_id" in proof:
        from . import iron_god_coding_slots as coding
        if proof["lease_worker_id"] != coding.worker_id(pid):
            return None
        active = _read(coding.path_for(root, pid))
        row = active if active is not None else _read(root / "verifying" / (pid + ".json"))
        if row is not None:
            coding._validate(row)
    else:
        active = _read(root / "active.json")
        row = active if active and active.get("packet_id") == pid else _read(root / "verifying" / (pid + ".json"))
    if (row is not None and row.get("development_slot") is True
            and all(row.get(k) == packet[k] for k in ("packet_id", "base_sha", "branch", "repository", "worktree"))
            and row.get("continuation") == packet.get("continuation")
            and row.get("lease_id") == proof["lease_id"]
            and row.get("lease_worker_id") == proof.get("lease_worker_id")
            and row.get("reserved_paths") == proof["reserved_paths"]
            and row.get("slot_proof") == {k: proof[k] for k in ("release_sha", "generation", "supervisor_instance_id")}):
        return row
    return None



def await_confirmed_worker(root: Path, packet: dict, worker: dict, *,
                           authorized: Callable[[], bool], timeout: float = 10,
                           wait: Callable[[float], None] = time.sleep) -> bool:
    """Do not edit a worktree until the parent proves which subprocess owns it."""
    deadline = time.monotonic() + timeout
    while authorized():
        row = worker_reservation(root, packet)
        if row is None:
            return False
        if row["launch_state"] == "SPAWN_CONFIRMED":
            return row.get("worker") == worker
        if row["launch_state"] != "SPAWN_UNCONFIRMED" or time.monotonic() >= deadline:
            return False
        wait(0.1)
    return False
