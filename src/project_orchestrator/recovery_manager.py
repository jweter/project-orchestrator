from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable

from .grant_lifecycle import (
    acquire_lifecycle_lock,
    atomic_lifecycle_json,
    release_lifecycle_lock,
)

ISSUE_LEASE_SECONDS = 60
RECOVERY_GENERATION_LEASE_SECONDS = 60
CLAIM_LEASE_SECONDS = 1800
UNKNOWN_LIVENESS_MAX_CHECKS = 5

LivenessProbe = Callable[[dict | None], str]


def process_start_fingerprint(pid: int | None = None) -> str | None:
    """Return a lightweight OS-backed process creation identity."""
    pid = pid or os.getpid()
    if sys.platform.startswith("linux"):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            start_ticks = stat[stat.rfind(")") + 2:].split()[19]
            boot_id = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
            return f"linux:{boot_id}:{start_ticks}"
        except (OSError, IndexError, ValueError):
            return None
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return None
            creation = wintypes.FILETIME()
            exit_time = wintypes.FILETIME()
            kernel = wintypes.FILETIME()
            user = wintypes.FILETIME()
            try:
                if not kernel32.GetProcessTimes(
                    handle, ctypes.byref(creation), ctypes.byref(exit_time),
                    ctypes.byref(kernel), ctypes.byref(user),
                ):
                    return None
                ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
                return f"windows:{ticks}"
            finally:
                kernel32.CloseHandle(handle)
        except (AttributeError, OSError):
            return None
    return None


def _windows_pid_liveness(pid: int) -> str:
    """Check a Windows process without sending it a signal."""
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return "DEAD" if ctypes.get_last_error() in {87, 1168} else "UNKNOWN"
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return "UNKNOWN"
            return "ALIVE" if exit_code.value == 259 else "DEAD"
        finally:
            kernel32.CloseHandle(handle)
    except (AttributeError, OSError):
        return "UNKNOWN"


def worker_liveness(worker: dict | None) -> str:
    """Return ALIVE, DEAD, or UNKNOWN without guessing across hosts."""
    if not isinstance(worker, dict):
        return "UNKNOWN"
    if worker.get("host") != socket.gethostname():
        return "UNKNOWN"
    pid = worker.get("pid")
    # A coerced float/bool/string can identify a different process.
    if type(pid) is not int or not 0 < pid <= 0xFFFFFFFF:
        return "UNKNOWN"
    # On Windows, os.kill(pid, 0) is destructive; use a read-only handle.
    if sys.platform == "win32":
        existence = _windows_pid_liveness(pid)
        if existence != "ALIVE":
            return existence
    else:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return "DEAD"
        except PermissionError:
            pass
        except OSError:
            return "UNKNOWN"
    expected = worker.get("process_start_fingerprint")
    if expected:
        try:
            from scripts.autonomous_slice_builder import process_start_fingerprint as builder_process_start_fingerprint
            actual = builder_process_start_fingerprint(pid)
        except (ImportError, OSError):
            return "UNKNOWN"
        if actual is None:
            return "UNKNOWN"
        if actual != expected:
            return "DEAD"
    return "ALIVE"


def recover_stale_issued_grants(
    state_root: Path,
    now: datetime | None,
    liveness_probe: LivenessProbe,
) -> list[str]:
    path = state_root / "hands-off-grant-lifecycle.json"
    lock = acquire_lifecycle_lock(path)
    try:
        if not path.exists():
            return []
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            grants = payload.get("grants", {})
        except (OSError, json.JSONDecodeError, TypeError) as exc:
            raise RuntimeError("GRANT_LIFECYCLE_UNREADABLE") from exc
        current = now or datetime.now(UTC)
        recovered: list[str] = []
        changed = False
        for grant_id, record in grants.items():
            if not isinstance(record, dict) or record.get("state") != "ISSUED":
                continue
            try:
                issued = datetime.fromisoformat(record["issued_at"])
                if issued.tzinfo is None:
                    issued = issued.replace(tzinfo=UTC)
            except (KeyError, TypeError, ValueError):
                continue
            if (current - issued).total_seconds() <= ISSUE_LEASE_SECONDS:
                continue
            liveness = liveness_probe(record.get("issuer"))
            record["last_issue_liveness_check_at"] = current.isoformat()
            record["issuer_liveness"] = liveness
            changed = True
            if liveness == "DEAD":
                record["state"] = "ABANDONED"
                record["finished_at"] = current.isoformat()
                record["result_status"] = "ISSUE_LEASE_EXPIRED_ISSUER_DEAD"
                recovered.append(grant_id)
            elif liveness == "UNKNOWN":
                checks = int(record.get("issue_unknown_liveness_checks", 0)) + 1
                record["issue_unknown_liveness_checks"] = checks
                if checks >= UNKNOWN_LIVENESS_MAX_CHECKS:
                    record["state"] = "QUARANTINED"
                    record["finished_at"] = current.isoformat()
                    record["result_status"] = "ISSUE_LEASE_UNKNOWN_QUARANTINED"
            else:
                record["issue_unknown_liveness_checks"] = 0
                record["result_status"] = "ISSUE_LEASE_EXPIRED_ISSUER_ALIVE"
        if changed:
            atomic_lifecycle_json(path, payload)
        return recovered
    finally:
        release_lifecycle_lock(lock)


def recover_stale_recovery_generations(
    state_root: Path,
    now: datetime | None,
    liveness_probe: LivenessProbe,
) -> list[str]:
    """Release recovery generations only when their owner is proven dead."""
    path = state_root / "hands-off-grant-lifecycle.json"
    lock = acquire_lifecycle_lock(path)
    try:
        if not path.exists():
            return []
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            grants = payload.get("grants", {})
        except (OSError, json.JSONDecodeError, TypeError):
            return []
        current = now or datetime.now(UTC)
        released: list[str] = []
        changed = False
        for grant_id, record in grants.items():
            if not isinstance(record, dict) or not record.get("recovery_generation"):
                continue
            try:
                started = datetime.fromisoformat(record["recovery_generation_started_at"])
                if started.tzinfo is None:
                    started = started.replace(tzinfo=UTC)
            except (KeyError, TypeError, ValueError):
                record["recovery_generation_liveness"] = "UNKNOWN"
                record["recovery_generation_result"] = "RECOVERY_GENERATION_TIMESTAMP_INVALID"
                record["recovery_state"] = "QUARANTINED"
                record["recovery_quarantine_reason"] = "RECOVERY_GENERATION_TIMESTAMP_INVALID"
                changed = True
                continue
            if (current - started).total_seconds() <= RECOVERY_GENERATION_LEASE_SECONDS:
                continue
            liveness = liveness_probe(record.get("recovery_generation_worker"))
            record["recovery_generation_last_liveness_check_at"] = current.isoformat()
            record["recovery_generation_liveness"] = liveness
            changed = True
            if liveness == "DEAD":
                record.pop("recovery_generation", None)
                record.pop("recovery_generation_started_at", None)
                record.pop("recovery_generation_worker", None)
                record["recovery_generation_released_at"] = current.isoformat()
                record["recovery_generation_result"] = "RECOVERY_GENERATION_OWNER_DEAD"
                # This recovery generation is proven dead and no longer owns
                # the repository. Only an independently durable PENDING
                # transport obligation reserves ownership before generation
                # acquisition; a dead RECOVERING owner must release it.
                if record.get("recovery_state") == "RECOVERING":
                    # Release only the dead recovery generation. The verified
                    # promotion obligation still owns this repository until a
                    # fresh recovery generation acquires it or promotion ends.
                    record["recovery_state"] = "PENDING"
                released.append(grant_id)
            elif liveness == "ALIVE":
                record["recovery_generation_result"] = "RECOVERY_GENERATION_OWNER_ALIVE"
            else:
                checks = int(record.get("recovery_generation_unknown_checks", 0)) + 1
                record["recovery_generation_unknown_checks"] = checks
                record["recovery_generation_result"] = "RECOVERY_GENERATION_OWNER_UNKNOWN"
                if checks >= UNKNOWN_LIVENESS_MAX_CHECKS:
                    record["recovery_state"] = "QUARANTINED"
                    record["recovery_quarantine_reason"] = "RECOVERY_GENERATION_OWNER_UNKNOWN"
        if changed:
            atomic_lifecycle_json(path, payload)
        return released
    finally:
        release_lifecycle_lock(lock)


def recover_stale_grant_claims(
    state_root: Path,
    now: datetime | None,
    liveness_probe: LivenessProbe,
) -> list[str]:
    """Abandon an expired claim only when its owning worker is proven dead."""
    path = state_root / "hands-off-grant-lifecycle.json"
    lock = acquire_lifecycle_lock(path)
    try:
        if not path.exists():
            return []
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            grants = payload.get("grants", {})
        except (OSError, json.JSONDecodeError, TypeError):
            return []
        current = now or datetime.now(UTC)
        abandoned: list[str] = []
        changed = False
        for grant_id, record in grants.items():
            if not isinstance(record, dict) or record.get("state") != "CLAIMED":
                continue
            try:
                heartbeat = datetime.fromisoformat(record.get("last_heartbeat_at", record.get("claimed_at")))
                if heartbeat.tzinfo is None:
                    heartbeat = heartbeat.replace(tzinfo=UTC)
                claim_expired = (current - heartbeat).total_seconds() > CLAIM_LEASE_SECONDS
            except (KeyError, TypeError, ValueError):
                # Invalid age cannot prove expiry. Confirmed worker death
                # is independently sufficient to enter existing recovery.
                claim_expired = False
            # A positively identified dead local worker cannot still own useful
            # work. Probe before the lease-age gate so that its lane is released
            # immediately. ALIVE and UNKNOWN owners retain the existing lease
            # protections and fail-closed timeout behavior.
            liveness = liveness_probe(record.get("worker"))
            if liveness != "DEAD" and not claim_expired:
                continue
            record["last_liveness_check_at"] = current.isoformat()
            record["worker_liveness"] = liveness
            changed = True
            if liveness == "DEAD":
                record["state"] = "ABANDONED"
                record["finished_at"] = current.isoformat()
                record["result_status"] = (
                    "CLAIM_WORKER_DEAD_FAST_RECOVERY"
                    if not claim_expired else "CLAIM_LEASE_EXPIRED_WORKER_DEAD"
                )
                abandoned.append(grant_id)
            elif liveness == "UNKNOWN":
                checks = int(record.get("unknown_liveness_checks", 0)) + 1
                record["unknown_liveness_checks"] = checks
                record.setdefault("unknown_liveness_first_seen_at", current.isoformat())
                if checks >= UNKNOWN_LIVENESS_MAX_CHECKS:
                    record["state"] = "QUARANTINED"
                    record["finished_at"] = current.isoformat()
                    record["result_status"] = "CLAIM_LEASE_UNKNOWN_QUARANTINED"
                else:
                    record["result_status"] = "CLAIM_LEASE_EXPIRED_WORKER_UNKNOWN"
            else:
                record["unknown_liveness_checks"] = 0
                record.pop("unknown_liveness_first_seen_at", None)
                record["result_status"] = "CLAIM_LEASE_EXPIRED_WORKER_ALIVE"
        if changed:
            atomic_lifecycle_json(path, payload)
        return abandoned
    finally:
        release_lifecycle_lock(lock)


def recheck_quarantined_claims(
    state_root: Path,
    now: datetime | None,
    liveness_probe: LivenessProbe,
) -> dict[str, str]:
    """Re-evaluate ownership quarantine; only proof of death authorizes recovery."""
    path = state_root / "hands-off-grant-lifecycle.json"
    lock = acquire_lifecycle_lock(path)
    try:
        if not path.exists():
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            grants = payload.get("grants", {})
        except (OSError, json.JSONDecodeError, TypeError):
            return {}
        current = now or datetime.now(UTC)
        outcomes: dict[str, str] = {}
        changed = False
        for grant_id, record in grants.items():
            if not isinstance(record, dict) or record.get("state") != "QUARANTINED":
                continue
            result_status = record.get("result_status")
            if result_status not in {"CLAIM_LEASE_UNKNOWN_QUARANTINED", "ISSUE_LEASE_UNKNOWN_QUARANTINED"}:
                continue
            if record.get("recovery_generation"):
                outcomes[grant_id] = "RECOVERY_GENERATION_ACTIVE"
                continue
            owner_field = "issuer" if result_status == "ISSUE_LEASE_UNKNOWN_QUARANTINED" else "worker"
            liveness = liveness_probe(record.get(owner_field))
            record["quarantine_last_recheck_at"] = current.isoformat()
            record["quarantine_rechecks"] = int(record.get("quarantine_rechecks", 0)) + 1
            record["worker_liveness"] = liveness
            changed = True
            if liveness == "DEAD":
                record["state"] = "ABANDONED"
                record["result_status"] = (
                    "ISSUE_LEASE_QUARANTINE_ISSUER_DEAD"
                    if owner_field == "issuer" else "CLAIM_LEASE_QUARANTINE_WORKER_DEAD"
                )
                record["finished_at"] = current.isoformat()
                outcomes[grant_id] = "RELEASED_TO_RECOVERY"
            elif liveness == "ALIVE":
                record["state"] = "ISSUED" if owner_field == "issuer" else "CLAIMED"
                record["result_status"] = (
                    "ISSUE_LEASE_QUARANTINE_ISSUER_ALIVE"
                    if owner_field == "issuer" else "CLAIM_LEASE_QUARANTINE_WORKER_ALIVE"
                )
                counter = "issue_unknown_liveness_checks" if owner_field == "issuer" else "unknown_liveness_checks"
                record[counter] = 0
                record.pop("unknown_liveness_first_seen_at", None)
                record.pop("finished_at", None)
                outcomes[grant_id] = "RESTORED_TO_ISSUED" if owner_field == "issuer" else "RESTORED_TO_CLAIMED"
            else:
                outcomes[grant_id] = "STILL_UNKNOWN"
        if changed:
            atomic_lifecycle_json(path, payload)
        return outcomes
    finally:
        release_lifecycle_lock(lock)


def quarantined_grants(state_root: Path) -> dict[str, dict]:
    """Expose safe actionable quarantine evidence without lease tokens/secrets."""
    path = state_root / "hands-off-grant-lifecycle.json"
    if not path.exists():
        return {}
    try:
        grants = json.loads(path.read_text(encoding="utf-8")).get("grants", {})
    except (OSError, json.JSONDecodeError, TypeError):
        return {}
    result: dict[str, dict] = {}
    for grant_id, record in grants.items():
        if not isinstance(record, dict):
            continue
        if record.get("state") == "QUARANTINED" or record.get("recovery_state") == "QUARANTINED":
            worker = record.get("worker") if isinstance(record.get("worker"), dict) else {}
            result[grant_id] = {
                "repository": record.get("repository"),
                "result_status": record.get("result_status"),
                "recovery_result": record.get("recovery_result"),
                "unknown_liveness_checks": record.get("unknown_liveness_checks", 0),
                "worker_host": worker.get("host"),
                "worker_pid": worker.get("pid"),
                "process_start_fingerprint": worker.get("process_start_fingerprint"),
                "finished_at": record.get("finished_at"),
            }
    return result


def _git_text(repo_root: Path, *args: str) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args], cwd=repo_root, text=True, capture_output=True, check=False, timeout=15
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return completed.stdout if completed.returncode == 0 else None


def _only_private_builder_bookkeeping(evidence: dict) -> bool:
    """Do not treat arbitrary untracked data as represented by a tracked diff.

    Recognized Aider bookkeeping is never staged, copied or published by this
    recovery path. It is deliberately outside the recovered product commit.
    """
    rows = evidence.get("untracked")
    if not isinstance(rows, list):
        return False
    for row in rows:
        if not isinstance(row, dict) or row.get("kind") != "file":
            return False
        path = row.get("path")
        if (not isinstance(path, str) or "\\" in path or ":" in path
                or any(part in {"", ".", ".."} for part in path.split("/"))):
            return False
        if path not in {".aider.chat.history.md", ".aider.input.history"} and not path.startswith(
                ".aider.tags.cache.v4/"):
            return False
        if (type(row.get("bytes")) is not int or row["bytes"] < 0
                or not isinstance(row.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])):
            return False
    return True


def _preservation_record_eligible(record: dict) -> bool:
    evidence = record.get("preserved_work_evidence")
    return (record.get("state") == "ABANDONED"
            and record.get("recovery_state") == "QUARANTINED"
            and record.get("result_status") in {
                "CLAIM_LEASE_EXPIRED_WORKER_DEAD", "CLAIM_WORKER_DEAD_FAST_RECOVERY",
                "CLAIM_LEASE_QUARANTINE_WORKER_DEAD",
            }
            and not record.get("recovery_generation")
            and isinstance(evidence, dict) and evidence.get("capture_status") == "CAPTURED"
            and record.get("preserved_work_revalidation") in {"PRESERVED_WORK_EXACT", "PRESERVED_WORK_CHANGED"}
            and isinstance(evidence.get("status_porcelain"), str)
            and len(evidence["status_porcelain"]) < 12000
            and isinstance(evidence.get("changed_paths"), list)
            and 0 < len(evidence["changed_paths"]) < 500
            and type(evidence.get("diff_bytes")) is int and evidence["diff_bytes"] > 0
            and _only_private_builder_bookkeeping(evidence))


def _verified_durable_preservation(record: dict, proof: dict) -> str | None:
    evidence = record.get("preserved_work_evidence")
    if not _preservation_record_eligible(record):
        return None
    try:
        repo_root = Path(proof["repository_path"]).resolve()
        commit_hint = str(proof["commit_sha"])
        remote_ref = str(proof["remote_ref"])
    except (KeyError, TypeError, OSError):
        return None
    if not repo_root.is_dir() or not remote_ref.startswith("origin/recovery/"):
        return None
    origin = _git_text(repo_root, "remote", "get-url", "origin")
    repository = str(record.get("repository") or "")
    if not origin or not repository:
        return None
    normalized_origin = origin.strip().replace("git@github.com:", "https://github.com/")
    if normalized_origin.endswith(".git"):
        normalized_origin = normalized_origin[:-4]
    if normalized_origin != "https://github.com/" + repository:
        return None
    base = str(record.get("base_sha") or "")
    if not all(re.fullmatch(r"[0-9a-f]{40}", sha) and sha != "0" * 40
               for sha in (commit_hint, base)):
        return None
    branch_ref = "refs/heads/" + remote_ref.removeprefix("origin/")
    if _git_text(repo_root, "check-ref-format", branch_ref) is None:
        return None
    commit = _git_text(repo_root, "rev-parse", f"{commit_hint}^{{commit}}")
    remote_commit = _git_text(repo_root, "rev-parse", remote_ref)
    if not commit or not remote_commit or commit.strip() != commit_hint or remote_commit.strip() != commit_hint:
        return None
    # A remote-tracking ref is only a cache. Require the live remote branch
    # to still preserve exactly the reviewed bytes, not a stale local ref.
    advertised = _git_text(repo_root, "ls-remote", "--exit-code", "--heads", "origin", branch_ref)
    if advertised is None or advertised.splitlines() != [f"{commit_hint}\t{branch_ref}"]:
        return None
    commit = commit_hint
    if _git_text(repo_root, "merge-base", "--is-ancestor", base, commit) is None:
        return None
    diff = _git_text(repo_root, "diff", "--binary", base, commit)
    names = _git_text(repo_root, "diff", "--name-only", base, commit)
    if diff is None or names is None:
        return None
    payload = diff.encode("utf-8", errors="replace")
    if hashlib.sha256(payload).hexdigest() != evidence.get("diff_sha256"):
        return None
    if len(payload) != evidence.get("diff_bytes"):
        return None
    if [p for p in names.splitlines() if p] != evidence.get("changed_paths"):
        return None
    return commit


def discover_preserved_proof(workspace_root: Path, record: dict) -> dict | None:
    """Find an existing exact remote recovery commit without touching its workspace.

    Limit candidate discovery to existing recovery tracking refs, and do not
    interpret a clean/different current branch as evidence of preservation.
    """
    if not _preservation_record_eligible(record):
        return None
    repo = record.get("repository")
    if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        return None
    if any(part in {".", ".."} for part in repo.split("/")):
        return None
    try:
        root = workspace_root.resolve(strict=True)
        ws = Path(record.get("workspace_path") or root / repo.split("/")[-1]).resolve(strict=True)
        ws.relative_to(root)
    except (OSError, ValueError, TypeError):
        return None
    if ws == root or not ws.is_dir():
        return None
    origin = _git_text(ws, "remote", "get-url", "origin")
    if not origin or origin.strip().replace("git@github.com:", "https://github.com/").removesuffix(
            ".git") != "https://github.com/" + repo:
        return None
    top = _git_text(ws, "rev-parse", "--show-toplevel")
    if not top or Path(top.strip()).resolve() != ws:
        return None
    refs = _git_text(ws, "for-each-ref", "--format=%(refname) %(objectname)", "refs/remotes/origin/recovery/")
    if refs is None or len(refs.splitlines()) > 16:
        return None
    base = record.get("base_sha")
    if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{40}", base):
        return None
    evidence = record["preserved_work_evidence"]
    for line in refs.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        ref, commit = parts
        if (not ref.startswith("refs/remotes/origin/recovery/")
                or not re.fullmatch(r"[0-9a-f]{40}", commit) or commit == base):
            continue
        diff = _git_text(ws, "diff", "--binary", base, commit)
        if diff is None:
            continue
        payload = diff.encode("utf-8", errors="replace")
        if len(payload) != evidence["diff_bytes"] or hashlib.sha256(payload).hexdigest() != evidence.get("diff_sha256"):
            continue
        proof = {"repository_path": str(ws), "commit_sha": commit,
                 "remote_ref": ref.removeprefix("refs/remotes/")}
        if _verified_durable_preservation(record, proof):
            return proof
    return None


def terminalize_abandoned_preclaim_quarantines(
    state_root: Path,
    now: datetime | None = None,
    preserved_proofs: dict[str, dict] | None = None,
    *,
    workspace_root: Path | None = None,
) -> dict[str, str]:
    """Release only quarantines with proof that ownership can end safely."""
    path = state_root / "hands-off-grant-lifecycle.json"
    # Read an atomic snapshot, then perform bounded Git/network probes without
    # holding the global lifecycle lock. A heartbeat or new claim must not wait
    # behind historical recovery. Recheck complete records and owner control
    # under the lock before applying any terminal outcome.
    from . import iron_god_owner_control as owner

    def authority():
        try:
            decision = owner.evaluate(owner.control_root(state_root))
            if (decision.permitted is not True or type(decision.generation) is not int
                    or not decision.command_id or not decision.release_sha
                    or not decision.supervisor_instance_id):
                return None
            return (decision.generation, decision.command_id, decision.release_sha,
                    decision.supervisor_instance_id)
        except Exception:
            return None

    if not path.exists():
        return {}
    original_authority = authority()
    if original_authority is None:
        return {}
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8")).get("grants", {})
    except (OSError, json.JSONDecodeError, TypeError, AttributeError):
        return {}
    if not isinstance(snapshot, dict):
        return {}
    explicit = dict(preserved_proofs or {})
    proofs = dict(explicit)
    verified_preserved: dict[str, str] = {}
    for grant_id, proof in explicit.items():
        record = snapshot.get(grant_id)
        if not isinstance(record, dict) or not isinstance(proof, dict):
            return {grant_id: "PRESERVATION_PROOF_REJECTED"}
        commit = _verified_durable_preservation(record, proof)
        if not commit:
            return {grant_id: "PRESERVATION_PROOF_REJECTED"}
        verified_preserved[grant_id] = commit
    if workspace_root is not None:
        for grant_id, record in sorted(snapshot.items()):
            if grant_id in verified_preserved or not isinstance(record, dict):
                continue
            proof = discover_preserved_proof(workspace_root, record)
            if proof:
                proofs[grant_id] = proof
                verified_preserved[grant_id] = proof["commit_sha"]
    lock = acquire_lifecycle_lock(path)
    try:
        if authority() != original_authority:
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            grants = payload.get("grants", {})
        except (OSError, json.JSONDecodeError, TypeError, AttributeError):
            return {}
        if not isinstance(grants, dict):
            return {}
        for grant_id in explicit:
            if grants.get(grant_id) != snapshot.get(grant_id):
                return {grant_id: "PRESERVATION_PROOF_REJECTED"}
        current = now or datetime.now(UTC)
        outcomes: dict[str, str] = {}
        changed = False
        preserved_proofs = proofs
        for grant_id, record in grants.items():
            if not isinstance(record, dict):
                continue
            if record.get("state") != "ABANDONED" or record.get("recovery_state") != "QUARANTINED":
                continue
            if record != snapshot.get(grant_id):
                continue
            result_status = str(record.get("result_status") or "")
            if result_status in {
                "CLAIM_LEASE_EXPIRED_WORKER_DEAD", "CLAIM_WORKER_DEAD_FAST_RECOVERY",
                "CLAIM_LEASE_QUARANTINE_WORKER_DEAD",
            }:
                proof = preserved_proofs.get(grant_id)
                if not isinstance(proof, dict):
                    continue
                commit = verified_preserved[grant_id]
                record["recovery_state"] = "RECOVERED"
                record["recovery_result"] = "PRESERVED_AS_DURABLE_REMOTE_RECOVERY_COMMIT"
                record["preserved_recovery_commit"] = commit
                record["preserved_recovery_ref"] = proof["remote_ref"]
                record["preserved_recovery_scope"] = "EXACT_TRACKED_DIFF_ONLY_PRIVATE_BOOKKEEPING_EXCLUDED"
                record["recovered_at"] = current.isoformat()
                record.pop("recovery_next_attempt_at", None)
                outcomes[grant_id] = "TERMINALIZED_DURABLY_PRESERVED_WORK"
                changed = True
                continue
            expired_unclaimed = result_status == "ISSUE_LEASE_EXPIRED_ISSUER_DEAD"
            if not expired_unclaimed and not result_status.startswith("BUILDER_EXITED_WITHOUT_CLAIM:"):
                continue
            if ((expired_unclaimed and record.get("issuer_liveness") != "DEAD")
                or any(key in record for key in (
                    "claimed_at", "worker_pid", "worker_host", "process_start_fingerprint",
                    "execution_stage", "base_sha", "pr_number", "remote_head_sha",
                    "worker", "claim", "claim_nonce", "claim_token",
                ))
            ):
                outcomes[grant_id] = "PRECLAIM_IDENTITY_UNVERIFIED"
                continue
            if any((
                record.get("repository"),
                record.get("branch"),
                record.get("head_sha"),
                record.get("workspace_path"),
                record.get("preserved_work_evidence"),
                record.get("recovery_generation"),
            )):
                outcomes[grant_id] = "PRESERVED_OR_AMBIGUOUS_QUARANTINE"
                continue
            record["recovery_state"] = "RECOVERED"
            record["recovery_result"] = "TERMINAL_PRECLAIM_NO_PRODUCT_WORK"
            record["recovered_at"] = current.isoformat()
            record.pop("recovery_next_attempt_at", None)
            outcomes[grant_id] = "TERMINALIZED_PRECLAIM_NO_PRODUCT_WORK"
            changed = True
        if changed:
            # Reject a takeover/regrant or supervisor replacement even if
            # authority is permitted again. This is a fresh pre-write check,
            # not a cross-store atomic transaction with the owner controller.
            if authority() != original_authority:
                return {}
            atomic_lifecycle_json(path, payload)
        return outcomes
    finally:
        release_lifecycle_lock(lock)
