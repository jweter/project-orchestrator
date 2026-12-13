"""Resident integration of incomplete draft transport with existing durable claims.

Commissioning only until the same-branch adopter is implemented. No second
work queue and no success/merge credit for an incomplete checkpoint.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from . import iron_god_backlog as backlog
from . import iron_god_checkpoint_publication as transport
from . import iron_god_merge_readiness as readiness
from . import iron_god_portfolio_merger as merger
from . import iron_god_product_slots as slots
from . import iron_god_roadmap_refill as refill

if TYPE_CHECKING:
    from .iron_god_product_lane import ProductLane

STATES = {"CHECKPOINT_PENDING", "CHECKPOINT_DRAFT"}
FAILED = "FAIL: canonical preflight failed"


def protection_ready(release_repo: Path) -> bool:
    """Both installed merger implementations must recognize the protected prefix."""
    return (transport.BRANCH_PREFIX in getattr(readiness.load_merger(release_repo), "CHECKPOINT_BRANCH_PREFIXES", ())
            and transport.BRANCH_PREFIX in getattr(merger, "CHECKPOINT_BRANCH_PREFIXES", ()))


def _candidate(lane: ProductLane, pid: str, item: dict, approved: list[dict], ledger: dict, state: dict) -> dict | None:
    from . import iron_god_product_lane as pl

    packet = json.loads((lane.packets / (slots.packet_key(pid) + ".json")).read_text(encoding="utf-8"))
    row = json.loads(pl._checkpoint_path(lane, pid).read_text(encoding="utf-8"))
    original = packet.get("slice") or {}
    record = ledger["packets"].get(pid, {})
    proof = packet.get("development_slot") or {}
    done = {dep["id"] for dep in approved if backlog.is_done(dep, state)}
    if (not original or item.get("status") != "approved" or item.get("assignee") != backlog.AGENT_ID
            or backlog.conflicts(item, approved) or any(original.get(k) != item.get(k) for k in original)
            or not set(item.get("depends_on", [])) <= done
            or record.get("state") != "BLOCKED" or record.get("worker_status") != "FAIL"
            or record.get("exact_head_sha") != row.get("head_sha")
            or not pl._checkpoint_checks_valid(row.get("scope_checks"))
            or row.get("kind") != "INCOMPLETE_IMPLEMENTATION" or row.get("completion_verified") is not False
            or row.get("published") is not False or row.get("preflight_passed") is not False
            or not all(row.get(k) == packet.get(k) for k in ("packet_id", "repository", "base_sha", "branch"))
            or packet.get("packet_id") != pid or item["id"] != row.get("slice_id")
            or item["repository"] != row.get("repository") or item["roadmap_ref"] != row.get("roadmap_ref")
            or row.get("remaining_criteria") != packet["planning"]["acceptance_criteria"]
            or row.get("lease_id") != proof.get("lease_id") or row.get("reserved_paths") != proof.get("reserved_paths")
            or not row.get("reserved_paths") or set(row["reserved_paths"]) != backlog.edit_files(item)):
        return None
    return row


def _no_overlap(lane: ProductLane, row: dict) -> bool:
    from . import iron_god_product_lane as pl

    active = lane.active()
    if lane.active_path.exists() and not active:
        return False
    held = [r for _, r in slots.verification_slots(lane.root)] + ([active] if active else [])
    if any(r.get("packet_id") == row["packet_id"] for r in held):
        return False
    paths = {p.replace(chr(92), "/").casefold() for p in row["reserved_paths"]}
    for r in held:
        if r.get("repository") != row["repository"]:
            continue
        reserved = r.get("reserved_paths")
        if not isinstance(reserved, list) or not reserved:
            return False
        others = {p.replace(chr(92), "/").casefold() for p in reserved}
        if any(a == b or a.startswith(b + "/") or b.startswith(a + "/") for a in paths for b in others):
            return False
    return not any(r.get("state") in pl.ACTIVE_STATES and r.get("repository") == row["repository"]
                   and pid not in {r["packet_id"] for r in held} for pid, r in lane.ledger()["packets"].items())


def advance(lane: ProductLane, release_repo: Path, config: dict, *, authority_check: Callable,
            owned_paths: Callable) -> list[dict]:
    """Write publication intent before transport, and hold only the admitted slice."""
    from . import iron_god_product_lane as pl

    if (config.get("checkpoint_publication") is not True or config.get("planning") != "backlog"
            or "mve_target" in config):
        return []
    if not getattr(authority_check(), "permitted", False) or not protection_ready(release_repo):
        return []
    repos = pl.product_repositories(release_repo, config)
    approved, _ = backlog.load_backlog(release_repo)
    approved = backlog.promote_by_roadmap(approved, pl.verified_owner_roadmaps(lane, repos))
    approved += refill.admitted_items(lane.root, approved)
    by_id = {item["id"]: item for item in approved if item["repository"] in repos}
    state = backlog.load_state(lane.root)
    items = lane.publications()["items"]
    ledger = lane.ledger()
    events = []
    for ident, history in sorted(state["items"].items()):
        if history.get("outcome") not in {FAILED, backlog.CHECKPOINT_INCOMPLETE}:
            continue
        pid = (history.get("packets") or [None])[-1]
        if not pid or ident not in by_id:
            continue
        prior = items.get(pid)
        if prior and prior.get("state") != "CHECKPOINT_PENDING":
            continue
        try:
            if not pl._checkpoint_path(lane, pid).is_file():
                continue
            row = _candidate(lane, pid, by_id[ident], approved, ledger, state)
            if row is None or not _no_overlap(lane, row):
                continue
            desired = {"state": "CHECKPOINT_PENDING", "repository": row["repository"], "head_sha": row["head_sha"],
                       "branch": transport.branch_name(pid), "slice_id": ident, "reserved_paths": row["reserved_paths"],
                       "base_sha": row["base_sha"], "completion_verified": False}
            if prior is None:
                if not pl.disjoint_milestone_candidates([(row["repository"], by_id[ident])],
                        reserved_paths=set(checkpoint_owned_paths(lane, owned_paths, row["repository"])), capacity=1):
                    continue
                if not getattr(authority_check(), "permitted", False):
                    break
                items[pid] = desired.copy()
                pl._save_publications(lane, items)
            elif any(prior.get(k) != v for k, v in desired.items()):
                raise ValueError("CHECKPOINT_PUBLICATION_HISTORY_CONFLICT")
            if not backlog.claim_incomplete_checkpoint(lane.root, ident, packet_id=pid, head_sha=row["head_sha"]):
                raise ValueError("CHECKPOINT_BACKLOG_CLAIM_CHANGED")

            def current_claim() -> bool:
                current = backlog.load_state(lane.root)["items"].get(ident, {})
                pub = lane.publications()["items"].get(pid, {})
                return (current.get("outcome") == backlog.CHECKPOINT_INCOMPLETE
                        and (current.get("packets") or [None])[-1] == pid
                        and current.get("incomplete_checkpoint") == {"packet_id": pid, "head_sha": row["head_sha"]}
                        and all(pub.get(k) == v for k, v in desired.items()) and _no_overlap(lane, row))

            pr = transport.publish_checkpoint(lane.clone(row["repository"]), row,
                authorized=lambda: getattr(authority_check(), "permitted", False) is True,
                protection_ready=lambda _repo: protection_ready(release_repo), current_claim=current_claim)
            if not current_claim():
                raise ValueError("CHECKPOINT_BACKLOG_CLAIM_CHANGED")
            items[pid].update(state="CHECKPOINT_DRAFT", pr=pr)
            items[pid].pop("reason", None)
            pl._save_publications(lane, items)
            events.append({"packet_id": pid, "state": "CHECKPOINT_DRAFT", "pr": pr})
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired) as exc:
            reason = f"{type(exc).__name__}: {str(exc)[:200]}"
            if pid in items and items[pid].get("state") == "CHECKPOINT_PENDING":
                items[pid]["reason"] = reason
                pl._save_publications(lane, items)
            events.append({"packet_id": pid, "state": "CHECKPOINT_DEFERRED", "reason": reason})
    return events


def checkpoint_owned_paths(lane: ProductLane, owned_paths: Callable, repo: str) -> list[str]:
    """Hold only the unfinished slice's file scope, not the whole repository."""
    held = {p for row in lane.publications()["items"].values()
            if row.get("state") in STATES and row.get("repository") == repo for p in row["reserved_paths"]}
    return sorted(set(owned_paths(repo)) | held)
