"""Packet-addressed coding reservations for the existing product slot/lease system.

The resident remains the sole writer. This component is deliberately not an
alternative dispatcher: the resident uses these primitives for opt-in packet
dispatch and recovery. Runtime capacity is
still determined by the existing measured lease pool, never this registry.
"""
from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath
from typing import Callable

from . import iron_god_product_slots as slots
from .state_io import atomic_json

RUNTIME = "resource:ollama"


def worker_id(packet_id: str) -> str:
    return "iron-god-product-coding:" + slots.packet_key(packet_id)


def path_for(root: Path, packet_id: str) -> Path:
    return root / "coding" / (slots.packet_key(packet_id) + ".json")


def _scope(row: dict) -> set[str]:
    paths = row.get("reserved_paths")
    if not isinstance(paths, list) or not paths:
        raise ValueError("CODING_SCOPE_UNVERIFIED")
    result = set()
    for raw in paths:
        if not isinstance(raw, str) or not raw or chr(92) in raw or ":" in raw:
            raise ValueError("CODING_SCOPE_UNVERIFIED")
        p = PurePosixPath(raw)
        if p.is_absolute() or p.as_posix() != raw or any(x in {".", ".."} or x.endswith((".", " ")) for x in raw.split("/")):
            raise ValueError("CODING_SCOPE_UNVERIFIED")
        result.add(raw.casefold())
    if len(result) != len(paths):
        raise ValueError("CODING_SCOPE_DUPLICATE")
    return result


def _validate(row: dict) -> None:
    pid = slots.packet_key(row.get("packet_id"))
    if (row.get("development_slot") is not True or row.get("lease_worker_id") != worker_id(pid)
            or not isinstance(row.get("lease_id"), str) or not row["lease_id"]
            or not isinstance(row.get("repository"), str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", row["repository"])
            or not isinstance(row.get("base_sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", row["base_sha"])
            or not isinstance(row.get("branch"), str) or not row["branch"]
            or not isinstance(row.get("worktree"), str) or not Path(row["worktree"]).is_absolute()
            or row.get("launch_state") not in {"SPAWN_UNCONFIRMED", "SPAWN_CONFIRMED"}):
        raise ValueError("CODING_RESERVATION_IDENTITY_UNVERIFIED")
    if "spawn_intent" in row and (type(row["spawn_intent"]) is not bool
            or (row["spawn_intent"] is False and (row["launch_state"] != "SPAWN_UNCONFIRMED" or row.get("worker") is not None))):
        raise ValueError("CODING_SPAWN_INTENT_INVALID")
    proof = row.get("slot_proof")
    if (not isinstance(proof, dict) or type(proof.get("generation")) is not int
            or not isinstance(proof.get("supervisor_instance_id"), str) or not proof["supervisor_instance_id"]
            or not isinstance(proof.get("release_sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", proof["release_sha"])):
        raise ValueError("CODING_AUTHORITY_PROOF_UNVERIFIED")
    _scope(row)


def records(root: Path) -> list[tuple[Path, dict]]:
    try:
        paths = sorted((root / "coding").iterdir())
    except FileNotFoundError:
        return []
    result = []
    for p in paths:
        if p.suffix != ".json":
            continue
        row = slots._read(p)
        if row is None:
            continue
        _validate(row)
        if p.stem != row["packet_id"]:
            raise ValueError("CODING_RESERVATION_FILENAME_MISMATCH")
        result.append((p, row))
    return result


def _overlap(a: set[str], b: set[str]) -> bool:
    return any(x == y or x.startswith(y + "/") or y.startswith(x + "/") for x in a for y in b)


def reserve(root: Path, row: dict, pool, *, limit: int, supervisor_pid: int, authority: Callable) -> Path:
    """Persist a single pre-spawn claim after existing lease and scope admission.

    Do not call concurrently from workers: the resident owns the journal, while
    RuntimeLeasePool provides its own cross-process resource transaction lock.
    The legacy active record must drain before migrating to packet-addressed mode.
    """
    slots.slot_limit({"development_slots": limit})
    _validate(row)
    if row["launch_state"] != "SPAWN_UNCONFIRMED" or row.get("worker") is not None or "verification_head" in row:
        raise ValueError("CODING_RESERVATION_NOT_PRESPAWN")
    if slots._read(root / "active.json") is not None:
        raise ValueError("CODING_LEGACY_RESERVATION_PRESENT")
    if not slots.same_authority(authority(), row["slot_proof"]):
        raise ValueError("CODING_AUTHORITY_REVOKED")
    lease = pool.assert_fence(row["lease_worker_id"], row["lease_id"])
    if lease.runtime_id != RUNTIME or lease.owner_pid != supervisor_pid:
        raise ValueError("CODING_RUNTIME_LEASE_MISMATCH")
    held = [r for _, r in records(root)] + [r for _, r in slots.verification_slots(root)]
    if len(held) >= limit:
        raise ValueError("CODING_DEVELOPMENT_SLOTS_OCCUPIED")
    scope = _scope(row)
    worktree = Path(row["worktree"]).resolve().as_posix().casefold()
    for other in held:
        # Compare filesystem identities, not the spelling of an absolute path.
        # Windows permits case and separator aliases; dot segments and junctions
        # can also point two reservations at the same physical worktree.
        other_worktree = other.get("worktree")
        if not isinstance(other_worktree, str) or not Path(other_worktree).is_absolute():
            raise ValueError("CODING_HELD_WORKTREE_UNVERIFIED")
        if (str(other.get("packet_id", "")).casefold() == row["packet_id"].casefold()
                or other.get("lease_id") == row["lease_id"]
                or Path(other_worktree).resolve().as_posix().casefold() == worktree):
            raise ValueError("CODING_RESERVATION_ALREADY_HELD")
        if str(other.get("repository", "")).casefold() == row["repository"].casefold():
            # Loose Git refs on Windows can alias by case.
            if (str(other.get("branch", "")).casefold() == row["branch"].casefold()
                    or _overlap(scope, _scope(other))):
                raise ValueError("CODING_SCOPE_ALREADY_HELD")
    if not slots.same_authority(authority(), row["slot_proof"]):
        raise ValueError("CODING_AUTHORITY_REVOKED")
    pool.assert_fence(row["lease_worker_id"], row["lease_id"])
    path = path_for(root, row["packet_id"])
    if slots._read(path) is not None:
        raise ValueError("CODING_RESERVATION_ALREADY_HELD")
    atomic_json(path, row)
    return path


def arm_spawn(root: Path, expected: dict) -> dict:
    """Durable point of no return: after this write, a process may exist."""
    _validate(expected)
    path = path_for(root, expected["packet_id"])
    if expected.get("spawn_intent") is not False or slots._read(path) != expected:
        raise ValueError("CODING_PRESPAWN_CLAIM_CHANGED")
    armed = {**expected, "spawn_intent": True}
    atomic_json(path, armed)
    return armed


def startup_path(root: Path, packet_id: str) -> Path:
    return root / "coding-started" / (slots.packet_key(packet_id) + ".json")


def _startup_identity(row: dict) -> dict:
    return {k: row[k] for k in ("packet_id", "repository", "base_sha", "branch", "worktree",
                                "lease_id", "lease_worker_id", "slot_proof")}


def record_startup(root: Path, packet: dict, worker: dict) -> None:
    """Child receipt only; the worker still awaits resident confirmation.

    The armed reservation and exact packet/lease identify a single launch.
    A receipt does not grant authority or prove that a model ran.
    """
    row = slots.worker_reservation(root, packet)
    if (row is None or row.get("spawn_intent") is not True
            or (row["launch_state"] == "SPAWN_CONFIRMED" and row.get("worker") != worker)
            or type(worker.get("pid")) is not int or worker["pid"] <= 0
            or any(not isinstance(worker.get(k), str) or not worker[k].strip() for k in ("host", "process_start_fingerprint"))):
        raise ValueError("CODING_STARTUP_IDENTITY_UNVERIFIED")
    path = startup_path(root, row["packet_id"])
    receipt = {**_startup_identity(row), "worker": worker}
    prior = slots._read(path)
    if prior is not None and prior != receipt:
        raise ValueError("CODING_STARTUP_RECEIPT_CONFLICT")
    if prior is None:
        atomic_json(path, receipt)


def startup_worker(root: Path, row: dict) -> dict | None:
    if row.get("spawn_intent") is not True or row.get("launch_state") != "SPAWN_UNCONFIRMED":
        return None
    receipt = slots._read(startup_path(root, row["packet_id"]))
    if receipt is None:
        return None
    worker = receipt.get("worker")
    if (receipt != {**_startup_identity(row), "worker": worker} or not isinstance(worker, dict)
            or type(worker.get("pid")) is not int or worker["pid"] <= 0
            or any(not isinstance(worker.get(k), str) or not worker[k].strip() for k in ("host", "process_start_fingerprint"))):
        raise ValueError("CODING_STARTUP_RECEIPT_UNVERIFIED")
    return worker


def confirm(root: Path, expected: dict, worker: dict) -> dict:
    """Record observed process identity, including when authority was revoked
    after spawn; a process that might exist must remain reserved for draining.
    """
    _validate(expected)
    path = path_for(root, expected["packet_id"])
    if (slots._read(path) != expected or expected["launch_state"] != "SPAWN_UNCONFIRMED"
            or expected.get("spawn_intent") is False):
        raise ValueError("CODING_RESERVATION_CHANGED")
    if (not isinstance(worker, dict) or type(worker.get("pid")) is not int or worker["pid"] <= 0
            or any(not isinstance(worker.get(k), str) or not worker[k] for k in ("host", "process_start_fingerprint"))):
        raise ValueError("CODING_WORKER_IDENTITY_UNCONFIRMED")
    updated = {**expected, "worker": worker, "launch_state": "SPAWN_CONFIRMED"}
    atomic_json(path, updated)
    return updated


def release_moved(root: Path, row: dict, pool) -> bool:
    """Replay the exact coding lease release after the atomic verification move."""
    _validate(row)
    key = row["packet_id"]
    if slots._read(path_for(root, key)) is not None or slots._read(root / "verifying" / (key + ".json")) != row:
        raise ValueError("CODING_VERIFICATION_MOVE_UNCONFIRMED")
    receipt = slots.ready_receipt(root, key)
    if (not receipt or not slots.matching_receipt(receipt, row)
            or row.get("verification_head") != receipt["head_sha"]):
        raise ValueError("CODING_VERIFICATION_RECEIPT_MISMATCH")
    return pool.release(row["lease_worker_id"], row["lease_id"])


def move_to_verification(root: Path, expected: dict, pool, *, authority: Callable,
                         exact_git: Callable[[dict, str], bool]) -> dict:
    """Move without an ownership gap. A later replay cannot release another lease."""
    _validate(expected)
    path = path_for(root, expected["packet_id"])
    if slots._read(path) != expected or expected["launch_state"] != "SPAWN_CONFIRMED":
        raise ValueError("CODING_RESERVATION_CHANGED")
    receipt = slots.ready_receipt(root, expected["packet_id"])
    if not receipt or not slots.matching_receipt(receipt, expected):
        raise ValueError("CODING_VERIFICATION_RECEIPT_MISMATCH")
    head = receipt["head_sha"]
    if "verification_head" in expected and expected["verification_head"] != head:
        raise ValueError("CODING_VERIFICATION_HEAD_CHANGED")
    if not exact_git(expected, head) or not slots.same_authority(authority(), expected["slot_proof"]):
        raise ValueError("CODING_VERIFICATION_MOVE_UNVERIFIED")
    target = root / "verifying" / (expected["packet_id"] + ".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    if slots._read(target) is not None:
        raise ValueError("CODING_VERIFICATION_TARGET_EXISTS")
    updated = {**expected, "verification_head": head}
    atomic_json(path, updated)
    os.replace(path, target)
    release_moved(root, updated, pool)
    return updated
