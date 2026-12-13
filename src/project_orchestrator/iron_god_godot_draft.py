"""Replay-safe remote draft transport for Godot's existing durable job claim.

The resident supplies current graph admission, foreign path reservations and
target CI/promotion protection. Only independently completed drafts can be
marked ready, then the common publication gate handles review and merge.
"""
from __future__ import annotations

import json
import time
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
    def normal(p: str) -> str:
        return p.replace(chr(92), "/").casefold()
    return any(a == b or a.startswith(b + "/") or b.startswith(a + "/")
               for a in map(normal, paths) for b in map(normal, reserved))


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


def adoption(root: Path, current: dict, clone: Path, *, authorized: Callable[[], bool],
             protection_ready: Callable[[str], bool], foreign_paths: Callable[[dict], list[str]]) -> dict | None:
    """Recover the original admitted request, exempting only its exact draft.

    Read-only: a scheduler must re-run this proof just before dispatch and
    still acquire the existing runtime lease. Never clear a foreign reservation.
    """
    if not isinstance(current, dict) or not isinstance(current.get("gdscript"), dict):
        return None
    job = gd.read_job(root, current)
    original = job.get("request")
    journal = job.get("draft_checkpoint") or {}
    saved = job.get("preserved_checkpoint") or {}
    candidate = saved.get("checkpoint") or job.get("resume_checkpoint")
    pr = journal.get("pr")
    if (job.get("state") not in {"FAILED", "WAITING"} or not isinstance(original, dict)
            or not _same_request(original, current) or job.get("base") != original.get("exact_head")
            or not gd.eligible(original, repository=current["repository"], base=current["exact_head"])
            or type(job.get("attempts")) is not int or not 0 <= job["attempts"] < gd.MAX_ATTEMPTS
            or not isinstance(candidate, dict) or not isinstance(pr, dict)
            or journal.get("state") != "DRAFT" or journal.get("target_head") != pr.get("head_sha")
            or candidate.get("head_sha") != pr.get("head_sha")
            or (saved and saved.get("attempt_token") != job.get("attempt_token"))):
        return None
    pid = "godot-" + gd.job_path(root, original).stem
    repo = original["repository"]
    if (journal.get("packet_id") != pid or journal.get("base_sha") != original["exact_head"]
            or journal.get("branch") != transport.branch_name(pid)):
        return None
    module = original["gdscript"]["module"]
    conflicts = current.get("reserved_conflicts")
    if not isinstance(conflicts, list) or any(not isinstance(p, str) or p != module for p in conflicts):
        return None
    scope = {module, original["gdscript"]["test_script"]}
    if original.get("graph_path"):
        scope.add(original["graph_path"])
    def fence() -> bool:
        return (authorized() is True and protection_ready(repo) is True
                and gd.read_job(root, original) == job and gd.verify_resume(original, clone, candidate))
    if not fence():
        return None
    try:
        if transport.verify_draft(clone, repo, pid, pr) != pr:
            return None
        other = foreign_paths(pr)
        if (not isinstance(other, list) or any(not isinstance(p, str) or not p for p in other)
                or _overlap(other, scope)):
            return None
        if transport.verify_draft(clone, repo, pid, pr) != pr or not fence():
            return None
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        return None
    return original


def stage_completed(root: Path, request: dict, clone: Path, *, authorized: Callable[[], bool],
                    current_request: Callable[[], dict | None], protection_ready: Callable[[str], bool],
                    foreign_paths: Callable[[dict], list[str]], save_report: Callable[[str, dict], None],
                    run=gd.bounded.default_run) -> dict:
    """Independently verify and fast-forward the existing draft, without promoting it.

    A completed candidate must descend from the existing draft, retain the original
    oracle and remain clean at the exact verified head. The completion journal is
    written before the remote mutation, so a lost response cannot create a new PR.
    """
    repo, base = request["repository"], request["exact_head"]
    path = gd.job_path(root, request)
    pid = "godot-" + path.stem
    job = gd.read_job(root, request)
    journal = job.get("draft_checkpoint") or {}
    pr = journal.get("pr")
    result = job.get("result") or {}
    head = result.get("head")
    branch = transport.branch_name(pid)
    if (not gd.eligible(request, repository=repo, base=base) or job.get("state") != "BUILT"
            or job.get("request") != request or job.get("base") != base
            or journal.get("packet_id") != pid or journal.get("base_sha") != base or journal.get("branch") != branch
            or journal.get("state") not in {"DRAFT", "COMPLETE_PENDING", "COMPLETED_DRAFT"}
            or not isinstance(pr, dict) or not isinstance(head, str) or not gd.HEX.fullmatch(head)
            or result.get("status") != "BUILT_AND_VERIFIED" or result.get("request") != request["id"]
            or result.get("base") != base or not job.get("attempt_token")
            or result.get("branch") != gd.attempt_branch(request, job["attempt_token"])
            or not gd.checkpoint_scope(request, clone, base, head)
            or gd._git(clone, "merge-base", "--is-ancestor", pr["head_sha"], head).returncode):
        raise ValueError("GODOT_COMPLETION_IDENTITY_UNVERIFIED")
    if journal["state"] in {"COMPLETE_PENDING", "COMPLETED_DRAFT"} and journal.get("target_head") != head:
        raise ValueError("GODOT_COMPLETION_INTENT_CHANGED")
    workspace = clone.parent / "godot-lane" / result["branch"].replace("/", "-")
    if Path(result.get("workspace", "")).resolve() != workspace.resolve():
        raise ValueError("GODOT_COMPLETION_WORKTREE_CHANGED")
    module, oracle = (request["gdscript"][k] for k in ("module", "test_script"))
    scope = {module, oracle}
    if request.get("graph_path"):
        scope.add(request["graph_path"])

    def local_exact() -> bool:
        common = gd._git(workspace, "rev-parse", "--path-format=absolute", "--git-common-dir")
        expected = gd._git(clone, "rev-parse", "--path-format=absolute", "--git-common-dir")
        current = gd._git(workspace, "rev-parse", "HEAD")
        symbolic = gd._git(workspace, "symbolic-ref", "HEAD")
        dirty = gd._git(workspace, "status", "--porcelain", "--untracked-files=all")
        return (not any(x.returncode for x in (common, expected, current, symbolic, dirty))
                and Path(common.stdout.strip()).resolve() == Path(expected.stdout.strip()).resolve()
                and current.stdout.strip() == head and symbolic.stdout.strip() == "refs/heads/" + result["branch"]
                and not dirty.stdout.strip() and gd.checkpoint_scope(request, clone, base, head))

    def fence() -> bool:
        admitted = current_request()
        if (authorized() is not True or protection_ready(repo) is not True or gd.read_job(root, request) != job
                or not _same_request(request, admitted) or not local_exact()):
            return False
        conflicts = admitted.get("reserved_conflicts")
        if not isinstance(conflicts, list) or any(p != module for p in conflicts):
            return False
        remote = transport.remote_head(clone, branch)
        if remote not in {pr["head_sha"], head}:
            return False
        observed = transport.exact_draft(transport.list_prs(repo, branch), repo, branch, remote)
        if observed != {**pr, "head_sha": remote}:
            return False
        other = foreign_paths(observed)
        return isinstance(other, list) and all(isinstance(p, str) and p for p in other) and not _overlap(other, scope)

    if not fence():
        raise ValueError("GODOT_COMPLETION_CLAIM_UNVERIFIED")
    report = gd.independent_verification(request, result, run=run)
    if (report.get("passed") is not True or report.get("head_sha") != head or report.get("base_sha") != base
            or {c.get("name") for c in report.get("checks", []) if c.get("ok") is True}
                != {"parse", "independent_test", "canonical_preflight"} or not fence()):
        raise ValueError("GODOT_COMPLETION_VERIFICATION_FAILED")
    save_report(pid, report)
    if not fence():
        raise ValueError("GODOT_COMPLETION_CLAIM_UNVERIFIED")
    ref = gd.checkpoint_ref(request, head)
    pinned = gd._git(clone, "update-ref", ref, head, "0" * 40)
    if pinned.returncode:
        prior = gd._git(clone, "rev-parse", "--verify", ref)
        if prior.returncode or prior.stdout.strip() != head:
            raise ValueError("GODOT_COMPLETION_PIN_CONFLICT")
    journal = {**journal, "state": "COMPLETE_PENDING", "target_head": head, "verified_by": pid,
               "completion_ref": ref}
    job["draft_checkpoint"] = journal
    atomic_json(path, job)
    if head == pr["head_sha"]:
        updated = transport.verify_draft(clone, repo, pid, pr)
    else:
        updated = transport.update_draft(clone, repo, pid, pr, head, candidate_ref=ref,
                                         authorized=authorized, current_claim=fence, protection_ready=protection_ready)
    if updated != {**pr, "head_sha": head} or not fence():
        raise ValueError("GODOT_COMPLETION_TRANSPORT_UNCONFIRMED")
    job["draft_checkpoint"] = {**journal, "state": "COMPLETED_DRAFT", "pr": updated}
    atomic_json(path, job)
    return updated


def handoff_completed(root: Path, request: dict, clone: Path, *, authorized: Callable[[], bool],
                      current_request: Callable[[], dict | None], protection_ready: Callable[[str], bool],
                      foreign_paths: Callable[[dict], list[str]], read_report: Callable[[str], dict],
                      register: Callable[[str, dict], None]) -> dict:
    """Promote the exact independently completed draft after canonical CI, then
    register it with the common delivery lane. No direct merge or extra PR.
    A durable ready intent is recorded only after observing green native CI.
    """
    repo, base = request["repository"], request["exact_head"]
    path = gd.job_path(root, request)
    pid = "godot-" + path.stem
    branch = transport.branch_name(pid)
    job = gd.read_job(root, request)
    journal = job.get("draft_checkpoint") or {}
    pr = journal.get("pr")
    result = job.get("result") or {}
    head = result.get("head")
    if (not gd.eligible(request, repository=repo, base=base) or job.get("state") != "BUILT"
            or job.get("request") != request or job.get("base") != base
            or journal.get("state") not in {"COMPLETED_DRAFT", "READY_INTENT"}
            or journal.get("packet_id") != pid or journal.get("base_sha") != base or journal.get("branch") != branch
            or journal.get("verified_by") != pid or journal.get("target_head") != head
            or not isinstance(pr, dict) or pr.get("head_sha") != head or pr.get("branch") != branch
            or pr.get("is_draft") is not True or not isinstance(head, str) or not gd.HEX.fullmatch(head)
            or result.get("request") != request["id"] or result.get("base") != base
            or result.get("status") != "BUILT_AND_VERIFIED" or journal.get("completion_ref") != gd.checkpoint_ref(request, head)):
        raise ValueError("GODOT_READY_IDENTITY_UNVERIFIED")
    module, oracle = (request["gdscript"][k] for k in ("module", "test_script"))
    scope = {module, oracle, *([request["graph_path"]] if request.get("graph_path") else [])}
    def local_proof() -> bool:
        report = read_report(pid)
        pin = gd._git(clone, "rev-parse", "--verify", journal["completion_ref"])
        return (isinstance(report, dict) and report.get("passed") is True and report.get("head_sha") == head
                and report.get("base_sha") == base and {c.get("name") for c in report.get("checks", []) if c.get("ok") is True}
                == {"parse", "independent_test", "canonical_preflight"}
                and pin.returncode == 0 and pin.stdout.strip() == head and gd.checkpoint_scope(request, clone, base, head))
    def observe() -> tuple[dict, dict]:
        row = json.loads(transport._run("gh", "pr", "view", str(pr["number"]), "--repo", repo, "--json",
                                        transport.PR_FIELDS + ",statusCheckRollup"))
        if (not isinstance(row, dict) or type(row.get("isDraft")) is not bool
                or transport.exact_draft([{**row, "isDraft": True}], repo, branch, head) != pr
                or transport.remote_head(clone, branch) != head):
            raise ValueError("GODOT_READY_REMOTE_IDENTITY_CHANGED")
        return row, {**pr, "is_draft": row["isDraft"]}
    def green(row: dict) -> bool:
        checks = row.get("statusCheckRollup")
        return (isinstance(checks, list) and bool(checks)
                and all(isinstance(c, dict) and c.get("status") == "COMPLETED"
                        and c.get("conclusion") in {"SUCCESS", "NEUTRAL", "SKIPPED"} for c in checks)
                and any(c.get("name") == "Canonical preflight" and c.get("conclusion") == "SUCCESS" for c in checks))
    def fence() -> bool:
        admitted = current_request()
        if (authorized() is not True or protection_ready(repo) is not True or gd.read_job(root, request) != job
                or not _same_request(request, admitted) or not local_proof()):
            return False
        conflicts = admitted.get("reserved_conflicts")
        if not isinstance(conflicts, list) or any(p != module for p in conflicts):
            return False
        row, observed = observe()
        if not row["isDraft"] and journal["state"] != "READY_INTENT":
            return False
        if journal["state"] == "READY_INTENT" and not green(row):
            return False
        other = foreign_paths(observed)
        return isinstance(other, list) and all(isinstance(p, str) and p for p in other) and not _overlap(other, scope)
    if not fence():
        raise ValueError("GODOT_READY_CLAIM_UNVERIFIED")
    row, observed = observe()
    if not green(row):
        return {"status": "WAITING_FOR_CHECKPOINT_CI", "id": request["id"]}
    if journal["state"] != "READY_INTENT":
        if not row["isDraft"]:
            raise ValueError("GODOT_UNEXPECTED_READY")
        journal = {**journal, "state": "READY_INTENT", "published_at": time.time()}
        job["draft_checkpoint"] = journal
        atomic_json(path, job)
    if not fence():
        raise ValueError("GODOT_READY_CLAIM_UNVERIFIED")
    if observed["is_draft"]:
        if not transport.ready_checkpoint(repo, pid, pr, authorized=authorized, current_claim=fence, ready_intent=True):
            return {"status": "WAITING_FOR_CHECKPOINT_CI", "id": request["id"]}
    row, observed = observe()
    if observed["is_draft"] or not green(row) or not fence():
        raise ValueError("GODOT_READY_TRANSPORT_UNCONFIRMED")
    item = gd.publication_item(request, {**result, "branch": branch}, pid)
    item.update(state="AWAITING_CI", pr=observed, published_at=journal["published_at"],
                checkpoint_completion_verified=True)
    register(pid, item)
    job["draft_checkpoint"] = {**journal, "state": "HANDED_OFF", "pr": observed}
    job["state"] = "PUBLISHED"
    atomic_json(path, job)
    return {"status": "PUBLICATION_REGISTERED", "id": request["id"], "verifier": pid}
