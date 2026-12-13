"""Durable Godot scheduling: one authorized local worker, no concurrent model.

This lane only dispatches graph-declared, owner-authorized GDScript work. It
doesn't grant work authority, replace the source graph, or waive CI. An
unreconciled worker is a blocker, never permission to launch a duplicate.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

from . import iron_god_gdscript_builder as builder
from . import iron_god_cpp_builder as bounded
from .state_io import atomic_json

MAX_ATTEMPTS = 2
JOB_DIR = "godot-jobs"
HEX = re.compile(r"^[0-9a-f]{40}$")


def eligible(request: dict[str, Any], *, repository: str, base: str) -> bool:
    """A compiled request is necessary; mere keywords never authorize execution."""
    return (isinstance(request, dict)
            and request.get("repository") == repository
            and request.get("exact_head") == base
            and bool(HEX.fullmatch(base))
            and request.get("owner_approved") is True
            and isinstance(request.get("gdscript"), dict)
            and type(request.get("capability_level")) is int and request["capability_level"] == 1
            and isinstance(request.get("route"), dict)
            and request["route"].get("builder") == "LOCAL"
            and not request.get("reserved_conflicts")
            and isinstance(request.get("id"), str) and bool(request["id"]))


def job_path(root: Path, request: dict[str, Any]) -> Path:
    ident = hashlib.sha256(json.dumps([request["repository"], request["id"]], separators=(",", ":")).encode()).hexdigest()[:24]
    return Path(root) / JOB_DIR / (ident + ".json")


def read_job(root: Path, request: dict[str, Any]) -> dict[str, Any]:
    try:
        item = json.loads(job_path(root, request).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"id": request["id"], "repository": request["repository"], "state": "NEW", "attempts": 0}
    except (OSError, ValueError):
        return {"id": request["id"], "repository": request["repository"], "state": "NEEDS_RECONCILIATION"}
    return item if isinstance(item, dict) else {"state": "NEEDS_RECONCILIATION"}


def merged_request_ids(root: Path) -> frozenset[str]:
    """Only the common publisher's verified MERGED receipt completes a graph slice."""
    try:
        publications = json.loads((Path(root) / "publications.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    items = publications.get("items") if isinstance(publications, dict) else None
    if not isinstance(items, dict):
        return frozenset()
    return frozenset(
        item["source_request_id"] for item in items.values()
        if isinstance(item, dict) and item.get("lane") == "godot"
        and item.get("state") == "MERGED"
        and isinstance(item.get("source_request_id"), str)
        and item.get("merged_sha")
    )


def pending_jobs(root: Path) -> list[dict[str, Any]]:
    """Previously accepted jobs are always harvested, even between 10-min refills."""
    folder = Path(root) / JOB_DIR
    jobs: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        if path.name.endswith(".request.json") or path.name.endswith(".result.json"):
            continue
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue  # in_progress() separately refuses ambiguous state
        if isinstance(row, dict) and row.get("state") in {"RUNNING", "BUILT", "RELEASE_PENDING"}:
            jobs.append(row)
    return jobs


def in_progress(root: Path) -> bool:
    folder = Path(root) / JOB_DIR
    for path in folder.glob("*.json") if folder.is_dir() else []:
        if path.name.endswith((".request.json", ".result.json")):
            continue
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True
        if not isinstance(job, dict) or job.get("state") in {"STARTING", "RUNNING", "RELEASE_PENDING", "NEEDS_RECONCILIATION"}:
            return True
    return False


def _git(clone: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(clone), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=60, check=False)


def checkpoint_scope(request: dict, clone: Path, base: str, head: str) -> bool:
    """Prove a committed candidate changes only the admitted regular module."""
    if not eligible(request, repository=request.get("repository", ""), base=base) or not HEX.fullmatch(head) or head == base:
        return False
    spec = request["gdscript"]
    module, oracle = spec.get("module"), spec.get("test_script")
    if not all(builder._canonical(x, suffix=".gd") for x in (module, oracle)) or module == oracle or request.get("allowed_paths") != [module]:
        return False
    ancestry = _git(clone, "merge-base", "--is-ancestor", base, head)
    diff = _git(clone, "diff", "--no-renames", "--name-only", "-z", base, head)
    if ancestry.returncode or diff.returncode or diff.stdout.split("\0") != [module, ""]:
        return False
    for sha, path in ((head, module), (base, oracle), (head, oracle)):
        entry = _git(clone, "ls-tree", sha, "--", path)
        if entry.returncode or not re.fullmatch(r"100644 blob [0-9a-f]{40}\t" + re.escape(path), entry.stdout.rstrip("\r\n")):
            return False
    return True


def checkpoint_ref(request: dict, head: str) -> str:
    return "refs/iron-god/checkpoints/godot-" + hashlib.sha256(
        json.dumps([request["repository"], request["id"], request["exact_head"], head], separators=(",", ":")).encode()).hexdigest()


def preflight_checkpoint(request: dict, clone: Path, job: dict) -> dict | None:
    """Pin only the previous author's exact scoped full-preflight failure.

    This is local incomplete evidence, never a successful publication. Missing
    native evidence or an interrupted/infrastructure check is not eligible.
    """
    result = job.get("result") or {}
    if job.get("state") != "FAILED" or result.get("status") != "FAILED" or result.get("reason") != "CANONICAL_FULL_PREFLIGHT_NOT_GREEN":
        return None
    base, head = request["exact_head"], result.get("head")
    preflight = result.get("preflight") or {}
    branch = result.get("branch")
    key = hashlib.sha256(str(request["id"]).encode()).hexdigest()[:12]
    if (not isinstance(head, str) or not HEX.fullmatch(head) or not isinstance(branch, str)
            or not re.fullmatch(rf"ig/godot-{key}-[a-f0-9]{{12}}", branch)
            or result.get("request") != request["id"] or result.get("base") != base
            or preflight.get("ok") is not False or preflight.get("head_sha") != head
            or not str(preflight.get("detail", "")).startswith(f"exit 1, status FAILED, mode FULL, head {head[:12]}:")
            or not checkpoint_scope(request, clone, base, head)):
        return None
    branch_head = _git(clone, "rev-parse", "--verify", "refs/heads/" + branch)
    if branch_head.returncode or branch_head.stdout.strip() != head:
        return None
    ref = checkpoint_ref(request, head)
    pinned = _git(clone, "update-ref", ref, head, "0" * 40)
    if pinned.returncode:
        found = _git(clone, "rev-parse", "--verify", ref)
        if found.returncode or found.stdout.strip() != head:
            raise ValueError("GODOT_CHECKPOINT_PIN_CONFLICT")
    return {"head_sha": head, "base_sha": base, "ref": ref, "failure": str(preflight["detail"])[:500]}


def verify_resume(request: dict, clone: Path, resume: dict) -> bool:
    head = resume.get("head_sha")
    if (not isinstance(head, str) or not HEX.fullmatch(head) or resume.get("base_sha") != request["exact_head"]
            or resume.get("ref") != checkpoint_ref(request, head)
            or not isinstance(resume.get("failure"), str)
            or not resume["failure"].startswith(f"exit 1, status FAILED, mode FULL, head {head[:12]}:")
            or not checkpoint_scope(request, clone, request["exact_head"], head)):
        return False
    pinned = _git(clone, "rev-parse", "--verify", resume["ref"])
    return pinned.returncode == 0 and pinned.stdout.strip() == head


def advance(
    root: Path, request: dict[str, Any], *, base: str, clone: Path,
    may_start: bool, reserve: Callable[[], str | None],
    release: Callable[[str], None],
    spawn: Callable[[Path, Path, Path, str], dict[str, Any] | None],
    liveness: Callable[[dict[str, Any]], str],
) -> dict[str, Any]:
    """Start one release-bound author or harvest its result, never replay blindly."""
    if not eligible(request, repository=request.get("repository", ""), base=base):
        return {"status": "NOT_AUTHORIZED"}
    path = job_path(root, request)
    job = read_job(root, request)
    if job.get("id") != request["id"] or job.get("repository") != request["repository"]:
        return {"status": "NEEDS_RECONCILIATION", "reason": "JOB_IDENTITY_CHANGED"}
    if job.get("request") is not None and job["request"] != request:
        return {"status": "NEEDS_RECONCILIATION", "reason": "AUTHORITY_SNAPSHOT_CHANGED"}
    if job.get("base") and job["base"] != base:
        return {"status": "NEEDS_RECONCILIATION", "reason": "BASE_HEAD_CHANGED"}
    if job.get("state") in {"STARTING", "NEEDS_RECONCILIATION"}:
        return {"status": "NEEDS_RECONCILIATION", "reason": "UNCERTAIN_WORKER_IDENTITY"}
    def confirmed_dead() -> bool:
        worker = job.get("worker")
        return (isinstance(worker, dict) and type(worker.get("pid")) is int and worker["pid"] > 0
                and all(isinstance(worker.get(k), str) and worker[k] for k in ("host", "process_start_fingerprint"))
                and liveness(worker) == "DEAD")

    def finish_release() -> dict[str, Any]:
        # Persist the disposition before touching the generation-fenced lease.
        # Replay after a crash is safe: release() cannot remove a replacement lease.
        target = job.get("release_target")
        lease = job.get("lease_id")
        if (target not in {"BUILT", "FAILED", "WAITING"} or not isinstance(lease, str) or not lease
                or not confirmed_dead()):
            return {"status": "NEEDS_RECONCILIATION", "reason": "RELEASE_EVIDENCE_UNVERIFIED"}
        release(lease)
        job.update(state=target, released_lease_id=lease)
        job.pop("release_target", None)
        job.pop("lease_id", None)
        atomic_json(path, job)
        return {"status": target, "id": request["id"], "reason": job.get("reason", "")}

    if job.get("state") == "RELEASE_PENDING":
        return finish_release()
    if job.get("state") == "RUNNING":
        if not confirmed_dead():
            return {"status": "RUNNING", "id": request["id"], "reason": "WORKER_ALIVE_OR_UNCERTAIN"}
        result_file = Path(job["result_path"])
        try:
            result = json.loads(result_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            # Confirmed death is environmental evidence, not an authored handback.
            # Leave any old worktree untouched, charge the already spent attempt,
            # and permit another bounded attempt only after releasing this lease.
            job.pop("result", None)
            job.update(reason="WORKER_EXITED_WITHOUT_RESULT", interruption={
                "worker": job["worker"], "base": base, "liveness": "DEAD", "result_missing": True},
                state="RELEASE_PENDING", release_target="FAILED")
            atomic_json(path, job)
            return finish_release()
        except (OSError, ValueError):
            return {"status": "NEEDS_RECONCILIATION", "reason": "UNREADABLE_WORKER_RESULT"}
        if (not isinstance(result, dict) or result.get("request") != request["id"]
                or result.get("base") != base):
            return {"status": "NEEDS_RECONCILIATION", "reason": "RESULT_IDENTITY_MISMATCH"}
        job["result"] = result
        target = "BUILT" if result.get("status") == "BUILT_AND_VERIFIED" else "FAILED"
        job["reason"] = result.get("reason", "")
        if result.get("status") == "WAITING_FOR_MEMORY":
            target = "WAITING"
            job["attempts"] = max(0, int(job["attempts"]) - 1)
        job.update(state="RELEASE_PENDING", release_target=target)
        atomic_json(path, job)
        return finish_release()
    if job.get("state") in {"BUILT", "PUBLISHED"}:
        return {"status": job["state"], "id": request["id"]}
    if job.get("state") == "FAILED" and int(job.get("attempts", 0)) >= MAX_ATTEMPTS:
        return {"status": "ATTEMPTS_EXHAUSTED", "id": request["id"]}
    if not may_start or in_progress(root):
        return {"status": "WAITING_FOR_OTHER_LOCAL_WORK"}
    if int(job.get("attempts", 0)) >= MAX_ATTEMPTS:
        return {"status": "ATTEMPTS_EXHAUSTED"}
    if builder.validate(request, clone) or builder.toolchain_problems():
        return {"status": "NOT_READY", "reason": "GDSCRIPT_SCOPE_OR_TOOLCHAIN_UNVERIFIED"}
    resume = preflight_checkpoint(request, clone, job)
    if job.get("state") == "WAITING" and job.get("resume_checkpoint") is not None:
        resume = job["resume_checkpoint"]
        if not isinstance(resume, dict) or not verify_resume(request, clone, resume):
            return {"status": "NOT_READY", "reason": "GODOT_CHECKPOINT_IDENTITY_UNVERIFIED"}
    lease_id = reserve()
    if not lease_id:
        return {"status": "WAITING_FOR_RUNTIME_LEASE"}
    path.parent.mkdir(parents=True, exist_ok=True)
    request_file = path.with_suffix(".request.json")
    result_file = path.with_suffix(".result.json")
    # Preserve prior failed attempt evidence; a retry never erases the
    # initial worker handback, independent verifier reason or capped counter.
    if job.get("state") == "FAILED":
        prior = list(job.get("prior_results") or [])
        prior.append({
            "attempt": int(job.get("attempts", 0)),
            "worker_result": job.get("result"),
            "independent_failure": job.get("reason"),
            "interruption": job.get("interruption"),
        })
        job["prior_results"] = prior[:MAX_ATTEMPTS]
    # State is durable *before* Popen. A crash here requires owner-safe
    # reconciliation instead of creating a second potentially live worker.
    for stale in ("result", "reason", "interruption", "released_lease_id"):
        job.pop(stale, None)
    job.update(state="STARTING", base=base, lease_id=lease_id,
               request=request, result_path=str(result_file))
    atomic_json(path, job)
    if resume is not None:
        job["resume_checkpoint"] = resume
        atomic_json(path, job)
    else:
        job.pop("resume_checkpoint", None)
        atomic_json(path, job)
    atomic_json(request_file, {**request, "_resume_checkpoint": resume} if resume else request)
    result_file.unlink(missing_ok=True)
    try:
        worker = spawn(request_file, result_file, clone, base)
    except Exception:
        worker = None
    if not isinstance(worker, dict) or not all(worker.get(k) for k in ("pid", "host", "process_start_fingerprint")):
        job["state"] = "NEEDS_RECONCILIATION"
        atomic_json(path, job)
        # Do not release: the subprocess may have launched without a usable
        # identity, and shared model ownership must not be silently revoked.
        return {"status": "NEEDS_RECONCILIATION", "reason": "UNCONFIRMED_WORKER_LAUNCH"}
    job.update(state="RUNNING", worker=worker, attempts=int(job.get("attempts", 0)) + 1)
    atomic_json(path, job)
    return {"status": "STARTED", "id": request["id"], "pid": worker["pid"]}


def independent_verification(request: dict[str, Any], result: dict[str, Any], *,
                             run: bounded.Run = bounded.default_run) -> dict[str, Any]:
    """Supervisor re-runs the immutable Godot test on the exact authored head."""
    base, head = str(result.get("base") or ""), str(result.get("head") or "")
    workspace = Path(str(result.get("workspace") or ""))
    report: dict[str, Any] = {"passed": False, "base_sha": base, "head_sha": head, "checks": []}
    if not HEX.fullmatch(base) or not HEX.fullmatch(head) or head == base or not workspace.is_dir():
        report["reason"] = "INVALID_RESULT_IDENTITY"
        return report
    code, current = run(["git", "rev-parse", "HEAD"], workspace, 60)
    code2, diff = run(["git", "diff", "--name-only", base, head], workspace, 60)
    clean_code, dirty = run(["git", "status", "--porcelain"], workspace, 60)
    wanted = request["gdscript"]["module"]
    if (code != 0 or code2 != 0 or clean_code != 0 or dirty.strip()
            or current.strip() != head or diff.splitlines() != [wanted]):
        report["reason"] = "EXACT_HEAD_OR_SCOPE_MISMATCH"
        return report
    # Never trust the author's status alone: unchanged acceptance source is
    # proven by the exact-base diff, with the test outside mutable scope.
    if builder.validate(request, workspace):
        report["reason"] = "GDSCRIPT_AUTHORITY_OR_TEST_CHANGED"
        return report
    try:
        task = builder.make_task(request, workspace)
    except ValueError as exc:
        report["reason"] = str(exc)[:180]
        return report
    for stage, command in (("parse", task.build), ("independent_test", task.test)):
        rc, output = run(command, workspace, 900)
        report["checks"].append({"name": stage, "ok": rc == 0, "tail": output[-500:]})
        if rc != 0:
            report["reason"] = stage.upper() + "_FAILED"
            return report
    recorded = result.get("preflight") or {}
    if not (isinstance(recorded, dict) and recorded.get("ok") is True and recorded.get("head_sha") == head):
        report["reason"] = "CANONICAL_PREFLIGHT_UNVERIFIED"
        return report
    report["checks"].append({"name": "canonical_preflight", "ok": True})
    report["passed"] = True
    return report


def publication_item(request: dict[str, Any], result: dict[str, Any], verifier: str) -> dict[str, Any]:
    """Use existing publication/CI/merge gate; never merge from this module."""
    return {
        "repository": request["repository"], "branch": result["branch"], "head_sha": result["head"],
        "state": "PUBLISH_PENDING", "verified_by": verifier, "note": "local Godot/GDScript lane",
        "lane": "godot", "source_request_id": request["id"], "base_sha": result["base"],
        "title": (f"Iron God [{request['id']}]: " + request["objective"])[:120],
        "body": (f"Local Godot GDScript slice: {request['id']}\\n\\n"
                 f"{request['objective']}\\n\\n"
                 f"Base: {result['base']}\\nHead: {result['head']}\\n\\n"
                 "Godot headless parse and fixed independent behavioral test were "
                 "re-checked by the supervisor. The canonical preflight, exact-head "
                 "GitHub CI, review and existing merge gates are mandatory."),
    }


def finalize(root: Path, request: dict[str, Any], *,
             save_report: Callable[[str, dict[str, Any]], None],
             add_publication: Callable[[str, dict[str, Any]], None],
             run: bounded.Run = bounded.default_run) -> dict[str, Any]:
    job = read_job(root, request)
    if job.get("state") != "BUILT":
        return {"status": job.get("state", "NEW")}
    result = job["result"]
    verifier = "godot-" + job_path(root, request).stem
    report = independent_verification(request, result, run=run)
    save_report(verifier, report)
    if not report["passed"]:
        job["state"] = "FAILED"
        job["reason"] = report.get("reason")
        atomic_json(job_path(root, request), job)
        return {"status": "VERIFICATION_FAILED", "reason": job["reason"]}
    add_publication(verifier, publication_item(request, result, verifier))
    job["state"] = "PUBLISHED"
    atomic_json(job_path(root, request), job)
    return {"status": "PUBLICATION_REGISTERED", "id": request["id"], "verifier": verifier}
