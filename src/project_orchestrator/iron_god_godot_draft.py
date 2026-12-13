"""Replay-safe remote draft transport for Godot's existing durable job claim.

This adapter is not yet called by the live scheduler. The caller must supply
current graph admission, foreign path reservations, and target CI/promotion
protection. It never promotes or merges a draft and never starts a model.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from . import iron_god_checkpoint_publication as transport
from . import iron_god_gdscript_lane as gd
from .state_io import atomic_json


def _same_request(original: dict, current: dict) -> bool:
    if not isinstance(original, dict) or not isinstance(current, dict):
        return False
    # Only the observed reservation list may change because of our own draft.
    return ({k: v for k, v in original.items() if k != "reserved_conflicts"}
            == {k: v for k, v in current.items() if k != "reserved_conflicts"})


def _overlap(paths: list[str], reserved: set[str]) -> bool:
    return any(a == b or a.startswith(b + "/") or b.startswith(a + "/")
               for a in paths for b in reserved)


def advance(root: Path, request: dict, clone: Path, *, authorized: Callable[[], bool],
            current_request: Callable[[], dict | None], protection_ready: Callable[[str], bool],
            foreign_paths: Callable[[dict | None], list[str]]) -> dict:
    """Publish or advance a failed Godot attempt on exactly one protected draft.

    `foreign_paths` must exclude only the exact owned draft (if passed), not
    all PRs editing the module. A durable intent precedes every remote mutation;
    recovery repeats the same transport action, never creates a second PR.
    """
    repo, base = request["repository"], request["exact_head"]
    if not gd.eligible(request, repository=repo, base=base):
        raise ValueError("GODOT_DRAFT_REQUEST_NOT_ADMITTED")
    path = gd.job_path(root, request)
    job = gd.read_job(root, request)
    saved = job.get("preserved_checkpoint") or {}
    candidate = saved.get("checkpoint")
    if (job.get("state") != "FAILED" or job.get("request") != request or job.get("base") != base
            or saved.get("attempt_token") != job.get("attempt_token")
            or not isinstance(candidate, dict) or not gd.verify_resume(request, clone, candidate)):
        raise ValueError("GODOT_DRAFT_CHECKPOINT_UNVERIFIED")
    pid = "godot-" + path.stem
    branch = transport.branch_name(pid)
    head = candidate["head_sha"]
    scope = {request["gdscript"]["module"], request["gdscript"]["test_script"]}
    if request.get("graph_path"):
        scope.add(request["graph_path"])
    journal = job.get("draft_checkpoint")
    if journal is not None and (not isinstance(journal, dict) or journal.get("packet_id") != pid
            or journal.get("base_sha") != base or journal.get("branch") != branch
            or journal.get("state") not in {"CREATE_PENDING", "UPDATE_PENDING", "DRAFT"}):
        raise ValueError("GODOT_DRAFT_JOURNAL_INVALID")
    existing = (journal or {}).get("pr")
    if journal and journal["state"] in {"CREATE_PENDING", "UPDATE_PENDING"} and journal.get("target_head") != head:
        raise ValueError("GODOT_DRAFT_UNSETTLED_INTENT")

    def observed_draft() -> dict | None:
        # Recover a lost create/update response using the exact remote identity.
        # An unrelated draft at this deterministic branch is never adopted.
        observed = transport.remote_head(clone, branch)
        allowed_heads = ({head} if existing is None else {existing["head_sha"], head})
        if observed is not None and observed not in allowed_heads:
            raise ValueError("GODOT_DRAFT_REMOTE_HEAD_CHANGED")
        rows = transport.list_prs(repo, branch)
        if journal is None and (observed is not None or rows):
            raise ValueError("GODOT_DRAFT_REMOTE_WITHOUT_INTENT")
        if not rows:
            if existing is not None:
                raise ValueError("GODOT_DRAFT_REMOTE_PR_MISSING")
            return None
        if observed is None:
            raise ValueError("GODOT_DRAFT_REMOTE_REF_MISSING")
        pr = transport.exact_draft(rows, repo, branch, observed)
        if existing is not None and pr != {**existing, "head_sha": observed}:
            raise ValueError("GODOT_DRAFT_REMOTE_PR_CHANGED")
        return pr

    def fence() -> bool:
        fresh = gd.read_job(root, request)
        admitted = current_request()
        if (authorized() is not True or protection_ready(repo) is not True or fresh != job
                or not _same_request(request, admitted) or not gd.verify_resume(request, clone, candidate)):
            return False
        conflicts = admitted.get("reserved_conflicts")
        if not isinstance(conflicts, list) or any(not isinstance(p, str) for p in conflicts):
            return False
        observed = observed_draft()
        if observed is None and conflicts:
            return False
        if observed is not None and not set(conflicts) <= {request["gdscript"]["module"]}:
            return False
        other = foreign_paths(observed)
        return isinstance(other, list) and all(isinstance(p, str) and p for p in other) and not _overlap(other, scope)

    if not fence():
        raise ValueError("GODOT_DRAFT_CLAIM_UNVERIFIED")
    if existing is None:
        # The common initial publisher uses a stable packet pin; preserve the
        # candidate's per-head pin separately for subsequent fast-forwards.
        ref = f"refs/iron-god/checkpoints/{pid}"
        pinned = gd._git(clone, "update-ref", ref, head, "0" * 40)
        if pinned.returncode:
            prior = gd._git(clone, "rev-parse", "--verify", ref)
            if prior.returncode or prior.stdout.strip() != head:
                raise ValueError("GODOT_DRAFT_INITIAL_PIN_CONFLICT")
        journal = {"packet_id": pid, "base_sha": base, "branch": branch, "state": "CREATE_PENDING", "target_head": head}
        job["draft_checkpoint"] = journal
        atomic_json(path, job)
        row = {"packet_id": pid, "repository": repo, "base_sha": base, "head_sha": head, "ref": ref,
               "kind": "INCOMPLETE_IMPLEMENTATION", "completion_verified": False, "preflight_passed": False,
               "published": False, "failure_stage": candidate.get("failure_stage"),
               "remaining_criteria": request["slice_acceptance"]}
        pr = transport.publish_checkpoint(clone, row, authorized=authorized, current_claim=fence,
                                          protection_ready=protection_ready)
    elif existing.get("head_sha") == head:
        pr = transport.verify_draft(clone, repo, pid, existing)
    else:
        journal = {**journal, "state": "UPDATE_PENDING", "target_head": head}
        job["draft_checkpoint"] = journal
        atomic_json(path, job)
        pr = transport.update_draft(clone, repo, pid, existing, head, candidate_ref=candidate["ref"],
                                    authorized=authorized, current_claim=fence, protection_ready=protection_ready)
    # The operation might have succeeded just as authority changed. Persist no
    # unconfirmed completion; the intent remains replayable on the next pass.
    if not fence():
        raise ValueError("GODOT_DRAFT_CLAIM_CHANGED_AFTER_TRANSPORT")
    if (pr.get("branch") != branch or pr.get("head_sha") != head or pr.get("is_draft") is not True
            or type(pr.get("number")) is not int or pr["number"] <= 0
            or pr.get("url") != f"https://github.com/{repo}/pull/{pr['number']}"
            or (existing is not None and pr["number"] != existing["number"])):
        raise ValueError("GODOT_DRAFT_TRANSPORT_IDENTITY_CHANGED")
    job["draft_checkpoint"] = {**journal, "state": "DRAFT", "target_head": head, "pr": pr}
    atomic_json(path, job)
    return pr
