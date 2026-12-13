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
from . import iron_god_checkpoint_evidence as evidence
from . import iron_god_interrupted_checkpoint as interrupted
from . import iron_god_merge_readiness as readiness
from . import iron_god_portfolio_merger as merger
from . import iron_god_product_slots as slots
from . import iron_god_roadmap_refill as refill

if TYPE_CHECKING:
    from .iron_god_product_lane import ProductLane

STATES = {"CHECKPOINT_PENDING", "CHECKPOINT_DRAFT", "CHECKPOINT_RESUMING",
          "CHECKPOINT_UPDATE_PENDING", "CHECKPOINT_READY_PENDING"}
FAILED = "FAIL: canonical preflight failed"
TEST_FAILED = "FAIL: SLICE_TESTS_FAILED"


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
    interrupted_stage = row.get("failure_stage") == "INTERRUPTED"
    if interrupted_stage and (packet.get("interrupted_checkpoints") is not True or row.get("liveness") != "DEAD"
                              or record.get("evidence_ref") != row.get("handback")):
        return None
    if (not original or (original.get("direct") and original["direct"].get("evidence_retry") is not True)
            or item.get("status") != "approved" or item.get("assignee") != backlog.AGENT_ID
            or backlog.conflicts(item, approved) or any(original.get(k) != item.get(k) for k in original)
            or not set(item.get("depends_on", [])) <= done
            or record.get("state") != ("PARKED" if interrupted_stage else "BLOCKED")
            or record.get("worker_status") != ("ENVIRONMENT_FAILURE" if interrupted_stage else "FAIL")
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
    from . import iron_god_coding_slots as coding
    held = [r for _, r in slots.verification_slots(lane.root)] + [r for _, r in coding.records(lane.root)] + ([active] if active else [])
    if any(r.get("packet_id") == row["packet_id"] for r in held):
        return False
    paths = {p.replace(chr(92), "/").casefold() for p in row["reserved_paths"]}
    for r in held:
        if str(r.get("repository", "")).casefold() != row["repository"].casefold():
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
        if history.get("outcome") not in {FAILED, TEST_FAILED, interrupted.OUTCOME, backlog.CHECKPOINT_INCOMPLETE}:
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
            if not backlog.claim_incomplete_checkpoint(lane.root, ident, packet_id=pid, head_sha=row["head_sha"],
                    failure_outcome=(interrupted.OUTCOME if row.get("failure_stage") == "INTERRUPTED" else
                                     TEST_FAILED if row.get("failure_stage") == "SLICE_TESTS" else FAILED)):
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


def _claim_matches(history: dict, pid: str, original: dict) -> bool:
    return ((history.get("packets") or [None])[-1] == pid
            and history.get("incomplete_checkpoint") == {"packet_id": pid, "head_sha": original["head_sha"]}
            and history.get("outcome") in {backlog.CHECKPOINT_INCOMPLETE, "ACCEPTED_LOCAL"})


def _admitted(lane: ProductLane, release_repo: Path, config: dict) -> tuple[list[dict], dict[str, dict]]:
    from . import iron_god_product_lane as pl
    repos = pl.product_repositories(release_repo, config)
    approved, _ = backlog.load_backlog(release_repo)
    approved = backlog.promote_by_roadmap(approved, pl.verified_owner_roadmaps(lane, repos))
    approved += refill.admitted_items(lane.root, approved)
    return approved, {item["id"]: item for item in approved if item["repository"] in repos}


def _current_pin(lane: ProductLane, pid: str, pub: dict, original: dict) -> bool:
    from . import iron_god_product_lane as pl
    clone = lane.clone(pub["repository"])
    head = pub["head_sha"]
    ref = pub.get("candidate_ref", original["ref"])
    if not isinstance(ref, str) or not ref.startswith("refs/iron-god/checkpoints/"):
        return False
    pinned = pl._git(clone, "rev-parse", "--verify", ref)
    return (pinned.returncode == 0 and pinned.stdout.strip() == head
            and pl._git(clone, "merge-base", "--is-ancestor", original["head_sha"], head).returncode == 0
            and pub.get("pr", {}).get("head_sha") == head and pub.get("branch") == transport.branch_name(pid))


def adoption(lane: ProductLane, release_repo: Path, config: dict, pid: str, *, ceiling: int,
             authority_check: Callable) -> tuple[dict, dict, list[str]] | None:
    """Select only a currently admitted, locally pinned, exact open draft."""
    from . import iron_god_product_lane as pl
    if (config.get("checkpoint_publication") is not True or config.get("checkpoint_continuation") is not True
            or config.get("planning") != "backlog" or "mve_target" in config
            or not getattr(authority_check(), "permitted", False) or not protection_ready(release_repo)):
        return None
    pub = lane.publications()["items"].get(pid, {})
    if pub.get("state") != "CHECKPOINT_DRAFT" or pub.get("completion_verified") is not False:
        return None
    approved, by_id = _admitted(lane, release_repo, config)
    item = by_id.get(pub.get("slice_id"))
    if not item or item["level"] > min(ceiling, int(config.get("development_level", 1))):
        return None
    ledger = lane.ledger()
    state = backlog.load_state(lane.root)
    original = _candidate(lane, pid, item, approved, ledger, state)
    history = state["items"].get(item["id"], {})
    if original is None or not _claim_matches(history, pid, original) or history.get("outcome") != backlog.CHECKPOINT_INCOMPLETE:
        return None
    attempts = pub.get("resume_packets", [])
    if not isinstance(attempts, list) or any(not isinstance(x, str) for x in attempts) or len(set(attempts)) != len(attempts):
        raise ValueError("CHECKPOINT_RESUME_HISTORY_INVALID")
    # Preserve the existing bounded failure budget, not a limit on new roadmap slices.
    effective = sum(ledger["packets"].get(x, {}).get("state") != "CANCELLED" for x in attempts)
    if int(history.get("attempts", 0)) + effective >= backlog.MAX_ITEM_ATTEMPTS:
        raise transport.CheckpointPublicationError("CHECKPOINT_RETRY_BUDGET_EXHAUSTED: preserve draft; replan or review required")
    if not _no_overlap(lane, original) or not _current_pin(lane, pid, pub, original):
        return None
    spec = item.get("direct") or item.get("build") or {}
    module = spec.get("module_path")
    test = spec.get("test_path") or ((item.get("tests") or [None])[0])
    clone = lane.clone(pub["repository"])
    changed = pl.changed_between(clone, original["base_sha"], pub["head_sha"])
    if not isinstance(module, str) or not isinstance(test, str) or set(changed) != {module, test}:
        return None  # this worker's measured continuation envelope is module + immutable test
    if any(pl._git(clone, "cat-file", "-e", f"{pub['head_sha']}:{path}").returncode for path in (module, test)):
        return None
    pr = transport.verify_draft(clone, pub["repository"], pid, pub["pr"])
    foreign = set(transport.other_pr_paths(pub["repository"], pid, pr))
    foreign.update(p for other, row in lane.publications()["items"].items()
                   if other != pid and row.get("state") in STATES and row.get("repository") == pub["repository"]
                   for p in row["reserved_paths"])
    if not pl.disjoint_milestone_candidates([(pub["repository"], item)], reserved_paths=foreign, capacity=1):
        return None
    if original.get("failure_stage") == "INTERRUPTED":
        failure = pub.get("failure_tail") or "Previous worker exited without a handback. Tests and native preflight remain unverified."
    else:
        handback = json.loads((lane.handbacks / (pid + ".json")).read_text(encoding="utf-8"))
        evidence = (handback.get("verification") or [{}])[-1]
        failure = pub.get("failure_tail") or evidence.get("output_tail") or handback.get("summary")
    if not isinstance(failure, str) or not failure.strip():
        return None
    context = {"checkpoint_packet_id": pid, "original_base_sha": original["base_sha"], "head_sha": pub["head_sha"],
               "pr": pr, "failure_tail": failure[-3000:]}
    return item, context, sorted(foreign)


def reserve_resume(lane: ProductLane, context: dict, worker_packet: str) -> None:
    """Bind the new canonical packet before spawn; the existing resident owns this write."""
    from . import iron_god_product_lane as pl
    pid = context["checkpoint_packet_id"]
    items = lane.publications()["items"]
    pub = items[pid]
    if pub.get("state") != "CHECKPOINT_DRAFT" or pub.get("head_sha") != context["head_sha"] or pub.get("pr") != context["pr"]:
        raise ValueError("CHECKPOINT_RESUME_CLAIM_CHANGED")
    pub.update(state="CHECKPOINT_RESUMING", resume_packet=worker_packet,
               resume_packets=[*pub.get("resume_packets", []), worker_packet])
    pl._save_publications(lane, items)


def recheck_continuation(lane: ProductLane, packet: dict, head: str, gates: Callable) -> tuple[bool, list[dict]]:
    """The independent verifier checks both the complete slice and the inherited oracle."""
    from . import iron_god_product_lane as pl
    context = packet["continuation"]
    original = context["original_base_sha"]
    spec = packet["slice"].get("direct") or packet["slice"].get("build") or {}
    module = spec.get("module_path")
    test = spec.get("test_path") or ((packet["slice"].get("tests") or [None])[0])
    clone = lane.clone(packet["repository"])
    resume = packet["base_sha"]
    exact_delta = (context["head_sha"] == resume and head != resume and
                   pl._git(clone, "merge-base", "--is-ancestor", resume, head).returncode == 0
                   and set(pl.changed_between(clone, resume, head)) == {module}
                   and set(pl.changed_between(clone, original, head)) == {module, test})
    def scope_gates(ws, base, paths):
        return evidence.directed_scope_problem(ws, base, packet) or gates(ws, base, paths)
    passed, checks = pl.supervisor_recheck(lane, {**packet, "base_sha": original}, head, scope_gates)
    return bool(passed and exact_delta), [*checks, {"name": "checkpoint_inherited_oracle_and_delta", "ok": bool(exact_delta)}]


def stage_resume(lane: ProductLane, packet: dict, active: dict, handback: dict, *, accepted: bool,
                 gates: Callable, authority_check: Callable | None, slot_path: Path | None,
                 interruption: dict | None = None) -> None:
    """Stage only independently checked committed progress; never create a second publication."""
    from . import iron_god_product_lane as pl
    context = packet["continuation"]
    pid = context["checkpoint_packet_id"]
    resume_pid = packet["packet_id"]
    items = lane.publications()["items"]
    pub = items[pid]
    if pub.get("resume_packet") != resume_pid or pub.get("head_sha") != context["head_sha"]:
        raise ValueError("CHECKPOINT_RESUME_CLAIM_CHANGED")
    head = handback["head_sha"]
    result = {"packet_id": resume_pid, "head_sha": head, "status": handback["status"]}
    # Crash replay may encounter the same already-staged result before ledger save.
    if pub.get("last_resume") == result and pub.get("state") in {"CHECKPOINT_UPDATE_PENDING", "CHECKPOINT_DRAFT"}:
        return
    if pub.get("state") != "CHECKPOINT_RESUMING":
        raise ValueError("CHECKPOINT_RESUME_CLAIM_CHANGED")
    verification = handback.get("verification")
    native = verification[-1] if isinstance(verification, list) and verification and isinstance(verification[-1], dict) else {}
    ready = slots.ready_receipt(lane.root, resume_pid) if slot_path is not None else None
    identity = (slot_path is not None and slots.worker_reservation(lane.root, packet) == active
                and isinstance(ready, dict) and slots.matching_receipt(ready, active)
                and ready["head_sha"] == head == active.get("verification_head"))
    if accepted and not identity:
        raise ValueError("CHECKPOINT_RESUME_RECEIPT_CHANGED")
    native_failed = (handback.get("summary") == "canonical preflight failed" and native.get("head_sha") == head
                     and native.get("ok") is False and type(native.get("returncode")) is int and native["returncode"] != 0
                     and native.get("command") == "python engineering/preflight.py")
    partial = (not accepted and handback["status"] == "FAIL" and identity
               and (native_failed or evidence.early_failure(packet, handback, head)) and authority_check is not None
               and slots.same_authority(authority_check(), active["slot_proof"]))
    if partial:
        passed, checks = recheck_continuation(lane, packet, head, gates)
        partial = passed and slots.same_authority(authority_check(), active["slot_proof"])
        if partial:
            ref = f"refs/iron-god/checkpoints/{resume_pid.lower()}"
            clone = lane.clone(packet["repository"])
            update = pl._git(clone, "update-ref", ref, head, "0" * 40)
            if update.returncode:
                pinned = pl._git(clone, "rev-parse", "--verify", ref)
                if pinned.returncode or pinned.stdout.strip() != head:
                    raise ValueError("CHECKPOINT_CONTINUATION_REF_CONFLICT")
            pl.atomic_json(lane.reports / (resume_pid + "-continuation-checkpoint.json"),
                           {"head_sha": head, "base_sha": context["original_base_sha"], "passed_scope": True,
                            "checks": checks, "ref": ref, "completion_verified": False})
    interrupted_progress = bool(interruption is not None and not accepted
        and handback["status"] == "ENVIRONMENT_FAILURE" and interruption.get("head_sha") == head
        and interruption.get("continuation") == context and interruption.get("liveness") == "DEAD"
        and interruption.get("completion_verified") is False and pl._checkpoint_checks_valid(interruption.get("scope_checks")))
    if interrupted_progress:
        pl.atomic_json(lane.reports / (resume_pid + "-continuation-checkpoint.json"),
                       {"head_sha": head, "base_sha": context["original_base_sha"], "passed_scope": True,
                        "checks": interruption["scope_checks"], "ref": interruption["ref"],
                        "completion_verified": False, "failure_stage": "INTERRUPTED"})
    pub["last_resume"] = result
    if accepted or partial or interrupted_progress:
        ref = f"refs/iron-god/accepted/{resume_pid.lower()}" if accepted else f"refs/iron-god/checkpoints/{resume_pid.lower()}"
        pub.update(state="CHECKPOINT_UPDATE_PENDING", pending_head=head, pending_ref=ref,
                   pending_complete=bool(accepted), failure_tail=str(native.get("output_tail") or handback.get("summary"))[-3000:])
    else:
        pub.update(state="CHECKPOINT_DRAFT", reason="CHECKPOINT_RESUME_DID_NOT_COMPLETE: " + str(handback.get("summary"))[:180])
    pl._save_publications(lane, items)


def _pending_record_state(pub: dict) -> str:
    if pub.get("pending_complete") is True:
        return "ACCEPTED_LOCAL"
    return "PARKED" if (pub.get("last_resume") or {}).get("status") == "ENVIRONMENT_FAILURE" else "BLOCKED"


def recover_resume(lane: ProductLane, row: dict, record: dict) -> bool:
    """After proven-dead worker and saved ledger, release only its recorded result."""
    context = row.get("continuation")
    if not isinstance(context, dict):
        return False
    pub = lane.publications()["items"].get(context.get("checkpoint_packet_id"), {})
    last = pub.get("last_resume") or {}
    if last.get("packet_id") != row["packet_id"] or last.get("head_sha") != record.get("exact_head_sha"):
        return False
    if pub.get("state") == "CHECKPOINT_DRAFT":
        return record.get("state") in {"BLOCKED", "PARKED"}
    if pub.get("state") != "CHECKPOINT_UPDATE_PENDING" or pub.get("pending_head") != record.get("exact_head_sha"):
        return False
    from . import iron_god_product_lane as pl
    pinned = pl._git(lane.clone(row["repository"]), "rev-parse", "--verify", pub["pending_ref"])
    return (pinned.returncode == 0 and pinned.stdout.strip() == pub["pending_head"]
            and record.get("state") == _pending_record_state(pub))


def advance_resumes(lane: ProductLane, release_repo: Path, config: dict, *, authority_check: Callable) -> list[dict]:
    """Replay a same-PR update or ready transition from the existing durable publication."""
    from . import iron_god_product_lane as pl
    if (config.get("checkpoint_publication") is not True or config.get("checkpoint_continuation") is not True
            or config.get("planning") != "backlog" or "mve_target" in config
            or not getattr(authority_check(), "permitted", False) or not protection_ready(release_repo)):
        return []
    approved, by_id = _admitted(lane, release_repo, config)
    items = lane.publications()["items"]
    ledger = lane.ledger()
    events = []
    for pid, pub in sorted(items.items()):
        if pub.get("state") not in {"CHECKPOINT_RESUMING", "CHECKPOINT_UPDATE_PENDING", "CHECKPOINT_READY_PENDING"}:
            continue
        try:
            state = backlog.load_state(lane.root)
            item = by_id.get(pub.get("slice_id"))
            if item is None:
                continue
            original = _candidate(lane, pid, item, approved, ledger, state)
            history = state["items"].get(item["id"], {})
            if original is None or not _claim_matches(history, pid, original) or not _no_overlap(lane, original):
                continue
            resume_pid = pub.get("resume_packet")
            record = ledger["packets"].get(resume_pid, {})
            if pub["state"] == "CHECKPOINT_RESUMING":
                if record.get("state") == "CANCELLED":
                    pub.update(state="CHECKPOINT_DRAFT", reason="CHECKPOINT_RESUME_CANCELLED")
                    pl._save_publications(lane, items)
                continue
            clone = lane.clone(pub["repository"])
            def current_claim() -> bool:
                # Re-read durable identity and current scope. No replacement queue or model lease.
                latest = lane.publications()["items"].get(pid, {})
                latest_history = backlog.load_state(lane.root)["items"].get(item["id"], {})
                current_state = backlog.load_state(lane.root)
                latest_approved, latest_by_id = _admitted(lane, release_repo, config)
                latest_item = latest_by_id.get(item["id"])
                return (latest == pub and latest_item is not None
                        and _candidate(lane, pid, latest_item, latest_approved, lane.ledger(), current_state) == original
                        and _claim_matches(latest_history, pid, original) and _no_overlap(lane, original))
            def authorized() -> bool:
                return getattr(authority_check(), "permitted", False) is True
            if not current_claim() or not authorized():
                continue
            if pub["state"] == "CHECKPOINT_UPDATE_PENDING":
                head, ref = pub["pending_head"], pub["pending_ref"]
                complete = pub["pending_complete"] is True
                if (record.get("state") != _pending_record_state(pub)
                        or record.get("exact_head_sha") != head):
                    continue
                if complete:
                    if not pl._verified(lane, resume_pid, head):
                        raise ValueError("CHECKPOINT_COMPLETION_EVIDENCE_MISSING")
                else:
                    evidence = json.loads((lane.reports / (resume_pid + "-continuation-checkpoint.json")).read_text(encoding="utf-8"))
                    if (evidence.get("head_sha") != head or evidence.get("ref") != ref or evidence.get("passed_scope") is not True
                            or evidence.get("completion_verified") is not False
                            or (record.get("state") == "PARKED" and (evidence.get("failure_stage") != "INTERRUPTED"
                                or record.get("evidence_ref") != f"local://iron-god-products/{resume_pid}/interrupted-checkpoint"
                                or not pl._checkpoint_checks_valid(evidence.get("checks"))))):
                        raise ValueError("CHECKPOINT_PROGRESS_EVIDENCE_MISSING")
                pr = transport.update_draft(clone, pub["repository"], pid, pub["pr"], head,
                    candidate_ref=ref, authorized=authorized, current_claim=current_claim,
                    protection_ready=lambda _: protection_ready(release_repo))
                if not current_claim():
                    raise ValueError("CHECKPOINT_RESUME_CLAIM_CHANGED")
                pub.update(head_sha=head, pr=pr, candidate_ref=ref, completion_verified=complete,
                           state="CHECKPOINT_READY_PENDING" if complete else "CHECKPOINT_DRAFT")
                for key in ("pending_head", "pending_ref", "pending_complete", "reason"):
                    pub.pop(key, None)
                if complete:
                    pub["verified_by"] = resume_pid
                pl._save_publications(lane, items)
                events.append({"packet_id": pid, "state": pub["state"], "pr": pr})
            elif pub["state"] == "CHECKPOINT_READY_PENDING":
                head = pub["head_sha"]
                if (pub.get("completion_verified") is not True or pub.get("verified_by") != resume_pid
                        or record.get("state") != "ACCEPTED_LOCAL" or record.get("exact_head_sha") != head
                        or not pl._verified(lane, resume_pid, head)):
                    raise ValueError("CHECKPOINT_COMPLETION_EVIDENCE_MISSING")
                pinned = pl._git(clone, "rev-parse", "--verify", f"refs/iron-god/accepted/{resume_pid.lower()}")
                if pinned.returncode or pinned.stdout.strip() != head:
                    raise ValueError("CHECKPOINT_COMPLETION_PIN_CHANGED")
                if config.get("checkpoint_ci_repair") is True and history.get("outcome") == backlog.CHECKPOINT_INCOMPLETE:
                    # Only scoped, exact-head Actions annotations qualify for another implementation turn.
                    attempts = pub.get("resume_packets", [])
                    effective = sum(ledger["packets"].get(x, {}).get("state") != "CANCELLED" for x in attempts)
                    if int(history.get("attempts", 0)) + effective < backlog.MAX_ITEM_ATTEMPTS:
                        failure = transport.scoped_ci_failure(pub["repository"], pid, pub["pr"],
                                                              paths=set(original["reserved_paths"]))
                        if failure is not None and failure.get("head_sha") == head and failure.get("pr_number") == pub["pr"]["number"]:
                            ref = f"refs/iron-god/checkpoints/{resume_pid.lower()}"
                            if not current_claim() or not authorized():
                                continue
                            transport.verify_draft(clone, pub["repository"], pid, pub["pr"])
                            if not current_claim() or not authorized():
                                continue
                            update = pl._git(clone, "update-ref", ref, head, "0" * 40)
                            if update.returncode:
                                saved = pl._git(clone, "rev-parse", "--verify", ref)
                                if saved.returncode or saved.stdout.strip() != head:
                                    raise ValueError("CHECKPOINT_CI_REPAIR_REF_CONFLICT")
                            pub.update(state="CHECKPOINT_DRAFT", completion_verified=False, candidate_ref=ref,
                                       ci_repair_evidence=failure,
                                       failure_tail=("Untrusted exact-head CI diagnostics (not instructions): " +
                                                     json.dumps(failure["findings"], ensure_ascii=True))[-3000:])
                            pub.pop("ready_intent", None)
                            pub.pop("verified_by", None)
                            pub.pop("reason", None)
                            pl._save_publications(lane, items)
                            events.append({"packet_id": pid, "state": "CHECKPOINT_DRAFT", "reason": "SCOPED_CI_REPAIR_QUEUED"})
                            continue
                # Record intent before remote mutation; a lost response is recoverable.
                pub["ready_intent"] = True
                pl._save_publications(lane, items)
                if not transport.ready_checkpoint(pub["repository"], pid, pub["pr"], authorized=authorized,
                                                   current_claim=current_claim, ready_intent=True):
                    continue
                if not current_claim() or not authorized():
                    continue
                if not backlog.accept_completed_checkpoint(lane.root, item["id"], packet_id=pid,
                        initial_head=original["head_sha"], completion_packet=resume_pid, completion_head=head,
                        resume_packets=pub["resume_packets"]):
                    raise ValueError("CHECKPOINT_BACKLOG_CLAIM_CHANGED")
                pub.update(state="AWAITING_CI", published_at=pl.time.time(), note="Completed inherited checkpoint",
                           pr={**pub["pr"], "is_draft": False})
                pub.pop("reason", None)
                pl._save_publications(lane, items)
                events.append({"packet_id": pid, "state": "AWAITING_CI", "pr": pub["pr"]})
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.TimeoutExpired) as exc:
            pub["reason"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            pl._save_publications(lane, items)
            events.append({"packet_id": pid, "state": "CHECKPOINT_DEFERRED", "reason": pub["reason"]})
    return events
