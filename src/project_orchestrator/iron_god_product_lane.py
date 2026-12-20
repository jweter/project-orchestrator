"""Iron God portfolio rotation with durable coding and verification slots.

Owner decision 2026-10-26: open Iron God to every portfolio product
repository; choose the first at random, then rotate so no repository goes
stale; start every turn from GitHub's current ``main``; publish accepted work
through a pull request that must pass the repository's own CI before it is
squash-merged; keep supervisors and workers in contact through the shared
working memory. project-orchestrator itself is excluded (its local lineage is
far ahead of GitHub and is integrated separately).

Each pass uses the existing owner controller, model lease and calibration gate.
A committed turn can release inference and occupy a separate verification slot:

  dispatch -> worker (self-planned slice, change gates, canonical preflight)
  -> supervisor re-check of the exact head -> ACCEPTED_LOCAL (local ref)
  -> push branch + pull request -> every CI check green
  -> merge-readiness gate (exact verified head, settled review, no unresolved
     finding, green_pr_merger's mergeable/checks rules) -> squash merge
  -> VERIFIED Iron Memory lesson + working-memory note.

A review finding sends the pull request through a bounded repair: a directed
worker edit of the slice's module on the PR head, the same supervisor
re-check, a fast-forward push to the same pull request, fresh CI and review,
then resolution of the repaired conversations and the gate again.

A failed, cancelled, timed-out or unreported CI run leaves the pull request
open and the turn BLOCKED; nothing is ever force-pushed or merged around CI.
While the owner holds control nothing is dispatched, pushed or merged.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from .iron_god_roadmap_publication_evidence import RoadmapReleaseObserver
    from .local_first_state import LocalFirstState

from . import iron_god_main_presence as main_presence
from . import iron_god_backlog as backlog
from . import iron_god_fixed_defects as fixed_defects
from . import iron_god_recovery_launch as recovery_launch
from . import iron_god_external_acceptance as external_acceptance
from . import iron_god_capable_builder as capable_builder
from . import iron_god_capable_admission as capable_admission
from . import iron_god_cpp_lane as cpp_lane
from . import iron_god_gdscript_lane as gdscript_lane
from . import iron_god_godot_draft as godot_draft
from . import iron_god_dev_mode as dev_mode
from . import iron_god_execution_status as execution_status
from . import iron_god_model_routing as model_routing
from . import iron_god_pipeline_trace as pipeline_trace
from . import iron_god_product_slots as slots
from . import iron_god_coding_slots as coding
from . import iron_god_resident_checkpoints as checkpoints
from . import iron_god_interrupted_checkpoint as interrupted
from . import iron_god_local_drafter as local_drafter
from . import iron_god_microtask_progress as microtask_progress
from . import iron_god_task_decomposer as task_decomposer
from . import iron_god_stall_recovery as stall_recovery
from . import iron_god_strategic_upgrades as strategic_upgrades
from . import iron_god_roadmap_progress as roadmap_progress
from . import iron_god_development_memory as development_memory
from . import iron_god_failure_strategy as failure_strategy
from . import iron_god_merge_readiness as readiness
from . import iron_god_owner_control as owner_controller
from . import iron_god_roadmap_refill as roadmap_refill
from . import iron_god_temp as engine_temp
from .iron_god_conflict_detector import mutation_scopes_conflict
from .iron_god_resident_wake import observe_child_exit
from .iron_god_workspace import product_workspace
from .iron_god_packet_identity import allocate_product_packet_id
from . import iron_god_working_memory as working_memory
from . import iron_god_worktree_cleanup as worktree_cleanup
from . import iron_god_storage_receipt as storage_receipt
from .execution_authority import acknowledge_and_evaluate, evaluate_execution_authority, supervisor_identity
from .iron_god_calibration import capability_gate, load_profile, load_profiles, remove_tree
from .iron_god_local_model import available_gib, default_ollama_model, recent_pressure
from .iron_god_canon_lane import (
    WORKER_LEASE_ID,
    WORKER_LEASE_RUNTIME,
    default_lease_pool,
    default_resources,
    stop_worker,
    worker_alive,
)
from .learning import add_lesson, validate_memory
from .runtime_leases import RuntimeLeasePool
from .recovery_manager import worker_liveness
from .shared_memory import load_shared_memory, sync_shared_memory
from .state_io import atomic_json
from .worker_transport import (
    accept_locally,
    dispatch_canonical_slice,
    empty_ledger,
    load_ledger,
    record_independent_verification,
    record_worker_result,
    transition_packet,
    write_ledger,
)

POLICY_KEY = "portfolio_rotation"
ACTIVE_STATES = {"DISPATCHED", "IMPLEMENTING"}
PUBLICATION_OPEN = {"PUBLISH_PENDING", "AWAITING_CI"}
REPAIR_STATES = {"REPAIR_PENDING", "REPAIRING"}  # a pull request waiting for, or under, a review repair
MAX_REVIEW_REPAIRS = 2  # bounded: a finding the local model cannot fix in two directed attempts goes to the owner
SOURCE_SUFFIXES = (".py", ".ts", ".tsx", ".js", ".jsx", ".cpp", ".h", ".hpp", ".cs")
ENVELOPE_EXCLUDED_ROOTS = {"docs", "engineering", ".github", "data", "assets", "build", "dist", "node_modules"}
ALWAYS_FORBIDDEN = ["AGENTS.md", "DoWork.txt", "CLAUDE.md", "LICENSE", "SECURITY.md", "engineering/", ".github/",
                    "docs/"]
CI_APPEAR_SECONDS = 20 * 60
CI_TOTAL_SECONDS = 3 * 60 * 60
TURN_BUDGET_MINUTES = 120
CANON_HANDBACK_FIELDS = {"schema_version", "packet_id", "project", "repository", "branch", "head_sha", "probe_id",
                         "pattern_id", "evidence_ref", "observed_at", "status", "summary", "changed_paths",
                         "verification"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _git(cwd: Path, *args: str, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False,
                          timeout=timeout, encoding="utf-8", errors="replace")


def rotation_config(policy: dict[str, Any] | None) -> dict[str, Any] | None:
    config = (policy or {}).get(POLICY_KEY)
    return config if isinstance(config, dict) and config.get("enabled") is True else None


def minimum_delivery_target(config: dict[str, Any]) -> dict[str, str] | None:
    """Optional exact one-task commissioning selector. Absent means normal rotation."""
    if "mve_target" not in config:
        return None
    target = config["mve_target"]
    if (config.get("planning") != "backlog" or config.get("merge") != "auto"
            or not isinstance(target, dict) or set(target) != {"repository", "item_id", "base_sha"}
            or not all(isinstance(v, str) for v in target.values())
            or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", target["repository"])
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", target["item_id"])
            or not re.fullmatch(r"[0-9a-f]{40}", target["base_sha"])
            or target["base_sha"] == "0"*40):
        raise ValueError("MVE_TARGET_INVALID")
    return target


def minimum_delivery_prior_attempt(lane: ProductLane, target: dict[str, str],
                                   state: dict[str, Any], ledger: dict[str, Any]) -> bool:
    """A cancelled/refunded or interrupted launch still consumes this qualification turn."""
    lineage = backlog.lineage_base(target["item_id"])
    for ident, row in state["items"].items():
        if backlog.lineage_base(ident) == lineage and (
                row.get("packets") or row.get("attempts") or row.get("outcome") == "MERGED"):
            return True
    for pid in ledger["packets"]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", pid):
            raise ValueError("MVE_PACKET_ID_INVALID")
        packet = lane._json(lane.packets / f"{pid}.json", None)
        if not isinstance(packet, dict) or packet.get("packet_id") != pid:
            raise ValueError("MVE_PACKET_HISTORY_UNVERIFIED")
        spec = packet.get("slice")
        if (isinstance(spec, dict) and isinstance(spec.get("id"), str)
                and backlog.lineage_base(spec["id"]) == lineage):
            return True
    return False


def product_repositories(release_repo: Path, config: dict[str, Any]) -> list[str]:
    portfolio = json.loads((Path(release_repo) / "engineering" / "portfolio.json").read_text(encoding="utf-8"))
    excluded = set(config.get("exclude", []))
    return sorted({repo["name"] for project in portfolio.get("projects", [])
                   for repo in project.get("repositories", [])
                   if isinstance(repo, dict) and repo.get("name") and repo["name"] not in excluded})


def memory_project(release_repo: Path, repo: str) -> str:
    portfolio = json.loads((Path(release_repo) / "engineering" / "portfolio.json").read_text(encoding="utf-8"))
    for project in portfolio.get("projects", []):
        if any(isinstance(r, dict) and r.get("name") == repo for r in project.get("repositories", [])):
            return str(project.get("id") or "portfolio")
    return "portfolio"


class ProductLane:
    """Filesystem layout of the product rotation, beside the commissioning lane."""

    def __init__(self, state_root: Path):
        self.state_root = Path(state_root)
        self.root = self.state_root / "iron-god-products"
        self.ledger_path = self.root / "ledger.json"
        self.active_path = self.root / "active.json"
        self.rotation_path = self.root / "rotation.json"
        self.publications_path = self.root / "publications.json"
        self.packets = self.root / "packets"
        self.handbacks = self.root / "handbacks"
        self.reports = self.root / "reports"
        self.workspaces = product_workspace(self.state_root)
        self.worktrees = self.workspaces / "worktrees"

    def clone(self, repo: str) -> Path:
        return self.workspaces / repo.split("/", 1)[-1]

    def ledger(self) -> dict[str, Any]:
        return load_ledger(self.ledger_path) if self.ledger_path.exists() else empty_ledger()

    def save(self, ledger: dict[str, Any], before: dict[str, Any]) -> None:
        write_ledger(self.ledger_path, ledger,
                     expected_revision=before["revision"] if self.ledger_path.exists() else None)

    def _json(self, path: Path, default: Any) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    def active(self) -> dict[str, Any] | None:
        row = self._json(self.active_path, None)
        return row if isinstance(row, dict) and row else None

    def occupied(self) -> int:
        return slots.active_count(self.root)

    def rotation(self) -> dict[str, Any]:
        return self._json(self.rotation_path, {"schema_version": 1, "order": [], "cursor": -1, "turns": {}})

    def publications(self) -> dict[str, Any]:
        try:
            state = json.loads(self.publications_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"schema_version": 1, "items": {}}
        if (not isinstance(state, dict) or type(state.get("schema_version")) is not int
                or state["schema_version"] != 1 or not isinstance(state.get("items"), dict)
                or any(not isinstance(row, dict) for row in state["items"].values())):
            raise ValueError("PRODUCT_PUBLICATION_STATE_UNVERIFIED")
        return state


def _report(lane: ProductLane, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        verifying = slots.verification_slots(lane.root)
        workforce = {"supervisors": 1, "development_limit": getattr(lane, "slot_limit", 1),
                     "occupied": slots.active_count(lane.root),
                     "coding_reserved": slots.coding_count(lane.root),
                     "coding_dispatch_limit": getattr(lane, "coding_dispatch_limit", 1),
                     # Reservation capacity is not inference capacity: all
                     # guarded_generate/guarded_session callers still serialize.
                     "model_execution_mode": "EXCLUSIVE_MODEL_SLOT",
                     "model_generation_limit": 1,
                     "verifying": [{"packet_id": row["packet_id"], "repository": row["repository"],
                                    "head_sha": row.get("verification_head")} for _, row in verifying]}
    except (OSError, ValueError):
        workforce = {"status": "SLOT_STATE_UNVERIFIED"}
    payload = {"schema_version": 1, "observed_at_utc": _now(), "workforce": workforce, **payload}
    lane.root.mkdir(parents=True, exist_ok=True)
    atomic_json(lane.root / "lane-status.json", payload)
    try:  # the dashboard's execution view; never allowed to affect the lane
        active = lane.active()
        execution_status.note(
            execution_status.execution_dir(lane.root), "lane", status=payload.get("status"),
            reason=payload.get("reason"), detail=str(payload.get("detail") or "")[:300],
            repository=payload.get("repository"), observed_at_utc=payload["observed_at_utc"], route=payload.get("route"),
            active=({k: active.get(k) for k in ("packet_id", "repository", "task_id", "title", "capability_level",
                                                "model", "dispatched_at_utc", "route")}
                    | {"worker_pid": (active.get("worker") or {}).get("pid")}) if isinstance(active, dict) else None)
    except Exception:  # noqa: BLE001
        pass
    try:  # where every roadmap slice is and what stops it; the engine names its own gaps (read-only, never fatal)
        need = model_routing.required_gib(default_ollama_model().split("/", 1)[-1])
        free = available_gib()
        trace = pipeline_trace.refresh(lane.root, free_gib=free, need_gib=need)
        if (trace.get("by_blocker") or {}).get("DECOMPOSITION_WAITING_FOR_MEMORY") and free < need:
            # The trace sees roadmap slices that only memory holds back, even when no planning attempt happened this pass
            # (a stall is otherwise reported once, when the waiting author is harvested): the standing rule must see it too.
            lane.planning_memory_wait = getattr(lane, "planning_memory_wait", None) or {"required_gib": need, "available_gib": free}
    except Exception:  # noqa: BLE001
        pass
    _dev_mode_tick(lane, payload, final=True)
    return payload


# Outcomes after which a memory signal carried through the pass may still reach the standing rule. Any other blocking exit
# (low disk, a file conflict, a busy lease, a failed preflight...) cannot be fixed by closing programs, so the signal is dropped.
_CARRY_STATUSES = frozenset({"DISPATCHED", "ACCEPTED_LOCAL", "WAITING_FOR_MEMORY"})


def local_model_work_in_progress(lane: ProductLane) -> bool:
    """A local draft, a local decomposition, a progress preflight or an in-engine capable build is running right now.

    None of them is a product turn, so the pass that started them still ends IDLE. To Dev Mode that looked like "nothing
    to build": on 2026-11-14 it restored the owner's programs at 16:08Z while the draft started at 16:03Z was still
    running, the 7B was cancelled for memory at 16:13Z, and the 30-minute cooldown then kept Dev Mode from coming back.
    """
    try:
        if local_drafter.drafting_in_progress(lane.root) or task_decomposer.planning_in_progress(lane.root) \
                or roadmap_progress.verifying(lane.workspaces / "progress") \
                or gdscript_lane.in_progress(lane.root):
            return True
        return any(row.get("transport") == capable_builder.ENGINE_TRANSPORT and row.get("status") == "DISPATCHED"
                   for row in capable_builder._rows(capable_builder.dispatch_state(lane.root)))
    except Exception:  # noqa: BLE001 - unknown is not idle: keep the memory the work may be using
        return True


def _dev_mode_tick(lane: ProductLane, payload: dict[str, Any], final: bool = False) -> None:
    """Owner's standing rule (2026-11-08): if development stalls on memory, enter Dev Mode and carry on.

    The lane only reaches a memory wait after the owner's execution authority was verified. The rule itself needs authorised
    work to be waiting (``work_waiting``), memory as the sole blocker for the policy's stall time, and proof that closing the
    approved list would make the blocked model fit; see ``iron_god_dev_mode.engine_step``. It is OFF unless the policy says so.
    """
    cfg = getattr(lane, "dev_mode_config", None)
    if cfg is None:
        return
    try:
        status = str(payload.get("status") or "")
        route = payload.get("route") or {}
        waiting = status == "WAITING_FOR_MEMORY" and payload.get("work_waiting") is True
        carried = getattr(lane, "planning_memory_wait", None)
        if final and carried is not None:
            # Local decomposition or drafting stalled on memory earlier in this pass. The pass's final report (often
            # IDLE_...) must not erase that stall, or a policy with a stall time above zero could never accumulate it.
            lane.planning_memory_wait = None
            if not waiting and (status in _CARRY_STATUSES or status.startswith("IDLE")):
                waiting, route = True, carried
        out = dev_mode.engine_step(
            lane.state_root, cfg, waiting_for_memory=waiting,
            idle=status.startswith("IDLE") and not waiting and not slots.active_count(lane.root)
            and not local_model_work_in_progress(lane),
            required_gib=route.get("required_gib"), free_gib=route.get("available_gib"))
        if out and out.get("action") in {"ENTER", "RESTORED", "RESTORE_PENDING", "NO_HELP", "LIMIT", "COOLDOWN"}:
            execution_status.note(execution_status.execution_dir(lane.root), "devmode", **out)
            roadmap_refill.log_event(lane.root, "DEV_MODE_" + str(out["action"]), "portfolio", "dev-mode", out)
    except Exception:  # noqa: BLE001 - the rule must never break the lane
        pass


def verified_owner_roadmaps(lane: ProductLane, repos: list[str]) -> dict[str, set[str]]:
    """Owner-approved roadmap documents that really exist in each repository's last-synced clone (read from the document).

    A roadmap counts only with an ``OWNER-APPROVED`` status line and the standing-development-authorization section, the same
    test the roadmap refill applies. Best effort: a repository whose clone cannot be read simply has none.
    """
    found: dict[str, set[str]] = {}
    for repo in repos:
        try:
            clone = lane.clone(repo)
            for ref in ("origin/main", "origin/master", "HEAD"):
                listing = _git(clone, "ls-tree", "--name-only", ref, "docs/")
                if listing.returncode == 0:
                    break
            else:
                continue
            for path in listing.stdout.split():
                if not roadmap_refill.OWNER_ROADMAP.fullmatch(path):
                    continue
                shown = _git(clone, "show", f"{ref}:{path}")
                text = shown.stdout if shown.returncode == 0 else ""
                if re.search(r"^Status:\s*OWNER-APPROVED", text, re.M) and "standing development authorization" in text.lower():
                    found.setdefault(repo, set()).add(path)
        except Exception:  # noqa: BLE001 - an unreadable clone is not evidence of approval
            continue
    return found


def _repository_blockers(lane: ProductLane, remote_head: Callable[[str], str] | None) -> set[str]:
    """Repositories that cannot start work whatever the memory: an open publication or repair, or a failing base preflight."""
    publications = lane.publications()["items"]
    blocked = {item["repository"] for item in publications.values() if item["state"] in PUBLICATION_OPEN | REPAIR_STATES}
    readiness = lane._json(lane.root / "readiness.json", {"repositories": {}}).get("repositories", {})
    return blocked | unready_repositories(readiness, remote_head or remote_main_head)


def _approved_work_waiting(lane: ProductLane, release_repo: Path, config: dict[str, Any],
                           exclude: set[str] = frozenset()) -> bool:  # type: ignore[assignment]
    """Is there an approved backlog item some repository could start right now (memory aside)? Cheap and side-effect free."""
    try:
        approved, _ = backlog.load_backlog(release_repo)
        names = [n for n in product_repositories(release_repo, config) if n not in exclude]  # freeing memory cannot unblock these
        approved = backlog.promote_by_roadmap(approved, verified_owner_roadmaps(lane, names))
        state = backlog.load_state(lane.root)
        level = int(config.get("development_level", 1))
        target = minimum_delivery_target(config)
        if target is not None or (config.get("planning") == "backlog" and config.get("roadmap_refill", True)):
            # Runtime-admitted roadmap work is part of the dispatcher's queue,
            # not just the static release backlog. Do not run a refill here.
            approved = [*approved, *roadmap_refill.admitted_items(lane.root, approved)]
        approved, _ = microtask_progress.filter_replay_conflicted_items(lane.root, approved, state)
        if target is not None:
            # The one-attempt commissioning path must not create a memory
            # pressure signal for unrelated portfolio work.
            matches = [item for item in approved if item["id"] == target["item_id"]
                       and item["repository"] == target["repository"]]
            if len(matches) != 1 or target["repository"] not in names:
                return False
            chosen = matches[0]
            return (type(chosen.get("level")) is int and chosen["level"] == 1
                    and isinstance(chosen.get("build"), dict)
                    and final_backlog_exclusion(chosen, approved, state, max_level=min(level, 1)) is None)
        return any(backlog.next_item(approved, state, name, max_level=level) is not None
                   for name in names)
    except Exception:  # noqa: BLE001 - unknown is not "work is waiting"
        return False


def next_repository(lane: ProductLane, repos: list[str], busy: set[str],
                    rng: random.Random | None = None) -> str | None:
    """Round-robin over ``repos``: a random first pick, then strictly in rotation, skipping busy repositories.

    The order is shuffled once and persisted; repositories added later join at a
    random position, removed ones drop out, and the cursor survives restarts.
    """
    rotation = lane.rotation()
    order = [r for r in rotation.get("order", []) if r in repos]
    newcomers = [r for r in repos if r not in order]
    chooser = rng or random.SystemRandom()
    for repo in newcomers:
        order.insert(chooser.randint(0, len(order)), repo)
    if not order:
        return None
    if rotation.get("order") != order:
        last = rotation.get("order", [])[rotation.get("cursor", -1)] if 0 <= rotation.get("cursor", -1) < len(
            rotation.get("order", [])) else None
        rotation["cursor"] = order.index(last) if last in order else -1
        rotation["order"] = order
        rotation.setdefault("seeded_at_utc", _now())
        atomic_json(lane.rotation_path, rotation)
    start = rotation.get("cursor", -1)
    if start < 0:  # first ever pick: random, then rotation continues from it
        start = chooser.randrange(len(order)) - 1
    for offset in range(1, len(order) + 1):
        repo = order[(start + offset) % len(order)]
        if repo not in busy:
            return repo
    return None


def _advance_cursor(lane: ProductLane, repo: str, packet_id: str) -> None:
    rotation = lane.rotation()
    rotation["cursor"] = rotation["order"].index(repo)
    rotation.setdefault("turns", {})[repo] = {"last_turn_at_utc": _now(), "packet_id": packet_id}
    atomic_json(lane.rotation_path, rotation)


def sync_clone(lane: ProductLane, repo: str) -> tuple[Path, str]:
    """The lane's own clone of ``repo``, fetched from GitHub; returns it and the current origin/main SHA."""
    clone = lane.clone(repo)
    if not (clone / ".git").exists():
        lane.workspaces.mkdir(parents=True, exist_ok=True)
        cloned = subprocess.run(["gh", "repo", "clone", repo, str(clone), "--", "--filter=blob:none"],
                                capture_output=True, text=True, check=False, timeout=1800)
        if cloned.returncode != 0:
            raise RuntimeError("PRODUCT_CLONE_FAILED: " + cloned.stderr[-300:])
    origin = _git(clone, "remote", "get-url", "origin")
    if origin.returncode != 0 or repo.lower() not in origin.stdout.lower():
        raise RuntimeError("PRODUCT_CLONE_ORIGIN_MISMATCH")
    fetched = _git(clone, "fetch", "--prune", "origin", "main", timeout=1800)
    if fetched.returncode != 0:
        raise RuntimeError("PRODUCT_FETCH_FAILED: " + fetched.stderr[-300:])
    base = _git(clone, "rev-parse", "origin/main").stdout.strip()
    if len(base) != 40:
        raise RuntimeError("PRODUCT_MAIN_UNRESOLVED")
    return clone, base


def scope_envelope(clone: Path, base: str) -> list[str]:
    """Top-level code and test directories the self-planned slice may change."""
    listed = _git(clone, "ls-tree", "-r", "--name-only", base)
    roots: set[str] = set()
    for path in listed.stdout.splitlines():
        top, sep, _rest = path.partition("/")
        if sep and top not in ENVELOPE_EXCLUDED_ROOTS and not top.startswith(".") and path.endswith(SOURCE_SUFFIXES):
            roots.add(top + "/")
    return sorted(roots)[:32]


def python_packages(clone: Path, base: str, roots: list[str]) -> list[str]:
    """Real packages (``__init__.py`` directories) inside the envelope, excluding tests; script directories if none."""
    listed = _git(clone, "ls-tree", "-r", "--name-only", base).stdout.splitlines()

    def usable(path: str) -> bool:
        return under(path, roots) and not any(part in {"tests", "test"} for part in path.split("/"))

    real = {p.rsplit("/", 1)[0] + "/" for p in listed if p.endswith("/__init__.py") and usable(p)}
    if real:
        return sorted(real)
    # No real package anywhere in the envelope (Project-Everward: loose tooling scripts): script directories count,
    # imported as namespace packages from the repository root. Repositories that have packages are unchanged.
    return sorted({p.rsplit("/", 1)[0] + "/" for p in listed if p.endswith(".py") and "/" in p and usable(p)})


def remote_main_head(repo: str) -> str:
    """The repository's current GitHub ``main`` SHA, or "" when it cannot be established."""
    try:
        proc = subprocess.run(["gh", "api", f"repos/{repo}/commits/main", "-q", ".sha"],
                              capture_output=True, text=True, check=False, timeout=60)
    except (subprocess.SubprocessError, OSError, ValueError):  # timeout, missing gh, undecodable output
        return ""
    head = (proc.stdout or "").strip()
    return head if proc.returncode == 0 and len(head) == 40 else ""


def unready_repositories(rows: dict[str, Any], head_of: Callable[[str], str]) -> set[str]:
    """Repositories whose base preflight verdict is not-ready *for the commit it was judged on*.

    A verdict describes one base commit. Once the repository's main has moved the verdict no longer says
    anything about it (2026-11-02: VoiceStudio and the Web repository stayed excluded for a week on verdicts
    from 2026-10-27, so their approved roadmap slices were never considered). Whenever main cannot be read,
    or the verdict names no base, it keeps blocking: unknown is not ready.
    """
    blocked: set[str] = set()
    for repo, row in rows.items():
        if not isinstance(row, dict) or row.get("ready") is not False:
            continue
        base = str(row.get("base_sha") or "")
        try:
            head = head_of(repo) if base else ""
        except Exception:  # a lookup failure concerns this repository only; it stays blocked, the lane carries on
            head = ""
        if re.fullmatch(r"[0-9a-f]{40}", head or "") and head != base:
            continue  # main moved on: the old verdict has expired, the next exact-head preflight decides
        blocked.add(repo)
    return blocked


def record_readiness(lane: ProductLane, repo: str, base: str, *, ready: bool, reason: str = "") -> None:
    readiness = lane._json(lane.root / "readiness.json", {"schema_version": 1, "repositories": {}})
    readiness.setdefault("repositories", {})[repo] = {"repository": repo, "base_sha": base, "ready": ready,
                                                       "reason": reason, "checked_at_utc": _now()}
    atomic_json(lane.root / "readiness.json", readiness)


def open_pr_paths(repo: str) -> list[str]:
    """Paths owned by any open pull request; a turn never touches files under review."""
    proc = subprocess.run(["gh", "pr", "list", "--repo", repo, "--state", "open", "--limit", "100",
                           "--json", "files"], capture_output=True, text=True, check=False, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError("OPEN_PR_PATHS_UNAVAILABLE")
    return sorted({f["path"] for pr in json.loads(proc.stdout or "[]") for f in pr.get("files", []) if f.get("path")})


def milestone_worker_context(
    plans: list[dict[str, Any]], item: dict[str, Any] | None, *, repository: str, base: str,
) -> dict[str, Any] | None:
    """Snapshot the existing parent contract for a real child worker.

    Context is advisory provenance, not an additional grant, edit scope,
    dependency completion receipt or substitute for canonical acceptance.
    """
    if item is None or item.get("repository") != repository:
        return None
    lineage = backlog.lineage_base(item["id"])
    matches = []
    for plan in plans:
        parent = plan.get("parent_id")
        if (plan.get("status") != "ACTIVE" or plan.get("repository") != repository
                or not isinstance(parent, str) or not parent
                or not isinstance(plan.get("subtasks"), list)):
            continue
        for sub in plan["subtasks"]:
            if (isinstance(sub, dict) and isinstance(sub.get("key"), str)
                    and lineage == f"{parent}-{sub['key']}"
                    and item.get("roadmap_ref") == f"{plan.get('roadmap_ref')}.{sub['key']}"):
                matches.append((plan, sub))
    if len(matches) != 1:
        return None
    plan, sub = matches[0]
    acceptance = plan.get("slice_acceptance")
    dependencies = sub.get("depends_on")
    if (not isinstance(plan.get("objective"), str)
            or not isinstance(acceptance, list) or not acceptance
            or not all(isinstance(x, str) for x in acceptance)
            or not isinstance(dependencies, list)
            or not all(isinstance(x, str) for x in dependencies)):
        return None
    return {
        "parent_id": plan["parent_id"], "child_id": item["id"], "child_key": sub["key"],
        "repository": repository, "roadmap_ref": plan["roadmap_ref"],
        "parent_objective": plan["objective"], "parent_acceptance": list(acceptance),
        "dependency_keys": list(dependencies),
        "planned_at_head": plan.get("planned_at_head"), "dispatch_base": base,
        "authority": "CONTEXT_ONLY",
    }


def build_product_packet(repo: str, *, packet_id: str, base: str, worktree: Path, branch: str,
                         roots: list[str], avoid: list[str], memory_text: str, project: str,
                         attempted: list[str] | None = None, item: dict[str, Any] | None = None) -> dict[str, Any]:
    objective = (f"Choose and implement one small, high-value roadmap slice for {repo} within the scope envelope, "
                 "with a regression test, passing the repository's canonical preflight.")
    if item is not None:  # an approved backlog slice: built as written, never re-planned
        objective = f"[{item['id']}] {item['objective']}"
        attempted = []
    verification = ["python engineering/preflight.py"]
    packet = {
        "packet_id": packet_id, "project": project, "repository": repo,
        "source_ref": f"github:{repo}@origin/main:{base}", "base_sha": base, "branch": branch,
        "task": objective, "paths": roots, "verification": verification, "worktree": str(worktree),
        "runner_id": "aider-ollama", "avoid_paths": avoid, "working_memory": memory_text,
        "preflight_timeout_s": 7200, "attempted_functions": sorted(attempted or []),
        "planning": {
            "vision_ref": f"{repo} AGENTS.md and README.md (read-only worker context)",
            "roadmap_ref": f"{repo} roadmap as described in its own documentation",
            "architecture_ref": f"{repo} at origin/main {base}",
            "current_state_ref": "shared working memory excerpt in the packet",
            "dependency_evidence_ref": f"GitHub origin/main fetched at dispatch: {base}",
            "source_head_sha": base, "objective": objective,
            "acceptance_criteria": ["exactly one coherent slice inside the scope envelope",
                                    "a pytest regression test covers the change",
                                    "the builder change gates pass (protected paths, quality, diff size)",
                                    "the repository's canonical preflight passes at the exact head",
                                    "every CI check on the pull request passes before merge"],
            "allowed_paths": roots, "forbidden_paths": ALWAYS_FORBIDDEN, "verification_commands": verification,
            "expected_artifacts": ["a commit on the turn branch changing files only inside the scope envelope"],
            "run_budget_minutes": TURN_BUDGET_MINUTES,
            "handoff_instructions": "Implement one self-chosen slice within the envelope, run the canonical "
                                    "preflight, and hand back exact evidence plus a one-sentence note.",
            "escalation_policy": "ASK_SUPERVISOR_AND_PAUSE",
        },
    }
    if item is not None:
        slice_snapshot = {key: item.get(key) for key in ("id", "title", "roadmap_ref", "addresses", "why",
                                                           "consumer", "level", "build", "direct", "tests")}
        if item.get("origin") == roadmap_refill.ORIGIN:
            # Snapshot the admission exactly when a *real* product worker
            # starts. The offload selector later compares this immutable
            # packet against today's admitted roadmap and SQLite failure.
            # Standing roadmap authorization is not an execution grant.
            slice_snapshot.update({
                key: copy.deepcopy(item.get(key))
                for key in ("origin", "authorization", "status", "assignee")
            })
        packet["slice"] = slice_snapshot
        packet["planning"]["roadmap_ref"] = item["roadmap_ref"]
        packet["planning"]["handoff_instructions"] = ("Build the approved backlog slice exactly as specified, run "
                                                      "the canonical preflight, and hand back exact evidence.")
    return packet


def confirmed_worker_identity(worker: Any) -> bool:
    """Only a positive PID and nonblank string identity fields confirm launch."""
    return (isinstance(worker, dict)
            and type(worker.get("pid")) is int and worker["pid"] > 0
            and isinstance(worker.get("process_start_fingerprint"), str)
            and bool(worker["process_start_fingerprint"].strip())
            and isinstance(worker.get("host"), str) and bool(worker["host"].strip()))


def spawn_product_worker(release_repo: Path, packet_path: Path, handback_path: Path, *, release_sha: str,
                         log_path: Path, model: str | None = None) -> dict[str, Any]:
    env = {**os.environ, "PYTHONPATH": str(Path(release_repo) / "src"), "IRON_GOD_ACCEPTED_SHA": release_sha}
    if model:  # the model routing chose for THIS task; the worker, its Aider run and the door all read it from here
        env['EXPONENTIAL_BUILDER_MODEL'] = f'ollama/{model}'
    log_path.parent.mkdir(parents=True, exist_ok=True)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with log_path.open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, str(Path(release_repo) / "scripts" / "iron_god_product_worker.py"),
             "--packet", str(packet_path), "--handback", str(handback_path)],
            cwd=str(release_repo), env=env, stdout=log, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, creationflags=flags,
        )
    fingerprint = owner_controller.process_start_fingerprint(process.pid) or ""
    observe_child_exit(process)
    return {"pid": process.pid, "process_start_fingerprint": fingerprint,
            "host": owner_controller.socket.gethostname()}


def default_gates(release_repo: Path) -> Callable[[Path, str, list[str]], str | None]:
    """The builder's change gates from the pinned release (the same code the worker ran)."""
    root = str(Path(release_repo))
    if root not in sys.path:
        sys.path.insert(0, root)
    from scripts.autonomous_slice_builder import generated_change_failure

    return lambda worktree, base, paths: generated_change_failure(worktree, base, paths)


def under(path: str, roots: list[str]) -> bool:
    normalized = path.replace("\\", "/")
    return any(normalized == r.rstrip("/") or normalized.startswith(r.rstrip("/") + "/") for r in roots)


def changed_between(clone: Path, base: str, head: str) -> list[str]:
    diff = _git(clone, "diff", "--name-only", base, head)
    return sorted({line.strip() for line in diff.stdout.splitlines() if line.strip()})


def supervisor_recheck(lane: ProductLane, packet: dict[str, Any], head: str,
                       gates: Callable[[Path, str, list[str]], str | None]) -> tuple[bool, list[dict[str, Any]]]:
    """Re-check the exact handed-back head in a fresh detached worktree (scope and change gates)."""
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail[:600]})

    clone = lane.clone(packet["repository"])
    base = packet["base_sha"]
    add("candidate_commit_present", _git(clone, "cat-file", "-e", head + "^{commit}").returncode == 0, head)
    add("candidate_descends_from_exact_base",
        _git(clone, "merge-base", "--is-ancestor", base, head).returncode == 0 and head != base, base)
    if not all(c["ok"] for c in checks):
        return False, checks
    changed = changed_between(clone, base, head)
    forbidden = [*packet["planning"]["forbidden_paths"], *packet.get("avoid_paths", [])]
    outside = [p for p in changed if not under(p, packet["paths"]) or under(p, forbidden)]
    if "development_slot" in packet:
        reserved = set(packet["development_slot"]["reserved_paths"])
        outside.extend(path for path in changed if path not in reserved)
    add("changed_paths_within_envelope", bool(changed) and not outside, ", ".join(outside or changed)[:600])
    if outside:
        return False, checks
    verify_dir = lane.workspaces / "verify" / packet["packet_id"]
    _git(clone, "worktree", "remove", "--force", str(verify_dir))
    remove_tree(verify_dir)
    verify_dir.parent.mkdir(parents=True, exist_ok=True)
    added = _git(clone, "worktree", "add", "--detach", str(verify_dir), head)
    add("fresh_verification_worktree", added.returncode == 0, added.stderr)
    if added.returncode == 0:
        try:
            failure = gates(verify_dir, base, changed)
            add("builder_change_gates", failure is None, failure or "")
        finally:
            _git(clone, "worktree", "remove", "--force", str(verify_dir))
            remove_tree(verify_dir)
    return all(c["ok"] for c in checks), checks


def record_product_memory(release_repo: Path, packet: dict[str, Any], *, pr: dict[str, Any],
                          note: str, memory_root: Path | None) -> dict[str, Any]:
    lesson = {
        "project": memory_project(release_repo, packet["repository"]),
        "repository": packet["repository"],
        "source_type": "success_pattern",
        "source_ref": f"{pr['url']}@{pr['merged_sha']}",
        "symptom": (note or packet["task"])[:400],
        "root_cause": f"Iron God product turn {packet['packet_id']} chose this slice at origin/main {packet['base_sha']}.",
        "fix": f"Merged pull request #{pr['number']} at {pr['merged_sha']}.",
        "verification": "Worker canonical preflight at the exact head, supervisor re-check of scope and change "
                        "gates, and every CI check on the pull request passed before the squash merge.",
        "regression_protection": "The slice's own regression test and the repository's CI.",
        "residual_risk": "Self-planned by the local model; value judged by the repository's own gates and CI.",
        "evidence_state": "VERIFIED",
    }
    try:
        memory = load_shared_memory(memory_root)
    except (OSError, ValueError):
        memory = validate_memory({"schema_version": 1, "entries": []})
    return sync_shared_memory(add_lesson(memory, lesson), memory_root)


class GitHub:
    """The only outward-facing operations of the lane: push, open, inspect and merge one pull request."""

    PR_FIELDS = ("number,headRefOid,headRefName,headRepository,isCrossRepository,baseRefName,state,isDraft,mergeStateStatus,reviewDecision,"
                 "statusCheckRollup,createdAt,author,mergeCommit,mergedAt")

    def __init__(self, release_repo: Path | None = None) -> None:
        self.release_repo = release_repo
        self._merger: Any = None

    @property
    def merger(self) -> Any:
        """The portfolio's established review gate (scripts/green_pr_merger.py of the running release)."""
        if self._merger is None:
            self._merger = readiness.load_merger(self.release_repo or Path(__file__).resolve().parents[2])
        return self._merger

    def pull_request(self, repo: str, number: int) -> dict[str, Any]:
        return dict(self.merger.gh_json(["pr", "view", str(number), "--repo", repo, "--json", self.PR_FIELDS]))

    def review_threads(self, repo: str, number: int) -> list[dict[str, Any]]:
        return list(self.merger.review_threads(repo, number))

    def review_settled(self, repo: str, number: int, head: str, created_at: str) -> bool:
        return bool(self.merger.review_settled(repo, number, head, created_at))

    def age_seconds(self, created_at: str) -> float:
        return float(self.merger._age_seconds(created_at))

    def merged_tree_matches_main(self, repo: str, head: str, merge: str) -> bool:
        """Conservative proof: identical trees and merge commit still on main."""
        candidate = self.merger.gh_json(["api", f"repos/{repo}/commits/{head}"])
        merged = self.merger.gh_json(["api", f"repos/{repo}/commits/{merge}"])
        tree = (candidate.get("commit", {}).get("tree") or {}).get("sha")
        if (candidate.get("sha") != head or merged.get("sha") != merge
                or not isinstance(tree, str) or not re.fullmatch(r"[0-9a-f]{40}", tree)
                or (merged.get("commit", {}).get("tree") or {}).get("sha") != tree):
            return False
        comparison = self.merger.gh_json(["api", f"repos/{repo}/compare/{merge}...main"])
        return (comparison.get("status") in {"ahead", "identical"}
                and (comparison.get("base_commit") or {}).get("sha") == merge
                and (comparison.get("merge_base_commit") or {}).get("sha") == merge
                and comparison.get("behind_by") == 0)

    def resolve_thread(self, thread_id: str) -> None:
        query = "mutation($t:ID!){resolveReviewThread(input:{threadId:$t}){thread{isResolved}}}"
        done = subprocess.run(["gh", "api", "graphql", "-f", f"query={query}", "-f", f"t={thread_id}"],
                              capture_output=True, text=True, check=False, timeout=300)
        if done.returncode != 0:
            raise RuntimeError("THREAD_RESOLVE_FAILED: " + done.stderr[-300:])

    def push(self, clone: Path, branch: str, head: str) -> None:
        pushed = _git(clone, "push", "origin", f"{head}:refs/heads/{branch}", timeout=1800)
        if pushed.returncode != 0:
            raise RuntimeError("PUSH_FAILED: " + pushed.stderr[-300:])

    def open_pr(self, repo: str, branch: str, title: str, body: str) -> dict[str, Any]:
        made = subprocess.run(["gh", "pr", "create", "--repo", repo, "--base", "main", "--head", branch,
                               "--title", title, "--body", body], capture_output=True, text=True, check=False,
                              timeout=300)
        if made.returncode != 0:
            raise RuntimeError("PR_CREATE_FAILED: " + made.stderr[-300:])
        url = made.stdout.strip().splitlines()[-1]
        return {"url": url, "number": int(url.rstrip("/").rsplit("/", 1)[-1])}

    def checks(self, repo: str, number: int) -> list[dict[str, Any]]:
        proc = subprocess.run(["gh", "pr", "checks", str(number), "--repo", repo, "--json", "name,state,bucket"],
                              capture_output=True, text=True, check=False, timeout=300)
        if proc.returncode not in (0, 1, 8):  # gh exits 1/8 while checks fail/pend; output is still JSON
            raise RuntimeError("PR_CHECKS_UNAVAILABLE: " + proc.stderr[-200:])
        try:
            rows = json.loads(proc.stdout)
        except ValueError as exc:
            raise RuntimeError("PR_CHECKS_OBSERVATION_INVALID") from exc
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise RuntimeError("PR_CHECKS_OBSERVATION_INVALID")
        return rows

    def merge(self, repo: str, number: int, head: str) -> str:
        merged = subprocess.run(["gh", "pr", "merge", str(number), "--repo", repo, "--squash", "--delete-branch",
                                 "--match-head-commit", head], capture_output=True, text=True, check=False,
                                timeout=600)
        if merged.returncode != 0:
            raise RuntimeError("MERGE_FAILED: " + merged.stderr[-300:])
        data = self.pull_request(repo, number)
        merge_sha = (data.get("mergeCommit") or {}).get("oid")
        if (data.get("state") != "MERGED" or data.get("number") != number
                or data.get("headRefOid") != head or data.get("baseRefName") != "main"
                or not isinstance(merge_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", merge_sha)
                or merge_sha == "0" * 40):
            raise RuntimeError("MERGE_UNCONFIRMED")
        return merge_sha


def ci_verdict(checks: list[dict[str, Any]], *, published_at: float, now: float) -> str:
    """PASS only when checks exist and every one passed (or was skipped); otherwise WAIT or a BLOCKED reason."""
    buckets = [c.get("bucket") for c in checks]
    if any(b in {"fail", "cancel"} for b in buckets):
        return "BLOCKED_CI_FAILED"
    if not checks:
        return "BLOCKED_NO_CI_REPORTED" if now - published_at > CI_APPEAR_SECONDS else "WAIT"
    if any(b not in {"pass", "skipping"} for b in buckets):
        return "BLOCKED_CI_TIMEOUT" if now - published_at > CI_TOTAL_SECONDS else "WAIT"
    return "PASS" if "pass" in buckets else "BLOCKED_NO_CI_REPORTED"


def _record_slice_outcome(lane: ProductLane, packet_id: str, outcome: str) -> None:
    """Mirror a publication outcome onto its backlog item, if the turn built one."""
    try:
        packet = json.loads((lane.packets / f"{packet_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if packet.get("slice"):
        backlog.record_item(lane.root, packet["slice"]["id"], packet_id=packet_id, outcome=outcome)


def _save_publications(lane: ProductLane, items: dict[str, Any]) -> None:
    atomic_json(lane.publications_path, {"schema_version": 1, "items": items})


def _verified(lane: ProductLane, verifier: str, head: str) -> bool:
    """The lane's own supervisor re-check accepted exactly ``head`` (the slice's acceptance evidence)."""
    report = lane._json(lane.reports / f"{verifier}-verification.json", {})
    return report.get("passed") is True and report.get("head_sha") == head


def merge_readiness(lane: ProductLane, github: Any, packet_id: str, item: dict[str, Any]) -> readiness.Readiness:
    """Gather the live pull-request facts and ask the merge-readiness gate (see iron_god_merge_readiness)."""
    repo, number, head = item["repository"], int(item["pr"]["number"]), item["head_sha"]
    pr = github.pull_request(repo, number)
    current = str(pr.get("headRefOid") or "")
    settled = current == head and github.review_settled(repo, number, current, str(pr.get("createdAt")))
    threads = github.review_threads(repo, number)
    repair_ready = (current == head and not settled and isinstance(github, GitHub)
                    and github.merger.review_repair_ready(repo, number, head, threads))
    return readiness.assess(
        pr, threads, repository=repo, verified_head=head,
        verification_ok=_verified(lane, str(item.get("verified_by") or packet_id), head), settled=settled,
        age_seconds=github.age_seconds(str(pr.get("createdAt"))),
        repaired_thread_ids={str(t) for t in item.get("repaired_threads", [])}, merger=github.merger,
        repair_ready=repair_ready)


def _request_review_repair(lane: ProductLane, packet_id: str, item: dict[str, Any],
                           gate: readiness.Readiness) -> None:
    """Record the findings against the PR, commit, file and slice; queue a bounded repair or block."""
    repo = item["repository"]
    if item.get("lane") == "godot":
        # The existing directed review-repair worker is Python-only. Never
        # attempt to modify Godot source with the wrong repair transport.
        item.update(state="BLOCKED",
                    reason="GODOT_REVIEW_REPAIR_REQUIRES_APPROVED_GDSCRIPT_PATH")
        _record_slice_outcome(lane, packet_id, "PR_BLOCKED")
        working_memory.record(lane.state_root, repo, "GODOT_REVIEW_REPAIR_BLOCKED",
                              packet_id=packet_id, outcome="BLOCKED",
                              blocker=item["reason"])
        return
    attempts = int(item.get("repair_attempts", 0))
    plan = lane._json(lane.handbacks / f"{packet_id}.json", {}).get("plan") or {}
    module, test = plan.get("module_path"), plan.get("test_path")
    slice_id = (lane._json(lane.packets / f"{packet_id}.json", {}).get("slice") or {}).get("id")
    record = {"packet_id": packet_id, "pr": item["pr"], "head_sha": item["head_sha"], "slice": slice_id,
              "module_path": module, "findings": gate.findings, "recorded_at_utc": _now()}
    atomic_json(lane.reports / f"{packet_id}-review-findings-{attempts + 1}.json", record)
    out_of_scope = sorted({str(f.get("path")) for f in gate.findings if f.get("path") != module})
    if attempts >= MAX_REVIEW_REPAIRS:
        reason = f"REVIEW_REPAIR_EXHAUSTED after {attempts} attempt(s)"
    elif not module or out_of_scope:
        reason = "REVIEW_FINDING_OUT_OF_REPAIR_SCOPE: " + ", ".join(out_of_scope or ["(no planned module)"])
    else:
        item.update(state="REPAIR_PENDING", findings=gate.findings, repair_module=module, repair_test=test)
        working_memory.record(lane.state_root, repo, "REVIEW_FINDINGS_RECORDED", packet_id=packet_id,
                              detail=f"{len(gate.findings)} finding(s) on {module}; repair queued",
                              pr={**item["pr"], "state": "REPAIR_PENDING"})
        return
    item.update(state="BLOCKED", reason=reason[:300], findings=gate.findings)
    _record_slice_outcome(lane, packet_id, "PR_BLOCKED")
    working_memory.record(lane.state_root, repo, "REVIEW_REPAIR_BLOCKED", packet_id=packet_id, outcome="BLOCKED",
                          blocker=f"{reason[:200]} on pull request #{item['pr']['number']}",
                          pr={**item["pr"], "state": "OPEN_BLOCKED"})


def reconcile_terminal_publication(lane: ProductLane, github: GitHub, packet_id: str,
                                   item: dict[str, Any]) -> bool:
    """Observe externally merged PRs without claiming an unverified head or performing a merge.

    A blocked PR is not necessarily still open. Retain changed-head evidence
    for independent revalidation rather than treating an owner's merge as
    proof that the engine's old verification covers different source.
    """
    if item.get("state") not in {"BLOCKED", "AWAITING_OWNER_REVIEW"} or not item.get("pr"):
        return False
    if item.get("external_merge_observed"):
        return False  # immutable terminal observation; don't poll it every supervisor pass
    repo = item["repository"]
    number = int(item["pr"]["number"])
    try:
        observed = github.pull_request(repo, number)
    except Exception:  # unavailable remote evidence must not release a reservation
        return False
    merge_sha = (observed.get("mergeCommit") or {}).get("oid")
    head = observed.get("headRefOid")
    if (observed.get("number") != number or observed.get("state") != "MERGED"
            or observed.get("baseRefName") != "main"
            or not isinstance(merge_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", merge_sha)
            or not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head)):
        return False
    receipt = {"head_sha": head, "merge_sha": merge_sha, "observed_at_utc": _now()}
    item["external_merge_observed"] = receipt
    receipt["locally_verified_head"] = (
        head == item["head_sha"] and _verified(lane, str(item.get("verified_by") or packet_id), head)
    )
    # Even a locally verified identical head is NOT proof of remote CI and
    # review compliance. Keep the reservation until independent acceptance.
    item.update(state="BLOCKED", reason=backlog.EXTERNAL_MERGE_REVALIDATION_REQUIRED)
    try:
        packet = json.loads((lane.packets / f"{packet_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        packet = {}
    if packet.get("slice"):
        backlog.record_external_merge_observation(lane.root, packet["slice"]["id"], packet_id=packet_id)
    working_memory.record(lane.state_root, repo, "EXTERNAL_MERGE_OBSERVED", packet_id=packet_id,
                          outcome=backlog.EXTERNAL_MERGE_REVALIDATION_REQUIRED,
                          pr={**item["pr"], "state": "MERGED"})
    return True


def revalidate_same_head_external_merge(lane: ProductLane, github: GitHub,
                                       packet_id: str, item: dict[str, Any], *, now: float) -> bool:
    """Recover only a packet already independently verified at the merged head.

    A different head or tree needs fresh native acceptance, not this fast
    path. No GitHub mutation, worker launch or autonomous delivery credit.
    """
    receipt = item.get("external_merge_observed")
    if (item.get("state") != "BLOCKED" or item.get("reason") != backlog.EXTERNAL_MERGE_REVALIDATION_REQUIRED
            or not isinstance(receipt, dict) or receipt.get("locally_verified_head") is not True
            or receipt.get("head_sha") != item.get("head_sha") or item.get("lane") == "godot"):
        return False
    head, merged = receipt.get("head_sha"), receipt.get("merge_sha")
    if not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha)
               and sha != "0" * 40 for sha in (head, merged)):
        return False
    verifier = str(item.get("verified_by") or packet_id)
    if verifier != packet_id:  # review-repaired heads need their own explicit acceptance linkage
        return False
    report = lane._json(lane.reports / f"{verifier}-verification.json", {})
    required = {"candidate_commit_present", "candidate_descends_from_exact_base",
                "changed_paths_within_envelope", "fresh_verification_worktree", "builder_change_gates"}
    checks = report.get("checks")
    worker = report.get("worker_verification")
    if (report.get("packet_id") != packet_id or report.get("head_sha") != head
            or report.get("passed") is not True or not isinstance(checks, list)
            or not all(isinstance(c, dict) and c.get("ok") is True for c in checks)
            or not required <= {c.get("name") for c in checks}
            or not isinstance(worker, list)
            or not any(isinstance(c, dict) and c.get("command") == "python engineering/preflight.py"
                       and c.get("ok") is True and c.get("returncode") == 0 for c in worker)):
        return False
    packet = lane._json(lane.packets / f"{packet_id}.json", {})
    slice_ = packet.get("slice")
    repo = item.get("repository")
    if (packet.get("packet_id") != packet_id or packet.get("repository") != repo
            or not isinstance(slice_, dict) or not isinstance(slice_.get("id"), str)):
        return False
    # Rate-limit remote reads of historical reservations. No timeout grants authority.
    last = item.get("external_revalidation_checked_at")
    if type(last) in (int, float) and 0 <= now - last < 600:
        return False
    try:
        number = int(item["pr"]["number"])
        pr = github.pull_request(repo, number)
        def matches(view):
            return (view.get("number") == number and view.get("state") == "MERGED"
                    and view.get("baseRefName") == "main" and view.get("headRefOid") == head
                    and (view.get("mergeCommit") or {}).get("oid") == merged)
        merged_time = datetime.fromisoformat(str(pr.get("mergedAt") or "").replace("Z", "+00:00"))
        if merged_time.tzinfo is None or merged_time.timestamp() > now:
            item["external_revalidation_checked_at"] = now
            return False
        merged_at = merged_time.astimezone(UTC).isoformat()
        rollup = pr.get("statusCheckRollup")
        if (not matches(pr) or pr.get("isDraft") is not False
                or pr.get("reviewDecision") in {"CHANGES_REQUESTED", "REVIEW_REQUIRED"}
                or (pr.get("author") or {}).get("login") not in github.merger.ALLOWED_AUTHORS
                or not isinstance(rollup, list) or not rollup
                or not all(isinstance(c, dict) and c.get("status") == "COMPLETED"
                           and c.get("conclusion") in github.merger.PASS_CONCLUSIONS for c in rollup)
                or not any(c.get("name") == "Canonical preflight" and c.get("conclusion") == "SUCCESS"
                           for c in rollup)
                or not github.review_settled(repo, number, head, str(pr.get("createdAt")))
                or any(t.get("resolved") is not True for t in github.review_threads(repo, number))
                or not github.merged_tree_matches_main(repo, head, merged)
                or github.pull_request(repo, number) != pr):
            item["external_revalidation_checked_at"] = now
            return False
        if not backlog.record_revalidated_external_merge(
            lane.root, slice_["id"], packet_id=packet_id, head_sha=head, merge_sha=merged, merged_at_utc=merged_at
        ):
            item["external_revalidation_checked_at"] = now
            return False
    except Exception:
        item["external_revalidation_checked_at"] = now
        return False
    item.update(state="MERGED", merged_sha=merged, merged_at_utc=merged_at,
                external_merge_revalidated=True, external_revalidated_at_utc=_now(),
                external_revalidation_checked_at=now)
    item.pop("reason", None)
    return True


def revalidate_changed_head_external_merge(
    lane: ProductLane, github: GitHub, packet_id: str, item: dict[str, Any], *,
    release_sha: str, now: float, authority: Callable[[], Any],
    head_of: Callable[[str], str] = remote_main_head,
) -> bool:
    """Consume only release-bound native evidence for the current owner generation.

    The separate native verifier never releases reservations. The supervisor
    rechecks live GitHub identity, CI, review and current main immediately before
    the exact backlog compare-and-set. No externally merged work gets credit.
    """
    observed = item.get("external_merge_observed")
    if (item.get("state") != "BLOCKED" or item.get("reason") != backlog.EXTERNAL_MERGE_REVALIDATION_REQUIRED
            or not isinstance(observed, dict) or observed.get("head_sha") == item.get("head_sha")
            or item.get("lane") == "godot" or str(item.get("verified_by") or packet_id) != packet_id):
        return False
    try:
        report = lane._json(external_acceptance.receipt_path(lane, packet_id), {})
        if not report:
            return False
        job = item.get("external_native_job") or {}
        if (job.get("state") != "FINISHED" or not job.get("lease_id")
                or report.get("job_lease_id") != job.get("lease_id")
                or report.get("input_sha256") != job.get("input_sha256")
                or report.get("current_main_sha") != job.get("current_main_sha")
                or job.get("release_sha") != release_sha
                or job.get("owner_generation") != report.get("owner_generation")
                or job.get("supervisor_instance_id") != report.get("supervisor_instance_id")):
            return False
        packet = lane._json(lane.packets / f"{packet_id}.json", {})
        handback = lane._json(lane.handbacks / f"{packet_id}.json", {})
        slice_ = packet.get("slice") or {}
        repo, head, merged = item["repository"], observed["head_sha"], observed["merge_sha"]
        current = report.get("current_main_sha")
        if not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha)
                   and sha != "0"*40 for sha in (head, merged, current, release_sha, packet.get("base_sha"))):
            return False
        decision = authority()
        def permitted(d):
            return (getattr(d, "permitted", False) is True
                    and type(getattr(d, "generation", None)) is int
                    and d.generation == report.get("owner_generation")
                    and isinstance(d.supervisor_instance_id, str) and bool(d.supervisor_instance_id)
                    and d.supervisor_instance_id == report.get("supervisor_instance_id"))
        if not permitted(decision):
            return False
        verified_at = datetime.fromisoformat(str(report.get("verified_at_utc") or ""))
        if verified_at.tzinfo is None or not 0 <= now - verified_at.timestamp() <= 86400:
            return False
        count = report.get("example_count")
        if (report.get("schema_version") != 1 or report.get("status") != "NATIVE_ACCEPTANCE_VERIFIED"
                or report.get("release_sha") != release_sha or report.get("packet_id") != packet_id
                or packet.get("packet_id") != packet_id or packet.get("repository") != repo
                or handback.get("packet_id") != packet_id or handback.get("repository") != repo
                or report.get("repository") != repo or report.get("slice_id") != slice_.get("id")
                or not isinstance(slice_.get("id"), str) or report.get("base_sha") != packet.get("base_sha")
                or report.get("reviewed_head_sha") != head or report.get("merge_sha") != merged
                or report.get("verified_checkout_sha") != current
                or report.get("input_sha256") != external_acceptance.binding(packet, handback, item)
                or report.get("native_preflight_verified") is not True
                or report.get("repository_targeted_verified") is not True
                or type(report.get("native_returncode")) is not int or report["native_returncode"] != 0
                or type(count) is not int or not 3 <= count <= 100
                or report.get("owner_examples_verified") != count
                or report.get("reservation_released") is not False or report.get("authority_mutated") is not False
                or not all(isinstance(report.get(k), str) and re.fullmatch(r"[0-9a-f]{64}", report[k])
                           for k in ("contract_sha256", "owner_test_source_sha256"))):
            return False
        # A successful report may be polled repeatedly while remote checks are unavailable.
        last = item.get("external_revalidation_checked_at")
        if type(last) in (int, float) and 0 <= now - last < 600:
            return False
        item["external_revalidation_checked_at"] = now
        number = int(item["pr"]["number"])
        pr = github.pull_request(repo, number)
        when = datetime.fromisoformat(str(pr.get("mergedAt") or "").replace("Z", "+00:00"))
        checks = pr.get("statusCheckRollup")
        if (when.tzinfo is None or when.timestamp() > verified_at.timestamp()
                or pr.get("number") != number or pr.get("state") != "MERGED"
                or pr.get("baseRefName") != "main" or pr.get("headRefOid") != head
                or (pr.get("mergeCommit") or {}).get("oid") != merged
                or pr.get("isDraft") is not False
                or pr.get("reviewDecision") in {"CHANGES_REQUESTED", "REVIEW_REQUIRED"}
                or (pr.get("author") or {}).get("login") not in github.merger.ALLOWED_AUTHORS
                or not isinstance(checks, list) or not checks
                or not all(isinstance(c, dict) and c.get("status") == "COMPLETED"
                           and c.get("conclusion") in github.merger.PASS_CONCLUSIONS for c in checks)
                or not any(c.get("name") == "Canonical preflight" and c.get("conclusion") == "SUCCESS"
                           for c in checks)
                or not github.review_settled(repo, number, head, str(pr.get("createdAt")))
                or any(t.get("resolved") is not True for t in github.review_threads(repo, number))
                or github.pull_request(repo, number) != pr or head_of(repo) != current
                or not permitted(authority())):
            return False
        merged_at = when.astimezone(UTC).isoformat()
        if not backlog.record_revalidated_external_merge(
            lane.root, slice_["id"], packet_id=packet_id, head_sha=head,
            merge_sha=merged, merged_at_utc=merged_at,
        ):
            return False
    except Exception:
        return False  # unreadable evidence never releases the reservation
    item.update(state="MERGED", merged_sha=merged, merged_at_utc=merged_at,
                external_merge_revalidated=True, external_revalidated_at_utc=_now(),
                external_native_verified_main=current, external_native_contract_sha256=report["contract_sha256"])
    item.pop("reason", None)
    return True


def spawn_external_native_verifier(release_repo: Path, release_sha: str, lane: ProductLane,
                                  packet_id: str, lease_state: Path, lease_id: str) -> dict[str, Any]:
    env = {**os.environ, "PYTHONPATH": str(release_repo / "src"), "IRON_GOD_ACCEPTED_SHA": release_sha}
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    lane.reports.mkdir(parents=True, exist_ok=True)
    with (lane.reports / f"{packet_id}-external-native.log").open("ab") as log:
        proc = subprocess.Popen(
            [sys.executable, str(release_repo / "scripts" / "iron_god_external_verify.py"),
             "--state-root", str(lane.state_root), "--packet-id", packet_id,
             "--lease-state", str(lease_state), "--lease-id", lease_id],
            cwd=release_repo, env=env, stdout=log, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, creationflags=flags)
    return {"pid": proc.pid, "host": owner_controller.socket.gethostname(),
            "process_start_fingerprint": owner_controller.process_start_fingerprint(proc.pid)}


def external_native_turn(lane: ProductLane, release_repo: Path, release_sha: str, pool: RuntimeLeasePool,
                         *, may_start: bool, authority: Callable[[], Any],
                         resources: Callable[[], dict[str, Any]],
                         head_of: Callable[[str], str] = remote_main_head,
                         liveness: Callable[[dict], str] = worker_liveness,
                         spawn: Callable[..., dict[str, Any]] = spawn_external_native_verifier) -> dict | None:
    """One bounded recovery job in the existing publication ledger and shared lease.

    Never treat an absent/uncertain process as dead. Persist the launch intent
    before spawning, and retain it on ambiguous failure. A completed process is
    harvested before any other worker may reuse its capacity.
    """
    items = lane.publications()["items"]
    for pid, item in sorted(items.items()):
        job = item.get("external_native_job") or {}
        if job.get("state") not in {"LAUNCH_UNCONFIRMED", "RUNNING"}:
            continue
        identity = job.get("worker") or {}
        if (job.get("state") != "RUNNING" or not identity.get("process_start_fingerprint")
                or not isinstance(job.get("lease_id"), str) or not job["lease_id"]
                or liveness(identity) != "DEAD"):
            return {"status": "EXTERNAL_NATIVE_VERIFICATION_RUNNING_OR_UNCERTAIN", "packet_id": pid}
        pool.release(WORKER_LEASE_ID, job["lease_id"])
        job["state"] = "FINISHED"
        _save_publications(lane, items)
        # Give the publication gate the first opportunity to consume its receipt.
        return None
    if not may_start or pool.state_path is None or getattr(authority(), "permitted", False) is not True:
        return None
    for pid, item in sorted(items.items()):
        observed = item.get("external_merge_observed")
        if (item.get("state") != "BLOCKED" or item.get("reason") != backlog.EXTERNAL_MERGE_REVALIDATION_REQUIRED
                or not isinstance(observed, dict) or observed.get("head_sha") == item.get("head_sha")
                or item.get("lane") == "godot" or str(item.get("verified_by") or pid) != pid):
            continue
        job = item.get("external_native_job") or {}
        # One attempt for each installed release; no blind retry loop on CI,
        # network, scope, or environment failure. Owner may inspect the log.
        if job.get("release_sha") == release_sha:
            continue
        packet = lane._json(lane.packets / f"{pid}.json", {})
        handback = lane._json(lane.handbacks / f"{pid}.json", {})
        if not isinstance(packet.get("slice"), dict) or packet["slice"].get("level") != 1:
            continue
        row = backlog.load_state(lane.root).get("items", {}).get(packet["slice"].get("id"), {})
        if ((row.get("packets") or [None])[-1] != pid
                or row.get("outcome") != backlog.EXTERNAL_MERGE_REVALIDATION_REQUIRED):
            continue
        try:
            current = head_of(item["repository"])
            if not re.fullmatch(r"[0-9a-f]{40}", current) or current == "0"*40:
                continue
            decision = authority()
            if (resources().get("admitted") is not True or getattr(decision, "permitted", False) is not True
                    or type(getattr(decision, "generation", None)) is not int
                    or not getattr(decision, "supervisor_instance_id", None)):
                return None
            lease = pool.acquire(WORKER_LEASE_RUNTIME, WORKER_LEASE_ID, owner_pid=os.getpid())
        except Exception:
            return None
        record = {"state": "LAUNCH_UNCONFIRMED", "lease_id": lease.lease_id,
                  "release_sha": release_sha, "current_main_sha": current,
                  "owner_generation": decision.generation, "supervisor_instance_id": decision.supervisor_instance_id,
                  "input_sha256": external_acceptance.binding(packet, handback, item),
                  "started_at_utc": _now()}
        item["external_native_job"] = record
        try:
            _save_publications(lane, items)
        except Exception:
            pool.release(WORKER_LEASE_ID, lease.lease_id)
            raise
        try:
            identity = spawn(release_repo, release_sha, lane, pid, pool.state_path, lease.lease_id)
            if isinstance(identity, dict) and identity.get("pid") and identity.get("host") and identity.get(
                    "process_start_fingerprint"):
                record.update(state="RUNNING", worker=identity)
                _save_publications(lane, items)
        except Exception:
            # Popen may already have started. Do not release the lease.
            pass
        return {"status": "EXTERNAL_NATIVE_VERIFICATION_STARTED_OR_UNCERTAIN", "packet_id": pid}
    return None


def recover_review_observation(lane: ProductLane, github: GitHub, packet_id: str,
                               item: dict[str, Any]) -> bool:
    """Revisit a false CI absence only when fresh exact-head evidence calls for repair."""
    if (item.get("state") != "BLOCKED" or item.get("reason") != "BLOCKED_NO_CI_REPORTED"
            or not item.get("pr") or item.get("lane") in ("godot", "cpp")):
        return False
    packet = lane._json(lane.packets / f"{packet_id}.json", {})
    slice_id = (packet.get("slice") or {}).get("id")
    if not slice_id:
        return False
    row = backlog.load_state(lane.root).get("items", {}).get(slice_id, {})
    if (row.get("outcome") != "PR_BLOCKED" or (row.get("packets") or [None])[-1] != packet_id):
        return False
    try:
        checks = github.checks(item["repository"], int(item["pr"]["number"]))
        if not checks or ci_verdict(checks, published_at=0, now=0) != "PASS":
            return False
        gate = merge_readiness(lane, github, packet_id, item)
        if gate.status != readiness.REPAIR:
            return False
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.TimeoutExpired):
        return False
    plan = lane._json(lane.handbacks / f"{packet_id}.json", {}).get("plan") or {}
    if (not plan.get("module_path") or not gate.findings
            or any(f.get("path") != plan["module_path"] for f in gate.findings)
            or int(item.get("repair_attempts", 0)) >= MAX_REVIEW_REPAIRS):
        return False
    previous = item.get("reason")
    _request_review_repair(lane, packet_id, item, gate)
    if item.get("state") != "REPAIR_PENDING":
        return False
    item["recovered_ci_observation"] = {"previous_reason": previous, "head_sha": item["head_sha"],
                                        "at_utc": _now()}
    item.pop("reason", None)
    return True


def recover_ci_observation(lane: ProductLane, github: GitHub, packet_id: str,
                           item: dict[str, Any], *, now: float) -> bool:
    """Re-enter normal delivery only when the exact locally verified PR is now green.

    A cancelled or delayed CI run is not a permanent rejection of its code.
    Reopening grants no merge authority and never starts another model attempt.
    Give each exact head at most one renewed review window.
    """
    reasons = {"BLOCKED_CI_FAILED", "BLOCKED_NO_CI_REPORTED", "BLOCKED_CI_TIMEOUT",
               "BLOCKED_CI_OBSERVATION_TIMEOUT"}
    if (item.get("state") != "BLOCKED" or item.get("reason") not in reasons
            or not item.get("pr") or item.get("lane") in {"godot", "cpp"}
            or not isinstance(item.get("branch"), str) or not item["branch"]
            or item.get("external_merge_observed")):
        return False
    head, repo, number = item["head_sha"], item["repository"], item["pr"]["number"]
    prior = item.get("recovered_ci_green") or {}
    if prior.get("head_sha") == head or not _verified(lane, str(item.get("verified_by") or packet_id), head):
        return False
    packet = lane._json(lane.packets / f"{packet_id}.json", {})
    slice_id = (packet.get("slice") or {}).get("id")
    if not slice_id:
        return False
    history = backlog.load_state(lane.root)["items"].get(slice_id, {})
    if history.get("outcome") != "PR_BLOCKED" or (history.get("packets") or [None])[-1] != packet_id:
        return False

    def exact_green(pr: dict) -> bool:
        if continuation_identity_problem(repo, item["branch"], number, head, pr) or pr.get("isDraft") is not False:
            return False
        checks = pr.get("statusCheckRollup")
        return bool(isinstance(checks, list) and checks
                    and all(isinstance(c, dict) and c.get("status") == "COMPLETED"
                            and c.get("conclusion") in {"SUCCESS", "NEUTRAL", "SKIPPED"} for c in checks)
                    and any(c.get("conclusion") == "SUCCESS" for c in checks))
    try:
        if not exact_green(github.pull_request(repo, number)):
            return False
        checks = github.checks(repo, number)
        if ci_verdict(checks, published_at=now, now=now) != "PASS":
            return False
        if not exact_green(github.pull_request(repo, number)):
            return False
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, subprocess.TimeoutExpired):
        return False
    # Existing backlog claim and independently verified head stay unchanged.
    current = backlog.load_state(lane.root)["items"].get(slice_id, {})
    if current != history:
        return False
    item["recovered_ci_green"] = {"head_sha": head, "previous_reason": item["reason"],
                                  "previous_published_at": item.get("published_at"), "at_utc": _now()}
    item.update(state="AWAITING_CI", published_at=now)
    item.pop("reason", None)
    return True


def advance_publications(lane: ProductLane, release_repo: Path, *, github: GitHub, memory_root: Path | None,
                         now: Callable[[], float] = time.time, merge: str = "auto",
                         release_sha: str | None = None,
                         authority: Callable[[], Any] | None = None) -> list[dict[str, Any]]:
    """Move every open publication one step: push+PR, then CI, then squash merge (authority already checked).

    With ``merge="review"`` a green pull request waits for the owner on GitHub instead of being merged.
    """
    items = lane.publications()["items"]
    events = []
    for packet_id, item in sorted(items.items()):
        if item["state"] in checkpoints.STATES:
            continue  # incomplete drafts cannot enter CI acceptance, repair or merge paths
        if item["state"] not in PUBLICATION_OPEN:
            if merge == "auto" and recover_review_observation(lane, github, packet_id, item):
                _save_publications(lane, items)
                events.append({"packet_id": packet_id, "state": item["state"],
                               "reason": "RECOVERED_EXACT_HEAD_REVIEW_OBSERVATION"})
                continue
            if recover_ci_observation(lane, github, packet_id, item, now=now()):
                _save_publications(lane, items)
                events.append({"packet_id": packet_id, "state": item["state"],
                               "reason": "RECOVERED_EXACT_HEAD_CI_GREEN"})
                continue
            observed = reconcile_terminal_publication(lane, github, packet_id, item)
            before = item.get("external_revalidation_checked_at")
            accepted = revalidate_same_head_external_merge(lane, github, packet_id, item, now=now())
            if not accepted and release_sha is not None and authority is not None:
                accepted = revalidate_changed_head_external_merge(
                    lane, github, packet_id, item, release_sha=release_sha, now=now(), authority=authority)
            if observed or accepted or item.get("external_revalidation_checked_at") != before:
                _save_publications(lane, items)
                events.append({"packet_id": packet_id, "state": item["state"], "reason": item.get("reason")})
            continue
        repo = item["repository"]
        try:
            if item["state"] == "PUBLISH_PENDING" and item.get("pr"):
                # A verified review repair: fast-forward the same pull request (never forced), then fresh CI.
                github.push(lane.clone(repo), item["branch"], item["head_sha"])
                item.update(state="AWAITING_CI", published_at=now())
                working_memory.record(lane.state_root, repo, "REVIEW_REPAIR_PUSHED", packet_id=packet_id,
                                      pr={**item["pr"], "state": "AWAITING_CI"})
            elif item["state"] == "PUBLISH_PENDING":
                github.push(lane.clone(repo), item["branch"], item["head_sha"])
                pr = github.open_pr(repo, item["branch"], item["title"], item["body"])
                item.update(state="AWAITING_CI", pr=pr, published_at=now())
                working_memory.record(lane.state_root, repo, "PULL_REQUEST_OPENED", packet_id=packet_id,
                                      pr={"number": pr["number"], "state": "AWAITING_CI", "url": pr["url"]})
            else:
                # A failed read is not a failed check. Keep the existing reservation
                # and retry observation within the original CI deadline. Never apply
                # this recovery to a push, merge, or thread-resolution mutation.
                try:
                    observed_checks = github.checks(repo, item["pr"]["number"])
                    if not isinstance(observed_checks, list) or any(
                            not isinstance(check, dict) for check in observed_checks):
                        raise ValueError("PR_CHECKS_MALFORMED")
                except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
                    item["ci_observation_error"] = {"class": type(exc).__name__, "at_utc": _now()}
                    if now() - item["published_at"] <= CI_TOTAL_SECONDS:
                        events.append({"packet_id": packet_id, "state": item["state"],
                                       "reason": "CI_OBSERVATION_UNAVAILABLE"})
                        _save_publications(lane, items)
                        continue
                    verdict = "BLOCKED_CI_OBSERVATION_TIMEOUT"
                else:
                    item.pop("ci_observation_error", None)
                    verdict = ci_verdict(observed_checks, published_at=item["published_at"], now=now())
                if verdict == "PASS" and merge == "review":
                    item.update(state="AWAITING_OWNER_REVIEW", ci_passed_at_utc=_now())
                    working_memory.record(lane.state_root, repo, "AWAITING_OWNER_REVIEW", packet_id=packet_id,
                                          outcome="CI_GREEN_AWAITING_OWNER",
                                          pr={**item["pr"], "state": "CI_GREEN_AWAITING_OWNER"})
                elif verdict == "PASS":
                    gate = merge_readiness(lane, github, packet_id, item)
                    item["readiness"] = {"status": gate.status, "reason": gate.reason, "at_utc": _now()}
                    if gate.status == readiness.MERGE:
                        # Review findings and the PR head can change after the first gate.
                        # Refresh immediately before executing the irreversible merge.
                        fresh = merge_readiness(lane, github, packet_id, item)
                        item["readiness"] = {"status": fresh.status, "reason": fresh.reason, "at_utc": _now()}
                        if fresh.status == readiness.REPAIR:
                            _request_review_repair(lane, packet_id, item, fresh)
                        elif fresh.status != readiness.MERGE:
                            raise RuntimeError("MERGE_READINESS_CHANGED: " + fresh.reason)
                        else:
                            merged_sha = github.merge(repo, item["pr"]["number"], item["head_sha"])
                            item.update(state="MERGED", merged_sha=merged_sha, merged_at_utc=_now())
                            packet = json.loads((lane.packets / f"{packet_id}.json").read_text(encoding="utf-8"))
                            record_product_memory(release_repo, packet, note=item.get("note", ""),
                                                  memory_root=memory_root, pr={**item["pr"], "merged_sha": merged_sha})
                            working_memory.record(lane.state_root, repo, "MERGED", packet_id=packet_id,
                                                  outcome="MERGED", pr={**item["pr"], "state": "MERGED"})
                            _record_slice_outcome(lane, packet_id, "MERGED")
                            slice_id = (packet.get("slice") or {}).get("id")
                            if slice_id:
                                # Bind the existing publication to the exact admitted slice and
                                # independently verified head. The read-only observer also checks
                                # the original packet, verification file and backlog receipt.
                                item["autonomous_delivery_receipt"] = {
                                    "packet_id": packet_id, "repository": repo, "slice_id": slice_id,
                                    "base_sha": packet["base_sha"], "head_sha": item["head_sha"],
                                    "merge_sha": merged_sha, "pr_number": item["pr"]["number"],
                                    "verification_id": str(item.get("verified_by") or packet_id),
                                    "merged_at_utc": item["merged_at_utc"],
                                    "source": "EXACT_HEAD_AUTONOMOUS_MERGE",
                                }
                    elif gate.status == readiness.REPAIR:
                        _request_review_repair(lane, packet_id, item, gate)
                    elif gate.status == readiness.RESOLVE:
                        # New review feedback can arrive after the first snapshot, before a resolution.
                        # Read the current head and comments again immediately before mutating threads.
                        # Never clear a thread whose latest review now demands another repair.
                        fresh = merge_readiness(lane, github, packet_id, item)
                        item["readiness"] = {"status": fresh.status, "reason": fresh.reason, "at_utc": _now()}
                        expected_threads = {str(row["thread_id"]) for row in gate.findings}
                        fresh_threads = {str(row["thread_id"]) for row in fresh.findings}
                        if fresh.status == readiness.REPAIR:
                            _request_review_repair(lane, packet_id, item, fresh)
                        elif fresh.status != readiness.RESOLVE or fresh_threads != expected_threads:
                            raise RuntimeError("REVIEW_RESOLUTION_STATE_CHANGED: fresh review evidence required")
                        else:
                            for row in fresh.findings:
                                github.resolve_thread(str(row["thread_id"]))
                            item.setdefault("resolved_threads", []).extend(row["thread_id"] for row in fresh.findings)
                            working_memory.record(lane.state_root, repo, "REVIEW_THREADS_RESOLVED", packet_id=packet_id,
                                                  detail=f"{len(fresh.findings)} repaired finding(s) resolved",
                                                  pr={**item["pr"], "state": "AWAITING_MERGE_STATE"})
                    elif gate.status == readiness.WAIT and now() - item["published_at"] <= CI_TOTAL_SECONDS:
                        pass  # review still settling or GitHub still computing mergeability
                    else:
                        reason = ("MERGE_READINESS_TIMEOUT: " + gate.reason if gate.status == readiness.WAIT
                                  else gate.reason)
                        item.update(state="BLOCKED", reason=reason)
                        _record_slice_outcome(lane, packet_id, "PR_BLOCKED")
                        working_memory.record(lane.state_root, repo, "MERGE_READINESS_BLOCKED", packet_id=packet_id,
                                              outcome="BLOCKED",
                                              blocker=f"{reason} on pull request #{item['pr']['number']}",
                                              pr={**item["pr"], "state": "OPEN_BLOCKED"})
                elif verdict != "WAIT":
                    item.update(state="BLOCKED", reason=verdict)
                    _record_slice_outcome(lane, packet_id, "PR_BLOCKED")
                    working_memory.record(lane.state_root, repo, verdict, packet_id=packet_id, outcome="BLOCKED",
                                          blocker=f"{verdict} on pull request #{item['pr']['number']}",
                                          pr={**item["pr"], "state": "OPEN_BLOCKED"})
        except Exception as exc:  # A GitHub failure blocks this publication only; it never crashes the lane.
            item.update(state="BLOCKED", reason=f"{type(exc).__name__}: {str(exc)[:300]}")
            _record_slice_outcome(lane, packet_id, "PR_BLOCKED")
            working_memory.record(lane.state_root, repo, "PUBLICATION_FAILED", packet_id=packet_id,
                                  outcome="BLOCKED", blocker=item["reason"])
        events.append({"packet_id": packet_id, "state": item["state"], "reason": item.get("reason")})
        _save_publications(lane, items)
    in_flight = [f"{pid}: {it['state']}" + (f" PR #{it['pr']['number']}" if it.get("pr") else "")
                 for pid, it in sorted(items.items()) if it.get("state") in PUBLICATION_OPEN]
    execution_status.note(execution_status.execution_dir(lane.root), "delivery",
                          phase="DELIVERING" if in_flight else "IDLE", detail="; ".join(in_flight)[:300])
    return events


def _checkpoint_identity(lane: ProductLane, packet: dict, active: dict, handback: dict) -> dict | None:
    """An incomplete checkpoint is evidence, not acceptance or a new execution grant."""
    pid = slots.packet_key(active["packet_id"])
    head = active.get("verification_head")
    item = packet.get("slice") or {}
    verification = handback.get("verification") or []
    native = verification[-1] if isinstance(verification, list) and verification else None
    from .iron_god_checkpoint_evidence import early_failure
    early = early_failure(packet, handback, head)
    native_failed = (handback.get("summary") == "canonical preflight failed"
        and isinstance(native, dict) and native.get("command") == "python engineering/preflight.py"
        and native.get("ok") is False and type(native.get("returncode")) is int
        and native["returncode"] != 0 and native.get("head_sha") == head)
    if (active.get("development_slot") is not True or active.get("launch_state") != "SPAWN_CONFIRMED"
            or not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head)
            or packet.get("repair") or (item.get("direct") and item["direct"].get("evidence_retry") is not True)
            or not item.get("id") or item["id"] != active.get("task_id")
            or handback.get("status") != "FAIL" or not (early or native_failed)
            or handback.get("head_sha") != head or handback.get("repository") != packet.get("repository")
            or handback.get("branch") != packet.get("branch") or handback.get("probe_id") != pid):
        return None
    if slots.worker_reservation(lane.root, packet) != active:
        return None
    ready = slots.ready_receipt(lane.root, pid)
    if ready is None or not slots.matching_receipt(ready, active) or ready["head_sha"] != head:
        return None
    criteria = packet["planning"]["acceptance_criteria"]
    if not isinstance(criteria, list) or not criteria or not all(isinstance(c, str) and c for c in criteria):
        return None
    return {**({"failure_stage": "SLICE_TESTS", "failure_returncode": native["returncode"]} if early else {}),
            "schema_version": 1, "kind": "INCOMPLETE_IMPLEMENTATION", "packet_id": pid,
            "repository": packet["repository"], "slice_id": item["id"], "roadmap_ref": item["roadmap_ref"],
            "base_sha": packet["base_sha"], "head_sha": head, "branch": packet["branch"],
            "lease_id": active["lease_id"], "worker": active["worker"],
            "reserved_paths": active["reserved_paths"], "remaining_criteria": criteria,
            "preflight_returncode": None if early else native["returncode"], "preflight_passed": False,
            "ref": f"refs/iron-god/checkpoints/{pid.lower()}",
            "handback": f"local://iron-god-products/{pid}/handback",
            "completion_verified": False, "published": False}


def _checkpoint_path(lane: ProductLane, pid: str) -> Path:
    return lane.reports / (slots.packet_key(pid) + "-checkpoint.json")


def preserve_incomplete_checkpoint(lane: ProductLane, packet: dict, active: dict, handback: dict,
                                   gates: Callable, authority_check: Callable) -> dict | None:
    """Pin independently scope-checked committed progress before releasing its slot.

    Failed tests are not a merge or a publication grant. Only an exact,
    clean, committed candidate with a genuine failed native run is retained.
    Uncommitted or out-of-scope work follows the existing failure path.
    """
    row = _checkpoint_identity(lane, packet, active, handback)
    if row is None:
        return None
    clone = lane.clone(row["repository"])
    head = row["head_sha"]
    tree = Path(packet["worktree"])
    branch = _git(clone, "rev-parse", "--verify", "refs/heads/" + row["branch"])
    current = _git(tree, "rev-parse", "HEAD")
    clean = _git(tree, "status", "--porcelain", "--untracked-files=all")
    if (branch.returncode or branch.stdout.strip() != head or current.returncode or current.stdout.strip() != head
            or clean.returncode or clean.stdout.strip()):
        return None
    def checkpoint_gates(ws: Path, base: str, paths: list[str]) -> str | None:
        from .iron_god_checkpoint_evidence import directed_scope_problem
        scope_problem = directed_scope_problem(ws, base, packet)
        if scope_problem:
            return scope_problem
        if row.get("failure_stage") == "SLICE_TESTS" and not packet["slice"].get("direct"):
            # Re-derive the literal oracle from the original admitted packet in the detached verifier.
            # Do not trust the worker's own plan or a digest supplied by that worker.
            from scripts.iron_god_product_worker import PlanRejected, render_tests, validate_plan
            try:
                plan = validate_plan(packet["slice"]["build"], ws, base, packet)
                test = ws / plan["test_path"]
                if (set(paths) != {plan["module_path"], plan["test_path"]} or not test.is_file()
                        or test.is_symlink() or test.read_text(encoding="utf-8") != render_tests(plan)):
                    return "CHECKPOINT_APPROVED_ORACLE_MISMATCH"
            except (OSError, ValueError, TypeError, KeyError, PlanRejected):
                return "CHECKPOINT_APPROVED_ORACLE_UNVERIFIED"
        return gates(ws, base, paths)

    passed, checks = supervisor_recheck(lane, packet, head, checkpoint_gates)
    if not passed:
        return None
    if not slots.same_authority(authority_check(), active["slot_proof"]):
        return None
    row["failed_source_fingerprint"] = _failed_checkpoint_source(packet, handback)
    path = _checkpoint_path(lane, row["packet_id"])
    if path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(previous, dict) or any(previous.get(k) != v for k, v in row.items())
                or not _checkpoint_checks_valid(previous.get("scope_checks"))):
            raise ValueError("INCOMPLETE_CHECKPOINT_HISTORY_CONFLICT")
        # Evidence details (e.g. worktree creation output) can differ on replay.
        # Preserve the original report rather than rewriting its history.
        row = previous
    else:
        row["scope_checks"] = checks
    # CAS creation preserves any prior candidate and permits exact crash replay.
    pinned = _git(clone, "update-ref", row["ref"], head, "0" * 40)
    if pinned.returncode:
        existing = _git(clone, "rev-parse", "--verify", row["ref"])
        if existing.returncode or existing.stdout.strip() != head:
            raise ValueError("INCOMPLETE_CHECKPOINT_REF_CONFLICT")
    if not path.exists():
        atomic_json(path, row)
    return row


def _checkpoint_checks_valid(checks: Any) -> bool:
    return (isinstance(checks, list) and bool(checks)
            and all(isinstance(c, dict) and c.get("ok") is True for c in checks)
            and {c.get("name") for c in checks} >= {"candidate_commit_present", "candidate_descends_from_exact_base",
                "changed_paths_within_envelope", "fresh_verification_worktree", "builder_change_gates"})


def _recover_checkpoint_release(lane: ProductLane, active: dict, record: dict) -> bool:
    """Finish a crashed harvest only with the existing terminal packet and exact pin.

    No worker is launched and no failed slice becomes complete. The caller has
    already independently established that the old worker is dead.
    """
    pid = slots.packet_key(active["packet_id"])
    if record.get("state") != "BLOCKED" or record.get("worker_status") != "FAIL":
        return False
    path = _checkpoint_path(lane, pid)
    if not path.is_file():
        return False
    packet = json.loads((lane.packets / f"{pid}.json").read_text(encoding="utf-8"))
    handback = json.loads((lane.handbacks / f"{pid}.json").read_text(encoding="utf-8"))
    row = json.loads(path.read_text(encoding="utf-8"))
    expected = _checkpoint_identity(lane, packet, active, handback)
    if (expected is None or not isinstance(row, dict) or any(row.get(k) != v for k, v in expected.items())
            or record.get("exact_head_sha") != row.get("head_sha")):
        return False
    fingerprint = row.get("failed_source_fingerprint")
    if (not _checkpoint_checks_valid(row.get("scope_checks"))
            or (fingerprint is not None and (not isinstance(fingerprint, str)
                or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None))):
        return False
    pinned = _git(lane.clone(row["repository"]), "rev-parse", "--verify", row["ref"])
    if pinned.returncode or pinned.stdout.strip() != row["head_sha"]:
        return False
    state = backlog.load_state(lane.root).get("items", {}).get(row["slice_id"], {})
    if (state.get("packets") or [None])[-1] != pid:
        return False
    # Reproduce the original failure accounting if the crash preceded it.
    failure_outcome = "FAIL: SLICE_TESTS_FAILED" if row.get("failure_stage") == "SLICE_TESTS" else "FAIL: canonical preflight failed"
    if state.get("outcome") == "DISPATCHED":
        backlog.record_item(lane.root, row["slice_id"], packet_id=pid,
                            outcome=failure_outcome, failed_source_fingerprint=fingerprint)
    elif state.get("outcome") != failure_outcome:
        return False
    return True


def _failed_checkpoint_source(packet: dict, handback: dict) -> str | None:
    if handback.get("status") != "FAIL" or not handback.get("changed_paths"):
        return None
    from .iron_god_failed_source import read_candidate_sources, source_fingerprint
    try:
        return source_fingerprint(read_candidate_sources(Path(packet["worktree"]), handback["changed_paths"]))
    except (OSError, ValueError, TypeError, KeyError):
        return None


def harvest(lane: ProductLane, release_repo: Path, ledger: dict[str, Any], active: dict[str, Any], *,
            gates: Callable[[Path, str, list[str]], str | None],
            slot_path: Path | None = None, authority_check: Callable | None = None,
            liveness: Callable | None = None) -> dict[str, Any]:
    packet_id = active["packet_id"]
    packet = json.loads((lane.packets / f"{packet_id}.json").read_text(encoding="utf-8"))
    repo = packet["repository"]
    interruption = None
    try:
        handback = json.loads((lane.handbacks / f"{packet_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        # The existing synthetic missing-handback result remains explicitly environmental.
        # Only an actually absent report (not a corrupt one), a confirmed-dead worker,
        # and the current owner generation may yield a recoverable supervisor snapshot.
        if isinstance(exc, FileNotFoundError) and authority_check is not None and liveness is not None:
            interruption = interrupted.preserve(lane, packet, active, gates=gates,
                                                authorized=authority_check, dead=liveness)
        handback = {"project": packet["project"], "repository": repo, "branch": packet["branch"],
                    "head_sha": packet["base_sha"], "probe_id": packet_id, "pattern_id": "iron-god-product-turn",
                    "evidence_ref": f"local://iron-god-products/{packet_id}/missing-handback", "observed_at": _now(),
                    "status": "ENVIRONMENT_FAILURE", "summary": "WORKER_EXITED_WITHOUT_HANDBACK"}
        if interruption is not None:
            handback.update(head_sha=interruption["head_sha"], evidence_ref=interruption["handback"],
                            supervisor_snapshot=True, verification=[])
    note = str(handback.get("note") or "")
    current = ledger
    if current["packets"][packet_id]["state"] == "DISPATCHED":
        current = transition_packet(current, packet_id, state="IMPLEMENTING")
    worker_result = {k: v for k, v in handback.items() if k in CANON_HANDBACK_FIELDS}  # diagnostics stay in reports
    atomic_json(lane.reports / f"{packet_id}-handback-diagnostics.json",
                {k: v for k, v in handback.items() if k not in CANON_HANDBACK_FIELDS})
    slice_plan = handback.get("plan") or {}
    atomic_json(lane.reports / f"{packet_id}-transcript.json", {"tail": str(handback.get("transcript_tail", ""))})
    current = record_worker_result(current, packet_id, worker_result)
    outcome: dict[str, Any] = {"packet_id": packet_id, "repository": repo, "worker_status": handback["status"],
                               "worker_summary": handback.get("summary"), "head_sha": handback["head_sha"]}
    if handback["status"] == "PASS":
        head = handback["head_sha"]
        current = transition_packet(current, packet_id, state="PREFLIGHT_UNVERIFIED", exact_head_sha=head,
                                    evidence_ref=f"local://iron-god-products/{packet_id}/handback")
        passed, checks = (checkpoints.recheck_continuation(lane, packet, head, gates)
                          if packet.get("continuation") else supervisor_recheck(lane, packet, head, gates))
        if active.get("development_slot") is True:
            exact = slot_path is not None and head == active.get("verification_head")
            evidence = handback.get("verification") or []
            native = evidence[-1] if isinstance(evidence, list) and evidence else None
            clean = (isinstance(native, dict) and native.get("ok") is True
                     and type(native.get("returncode")) is int and native["returncode"] == 0
                     and native.get("head_sha") == head
                     and native.get("command") == "python engineering/preflight.py")
            checks += [{"name": "reserved_verification_head", "ok": exact, "detail": str(head)},
                       {"name": "exact_head_native_preflight", "ok": clean, "detail": str(head)}]
            passed = passed and exact and clean
        atomic_json(lane.reports / f"{packet_id}-verification.json",
                    {"packet_id": packet_id, "head_sha": head, "passed": passed, "checks": checks,
                     "worker_verification": handback.get("verification", []), "verified_at_utc": _now()})
        current = record_independent_verification(current, packet_id, verified_head_sha=head, passed=passed,
                                                   checks=checks,
                                                   evidence_ref=f"local://iron-god-products/{packet_id}/verification")
        outcome.update(verification_passed=passed, failed_checks=[c["name"] for c in checks if not c["ok"]])
        if passed:
            ref = f"refs/iron-god/accepted/{packet_id.lower()}"
            if slot_path is not None:
                if authority_check is None or not slots.same_authority(authority_check(), active["slot_proof"]):
                    return _report(lane, {"status": "WAITING_FOR_OWNER_AUTHORITY", "packet_id": packet_id})
                update = _git(lane.clone(repo), "update-ref", ref, head, "0" * 40)
                if update.returncode:
                    # If a crash followed the same protected update, revalidate its exact ref.
                    prior = _git(lane.clone(repo), "rev-parse", "--verify", ref)
                    if prior.returncode or prior.stdout.strip() != head:
                        return _report(lane, {"status": "PRODUCT_ACCEPTED_REF_UNVERIFIED", "packet_id": packet_id})
            else:
                _git(lane.clone(repo), "update-ref", ref, head)
            current = accept_locally(current, packet_id, accepted_ref=ref, accepted_sha=head,
                                     evidence_ref=f"local://iron-god-products/{packet_id}/verification")
        if passed and packet.get("continuation"):
            outcome["status"] = "ACCEPTED_LOCAL"
        elif passed and packet.get("repair"):
            # The repaired head replaces the pull request's verified head; its findings are now repaired.
            items = lane.publications()["items"]
            pub = items[packet["repair"]["publication"]]
            pub.update(state="PUBLISH_PENDING", head_sha=head, verified_by=packet_id,
                       repaired_threads=sorted({*pub.get("repaired_threads", []),
                                                *(str(f["thread_id"]) for f in packet["repair"]["findings"])}))
            pub.pop("findings", None)
            _save_publications(lane, items)
            outcome["status"] = "REPAIR_ACCEPTED"
        elif passed:
            items = lane.publications()["items"]
            item = packet.get("slice")
            roadmap = (f"Backlog item: {item['id']} ({item['title']})\nRoadmap: {item['roadmap_ref']}\n"
                       f"Addresses: {item['addresses']}\nWhy: {item['why']}\nConsumer: {item['consumer']}\n\n"
                       if item else "")
            items[packet_id] = {
                "repository": repo, "branch": packet["branch"], "head_sha": head, "state": "PUBLISH_PENDING",
                "note": note,
                "title": (f"Iron God [{item['id']}]: {item['title']}"[:120] if item else
                          f"Iron God: add {slice_plan['function_name']} to {slice_plan['module_path']}"
                          if slice_plan.get("function_name") else f"Iron God: {(note or 'autonomous slice')[:90]}"),
                "body": ("Autonomous Iron God product turn " + packet_id + ".\n\n" + roadmap +
                         f"Base: origin/main {packet['base_sha']}\nHead: {head}\n\n"
                         f"Slice: {slice_plan.get('objective', '(none)')}\n"
                         f"Files: {', '.join(handback.get('changed_paths', []))}\n"
                         + "".join(f"Example corrected by independent re-derivation: {c['call']} returns {c['now']} "
                                   f"(plan said {c['was']})\n" for c in handback.get("adjudicated_examples", []))
                         +
                         f"Worker note: {note or '(none)'}\n\n"
                         "Local Ollama/Aider produced the change inside the turn's scope envelope; the worker ran "
                         "the canonical preflight at the exact head and the supervisor re-checked scope and change "
                         "gates. Iron God merges only after every CI check on this pull request passes."),
            }
            _save_publications(lane, items)
            outcome["status"] = "ACCEPTED_LOCAL"
        else:
            outcome["status"] = "BLOCKED"
    else:
        outcome["status"] = current["packets"][packet_id]["state"]
    checkpoint = interruption
    if interruption is not None:
        outcome["checkpoint"] = {"head_sha": interruption["head_sha"], "ref": interruption["ref"],
                                 "remaining_criteria": interruption["remaining_criteria"], "failure_stage": "INTERRUPTED"}
    if packet.get("continuation"):
        checkpoints.stage_resume(lane, packet, active, handback, accepted=outcome["status"] == "ACCEPTED_LOCAL",
                                 gates=gates, authority_check=authority_check, slot_path=slot_path,
                                 interruption=interruption)
    elif slot_path is not None and authority_check is not None and handback["status"] == "FAIL":
        checkpoint = preserve_incomplete_checkpoint(lane, packet, active, handback, gates, authority_check)
        if checkpoint is not None:
            outcome["checkpoint"] = {"head_sha": checkpoint["head_sha"], "ref": checkpoint["ref"],
                                     "remaining_criteria": checkpoint["remaining_criteria"]}
    if packet.get("repair") and outcome["status"] != "REPAIR_ACCEPTED":
        # Bounded: another directed attempt while the budget lasts, then the pull request is blocked
        # with the findings and the failed attempts on record (never the same unbounded retry).
        items = lane.publications()["items"]
        pub = items[packet["repair"]["publication"]]
        if int(pub.get("repair_attempts", 0)) < MAX_REVIEW_REPAIRS:
            pub.update(state="REPAIR_PENDING")
        else:
            pub.update(state="BLOCKED", reason=f"REVIEW_REPAIR_EXHAUSTED: last attempt {handback['status']}: "
                                               f"{str(handback.get('summary', ''))[:200]}")
            _record_slice_outcome(lane, packet["repair"]["publication"], "PR_BLOCKED")
        _save_publications(lane, items)
    lane.save(current, ledger)
    if packet.get("slice"):
        summary = str(handback.get("summary", ""))
        result = (outcome["status"] if outcome["status"] == "ACCEPTED_LOCAL" else "SUPERVISOR_RECHECK_FAILED"
                  if handback["status"] == "PASS" else summary[:200] if summary.startswith(backlog.EXTERNAL)
                  else f"{handback['status']}: {summary}"[:200])
        failed_source_fingerprint = (checkpoint["failed_source_fingerprint"] if checkpoint is not None
                                     else _failed_checkpoint_source(packet, handback))
        backlog.record_item(lane.root, packet["slice"]["id"], packet_id=packet_id, outcome=result,
                            failed_source_fingerprint=failed_source_fingerprint)
    try:  # observed facts for planners; a memory failure never affects the lane
        recorded = result if packet.get("slice") else str(outcome["status"])
        development_memory.record_attempt(lane.root, packet, handback, recorded)
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError):
        pass
    tried =(f"{slice_plan['function_name']} in {slice_plan['module_path']}" if slice_plan.get("function_name")
             else None)
    working_memory.record(lane.state_root, repo, "TURN_" + outcome["status"], packet_id=packet_id,
                          outcome=outcome["status"], note=note, attempt=tried,
                          blocker=None if outcome["status"] == "ACCEPTED_LOCAL" else
                          f"{handback['status']}: {handback.get('summary', '')}", active=None)
    (slot_path or lane.active_path).unlink(missing_ok=True)
    if slot_path is not None:
        (lane.root / "verification-ready" / (packet_id + ".json")).unlink(missing_ok=True)
    return _report(lane, outcome)


def move_to_verification(lane: ProductLane, active: dict, pool: RuntimeLeasePool) -> bool:
    """Move the same reservation atomically; no gap in ownership of the worktree."""
    if active.get("development_slot") is not True:
        return False
    receipt = slots.ready_receipt(lane.root, active["packet_id"])
    if receipt is None:
        return False
    if not slots.matching_receipt(receipt, active):
        raise ValueError("PRODUCT_VERIFICATION_RECEIPT_MISMATCH")
    head = receipt["head_sha"]
    clone = lane.clone(active["repository"])
    branch = _git(clone, "rev-parse", "--verify", "refs/heads/" + active["branch"])
    ancestor = _git(clone, "merge-base", "--is-ancestor", active["base_sha"], head)
    if branch.returncode or branch.stdout.strip() != head or ancestor.returncode:
        raise ValueError("PRODUCT_VERIFICATION_GIT_IDENTITY_MISMATCH")
    path = lane.root / "verifying" / (slots.packet_key(active["packet_id"]) + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise ValueError("PRODUCT_VERIFICATION_SLOT_ALREADY_EXISTS")
    atomic_json(lane.active_path, {**active, "verification_head": head})
    try:
        os.replace(lane.active_path, path)
    except PermissionError:
        # Windows may hold an open non-share-delete handle while the worker
        # reads its own fence. Keep the prior record and retry next pass.
        return False
    _release(pool, active)
    return True


def recover_unstarted_coding(lane: ProductLane, path: Path, row: dict, pool: RuntimeLeasePool) -> bool:
    """Retire a proven pre-spawn reservation, never an ambiguous Popen intent.

    The resident is the sole writer. No model invocation can precede arm_spawn;
    older records without the explicit false marker are intentionally excluded.
    Replay terminal accounting before dropping the generation-fenced claim.
    """
    pid = row["packet_id"]
    if (row.get("spawn_intent") is not False or row.get("worker") is not None
            or row.get("launch_state") != "SPAWN_UNCONFIRMED" or slots._read(path) != row
            or slots.ready_receipt(lane.root, pid) is not None or (lane.handbacks / (pid + ".json")).exists()):
        return False
    packet = slots._read(lane.packets / (pid + ".json"))
    if packet is None or slots.worker_reservation(lane.root, packet) != row:
        return False
    ledger = lane.ledger()
    record = ledger["packets"].get(pid)
    if record is not None and (any(record.get(k) != row.get(k) for k in ("packet_id", "repository", "base_sha", "branch"))
            or record.get("state") not in {"DISPATCHED", "CANCELLED"}):
        return False
    task_id = row.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        return False
    prior = backlog.load_state(lane.root).get("items", {}).get(task_id, {})
    packets = prior.get("packets", [])
    if not isinstance(packets, list):
        return False
    outcome = "ENVIRONMENT_FAILURE: CODING_PRESPAWN_INTERRUPTED"
    if pid in packets and (packets[-1] != pid or prior.get("outcome") not in {"DISPATCHED", outcome}):
        return False
    if record is not None and record["state"] == "DISPATCHED":
        lane.save(transition_packet(ledger, pid, state="CANCELLED", evidence_ref="coding:proven-not-spawned"), ledger)
    if pid in packets:
        refunded = backlog.record_item(lane.root, task_id, packet_id=pid, outcome=outcome)
        if refunded.get("outcome") != outcome or (refunded.get("packets") or [None])[-1] != pid:
            return False
    pool.release(row["lease_worker_id"], row["lease_id"])
    path.unlink()
    return True


def recover_unreserved_coding_leases(lane: ProductLane, pool: RuntimeLeasePool) -> list[dict]:
    """Recover only the acquisition-before-reservation crash window.

    Called by the sole resident writer, never by generic stale-owner cleanup.
    A child cannot launch until reservation, ledger, backlog and arm intent
    exist. Any evidence that issuance progressed beyond that boundary retains
    the exact lease until normal packet reconciliation settles it.
    """
    coding_rows = coding.records(lane.root)
    verification_rows = slots.verification_slots(lane.root)
    held = {r["packet_id"] for _, r in [*coding_rows, *verification_rows]}
    legacy = slots._read(lane.active_path)
    if legacy is not None:
        held.add(legacy["packet_id"])
    ledger = lane.ledger()["packets"]
    state = backlog.load_state(lane.root)
    issued = {pid for item in state.get("items", {}).values() for pid in item.get("packets", [])}
    events = []
    prefix = coding.worker_id("x")[:-1]
    for lease in pool.snapshot()["leases"]:
        worker_id = lease["worker_id"]
        if not worker_id.startswith(prefix):
            continue
        pid = slots.packet_key(worker_id[len(prefix):])
        if lease["runtime_id"] != coding.RUNTIME or pid in held:
            continue
        if (pid in ledger or pid in issued or slots.ready_receipt(lane.root, pid) is not None
                or coding.startup_path(lane.root, pid).exists() or (lane.handbacks / (pid + ".json")).exists()):
            events.append({"status": "CODING_ORPHAN_ISSUANCE_UNVERIFIED", "packet_id": pid})
            continue
        packet = slots._read(lane.packets / (pid + ".json"))
        if packet is not None:
            proof = packet.get("development_slot") or {}
            if (packet.get("packet_id") != pid or proof.get("lease_worker_id") != worker_id
                    or proof.get("lease_id") != lease["lease_id"]):
                events.append({"status": "CODING_ORPHAN_IDENTITY_UNVERIFIED", "packet_id": pid})
                continue
        if pool.release(worker_id, lease["lease_id"]):
            events.append({"status": "CODING_UNRESERVED_LEASE_RECOVERED", "packet_id": pid})
    return events


def reconcile_coding_slots(lane: ProductLane, release_repo: Path, pool: RuntimeLeasePool,
                           *, permitted: bool, stop: Callable, gates: Callable,
                           liveness: Callable[[dict], str], authority_check: Callable) -> list[dict]:
    """Reconcile every packet-addressed coding claim using existing harvest.

    This is the migration's read/drain phase. Never dispatch here. Preserve
    ambiguous launches, liveness, or terminal history instead of freeing them.
    One uncertain worker does not prevent independent claims from being observed.
    """
    events = []
    for path, row in coding.records(lane.root):
        pid = row["packet_id"]
        def note(status: str, **extra):
            events.append({"status": status, "packet_id": pid, "repository": row["repository"], **extra})
        try:
            if row.get("spawn_intent") is False:
                if recover_unstarted_coding(lane, path, row, pool):
                    note("CODING_PRESPAWN_RECOVERED", worktree_preserved=row["worktree"])
                else:
                    note("CODING_PRESPAWN_IDENTITY_UNVERIFIED")
                continue
            worker = row.get("worker")
            if row["launch_state"] != "SPAWN_CONFIRMED":
                worker = coding.startup_worker(lane.root, row)
                packet = slots._read(lane.packets / (pid + ".json"))
                record = lane.ledger()["packets"].get(pid)
                claim = backlog.load_state(lane.root).get("items", {}).get(row.get("task_id"), {})
                if (not confirmed_worker_identity(worker) or packet is None or slots.worker_reservation(lane.root, packet) != row
                        or not record or record.get("state") != "DISPATCHED"
                        or any(record.get(k) != row.get(k) for k in ("packet_id", "repository", "base_sha", "branch"))
                        or claim.get("outcome") != "DISPATCHED" or (claim.get("packets") or [None])[-1] != pid
                        or liveness(worker) not in {"ALIVE", "DEAD"}):
                    note("WORKER_LAUNCH_UNCONFIRMED")
                    continue
                if permitted and slots.same_authority(authority_check(), row["slot_proof"]) and liveness(worker) == "ALIVE":
                    # Recovery never grants a new lease to an old process.
                    pool.assert_fence(row["lease_worker_id"], row["lease_id"])
                row = coding.confirm(lane.root, row, worker)
            if not confirmed_worker_identity(worker):
                note("WORKER_LAUNCH_UNCONFIRMED")
                continue
            authorized = permitted and slots.same_authority(authority_check(), row["slot_proof"])
            state = liveness(worker)
            if not authorized and state == "ALIVE":
                stop(worker)
                state = liveness(worker)
            if state not in {"ALIVE", "DEAD"}:
                note("PRODUCT_WORKER_LIVENESS_UNVERIFIED")
                continue
            ledger = lane.ledger()
            record = ledger["packets"].get(pid)
            packet = slots._read(lane.packets / (pid + ".json"))
            if (not record or packet is None or slots.worker_reservation(lane.root, packet) != row
                    or any(record.get(k) != row.get(k) for k in ("packet_id", "repository", "base_sha", "branch"))):
                note("CODING_LEDGER_IDENTITY_UNVERIFIED")
                continue
            if authorized and record["state"] in ACTIVE_STATES and slots.ready_receipt(lane.root, pid) is not None:
                def exact_git(candidate, head):
                    clone = lane.clone(candidate["repository"])
                    branch = _git(clone, "rev-parse", "--verify", "refs/heads/" + candidate["branch"])
                    ancestor = _git(clone, "merge-base", "--is-ancestor", candidate["base_sha"], head)
                    return branch.returncode == 0 and branch.stdout.strip() == head and ancestor.returncode == 0
                coding.move_to_verification(lane.root, row, pool, authority=authority_check, exact_git=exact_git)
                note("CODING_MOVED_TO_VERIFICATION")
                continue
            if state == "ALIVE":
                if authorized and record["state"] == "DISPATCHED":
                    lane.save(transition_packet(ledger, pid, state="IMPLEMENTING"), ledger)
                note("IMPLEMENTING" if authorized else "WAITING_FOR_WORKER_TO_STOP")
                continue
            # Proven death permits release of this generation only. Keep the
            # durable claim until existing ledger/checkpoint accounting settles.
            pool.release(row["lease_worker_id"], row["lease_id"])
            if not authorized:
                if record["state"] in ACTIVE_STATES:
                    lane.save(transition_packet(ledger, pid, state="CANCELLED",
                                                evidence_ref="owner-controller:coding-stopped"), ledger)
                elif record["state"] != "CANCELLED":
                    note("CODING_TERMINAL_HISTORY_UNVERIFIED")
                    continue
                if row.get("task_id"):
                    backlog.record_item(lane.root, row["task_id"], packet_id=pid,
                                        outcome="ENVIRONMENT_FAILURE: EXECUTION_AUTHORITY_REVOKED")
                path.unlink()
                (lane.root / "verification-ready" / (pid + ".json")).unlink(missing_ok=True)
                note("WORKER_STOPPED_AUTHORITY_REVOKED", worktree_preserved=row["worktree"])
                continue
            if record["state"] in ACTIVE_STATES:
                # No commit-ready receipt: PASS cannot satisfy the existing
                # exact-head verification check. Interrupted progress may still
                # be retained by the existing checkpoint harvest.
                events.append(harvest(lane, release_repo, ledger, row, gates=gates, slot_path=path,
                                      authority_check=authority_check, liveness=liveness))
            elif record["state"] == "CANCELLED" or checkpoints.recover_resume(lane, row, record) or interrupted.recover_release(lane, row, record):
                if record["state"] == "CANCELLED" and row.get("task_id"):
                    backlog.record_item(lane.root, row["task_id"], packet_id=pid,
                                        outcome="ENVIRONMENT_FAILURE: EXECUTION_AUTHORITY_REVOKED")
                path.unlink()
                (lane.root / "verification-ready" / (pid + ".json")).unlink(missing_ok=True)
                note("CODING_TERMINAL_RECOVERED")
            else:
                note("CODING_TERMINAL_HISTORY_UNVERIFIED")
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            note("CODING_RECONCILIATION_DEFERRED", detail=f"{type(exc).__name__}: {str(exc)[:200]}")
    return events


def reconcile_verification_slots(lane: ProductLane, release_repo: Path, pool: RuntimeLeasePool,
                                 *, permitted: bool, stop: Callable, gates: Callable,
                                 liveness: Callable[[dict], str], authority_check: Callable
                                 ) -> tuple[list[dict], list[tuple[Path, dict]]]:
    """Harvest or drain every known slot, keeping uncertain identities reserved."""
    results = []
    pending = []
    for path, row in slots.verification_slots(lane.root):
        if "lease_worker_id" in row:
            coding.release_moved(lane.root, row, pool)
        else:
            _release(pool, row)  # idempotent: recover a crash just after the atomic move
        worker = row.get("worker")
        state = liveness(worker) if confirmed_worker_identity(worker) else "UNKNOWN"
        if not permitted and state == "ALIVE":
            stop(worker)
            state = liveness(worker)
        if state != "DEAD":
            pending.append((path, row))
            continue
        ledger = lane.ledger()
        record = ledger["packets"].get(row["packet_id"])
        if not record or record.get("state") not in ACTIVE_STATES:
            if record and record.get("state") == "ACCEPTED_LOCAL":
                publication = lane.publications()["items"].get(row["packet_id"], {})
                ref = f"refs/iron-god/accepted/{row['packet_id'].lower()}"
                accepted = _git(lane.clone(row["repository"]), "rev-parse", "--verify", ref)
                if (accepted.returncode == 0
                        and accepted.stdout.strip() == row["verification_head"] == publication.get("head_sha")):
                    if row.get("task_id") and publication.get("state") != "MERGED":
                        backlog.record_item(lane.root, row["task_id"], packet_id=row["packet_id"],
                                            outcome="ACCEPTED_LOCAL")
                    path.unlink()
                    continue
            if record and record.get("state") == "CANCELLED":
                if row.get("task_id"):
                    backlog.record_item(lane.root, row["task_id"], packet_id=row["packet_id"],
                                        outcome="ENVIRONMENT_FAILURE: EXECUTION_AUTHORITY_REVOKED")
                path.unlink()
                continue
            if record and checkpoints.recover_resume(lane, row, record):
                path.unlink()
                (lane.root / "verification-ready" / (row["packet_id"] + ".json")).unlink(missing_ok=True)
                results.append({"status": "CHECKPOINT_RESUME_RECOVERED", "packet_id": row["packet_id"]})
                continue
            if record and (interrupted.recover_release(lane, row, record) or _recover_checkpoint_release(lane, row, record)):
                path.unlink()
                (lane.root / "verification-ready" / (row["packet_id"] + ".json")).unlink(missing_ok=True)
                results.append({"status": "INCOMPLETE_CHECKPOINT_RECOVERED", "packet_id": row["packet_id"]})
                continue
            # Ambiguous history retains its evidence; never re-accept.
            pending.append((path, row))
            continue
        if permitted and slots.same_authority(authority_check(), row["slot_proof"]):
            results.append(harvest(lane, release_repo, ledger, row, gates=gates, slot_path=path,
                                   authority_check=authority_check, liveness=liveness))
            if path.exists():
                pending.append((path, row))
        else:
            lane.save(transition_packet(ledger, row["packet_id"], state="CANCELLED",
                                        evidence_ref="owner-controller:verification-stopped"), ledger)
            if row.get("task_id"):
                backlog.record_item(lane.root, row["task_id"], packet_id=row["packet_id"],
                                    outcome="ENVIRONMENT_FAILURE: EXECUTION_AUTHORITY_REVOKED")
            path.unlink()
            results.append({"status": "WORKER_STOPPED_AUTHORITY_REVOKED",
                            "packet_id": row["packet_id"], "worktree_preserved": row.get("worktree")})
    return results, pending


def idle_fixed_defect_recovery(
    lane: ProductLane, release_repo: Path, state: dict[str, Any], *,
    owner_decision: Any, authority_check: Callable[[], Any],
) -> dict[str, Any]:
    """Release only proven obsolete failure packets during a fully idle, authorized turn."""
    if not any(category in fixed_defects.CATEGORIES
               for row in state["items"].values() if isinstance(row, dict)
               for category in backlog.counted_engineering_packets(row).values()):
        return {"status": "NO_COUNTED_FIXED_DEFECT_CATEGORY", "applied": 0}
    if local_model_work_in_progress(lane):
        return {"status": "DEFERRED_LOCAL_WORK_ACTIVE", "applied": 0}
    proof = {"generation": getattr(owner_decision, "generation", None),
             "supervisor_instance_id": getattr(owner_decision, "supervisor_instance_id", None)}
    lost_authority = False

    def authorized() -> bool:
        nonlocal lost_authority
        if not lost_authority:
            lost_authority = not slots.same_authority(authority_check(), proof)
        return not lost_authority

    try:
        if not authorized():
            return {"status": "OWNER_AUTHORITY_UNVERIFIED", "applied": 0}
        applied = fixed_defects.reconcile_registered_defects(
            lane.root, release_repo, authorized=authorized, fix_on_main=fixed_defects.gh_fix_is_on_main,
            max_packets=8, now=datetime.now(UTC))
    except (OSError, ValueError, RuntimeError) as exc:
        return {"status": "EVIDENCE_UNAVAILABLE", "applied": 0, "detail": str(exc)[:160]}
    if lost_authority:
        return {"status": "OWNER_AUTHORITY_UNVERIFIED", "applied": 0}
    return {"status": "APPLIED" if applied else "NO_VERIFIED_MATCH", "applied": applied}


def advance_product_lane(
    state_root: Path,
    release_repo: Path,
    *,
    supervisor: dict[str, Any],
    release_sha: str,
    allow_dispatch: bool,
    decide: Callable[[], Any] | None = None,
    spawn: Callable[..., dict[str, Any]] = spawn_product_worker,
    alive: Callable[[dict[str, Any]], bool] = worker_alive,
    stop: Callable[[dict[str, Any]], None] = stop_worker,
    resources: Callable[[], dict[str, Any]] = default_resources,
    lease_pool: RuntimeLeasePool | None = None,
    capability: Callable[[dict[str, Any]], str | None] | None = None,
    github: GitHub | None = None,
    sync: Callable[[ProductLane, str], tuple[Path, str]] = sync_clone,
    remote_head: Callable[[str], str] | None = None,
    owned_paths: Callable[[str], list[str]] = open_pr_paths,
    gates: Callable[[Path, str, list[str]], str | None] | None = None,
    memory_root: Path | None = None,
    rng: random.Random | None = None,
    policy: dict[str, Any] | None = None,
    profiles: Callable[[], dict[str, dict[str, Any]]] | None = None,
    free_gib: Callable[[], float | None] | None = None,
    memory_pressure: Callable[[], bool] | None = None,
    liveness: Callable[[dict], str] = worker_liveness,
    draining: bool = False,
    publication_state: LocalFirstState | None = None,
    publication_observer: RoadmapReleaseObserver | None = None,
) -> dict[str, Any]:
    """Advance the product rotation by one fail-closed step.

    Model choice is capability-aware (see ``iron_god_model_routing``): each task goes to a model whose measured profile
    covers its level, the primary builder first, a smaller model only for work it has demonstrated, and a wait (never a
    downgrade) when memory does not admit a qualifying model. Passing ``capability`` keeps the older single-profile gate.
    """
    from .iron_god_canon_lane import load_policy

    lane = ProductLane(state_root)
    lane.root.mkdir(parents=True, exist_ok=True)
    config = rotation_config(policy if policy is not None else load_policy(release_repo))
    if config is None:
        return {"status": "PORTFOLIO_ROTATION_DISABLED"}
    try:
        lane.slot_limit = slots.slot_limit(config) if config.get("planning") == "backlog" else 1
    except ValueError:
        return _report(lane, {"status": "PRODUCT_SLOT_POLICY_INVALID"})
    pool = lease_pool if lease_pool is not None else default_lease_pool()
    # Opt-in only; the existing measured runtime pool remains authoritative.
    parallel = (config.get("parallel_coding") is True and config.get("planning") == "backlog"
                and "mve_target" not in config and lane.slot_limit > 1)
    # A capacity report admits new coding work; it is not a prerequisite
    # for observing existing workers or honoring owner revocation.
    capacity_verified = True
    if parallel:
        try:
            capacity = pool.snapshot()["capacities"][WORKER_LEASE_RUNTIME]
            if type(capacity) is not int or capacity < 1:
                raise ValueError("CODING_RUNTIME_CAPACITY_INVALID")
            lane.coding_dispatch_limit = min(lane.slot_limit, capacity)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            capacity_verified = False
            lane.coding_dispatch_limit = 0
    if decide is None:
        decision = acknowledge_and_evaluate(owner_controller.control_root(state_root),
                                            supervisor_identity(supervisor), release_sha=release_sha)
    else:
        decision = decide()
    owner_decision = decision
    permitted = getattr(owner_decision, "permitted", False) is True
    authority_check = decide or (lambda: evaluate_execution_authority(
        owner_controller.control_root(state_root), release_sha=release_sha,
        supervisor=supervisor_identity(supervisor)))
    try:
        coding_events = reconcile_coding_slots(lane, release_repo, pool, permitted=permitted, stop=stop,
            gates=gates or (lambda *args: default_gates(release_repo)(*args)), liveness=liveness, authority_check=authority_check)
        completed, verifying = reconcile_verification_slots(
            lane, release_repo, pool, permitted=permitted, stop=stop,
            gates=gates or (lambda *args: default_gates(release_repo)(*args)), liveness=liveness,
            authority_check=authority_check)
        coding_pending = coding.records(lane.root)
        if lane.active_path.exists() and not lane.active():
            return _report(lane, {"status": "ACTIVE_WORKER_STATE_UNVERIFIED",
                                  "detail": "Preserve the existing active record and reconcile its identity before dispatch"})
        coding_events.extend(recover_unreserved_coding_leases(lane, pool))
    except (OSError, ValueError, RuntimeError) as exc:
        return _report(lane, {"status": "PRODUCT_VERIFICATION_STATE_UNVERIFIED", "detail": str(exc)})
    completed = [*coding_events, *completed]
    ledger = lane.ledger()
    active = lane.active()
    if coding_pending and (not parallel or not permitted or draining or active or lane.active_path.exists()
            or any(row.get("launch_state") != "SPAWN_CONFIRMED"
                   or not slots.same_authority(authority_check(), row["slot_proof"]) for _, row in coding_pending)
            or any(event["status"] != "IMPLEMENTING" and event["packet_id"] in
                   {row["packet_id"] for _, row in coding_pending} for event in coding_events)):
        return _report(lane, {"status": "PACKET_CODING_RECONCILING", "harvested": completed})
    # Coding and native verification share the development-slot envelope. The
    # existing focus/ownership selection must see both phases, not just active.json.
    verifying = [*verifying, *coding_pending]
    # An unreadable active record is not evidence that its worker is absent.
    # Never create a second branch/worker while ownership evidence is uncertain.
    if lane.active_path.exists() and not active:
        return _report(lane, {"status": "ACTIVE_WORKER_STATE_UNVERIFIED",
                              "detail": "Preserve the existing active record and reconcile its identity before dispatch"})
    if active and active.get("launch_state") == "SPAWN_UNCONFIRMED":
        # The process may have started just before the previous supervisor
        # crashed, but no authenticated PID was durably recorded. Do not
        # assume an exception, restart, or owner revocation proves non-execution.
        return _report(lane, {"status": "WORKER_LAUNCH_UNCONFIRMED",
                              "packet_id": active.get("packet_id"),
                              "repository": active.get("repository"),
                              "branch": active.get("branch"),
                              "base_sha": active.get("base_sha"),
                              "unfinished_criteria": active.get("unfinished_criteria"),
                              "next_action": active.get("next_action"),
                              "owner_authorized": getattr(decision, "permitted", False) is True})
    if not permitted:
        reasons = list(getattr(decision, "reasons", ()) or ("EXECUTION_AUTHORITY_DENIED",))
        if active:
            stop(active["worker"])
            if active.get("development_slot") is True and liveness(active["worker"]) != "DEAD":
                return _report(lane, {"status": "WAITING_FOR_WORKER_TO_STOP", "packet_id": active["packet_id"]})
            _release(pool, active)
            if active.get("development_slot") is True and active.get("task_id"):
                backlog.record_item(lane.root, active["task_id"], packet_id=active["packet_id"],
                                    outcome="ENVIRONMENT_FAILURE: EXECUTION_AUTHORITY_REVOKED")
            record = ledger["packets"].get(active["packet_id"])
            if record and record["state"] in ACTIVE_STATES:
                lane.save(transition_packet(ledger, active["packet_id"], state="CANCELLED",
                                            evidence_ref="owner-controller:" + ",".join(reasons)[:200]), ledger)
            lane.active_path.unlink(missing_ok=True)
            if active.get("repair_of"):
                # The owner taking control is not a failed repair: the publication waits for the next
                # authorized pass with its attempt refunded, instead of being stranded in REPAIRING.
                items = lane.publications()["items"]
                pub = items.get(active["repair_of"])
                if pub is not None and pub.get("state") == "REPAIRING":
                    pub.update(state="REPAIR_PENDING", repair_attempts=max(0, int(pub.get("repair_attempts", 1)) - 1))
                    _save_publications(lane, items)
            working_memory.record(state_root, active["repository"], "WORKER_STOPPED_AUTHORITY_REVOKED",
                                  packet_id=active["packet_id"], outcome="CANCELLED", active=None)
            return _report(lane, {"status": "WORKER_STOPPED_AUTHORITY_REVOKED", "packet_id": active["packet_id"],
                                  "worktree_preserved": active.get("worktree")})
        if completed:
            return completed[-1]
        return _report(lane, {"status": "WAITING_FOR_OWNER_AUTHORITY", "reasons": reasons})
    # The owner's standing Dev Mode rule exists only on an AUTHORIZED pass. It is attached after the authority check on purpose:
    # both denied-authority exits above report without it, so nothing can close the owner's programs while they hold control.
    try:
        lane.publications()
    except (OSError, ValueError):
        return _report(lane, {"status": "PRODUCT_PUBLICATION_STATE_UNVERIFIED"})
    lane.dev_mode_config = config.get("dev_mode")
    engine_temp.configure(config.get("engine_temp_root"))  # inherited by every worker, draft and preflight it starts
    merge = "review" if config.get("merge") == "review" else "auto"
    recovery = external_native_turn(
        lane, release_repo, release_sha, pool,
        may_start=False,  # harvest first; do not delay executable approved product work
        authority=lambda: evaluate_execution_authority(owner_controller.control_root(state_root),
                                                        release_sha=release_sha),
        resources=resources)
    if recovery is not None:
        return _report(lane, recovery)
    checkpoint_events = checkpoints.advance(lane, release_repo, config, authority_check=authority_check,
                                            owned_paths=owned_paths) if not draining else []
    if not draining:
        checkpoint_events += checkpoints.advance_resumes(lane, release_repo, config, authority_check=authority_check)
    original_owned_paths = owned_paths
    def owned_paths(repo: str) -> list[str]:
        return checkpoints.checkpoint_owned_paths(lane, original_owned_paths, repo)
    github = github or GitHub(release_repo)
    published = advance_publications(lane, release_repo, github=github, memory_root=memory_root,
                                     merge=merge, release_sha=release_sha,
                                     authority=lambda: evaluate_execution_authority(
                                         owner_controller.control_root(state_root), release_sha=release_sha))
    published = [*checkpoint_events, *published]
    if active:
        if active.get("development_slot") is True:
            worker_state = liveness(active.get("worker"))
        else:
            worker_state = "ALIVE" if alive(active["worker"]) else "DEAD"
        try:
            moved = worker_state in {"ALIVE", "DEAD"} and move_to_verification(lane, active, pool)
        except (OSError, ValueError) as exc:
            return _report(lane, {"status": "PRODUCT_VERIFICATION_HANDOFF_UNVERIFIED", "detail": str(exc),
                                  "packet_id": active["packet_id"]})
        if moved:
            verifying = slots.verification_slots(lane.root)
        elif worker_state == "UNKNOWN":
            return _report(lane, {"status": "PRODUCT_WORKER_LIVENESS_UNVERIFIED", "packet_id": active["packet_id"]})
        elif worker_state == "ALIVE":
            record = ledger["packets"].get(active["packet_id"])
            if record and record["state"] == "DISPATCHED":
                lane.save(transition_packet(ledger, active["packet_id"], state="IMPLEMENTING"), ledger)
            return _report(lane, {"status": "IMPLEMENTING", "packet_id": active["packet_id"],
                                  "repository": active["repository"], "publications": published})
        else:
            # Fail closed if a slot worker claims success without its committed-stage receipt.
            record = ledger["packets"].get(active["packet_id"], {})
            if checkpoints.recover_resume(lane, active, record) or interrupted.recover_release(lane, active, record):
                lane.active_path.unlink(missing_ok=True)
                _release(pool, active)
                return _report(lane, {"status": "INTERRUPTED_CHECKPOINT_RECOVERED", "packet_id": active["packet_id"]})
            result = harvest(lane, release_repo, ledger, active, gates=gates or default_gates(release_repo),
                             authority_check=authority_check, liveness=liveness)
            _release(pool, active)
            return result
    held_packets = {row["packet_id"] for _, row in verifying}
    orphaned = sorted(pid for pid, row in ledger["packets"].items()
                      if row.get("state") in ACTIVE_STATES and pid not in held_packets)
    if orphaned:
        return _report(lane, {"status": "ORPHANED_PRODUCT_WORKER_OWNERSHIP",
                              "packet_ids": orphaned[:20],
                              "next_action": "RECONCILE_LEDGER_PACKET_LEASE_AND_WORKTREE_BEFORE_DISPATCH",
                              "publications": published})
    if draining or len(verifying) >= lane.slot_limit:
        return _report(lane, {"status": "WAITING_FOR_PRODUCT_SLOT",
                              "reason": "SUPERVISOR_GENERATION_DRAIN" if draining else "DEVELOPMENT_SLOT_LIMIT",
                              "harvested": completed})
    # A recovery reservation can precede the transport ledger and active
    # packet. No absence of either file proves that this claim never launched.
    try:
        held_recoveries = recovery_launch.pending(backlog.load_state(lane.root))
    except (OSError, ValueError, TypeError, KeyError):
        return _report(lane, {"status": "RECOVERY_OWNERSHIP_UNVERIFIED",
                              "next_action": "RECONCILE_RECOVERY_RESERVATION_BEFORE_DISPATCH"})
    if held_recoveries:
        return _report(lane, {"status": "ORPHANED_ENGINEERING_RECOVERY_RESERVATION",
                              "packet_ids": sorted(held_recoveries.values()),
                              "next_action": "RECONCILE_RECOVERY_RESERVATION_PACKET_LEASE_AND_WORKTREE",
                              "publications": published})

    try:
        mve = minimum_delivery_target(config)
        if mve is not None:
            # Harvest previously launched jobs even when the target has
            # already spent its attempt. No new planner or capable dispatch.
            harvest_existing_planning_jobs(lane, release=(release_repo, release_sha),
                                           lease_pool=pool, draft_locally=True,
                                           reconcile_capable=True)
            if not allow_dispatch:
                return _report(lane, {"status": "WAITING_FOR_COMMISSIONING_LANE", "publications": published})
            mve_state = backlog.load_state(lane.root)
            if minimum_delivery_prior_attempt(lane, mve, mve_state, ledger):
                return _report(lane, {"status": "MVE_ATTEMPT_ALREADY_RECORDED",
                                      "repository": mve["repository"], "backlog_item": mve["item_id"],
                                      "next_action": "INSPECT_EXISTING_DELIVERY_OR_FAILURE_EVIDENCE"})
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return _report(lane, {"status": "MVE_TARGET_OR_HISTORY_UNVERIFIED"})
    if not allow_dispatch:
        if completed:
            return completed[-1]
        return _report(lane, {"status": "WAITING_FOR_COMMISSIONING_LANE", "publications": published})
    if not capacity_verified:
        return _report(lane, {"status": "CODING_RUNTIME_CAPACITY_UNVERIFIED", "publications": published})
    use_routing = capability is None
    ceiling = 9
    measured = free = None
    pressure = False
    if use_routing:
        measured = (profiles or (lambda: load_profiles(state_root)))()
        free = (free_gib or available_gib)()
        pressure = (memory_pressure or recent_pressure)()
        ceiling = model_routing.max_level_now(measured, free, after_pressure=pressure)
        if ceiling == 0:
            why = model_routing.route(1, measured, free, after_pressure=pressure)
            waiting_for_memory = why.reason.startswith(("WAITING_FOR_MEMORY", "AVAILABLE_MEMORY_UNKNOWN"))
            return _report(lane, {"status": "WAITING_FOR_MEMORY" if waiting_for_memory else "WAITING_FOR_CALIBRATION",
                                  "reason": why.reason, "route": why.as_dict(),
                                  "work_waiting": bool(waiting_for_memory and _approved_work_waiting(
                                      lane, release_repo, config, _repository_blockers(lane, remote_head)))})
    else:
        refused = capability({"capability_level": int(config.get("capability_level", 3))})
        if refused:
            return _report(lane, {"status": "WAITING_FOR_CALIBRATION", "reason": refused})
    publications = lane.publications()["items"]
    if mve is None and not coding_pending and config.get("checkpoint_continuation") is True:
        for checkpoint_id in sorted(publications):
            try:
                selected = checkpoints.adoption(lane, release_repo, config, checkpoint_id,
                    ceiling=ceiling, authority_check=authority_check)
            except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.TimeoutExpired) as exc:
                working_memory.record(lane.state_root, publications[checkpoint_id]["repository"], "CHECKPOINT_ADOPTION_DEFERRED",
                                      detail=f"{type(exc).__name__}: {str(exc)[:180]}")
                continue
            if selected is None:
                continue
            resume_item, context, foreign = selected
            repo = resume_item["repository"]
            route_decision = model_routing.route(resume_item["level"], measured or {}, free, after_pressure=pressure) if use_routing else None
            if route_decision is not None and route_decision.model is None:
                continue
            proof = {"generation": getattr(owner_decision, "generation", None),
                     "supervisor_instance_id": getattr(owner_decision, "supervisor_instance_id", None), "release_sha": release_sha}
            if not slots.same_authority(authority_check(), proof) or not resources().get("admitted"):
                continue
            try:
                lease = pool.acquire(WORKER_LEASE_RUNTIME, WORKER_LEASE_ID, owner_pid=os.getpid())
            except RuntimeError:
                break
            def guard() -> bool:
                try:
                    return (slots.same_authority(authority_check(), proof) and
                            checkpoints.adoption(lane, release_repo, config, checkpoint_id, ceiling=ceiling,
                                                 authority_check=authority_check) == selected)
                except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.TimeoutExpired):
                    return False  # a lost observation cannot start a stale worker or stop other repos
            try:
                result = dispatch(lane, release_repo, ledger, repo, release_sha=release_sha, spawn=spawn,
                    sync=lambda _lane, _repo: (_lane.clone(_repo), context["head_sha"]),
                    owned_paths=lambda _: foreign, lease_id=lease.lease_id, item=resume_item,
                    model=route_decision.model if route_decision else None,
                    route=route_decision.as_dict() if route_decision else None, expected_base=context["head_sha"],
                    slot_proof=proof, authority_check=authority_check, continuation=context, continuation_guard=guard,
                    early_test_checkpoints=config.get("early_test_checkpoints") is True,
                    interrupted_checkpoints=config.get("interrupted_checkpoints") is True)
            except BaseException:
                release_failed_dispatch(lane, pool, lease.lease_id)
                raise
            if result["status"] in {"DISPATCHED", "WORKER_LAUNCH_UNCONFIRMED"}:
                return result
            pool.release(WORKER_LEASE_ID, lease.lease_id)
    stranded = [pid for pid, item in publications.items() if item["state"] == "REPAIRING"]
    for pid in stranded:  # no worker is active, so a REPAIRING publication lost its repair (e.g. a crash)
        item = publications[pid]
        if int(item.get("repair_attempts", 0)) < MAX_REVIEW_REPAIRS:
            item.update(state="REPAIR_PENDING")
        else:
            item.update(state="BLOCKED", reason="REVIEW_REPAIR_EXHAUSTED: last repair worker ended without a handback")
            _record_slice_outcome(lane, pid, "PR_BLOCKED")
    if stranded:
        _save_publications(lane, publications)
    pending_repair = next(((pid, item) for pid, item in sorted(publications.items())
                           if item["state"] == "REPAIR_PENDING"), None)
    if pending_repair is not None and mve is None and not verifying:  # legacy repair uses its own whole-turn lease
        pid, item = pending_repair
        admission = resources()
        if not admission.get("admitted"):
            return _report(lane, {"status": "WAITING_FOR_RESOURCES", "repository": item["repository"],
                                  "admission": admission})
        try:
            lease = pool.acquire(WORKER_LEASE_RUNTIME, WORKER_LEASE_ID, owner_pid=os.getpid())
        except Exception as exc:  # Never share the local model.
            return _report(lane, {"status": "WAITING_FOR_RUNTIME_LEASE", "repository": item["repository"],
                                  "detail": f"{type(exc).__name__}: {str(exc)[:200]}"})
        try:
            result = dispatch_repair(lane, release_repo, ledger, pid, publications, release_sha=release_sha,
                                     spawn=spawn, owned_paths=owned_paths, lease_id=lease.lease_id,
                                     github=github, authority_check=authority_check)
        except BaseException:
            release_failed_dispatch(lane, pool, lease.lease_id)
            raise
        if result["status"] not in {"DISPATCHED", "WORKER_LAUNCH_UNCONFIRMED"}:
            pool.release(WORKER_LEASE_ID, lease.lease_id)
        return result
    repos = product_repositories(release_repo, config)
    if mve is not None:
        if mve["repository"] not in repos:
            return _report(lane, {"status": "MVE_REPOSITORY_NOT_AUTHORIZED"})
        repos = [mve["repository"]]
    busy = {item["repository"] for item in publications.values()
            if item["state"] in PUBLICATION_OPEN | REPAIR_STATES}
    # A repository whose own preflight fails on unchanged main cannot judge a slice; it waits
    # until an owner-held readiness check (product trial --preflight-only) passes again.
    repo_readiness = lane._json(lane.root / "readiness.json", {"repositories": {}}).get("repositories", {})
    unready = unready_repositories(repo_readiness, remote_head or remote_main_head)
    busy |= unready
    verifying_repos = {row["repository"] for _, row in verifying}
    hard_busy = set(busy)
    # An open sibling PR has not finished its dependencies, but may coexist
    # with another explicitly disjoint child from this same milestone.
    publication_holds: dict[str, list[dict]] = {}
    for pid, pub in publications.items():
        name = pub["repository"]
        if name not in verifying_repos or pub["state"] not in PUBLICATION_OPEN:
            continue
        packet_key = slots.packet_key(pid)
        packet = lane._json(lane.packets / (packet_key + ".json"), {})
        proof = packet.get("development_slot") or {}
        milestone = packet.get("milestone_context") or {}
        if (packet.get("packet_id") == pid and packet.get("repository") == name
                and proof.get("reserved_paths") and milestone.get("parent_id")):
            publication_holds.setdefault(name, []).append({
                "reserved_paths": proof["reserved_paths"], "milestone_context": milestone})
    for name, holds in publication_holds.items():
        current = [pub for pub in publications.values() if pub["repository"] == name
                   and pub["state"] in PUBLICATION_OPEN | REPAIR_STATES]
        if len(current) == len(holds) and name not in unready:
            hard_busy.discard(name)
    busy |= verifying_repos
    items: dict[str, dict[str, Any]] = {}
    rejected: dict[str, list[str]] = {}
    if config.get("planning") == "backlog":  # roadmap-driven: only approved slices, never self-invented ones
        approved, rejected = backlog.load_backlog(release_repo)
        approved = backlog.promote_by_roadmap(approved, verified_owner_roadmaps(lane, repos))  # the owner's roadmap IS the approval
        state = backlog.load_state(lane.root)
        static_approved = approved
        publication_vetoed_ids: frozenset[str] = frozenset()
        binding = {} if publication_state is None else {
            "publication_state": publication_state, "publication_observer": publication_observer,
        }
        level = int(config.get("development_level", 1))
        if mve is not None:
            # Consume only an already admitted exact task. No planning,
            # reauthoring, decomposition, progress jobs, or capable offload.
            approved = [*approved, *roadmap_refill.admitted_items(lane.root, approved)]
            level = min(level, 1)
        elif coding_pending:
            # Do not launch legacy planner/native/model jobs beside packet coding.
            # Already admitted roadmap work can continue to fill free slots.
            approved = [*approved, *roadmap_refill.admitted_items(lane.root, approved)]
        elif config.get("roadmap_refill", True):
            approved = refill_from_roadmaps(
                lane, repos, busy, approved, state, level, sync, owned_paths,
                capable={"enabled": config.get("capable_builder") is True,
                         "local_only_proving_mode": config.get("local_only_proving_mode") is True,
                         "allow_local_escalation": config.get("allow_local_escalation") is True,
                         "daily_limit": int(config.get("capable_builder_daily_limit", capable_builder.DEFAULT_DAILY_LIMIT)),
                         # "engine": the builder runs as an engine stage on this machine (owner decision 2026-11-14)
                         "transport": capable_builder.ENGINE_TRANSPORT
                         if config.get("capable_builder_transport") == "engine" else capable_builder.ROUTINE_TRANSPORT,
                         "model": config.get("capable_builder_model")},
                record_progress=config.get("roadmap_progress", True) is True, release=(release_repo, release_sha),
                draft_locally=config.get("local_draft_author", True) is True, lease_pool=pool,
                godot_checkpoint_workflows=config.get("godot_checkpoint_workflows")
                if config.get("checkpoint_publication") is True and config.get("checkpoint_continuation") is True
                and isinstance(config.get("godot_checkpoint_workflows"), dict) else None,
                **binding)
        if publication_state is not None and (mve is not None or coding_pending or config.get("roadmap_refill", True)):
            runtime = roadmap_refill.admitted_items(lane.root, static_approved)
            publication_vetoed_ids = roadmap_refill.publication_replay_holds(
                lane.root, runtime, publication_state) - {
                    item["id"] for item in approved if item["status"] == "done"
                }
            # Preserve only an existing verified transient done projection,
            # not an approved row held for durable reconciliation.
            approved = [item for item in approved if item["id"] not in publication_vetoed_ids
                        or item["status"] == "done"]
        approved, replay_vetoed_ids = microtask_progress.filter_replay_conflicted_items(
            lane.root, approved, state,
        )
        repo_blocked = set(busy)  # repository-level blockers only, before the memory-derived exclusions below
        select_level = min(level, ceiling)  # a momentary memory dip must never reclassify work as "beyond the local builder"
        if mve is not None:
            matches = [x for x in approved if x["id"] == mve["item_id"] and x["repository"] == mve["repository"]]
            if (len(matches) != 1 or type(matches[0].get("level")) is not int or matches[0]["level"] != 1
                    or not isinstance(matches[0].get("build"), dict)):
                return _report(lane, {"status": "MVE_APPROVED_LEVEL_ONE_TARGET_UNAVAILABLE"})
            chosen = matches[0]
            reason = final_backlog_exclusion(chosen, approved, state, max_level=select_level)
            if reason is not None or mve["repository"] in busy:
                return _report(lane, {"status": "MVE_TARGET_BLOCKED",
                                      "reason": reason[0] if reason else "REPOSITORY_BUSY_OR_UNREADY"})
            items[mve["repository"]] = chosen
        else:
            for name in repos:
                chosen = backlog.next_item(approved, state, name, max_level=select_level)
                if chosen is not None:
                    items[name] = chosen
        busy |= {name for name in repos if name not in items}
        if use_routing and select_level < level and not items:
            # Approved work exists at a level the policy allows, but memory right now only admits smaller models. That is a
            # memory wait (so the standing Dev Mode rule can act), not an idle lane.
            held = next((x for x in (backlog.next_item(approved, state, n, max_level=level)
                                     for n in repos if n not in repo_blocked) if x is not None), None)
            if held is not None:
                held_route = model_routing.route(held.get("level"), measured or {}, free, after_pressure=pressure)
                if held_route.model is None:
                    by_memory = held_route.reason.startswith(("WAITING_FOR_MEMORY", "AVAILABLE_MEMORY_UNKNOWN"))
                    return _report(lane, {"status": "WAITING_FOR_MEMORY" if by_memory else "WAITING_FOR_CALIBRATION",
                                          "reason": held_route.reason, "repository": held.get("repository"),
                                          "backlog_item": held.get("id"), "route": held_route.as_dict(),
                                          "work_waiting": by_memory})  # a calibration gap is not a memory stall
    repo = next_repository(lane, repos, busy, rng)
    if mve is None and config.get("planning") == "backlog":
        focus_busy = hard_busy | {name for name in repos if name not in items and name not in verifying_repos}
        plans = task_decomposer.load_plans(lane.root)

        def routable_focus(item):
            name = item["repository"]
            if name in verifying_repos:
                lineage = milestone_worker_context(plans, item, repository=name, base="")
                rows = [row for _, row in verifying if row["repository"] == name] + publication_holds.get(name, [])
                if not lineage or not all(row.get("reserved_paths") and (row.get("milestone_context") or {}).get(
                        "parent_id") == lineage["parent_id"] for row in rows):
                    return False
                if not disjoint_milestone_candidates(
                        [(name, item)], reserved_paths={path for row in rows for path in row["reserved_paths"]},
                        capacity=lane.slot_limit - len(verifying)):
                    return False
            return not use_routing or model_routing.route(
                item["level"], measured or {}, (free_gib or available_gib)(),
                after_pressure=bool(pressure)).model is not None

        candidates = focused_milestone_candidates(
            plans, repos, focus_busy, approved, state, max_level=select_level, routable=routable_focus,
        )
        if candidates:
            repo, items[candidates[0][0]] = candidates[0]
    if repo is not None and local_drafter.drafting_in_progress(lane.root):
        # the single local model is planning a roadmap slice; start no builder beside it
        return _report(lane, {"status": "WAITING_FOR_LOCAL_DRAFT", "repository": repo})
    if repo is None and mve is not None:
        return _report(lane, {"status": "MVE_TARGET_NOT_DISPATCHABLE"})
    if repo is None:
        if completed:
            return completed[-1]
        if verifying:
            return _report(lane, {"status": "VERIFYING_PRODUCT_SLOTS", "publications": published})
        recovery = external_native_turn(
            lane, release_repo, release_sha, pool,
            may_start=not local_drafter.drafting_in_progress(lane.root)
            and not task_decomposer.planning_in_progress(lane.root)
            and not roadmap_progress.verifying(lane.workspaces / "progress"),
            authority=lambda: evaluate_execution_authority(owner_controller.control_root(state_root),
                                                            release_sha=release_sha),
            resources=resources)
        if recovery is not None:
            return _report(lane, recovery)
        if config.get("planning") == "backlog" and publication_vetoed_ids:
            return _report(lane, {
                "status": "WAITING_FOR_DURABLE_PUBLICATION_RECONCILIATION",
                "blocked_item_ids": sorted(publication_vetoed_ids)[:12],
                "publications": published,
            })
        if config.get("planning") == "backlog" and replay_vetoed_ids:
            return _report(lane, {
                "status": "WAITING_FOR_MICROTASK_RECONCILIATION",
                "blocked_item_ids": replay_vetoed_ids[:12],
                "next_action": "RECONCILE_CANONICAL_BACKLOG_AND_IMMUTABLE_CHECKPOINT_BEFORE_DISPATCH",
                "publications": published,
            })
        idle = "IDLE_NO_APPROVED_BACKLOG_ITEM" if config.get("planning") == "backlog" and not items else (
            "IDLE_ALL_REPOSITORIES_AWAITING_CI")
        recovery_report = {}
        if idle == "IDLE_NO_APPROVED_BACKLOG_ITEM":
            fixed_recovery = idle_fixed_defect_recovery(
                lane, release_repo, state, owner_decision=owner_decision, authority_check=authority_check)
            recovery_report = {"fixed_defect_recovery": fixed_recovery}
            if fixed_recovery["applied"]:
                # Recompute from the locked write, not the stale pre-recovery state.
                # Let the next normal turn re-check all ownership and admission
                # boundaries before reserving or launching any recovered work.
                state = backlog.load_state(lane.root)
                idle = "FIXED_DEFECT_RECOVERY_APPLIED"
        explained = []
        if config.get("planning") == "backlog":
            # Presence only relabels an already excluded slice. Fetching its
            # repository cannot help claim ready work, so do it only for the
            # idle report and keep the canonical backlog untouched.
            explained = explain_idle_backlog(lane, approved, state, sync,
                                            max_level=level, select_level=select_level)
        return _report(lane, {"status": idle, "publications": published, **recovery_report,
                              **idle_diagnostics(lane, explained, rejected)})
    recovery_context = None
    if mve is None and config.get("planning") == "backlog" and repo in items:
        previous = items[repo]
        alternative = choose_failed_worker_alternative(
            repo, repos, busy, items, approved, state, max_level=select_level,
            plans=task_decomposer.load_plans(lane.root),
            routable=(lambda task: model_routing.route(
                task["level"], measured or {}, (free_gib or available_gib)(),
                after_pressure=bool(pressure)).model is not None)
            if use_routing else None,
        )
        if alternative is not None:
            target_repo, target_item, failed_packet = alternative
            recovery_context = (repo, previous["id"], failed_packet, target_item["id"])
            repo = target_repo
            items[repo] = target_item
    decision = None
    if use_routing:
        chosen_item = items.get(repo)
        task_level = chosen_item.get("level") if chosen_item is not None else int(config.get("capability_level", 3))
        decision = model_routing.route(task_level, measured or {}, (free_gib or available_gib)(),
                                       after_pressure=bool(pressure))
        if decision.model is None and mve is not None:
            return _report(lane, {"status": "MVE_TARGET_MODEL_UNAVAILABLE", "reason": decision.reason})
        if decision.model is None:  # no downgrade: try another already approved repository first
            alternative = next_routable_local_repository(
                repos, busy, items, measured or {}, (free_gib or available_gib)(),
                after_pressure=bool(pressure), exclude=repo,
            )
            # The first eligible item in a repository need not be routable.
            # Search the remaining canonical candidates before declaring a wait.
            alternative_item = None
            if alternative is None and config.get("planning") == "backlog":
                fallback = next_routable_backlog_item(
                    repos, busy, approved, state, max_level=select_level,
                    profiles=measured or {}, free_gib=(free_gib or available_gib)(),
                    after_pressure=bool(pressure), exclude_item=chosen_item["id"],
                )
                if fallback is not None:
                    alternative, alternative_item = fallback
            if alternative is not None:
                recovery = stall_recovery.recovery_decision(
                    {"id": str(chosen_item.get("id")) if chosen_item else repo,
                     "route": {"builder": "LOCAL"}, "capability_level": task_level},
                    reason=decision.reason, attempts=0,
                    eligible_alternatives=[{"id": alternative, "eligible": True, "owner_approved": True}],
                    owner_authorized=True, memory_available=True,
                )
                if recovery["action"] == "CONTINUE_OTHER_LOCAL":
                    repo = alternative
                    if alternative_item is not None:
                        items[repo] = alternative_item
                    chosen_item = items[repo]
                    decision = model_routing.route(
                        chosen_item.get("level"), measured or {}, (free_gib or available_gib)(),
                        after_pressure=bool(pressure),
                    )
            if decision.model is None:
                why_waiting = decision.reason.startswith(("WAITING_FOR_MEMORY", "AVAILABLE_MEMORY_UNKNOWN"))
                return _report(lane, {"status": "WAITING_FOR_MEMORY" if why_waiting else "WAITING_FOR_CALIBRATION",
                                      "reason": decision.reason, "repository": repo, "route": decision.as_dict(),
                                      "work_waiting": bool(why_waiting)})
    if decision is not None and decision.model is not None and decision.required_gib and decision.available_gib is not None             and decision.available_gib < decision.required_gib:
        # Below the comfortable level the model still runs (owner decision 2026-11-08); the standing rule is told so it can
        # free memory while the run proceeds. Sustained real pressure still cancels the run.
        lane.planning_memory_wait = {"required_gib": decision.required_gib, "available_gib": decision.available_gib}
    if config.get("planning") == "backlog" and items.get(repo) is not None:
        # Final dispatch boundary: re-read the canonical outcome immediately
        # before worker admission; an approved item surviving a crash must not
        # replay if its previous accepted/merged receipt lost the state row.
        current_state = backlog.load_state(lane.root)
        chosen = items[repo]
        if (publication_state is not None and chosen not in static_approved
                and chosen.get("origin") == roadmap_refill.ORIGIN):
            current_admitted = roadmap_refill.admitted_items(lane.root, static_approved)
            if (chosen not in current_admitted or chosen["id"] in roadmap_refill.publication_replay_holds(
                    lane.root, [chosen], publication_state)):
                return _report(lane, {
                    "status": "WAITING_FOR_DURABLE_PUBLICATION_RECONCILIATION",
                    "repository": repo, "backlog_item": chosen["id"],
                })
        _safe, conflicts = microtask_progress.filter_replay_conflicted_items(
            lane.root, approved, current_state,
        )
        if items[repo]["id"] in conflicts:
            return _report(lane, {
                "status": "WAITING_FOR_MICROTASK_RECONCILIATION",
                "repository": repo, "backlog_item": items[repo]["id"],
                "next_action": "RECONCILE_CANONICAL_BACKLOG_AND_IMMUTABLE_CHECKPOINT_BEFORE_DISPATCH",
            })
        if mve is not None:
            try:
                if minimum_delivery_prior_attempt(lane, mve, current_state, lane.ledger()):
                    return _report(lane, {"status": "MVE_ATTEMPT_ALREADY_RECORDED"})
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                return _report(lane, {"status": "MVE_TARGET_OR_HISTORY_UNVERIFIED"})
        reason = final_backlog_exclusion(items[repo], approved, current_state, max_level=select_level)
        if reason is not None:
            return _report(lane, {
                "status": "WAITING_FOR_BACKLOG_RECONCILIATION",
                "repository": repo, "backlog_item": items[repo]["id"],
                "reason": reason[0], "detail": reason[1],
            })
    admission = resources()
    if not admission.get("admitted"):
        return _report(lane, {"status": "WAITING_FOR_RESOURCES", "repository": repo, "admission": admission})
    proof = None
    if lane.slot_limit > 1 and mve is None and items.get(repo) is not None and decide is None:
        if (type(getattr(owner_decision, "generation", None)) is not int
                or not getattr(owner_decision, "supervisor_instance_id", None)):
            return _report(lane, {"status": "OWNER_GENERATION_UNVERIFIED", "repository": repo})
    if (lane.slot_limit > 1 and mve is None and items.get(repo) is not None
            and type(getattr(owner_decision, "generation", None)) is int
            and getattr(owner_decision, "supervisor_instance_id", None)):
        proof = {"generation": owner_decision.generation, "supervisor_instance_id": owner_decision.supervisor_instance_id,
                 "release_sha": release_sha}
        if not slots.same_authority(authority_check(), proof):
            return _report(lane, {"status": "WAITING_FOR_OWNER_AUTHORITY", "repository": repo})
    if (verifying or parallel) and proof is None:
        return _report(lane, {"status": "VERIFYING_PRODUCT_SLOTS", "publications": published})
    if parallel:
        # One normal dispatch per resident turn, using the existing selection,
        # final admission and scope checks. Subsequent turns refill immediately.
        if len(coding_pending) >= lane.coding_dispatch_limit:
            return _report(lane, {"status": "WAITING_FOR_RUNTIME_LEASE", "repository": repo})
        return dispatch(lane, release_repo, ledger, repo, release_sha=release_sha, spawn=spawn, sync=sync,
                        owned_paths=owned_paths, lease_id="", item=items.get(repo),
                        model=decision.model if decision is not None else None,
                        route=decision.as_dict() if decision is not None else None,
                        slot_proof=proof, authority_check=authority_check, coding_pool=pool,
                        early_test_checkpoints=config.get("early_test_checkpoints") is True and config.get("checkpoint_publication") is True and config.get("checkpoint_continuation") is True,
                        interrupted_checkpoints=config.get("interrupted_checkpoints") is True and config.get("checkpoint_publication") is True and config.get("checkpoint_continuation") is True,
                        held_paths=({path for _, row in verifying if row["repository"] == repo for path in row.get("reserved_paths", [])}
                                    | {path for row in publication_holds.get(repo, []) for path in row["reserved_paths"]}))
    try:
        lease = pool.acquire(WORKER_LEASE_RUNTIME, WORKER_LEASE_ID, owner_pid=os.getpid())
    except Exception as exc:  # Never share the local model.
        return _report(lane, {"status": "WAITING_FOR_RUNTIME_LEASE", "repository": repo,
                              "detail": f"{type(exc).__name__}: {str(exc)[:200]}"})
    try:
        result = dispatch(lane, release_repo, ledger, repo, release_sha=release_sha, spawn=spawn, sync=sync,
                          owned_paths=owned_paths, lease_id=lease.lease_id, item=items.get(repo),
                          model=decision.model if decision is not None else None,
                          route=decision.as_dict() if decision is not None else None,
                          expected_base=mve["base_sha"] if mve is not None else None,
                          slot_proof=proof, authority_check=authority_check if proof is not None else None,
                          early_test_checkpoints=(config.get("early_test_checkpoints") is True and
                                                  config.get("checkpoint_publication") is True and
                                                  config.get("checkpoint_continuation") is True and mve is None),
                          interrupted_checkpoints=(config.get("interrupted_checkpoints") is True and
                                                   config.get("checkpoint_publication") is True and
                                                   config.get("checkpoint_continuation") is True and mve is None),
                          held_paths=({path for _, row in verifying if row["repository"] == repo
                                       for path in row.get("reserved_paths", [])}
                                      | {path for row in publication_holds.get(repo, [])
                                         for path in row["reserved_paths"]}))
    except BaseException:
        release_failed_dispatch(lane, pool, lease.lease_id)
        raise
    if result["status"] not in {"DISPATCHED", "WORKER_LAUNCH_UNCONFIRMED"}:
        pool.release(WORKER_LEASE_ID, lease.lease_id)
    if recovery_context is not None and result["status"] == "DISPATCHED" and result.get("packet_id"):
        origin_repo, failed_id, failed_packet, alternative_id = recovery_context
        if items[repo]["id"] != alternative_id:
            return result  # a later routing fallback is not the recorded diversion
        if backlog.record_recovery_diversion(
            lane.root, failed_id, failed_packet_id=failed_packet,
            alternative_packet_id=result["packet_id"], alternative_item_id=alternative_id,
        ):
            working_memory.record(
                lane.state_root, origin_repo, "LOCAL_FAILURE_ALTERNATIVE_DISPATCHED",
                packet_id=result["packet_id"],
                detail=f"{failed_id} failed in {failed_packet}; continued {alternative_id} in {repo}",
            )
    if completed:
        return _report(lane, {**result, "harvested": [{"status": row["status"], "packet_id": row.get("packet_id")}
                                                    for row in completed]})
    return result


def idle_diagnostics(lane: ProductLane, explained: list[dict[str, Any]], rejected: dict[str, list[str]]) -> dict[str, Any]:
    """Why every candidate is excluded, written beside the lane status so an idle lane is never opaque.

    The full per-item and per-request tables go to ``eligibility.json``; the status itself carries per-repository counts.
    A failure to gather them is recorded, never raised: diagnostics must not stop the rotation.
    """
    try:
        requests = roadmap_refill.request_status(lane.root)
        clarifications = roadmap_refill.current_clarifications(lane.root)
        atomic_json(lane.root / "eligibility.json", {
            "schema_version": 1, "observed_at_utc": _now(), "items": explained, "requests": requests,
            "malformed_backlog_items": rejected, "roadmap_clarifications": clarifications})
        return {"eligibility_file": "eligibility.json", "exclusions": backlog.summarize_exclusions(explained),
                "roadmap_clarification_count": len(clarifications),
                # Historical request files are preserved, not treated as live
                # missing-work blockers. An old missing-module error must not
                # send the scheduler back to work already merged in GitHub.
                "historical_request_count": sum(row.get("historical_request") is True for row in requests),
                "requests_waiting": [{key: row[key] for key in ("id", "repository", "builder", "blocked_by")}
                                     for row in requests if row.get("blocked_by")
                                     and row.get("head_is_current") is not False][:12],
                "malformed_backlog_items": sorted(rejected)[:12]}
    except Exception as exc:  # diagnostics are best effort
        return {"diagnostics_error": f"{type(exc).__name__}: {str(exc)[:160]}"}


def repository_unsupported(clone: Path, head: str) -> str | None:
    """Why the Python product lane cannot build this repository at all (e.g. an Unreal/C++ game), else None."""
    roots = scope_envelope(clone, head)
    return None if roots and python_packages(clone, head, roots) else "NO_PYTHON_PACKAGE_FOR_LOCAL_BUILDER"


def hand_to_capable_builder(lane: ProductLane, name: str, report: dict[str, Any], capable: dict[str, Any],
                            hold_for_local: bool = False, queue: list[dict[str, Any]] | None = None,
                            clone: Path | None = None) -> None:
    """Dispatch CAPABLE-routed requests within budget and record every outcome; failures never stop the rotation.

    With the local builder on, a slice that has not yet been tried locally waits for its local decomposition first.
    """
    for request in report.get("capable_requests", []):
        if cpp_lane.classify(request) is not None:  # native work is built by the local C++ lane, never by the paid builder
            continue
        if hold_for_local and task_decomposer.decomposable(request) and not task_decomposer.plan_path(
                lane.root, request["id"]).is_file():
            roadmap_refill.log_event(lane.root, "CAPABLE_HELD_FOR_LOCAL_DECOMPOSITION", name, request["id"],
                                     {"reason": "the local builder tries to decompose this slice first"})
            continue
        if queue is not None:  # admitted for the whole pass by admit_capable_requests, not by visiting order
            queue.append({"name": name, "request": request, "clone": clone})
            continue
        _dispatch_capable(lane, name, request, capable, clone)


def clean_finished_worktrees(lane: ProductLane) -> None:
    """The engine cleans up after itself: finished turn worktrees are archived and removed while no turn is active.

    Only the lane starts turns and it is here, so none can start meanwhile. Best effort: a failure is recorded and the
    rotation continues; the allocation gate still protects the disk.
    """
    if lane.active() is not None:
        return
    report: dict[str, Any] | None = None
    cleanup_error: str | None = None
    try:
        report = worktree_cleanup.auto_clean(lane.state_root)
    except Exception as exc:
        cleanup_error = f"{type(exc).__name__}: {str(exc)[:200]}"
        working_memory.record(lane.state_root, "<portfolio>", "WORKTREE_CLEANUP_FAILED", outcome="SKIPPED",
                              blocker=cleanup_error)
    # Disk accounting is evidence-only. It runs even if cleanup is not due or fails,
    # and can never grant deletion authority or interrupt product development.
    try:
        storage_receipt.record_storage_receipt(lane.state_root, report, cleanup_error=cleanup_error)
    except Exception as exc:
        working_memory.record(lane.state_root, "<portfolio>", "STORAGE_RECEIPT_FAILED", outcome="SKIPPED",
                              blocker=f"{type(exc).__name__}: {str(exc)[:200]}")
    if report and (report["removed"] or report["left_for_next_run"]):
        roadmap_refill.log_event(lane.root, "WORKTREES_CLEANED", "<portfolio>", "", {
            key: report[key] for key in ("worktrees", "eligible", "removed", "left_for_next_run")})


def focused_milestone_candidates(
    plans: list[dict[str, Any]], repos: list[str], busy: set[str],
    approved: list[dict[str, Any]], state: dict[str, Any], *, max_level: int,
    routable: Callable[[dict[str, Any]], bool] | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Return all eligible children of the oldest ready active milestone.

    Request authorability is not execution eligibility. In particular, an
    admitted child may be PENDING without any live packet. Use the canonical
    child revision and the backlog's own exclusion, not request readiness.
    This is a read-only candidate projection, not a reservation or lease.
    """
    done = {item["id"] for item in approved if backlog.is_done(item, state)}
    active = [p for p in plans if p.get("status") == "ACTIVE"
              and isinstance(p.get("parent_id"), str) and p["parent_id"]
              and p.get("repository") in repos and p["repository"] not in busy
              and isinstance(p.get("subtasks"), list)]
    for plan in sorted(active, key=lambda p: (str(p.get("created_at") or ""), p["parent_id"])):
        repository = plan["repository"]
        candidates = []
        seen = set()
        for sub in plan["subtasks"]:
            if not isinstance(sub, dict) or not isinstance(sub.get("key"), str):
                continue
            base = f"{plan['parent_id']}-{sub['key']}"
            if not isinstance(sub.get("depends_on"), list) or any(
                not isinstance(dep, str)
                or task_decomposer.child_slice_status(f"{plan['parent_id']}-{dep}", approved, state)[0] != "DONE"
                for dep in sub["depends_on"]
            ):
                continue
            status, latest_id = task_decomposer.child_slice_status(base, approved, state)
            if status != "PENDING" or latest_id in seen:
                continue
            matches = [item for item in approved if item["id"] == latest_id
                       and item["repository"] == repository
                       and backlog.lineage_base(item["id"]) == base
                       and item.get("roadmap_ref") == f"{plan.get('roadmap_ref')}.{sub['key']}"]
            if len(matches) != 1:
                continue
            item = matches[0]
            if backlog.exclusion(item, state, items=approved, done=done, max_level=max_level) is not None:
                continue
            if routable is None or routable(item):
                candidates.append((repository, item))
                seen.add(latest_id)
        if candidates:
            return candidates
    return []


def focused_milestone_candidate(
    plans: list[dict[str, Any]], repos: list[str], busy: set[str],
    approved: list[dict[str, Any]], state: dict[str, Any], *, max_level: int,
    routable: Callable[[dict[str, Any]], bool] | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """The single-worker lane consumes the first canonical sibling candidate."""
    candidates = focused_milestone_candidates(
        plans, repos, busy, approved, state, max_level=max_level, routable=routable,
    )
    return candidates[0] if candidates else None


def disjoint_milestone_candidates(
    candidates: list[tuple[str, dict[str, Any]]], *,
    reserved_paths: set[str], capacity: int,
) -> list[tuple[str, dict[str, Any]]]:
    """Conservative proposed batch; no live ownership or resource claim.

    Missing file envelopes cannot be proven disjoint. Normalize Windows path
    aliases and reject overlaps with existing reservations or selected peers.
    Batches are single-repository. Capacity is supplied by the caller;
    never silently raise a resource limit.
    """
    if type(capacity) is not int or capacity < 0:
        raise ValueError("milestone candidate capacity must be a nonnegative integer")

    def normalize(path: str) -> str:
        return path.replace(chr(92), "/").casefold().rstrip("/")

    # Only an explicit, typed inventory can establish that no paths are held.
    # Do not interpret unknown inventories as empty or iterate text as paths.
    if not isinstance(reserved_paths, (set, frozenset)) or any(
        not isinstance(path, str) for path in reserved_paths
    ):
        return []
    held = {normalize(path) for path in reserved_paths}
    selected = []
    repository = candidates[0][0] if candidates else None
    for repo, item in candidates:
        if len(selected) >= capacity:
            break
        if repo != repository:
            continue
        paths = {normalize(path) for path in backlog.edit_files(item)}
        if not paths or any(
            not path or path.startswith("/") or ":" in path
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or any(char in path for char in "*?[]")
            or any(part.rstrip(" .") != part
                   or re.fullmatch(r"(?:con|prn|aux|nul|com[1-9Â¹Â²Â³]|lpt[1-9Â¹Â²Â³])", part.split(".", 1)[0])
                   for part in path.split("/"))
            for path in paths
        ):
            continue
        if held and mutation_scopes_conflict(
            {"allowed_paths": sorted(paths)}, {"allowed_paths": sorted(held)},
        ):
            continue
        selected.append((repo, item))
        held.update(paths)
    return selected


def choose_failed_worker_alternative(
    selected_repo: str, repos: list[str], busy: set[str],
    chosen: dict[str, dict[str, Any]], approved: list[dict[str, Any]],
    state: dict[str, Any], *, max_level: int,
    routable: Callable[[dict[str, Any]], bool] | None = None,
    plans: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any], str] | None:
    """Use existing failure evidence to prefer one *different* eligible task.

    This is a single-cycle preference, not a second queue. A successful
    alternative launch is recorded against the exact failed packet in the
    existing backlog ledger, so restarting the supervisor cannot repeatedly
    postpone the same failed task. Ready siblings of its active milestone
    take precedence, then the existing portfolio fallback applies.
    """
    first = chosen.get(selected_repo)
    if first is None:
        return None
    row = state.get("items", {}).get(first["id"], {})
    failed_packet = backlog.failed_worker_evidence(row)
    if failed_packet is None:
        return None
    done = {item["id"] for item in approved if backlog.is_done(item, state)}
    start = repos.index(selected_repo) if selected_repo in repos else 0
    rotated = [*repos[start + 1:], *repos[:start]]
    candidates = [
        (repo, chosen[repo])
        for repo in rotated
        if repo != selected_repo and repo not in busy and repo in chosen
    ]
    # Keep the team on the same milestone after a worker failure if a
    # genuinely independent sibling is ready. Do not select another revision
    # of the failed child as a diversion; that would repeat the same work.
    lineage = backlog.lineage_base(first["id"])
    parent_plans = [
        p for p in plans or []
        if p.get("status") == "ACTIVE" and p.get("repository") == selected_repo
        and isinstance(p.get("parent_id"), str) and p["parent_id"]
        and isinstance(p.get("subtasks"), list)
        and any(
            isinstance(sub, dict) and isinstance(sub.get("key"), str)
            and lineage == f"{p['parent_id']}-{sub['key']}"
            and first.get("roadmap_ref") == f"{p.get('roadmap_ref')}.{sub['key']}"
            for sub in p["subtasks"]
        )
    ]
    if len(parent_plans) == 1:
        sibling = focused_milestone_candidate(
            parent_plans, repos, busy, approved, state, max_level=max_level,
            routable=lambda task: backlog.lineage_base(task["id"]) != lineage
            and (routable is None or routable(task)),
        )
        if sibling is not None:
            candidates.insert(0, sibling)
    # Stay productive even when no other repository has an eligible slice.
    candidates.extend(
        (selected_repo, item) for item in approved
        if item["repository"] == selected_repo and item["id"] != first["id"]
    )
    for repository, alternative in candidates:
        # A preselected alternative is only a hint. Bind it to one exact
        # current canonical row, including its repository and eligibility.
        matches = [item for item in approved if item["id"] == alternative["id"]]
        if len(matches) != 1 or matches[0]["repository"] != repository:
            continue
        alternative = matches[0]
        if backlog.lineage_base(alternative["id"]) == lineage:
            continue
        if backlog.exclusion(alternative, state, items=approved, done=done, max_level=max_level) is not None:
            continue
        if routable is not None and not routable(alternative):
            continue
        action = stall_recovery.recovery_decision(
            {"id": first["id"], "route": {"builder": "LOCAL"},
             "capability_level": first["level"]},
            reason=str(row.get("outcome") or "FAILED_IMPLEMENTATION"),
            attempts=int(row.get("attempts", 0)), owner_authorized=True,
            memory_available=True,
            eligible_alternatives=[{
                "id": alternative["id"], "eligible": True, "owner_approved": True,
            }],
        )
        if action["action"] == "CONTINUE_OTHER_LOCAL":
            return repository, alternative, failed_packet
    return None


def final_backlog_exclusion(
    item: dict[str, Any], approved: list[dict[str, Any]], state: dict[str, Any],
    *, max_level: int,
) -> tuple[str, str] | None:
    """Recheck canonical eligibility after selection, before acquiring a worker lease."""
    done = {candidate["id"] for candidate in approved if backlog.is_done(candidate, state)}
    return backlog.exclusion(item, state, items=approved, done=done, max_level=max_level)


def next_routable_backlog_item(
    repos: list[str], busy: set[str], approved: list[dict[str, Any]], state: dict[str, Any],
    *, max_level: int, profiles: dict[str, Any], free_gib: float,
    after_pressure: bool, exclude_item: str,
) -> tuple[str, dict[str, Any]] | None:
    """Use the existing canonical eligibility rules, never reopen a spent slice."""
    done = {item["id"] for item in approved if backlog.is_done(item, state)}
    for repository in repos:
        if repository in busy:
            continue
        for item in approved:
            if item["repository"] != repository or item["id"] == exclude_item:
                continue
            if backlog.exclusion(item, state, items=approved, done=done, max_level=max_level) is not None:
                continue
            route = model_routing.route(item["level"], profiles, free_gib, after_pressure=after_pressure)
            if route.model is not None:
                return repository, item
    return None


def next_routable_local_repository(
    repos: list[str], busy: set[str], items: dict[str, dict[str, Any]],
    profiles: dict[str, Any], free_gib: float, *, after_pressure: bool, exclude: str,
) -> str | None:
    """Find already approved, measured-routable work without inventing authority."""
    for candidate in repos:
        if candidate == exclude or candidate in busy or candidate not in items:
            continue
        route = model_routing.route(items[candidate].get("level"), profiles, free_gib,
                                    after_pressure=after_pressure)
        if route.model is not None:
            return candidate
    return None


def local_escalation_authorized(capable: dict[str, Any], *, draft_locally: bool) -> bool:
    """Optional escalation cannot consume LOCAL work without explicit authorization.

    A Claude window or an enabled capable builder is not permission to route
    ordinary local tasks away from Ollama. Local-only proving mode always wins.
    """
    return (draft_locally and capable.get("enabled") is True
            and capable.get("allow_local_escalation") is True
            and capable.get("local_only_proving_mode") is not True)


def reroute_slices_the_local_lane_cannot_verify(
    report: dict[str, Any], *, already_local: frozenset[str] = frozenset()
) -> list[dict[str, Any]]:
    """Move LOCAL Level 1 slices that declare too few acceptance examples to the capable builder; returns what moved.

    The local lane builds only against the roadmap's own independent examples (a self-authored oracle is refused), so a
    slice without them was reported NEEDS_ACCEPTANCE_EXAMPLES on every pass and nothing ever built it: measured on the live
    engine, 2026-11-15 (knowledge-engine-core core-online-evidence-failure-classification, VoiceStudio
    s5-full-render-codec-args). The capable builder needs no examples: it works from the slice's objective and acceptance
    criteria, and the engine verifies its change with the repository's own preflight before any pull request exists.
    """
    kept: list[dict[str, Any]] = []
    moved: list[dict[str, Any]] = []
    # process_drafts() has already admitted matching owner-approved local
    # drafts during refill_repository(). A missing roadmap example is NOT
    # authority to re-route a successfully admitted draft to cloud-capable
    # execution. Preserve the original LOCAL ledger and worker lifecycle.
    admitted = set(report.get("admitted") or []) | set(already_local)
    for request in report.get("local_requests", []):
        # Executable Godot work has its own fixed, independently checked
        # SceneTree oracle. Python acceptance_examples are irrelevant and
        # must never route this approved LOCAL work into a paid builder.
        godot_authorized = gdscript_lane.eligible(
            request, repository=str(request.get("repository") or ""),
            base=str(request.get("exact_head") or ""),
        )
        if (not godot_authorized and request.get("id") not in admitted
                and local_drafter.missing_examples(request)):
            moved.append({**request, "route": {**request["route"], "builder": roadmap_refill.CAPABLE,
                                               "reason": "LOCAL_SLICE_WITHOUT_ACCEPTANCE_EXAMPLES", "was": "LOCAL"}})
        else:
            kept.append(request)
    if moved:
        report["local_requests"] = kept
        report["capable_requests"] = [*report.get("capable_requests", []), *moved]
    return moved


def spawn_capable_engine(release_repo: Path, release_sha: str, job_file: Path, log_path: Path) -> int:
    """Launch the in-engine capable build like a product worker: release-bound, its own process."""
    env = {**os.environ, "PYTHONPATH": str(Path(release_repo) / "src"), "IRON_GOD_ACCEPTED_SHA": release_sha}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with log_path.open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, str(Path(release_repo) / "scripts" / "iron_god_capable_engine_runner.py"), "--job",
             str(job_file)], cwd=str(release_repo), env=env, stdout=log, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, creationflags=flags)
    return process.pid


def capable_engine_effects(lane: ProductLane, capable: dict[str, Any], clone: Path | None) -> dict[str, Any] | None:
    """What the in-engine builder needs from the lane, or None when it cannot run here (no release, no clone)."""
    release, lease_pool = capable.get("release"), capable.get("lease_pool")
    if capable.get("transport") != capable_builder.ENGINE_TRANSPORT or release is None or clone is None:
        return None
    release_repo, release_sha = release

    def reserve() -> str | None:
        """The same runtime lease as a worker or a draft: one writer, and never beside the local model."""
        if lane.active() is not None or roadmap_progress.verifying(lane.workspaces / "progress") \
                or local_drafter.drafting_in_progress(lane.root):
            return None
        if lease_pool is None:
            return "unleased"
        try:
            return lease_pool.acquire(WORKER_LEASE_RUNTIME, WORKER_LEASE_ID, owner_pid=os.getpid()).lease_id
        except Exception:
            return None

    return {"clone": clone, "worktrees": lane.worktrees, "model": capable.get("model"), "reserve": reserve,
            "release": (lambda lease_id: lease_pool.release(WORKER_LEASE_ID, lease_id)) if lease_pool is not None else None,
            "spawn": lambda job_file: spawn_capable_engine(
                release_repo, release_sha, job_file, lane.reports / f"capable-engine-{job_file.stem}.log")}


def _dispatch_capable(lane: ProductLane, name: str, request: dict[str, Any], capable: dict[str, Any],
                      clone: Path | None = None) -> None:
    transport = capable.get("transport", capable_builder.ROUTINE_TRANSPORT)
    try:
        result = capable_builder.dispatch_request(request, lane_root=lane.root, enabled=capable["enabled"],
                                                  daily_limit=capable["daily_limit"], transport=transport,
                                                  engine=None if capable.get("local_only_proving_mode") else
                                                  capable_engine_effects(lane, capable, clone),
                                                  local_only=capable.get("local_only_proving_mode") is True)
    except Exception as exc:  # a routine API error is a recorded blocker, not a crash
        result = {"dispatched": False, "reason": f"CAPABLE_BUILDER_ERROR: {type(exc).__name__}"}
    kind = "CAPABLE_DISPATCHED" if result.get("dispatched") else "CAPABLE_NOT_DISPATCHED"
    roadmap_refill.log_event(lane.root, kind, name, request["id"],
                             {key: value for key, value in result.items() if key != "dispatched"})
    working_memory.record(lane.state_root, name, kind, detail=f"{request['id']}: {result.get('reason')}",
                          outcome=None if result.get("dispatched") else "BLOCKED")


def admit_capable_requests(lane: ProductLane, queue: list[dict[str, Any]], capable: dict[str, Any]) -> None:
    """Admit this pass's capable candidates together: fair, deterministic, and never the whole budget in one burst."""
    if not queue:
        return
    if capable.get("strategic_upgrades_only") is True:
        # A scheduled Claude window is a bonus for owner-approved systemic
        # upgrades, not a reason to consume tokens on ordinary product slices.
        chosen = strategic_upgrades.strategic_upgrade_candidates(
            [item["request"] for item in queue],
            cloud_authorized=capable.get("cloud_authorized") is True,
            remaining_tokens=capable.get("remaining_tokens", 0),
            window_open=capable.get("window_open") is True,
        )
        permitted = {request["id"] for request in chosen}
        queue = [item for item in queue if item["request"]["id"] in permitted]
        queue.sort(key=lambda item: next(i for i, req in enumerate(chosen) if req["id"] == item["request"]["id"]))
        if not queue:
            return
    now = time.time()
    rows = capable_builder._rows(capable_builder.dispatch_state(lane.root))
    if not capable["enabled"] or capable.get("local_only_proving_mode"):
        # Explicit local-only proving mode overrides even an enabled/token-configured capable builder.
        # All CAPABLE requests remain visible blockers; none may consume Claude tokens.
        for item in capable_admission.sorted_candidates(queue, rows, now):
            _dispatch_capable(lane, item["name"], item["request"], capable, item.get("clone"))
        return
    eligible = []
    for item in queue:  # a request the existing guards would refuse must not use up a pass slot (read-only check)
        try:
            guard = capable_builder.decide(item["request"], lane_root=lane.root, enabled=True,
                                           daily_limit=capable["daily_limit"], now=now,
                                           transport=capable.get("transport", capable_builder.ROUTINE_TRANSPORT))
        except Exception:
            guard = {"dispatch": True, "reason": "WITHIN_BUDGET"}  # let the dispatch-time guard decide and record it
        if guard["dispatch"] or guard["reason"] == "DAILY_BUDGET_EXHAUSTED":
            eligible.append(item)
        else:
            roadmap_refill.log_event(lane.root, "CAPABLE_NOT_DISPATCHED", item["name"], item["request"]["id"],
                                     {key: value for key, value in guard.items() if key != "dispatch"})
    verdict = capable_admission.plan(eligible, rows, capable["daily_limit"], now)
    for held in verdict["deferred"]:
        item = held["candidate"]
        roadmap_refill.log_event(lane.root, "CAPABLE_NOT_DISPATCHED", item["name"], item["request"]["id"],
                                 {"reason": held["reason"], "remaining": verdict["remaining"],
                                  "pass_cap": verdict["pass_cap"], "next_slot_at": verdict["next_slot_at"]})
    for item in verdict["admit"]:
        _dispatch_capable(lane, item["name"], item["request"], capable, item.get("clone"))


def spawn_draft_author(release_repo: Path, release_sha: str, request_file: Path, clone: Path, base: str, result: Path,
                       log_path: Path) -> int:
    """Launch the local draft author like a product worker: release-bound, its own process."""
    env = {**os.environ, "PYTHONPATH": str(Path(release_repo) / "src"), "IRON_GOD_ACCEPTED_SHA": release_sha}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with log_path.open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, str(Path(release_repo) / "scripts" / "iron_god_draft_author.py"), "--request",
             str(request_file), "--clone", str(clone), "--base", base, "--result", str(result)],
            cwd=str(release_repo), env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=flags)
    return process.pid


def draft_with_local_builder(lane: ProductLane, name: str, report: dict[str, Any], clone: Path, head: str,
                             release: tuple[Path, str] | None, lease_pool: Any = None) -> None:
    """Harvest and start local draft jobs for LOCAL-routed Level 1 requests; outcomes are logged, never fatal."""
    if release is None:
        return
    release_repo, release_sha = release

    def reserve_model() -> str | None:
        """The draft takes the same runtime lease as a worker, so no repair or build runs beside the local model."""
        if lease_pool is None:
            return None
        try:
            return lease_pool.acquire(WORKER_LEASE_RUNTIME, WORKER_LEASE_ID, owner_pid=os.getpid()).lease_id
        except Exception:
            return None

    def release_model(lease_id: str) -> None:
        lease_pool.release(WORKER_LEASE_ID, lease_id)

    try:
        outcomes = local_drafter.advance(
            lane.root, report.get("local_requests", []), clone, head,
            spawn=lambda request_file, tree, base, out: spawn_draft_author(
                release_repo, release_sha, request_file, tree, base, out, lane.reports / f"draft-{out.stem}.log"),
            may_start=lane.active() is None and not roadmap_progress.verifying(lane.workspaces / "progress"),
            reserve=reserve_model, release=release_model,
            extra={"attempted_functions": sorted(working_memory.attempted_functions(lane.state_root, name))})
    except Exception as exc:  # drafting is best-effort; other repositories and the rotation continue
        outcomes = [{"id": name, "status": "ERROR", "reason": f"{type(exc).__name__}: {str(exc)[:200]}"}]
    log_draft_outcomes(lane, name, outcomes)


def spawn_cpp_author(release_repo: Path, release_sha: str, request_file: Path, clone: Path, base: str, result: Path,
                     log_path: Path) -> int:
    """Launch the local C++ author like a product worker: release-bound, its own process."""
    env = {**os.environ, "PYTHONPATH": str(Path(release_repo) / "src"), "IRON_GOD_ACCEPTED_SHA": release_sha}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with log_path.open("ab") as log:
        return subprocess.Popen(
            [sys.executable, str(Path(release_repo) / "scripts" / "iron_god_cpp_author.py"), "--request", str(request_file),
             "--clone", str(clone), "--base", base, "--result", str(result)],
            cwd=str(release_repo), env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=flags).pid


def build_native_requests(lane: ProductLane, name: str, report: dict[str, Any], clone: Path, head: str,
                          release: tuple[Path, str] | None) -> None:
    """Advance the local C++ lane for this repository's native requests; outcomes are logged, never fatal."""
    # Everward's active owner-directed stack is Godot/GDScript; the old C++
    # profile must not silently restart obsolete Unreal development.
    native = [r for r in report.get("capable_requests", [])
              if r.get("repository") != "jweter/Project-Everward"
              and cpp_lane.classify(r) is not None]
    if not native or release is None:
        return
    release_repo, release_sha = release
    try:
        outcomes = cpp_lane.advance(
            lane.root, native,
            may_start=lane.active() is None and not roadmap_progress.verifying(lane.workspaces / "progress"),
            spawn=lambda request_file, result: spawn_cpp_author(
                release_repo, release_sha, request_file, clone, head, result, lane.reports / f"cpp-{result.stem}.log"),
            alive=lambda pid: owner_controller.process_start_fingerprint(pid) is not None)
    except Exception as exc:  # native building is best-effort; the rest of the rotation continues
        outcomes = [{"id": name, "status": "ERROR", "reason": f"{type(exc).__name__}: {str(exc)[:200]}"}]
    try:
        def add_publication(packet_id: str, item: dict[str, Any]) -> None:
            items = lane.publications()["items"]
            items.setdefault(packet_id, item)
            _save_publications(lane, items)

        if lane.active() is None:
            outcomes += cpp_lane.finalize(
                lane.root, native, add_publication=add_publication,
                save_report=lambda verifier, data: atomic_json(lane.reports / f"{verifier}-verification.json", data))
    except Exception as exc:  # a failed hand-off is recorded and retried next cycle
        outcomes.append({"id": name, "status": "ERROR", "reason": f"{type(exc).__name__}: {str(exc)[:200]}"})
    for row in outcomes:
        roadmap_refill.log_event(lane.root, "CPP_" + str(row["status"]), name, str(row["id"]), {"reason": row.get("reason", "")})
        working_memory.record(lane.state_root, name, "CPP_" + str(row["status"]), detail=f"{row['id']}: {row.get('reason', '')}",
                              outcome=None if row["status"] in ("STARTED", "BUILT_AND_VERIFIED", "PUBLICATION_REGISTERED") else "BLOCKED")


def spawn_godot_author(release_repo: Path, release_sha: str, request_file: Path, result_file: Path,
                       clone: Path, head: str, log_path: Path, *, model: str, state_root: Path) -> dict[str, Any]:
    """Release-pinned Godot worker; never push, merge, or loosen the owner grant."""
    env = {**os.environ, "PYTHONPATH": str(Path(release_repo) / "src"),
           "IRON_GOD_ACCEPTED_SHA": release_sha}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with log_path.open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, str(Path(release_repo) / "scripts" / "iron_god_gdscript_author.py"),
             "--request", str(request_file), "--result", str(result_file),
             "--clone", str(clone), "--base", head, "--release-repo", str(release_repo),
             "--model", model, "--state-root", str(state_root)],
            cwd=str(release_repo), env=env, stdout=log, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, creationflags=flags,
        )
    return {"pid": process.pid, "process_start_fingerprint":
            owner_controller.process_start_fingerprint(process.pid) or "",
            "host": owner_controller.socket.gethostname()}


def godot_job_outcome(lane: ProductLane, request: dict[str, Any], outcome: dict[str, Any]) -> None:
    """Observational progress from the same bounded roadmap/working-memory ledger."""
    status = str(outcome.get("status") or "UNKNOWN")
    if status in {"RUNNING", "WAITING_FOR_OTHER_LOCAL_WORK"}:
        return
    repo, ident = request["repository"], request["id"]
    roadmap_refill.log_event(lane.root, "GODOT_" + status, repo, ident,
                             {"reason": outcome.get("reason", "")})
    working_memory.record(
        lane.state_root, repo, "GODOT_" + status,
        detail=f"{ident}: {str(outcome.get('reason') or '')[:160]}",
        outcome="BLOCKED" if status in {"NOT_READY", "FAILED", "VERIFICATION_FAILED",
                                        "NEEDS_RECONCILIATION", "NOT_AUTHORIZED"} else None,
    )


def harvest_godot_jobs(lane: ProductLane, lease_pool: Any, *, release_sha: str | None = None) -> None:
    """Harvest on *every* pass, even when the roadmap's 10-minute refill is not due."""
    if lease_pool is None:
        return
    _reserve, release = runtime_lease(lease_pool)
    for job in gdscript_lane.pending_jobs(lane.root):
        request = job.get("request")
        if not isinstance(request, dict) or not request.get("repository"):
            continue
        try:
            result = gdscript_lane.advance(
                lane.root, request, base=str(job["base"]), clone=lane.clone(request["repository"]),
                may_start=False, reserve=lambda: None, release=release, spawn=lambda *_args: None,
                liveness=worker_liveness,
                authorized=lambda: release_sha is not None and owner_controller.evaluate(
                    owner_controller.control_root(lane.state_root), release_sha=release_sha).permitted is True,
            )
            if result["status"] == "BUILT" and gdscript_lane.read_job(lane.root, request).get("draft_checkpoint"):
                # Remote draft completion needs a fresh admitted graph request.
                result = {"status": "WAITING_FOR_DRAFT_ADMISSION"}
            elif result["status"] == "BUILT":
                result = gdscript_lane.finalize(
                    lane.root, request,
                    save_report=lambda verifier, data: atomic_json(
                        lane.reports / f"{verifier}-verification.json", data),
                    add_publication=lambda verifier, item: _add_godot_publication(lane, verifier, item, request),
                )
            if result["status"] not in {"RUNNING", "WAITING_FOR_OTHER_LOCAL_WORK"}:
                godot_job_outcome(lane, request, result)
        except Exception as exc:
            godot_job_outcome(lane, request, {
                "status": "NEEDS_RECONCILIATION",
                "reason": f"HARVEST_EXCEPTION: {type(exc).__name__}: {str(exc)[:140]}",
            })


def _add_godot_publication(lane: ProductLane, verifier: str, item: dict[str, Any],
                           request: dict[str, Any]) -> None:
    """Persist the exact packet consumed by the existing PR merger *before* publishing.

    The common publication flow loads packets/{verifier}.json immediately
    after merging to record product memory and completion evidence. Without
    this packet, a green Godot PR would merge but remain falsely BLOCKED.
    """
    if item.get("lane") != "godot" or item.get("source_request_id") != request.get("id"):
        raise RuntimeError("GODOT_PUBLICATION_REQUEST_BINDING_INVALID")
    if item.get("base_sha") != request.get("exact_head"):
        raise RuntimeError("GODOT_PUBLICATION_BASE_MISMATCH")
    packet = {
        "schema_version": 1, "packet_id": verifier,
        "project": "everward", "repository": request["repository"],
        "branch": item["branch"], "base_sha": item["base_sha"],
        "task": request["objective"], "source_ref": request.get("roadmap_ref", ""),
        "slice": {"id": request["id"], "level": request["capability_level"],
                  "title": request["objective"], "build": None,
                  "gdscript": request["gdscript"]},
    }
    packet_file = lane.packets / f"{verifier}.json"
    if packet_file.is_file():
        if lane._json(packet_file, None) != packet:
            raise RuntimeError("GODOT_PUBLICATION_PACKET_CONFLICT")
    else:
        atomic_json(packet_file, packet)
    records = lane.publications()["items"]
    if verifier in records and records[verifier] != item:
        # Recovery after common delivery has already advanced a registered draft.
        old = records[verifier]
        keys = ("repository", "branch", "head_sha", "base_sha", "verified_by", "source_request_id", "pr", "published_at")
        if (item.get("checkpoint_completion_verified") is not True or old.get("checkpoint_completion_verified") is not True
                or any(old.get(k) != item.get(k) for k in keys)):
            raise RuntimeError("GODOT_PUBLICATION_RECORD_CONFLICT")
    records.setdefault(verifier, item)
    _save_publications(lane, records)


def godot_draft_context(lane: ProductLane, current: dict, clone: Path, release: tuple[Path, str],
                        workflow_trees: dict[str, str]) -> dict[str, Callable]:
    """Bind opt-in draft mutation to the exact reviewed target workflow tree.

    A fresh remote main observation proves the compiled graph is still current.
    This is a commissioning proof, not a new source of work authority.
    """
    repo, base = current["repository"], current["exact_head"]
    release_repo, release_sha = release
    transport = godot_draft.transport
    scope = [current["gdscript"]["module"], current["gdscript"]["test_script"]]
    if current.get("graph_path"):
        scope.append(current["graph_path"])
    pid = "godot-" + gdscript_lane.job_path(lane.root, current).stem
    def authorized() -> bool:
        return owner_controller.evaluate(owner_controller.control_root(lane.state_root), release_sha=release_sha).permitted is True
    def current_request() -> dict | None:
        transport.verify_origin(clone, repo)
        if transport.remote_head(clone, "main") != base:
            return None
        return current
    def protected(name: str) -> bool:
        approved = workflow_trees.get(name)
        if not isinstance(approved, str) or not re.fullmatch(r"[0-9a-f]{40}", approved) or name != repo:
            return False
        tree = _git(clone, "rev-parse", base + ":.github/workflows")
        return (tree.returncode == 0 and tree.stdout.strip() == approved and checkpoints.protection_ready(release_repo)
                and current_request() is not None)
    def foreign_paths(pr: dict | None) -> list[str]:
        if not checkpoints._no_overlap(lane, {"packet_id": pid, "repository": repo, "reserved_paths": scope}):
            return scope  # fail closed on overlapping active or orphaned local claims
        if pr is not None:
            paths = transport.other_pr_paths(repo, pid, pr)
        else:
            rows = json.loads(transport._run("gh", "pr", "list", "--repo", repo, "--state", "open", "--limit", "100",
                                             "--json", "files,changedFiles"))
            if not isinstance(rows, list) or len(rows) >= 100:
                raise ValueError("GODOT_OPEN_PR_SCOPE_UNVERIFIED")
            paths = []
            for row in rows:
                files = row.get("files") if isinstance(row, dict) else None
                if (not isinstance(files, list) or type(row.get("changedFiles")) is not int or len(files) != row["changedFiles"]
                        or any(not isinstance(f, dict) or not isinstance(f.get("path"), str) or not f["path"] for f in files)):
                    raise ValueError("GODOT_OPEN_PR_SCOPE_UNVERIFIED")
                paths.extend(f["path"] for f in files)
        return sorted(set(paths) | set(checkpoints.checkpoint_owned_paths(lane, lambda _: [], repo)))
    return {"authorized": authorized, "current_request": current_request, "protection_ready": protected,
            "foreign_paths": foreign_paths}


def build_godot_requests(lane: ProductLane, name: str, report: dict[str, Any], clone: Path, head: str,
                         release: tuple[Path, str] | None, lease_pool: Any,
                         *, checkpoint_workflows: dict[str, str] | None = None) -> None:
    """Start at most one declared, local, owner-authorized Godot request."""
    if release is None or lease_pool is None:
        return
    release_repo, release_sha = release
    owner = owner_controller.evaluate(
        owner_controller.control_root(lane.state_root), release_sha=release_sha,
    )
    if owner.permitted is not True:
        return
    checkpoint_workflows = checkpoint_workflows if name in (checkpoint_workflows or {}) else None
    candidates = [r for r in report.get("local_requests", [])
                  if gdscript_lane.eligible(r, repository=name, base=head)
                  or (checkpoint_workflows and gdscript_lane.eligible({**r, "reserved_conflicts": []}, repository=name, base=head)
                      and gdscript_lane.read_job(lane.root, r).get("draft_checkpoint"))]
    if not candidates:
        return
    reserve, give_back = runtime_lease(lease_pool)
    for request in candidates:
        try:
            current = request
            job = gdscript_lane.read_job(lane.root, request)
            journal = job.get("draft_checkpoint")
            start_fence = None
            if journal or (checkpoint_workflows and job.get("preserved_checkpoint")):
                if not checkpoint_workflows:
                    godot_job_outcome(lane, request, {"status": "WAITING_FOR_CHECKPOINT_COMMISSIONING"})
                    continue
                context = godot_draft_context(lane, current, clone, release, checkpoint_workflows)
                original = job.get("request")
                if not godot_draft._same_request(original, current):
                    raise ValueError("GODOT_DRAFT_REQUEST_CHANGED")
                if job.get("state") == "BUILT":
                    if journal.get("state") not in {"COMPLETED_DRAFT", "READY_INTENT"}:
                        godot_draft.stage_completed(lane.root, original, clone, **context,
                            save_report=lambda pid, data: atomic_json(lane.reports / f"{pid}-verification.json", data))
                    result = godot_draft.handoff_completed(lane.root, original, clone, **context,
                        read_report=lambda pid: lane._json(lane.reports / f"{pid}-verification.json", {}),
                        register=lambda pid, item: _add_godot_publication(lane, pid, item, original))
                    godot_job_outcome(lane, original, result)
                    continue
                if job.get("state") == "FAILED" and job.get("preserved_checkpoint"):
                    godot_draft.advance(lane.root, original, clone, **context)
                if job.get("state") not in {"FAILED", "WAITING"}:
                    continue
                def adopt() -> dict | None:
                    latest = context["current_request"]()
                    if latest is None:
                        return None
                    return godot_draft.adoption(lane.root, latest, clone, authorized=context["authorized"],
                        protection_ready=context["protection_ready"], foreign_paths=context["foreign_paths"])
                if adopt() != original:
                    godot_job_outcome(lane, current, {"status": "WAITING_FOR_CHECKPOINT_ADOPTION"})
                    continue
                request = original
                start_fence = lambda: adopt() == original
            # Use the same measured per-model memory/capability routing as
            # the main Product lane, not Ollama's unrelated default 7B model.
            selected = model_routing.route(
                1, load_profiles(lane.state_root), available_gib(),
                after_pressure=recent_pressure(),
            )
            if selected.model is None:
                godot_job_outcome(lane, request, {
                    "status": ("WAITING_FOR_MEMORY" if selected.reason.startswith(
                        ("WAITING_FOR_MEMORY", "AVAILABLE_MEMORY_UNKNOWN"))
                        else "WAITING_FOR_CALIBRATION"),
                    "reason": selected.reason,
                })
                continue
            may_start = (lane.active() is None
                         and not local_drafter.drafting_in_progress(lane.root)
                         and not task_decomposer.planning_in_progress(lane.root)
                         and not roadmap_progress.verifying(lane.workspaces / "progress"))
            result = gdscript_lane.advance(
                lane.root, request, base=head, clone=clone, may_start=may_start,
                reserve=reserve, release=give_back,
                spawn=lambda request_file, result_file, source, exact_head: spawn_godot_author(
                    release_repo, release_sha, request_file, result_file, source, exact_head,
                    lane.reports / f"godot-{result_file.stem}.log",
                    model=selected.model, state_root=lane.state_root),
                liveness=worker_liveness,
                authorized=lambda: owner_controller.evaluate(
                    owner_controller.control_root(lane.state_root), release_sha=release_sha).permitted is True,
                start_fence=start_fence,
            )
            if result["status"] == "BUILT" and gdscript_lane.read_job(lane.root, request).get("draft_checkpoint"):
                result = {"status": "WAITING_FOR_DRAFT_ADMISSION"}
            elif result["status"] == "BUILT":
                result = gdscript_lane.finalize(
                    lane.root, request,
                    save_report=lambda verifier, data: atomic_json(
                        lane.reports / f"{verifier}-verification.json", data),
                    add_publication=lambda verifier, item: _add_godot_publication(lane, verifier, item, request),
                )
        except Exception as exc:
            result = {"status": "NEEDS_RECONCILIATION",
                      "reason": f"{type(exc).__name__}: {str(exc)[:180]}"}
        godot_job_outcome(lane, request, result)
        if result.get("status") in {"STARTED", "RUNNING", "NEEDS_RECONCILIATION",
                                    "PUBLICATION_REGISTERED"}:
            break


def spawn_decompose_author(release_repo: Path, release_sha: str, request_file: Path, clone: Path, base: str,
                           result: Path, log_path: Path) -> int:
    """Launch the local decomposition author like a product worker: release-bound, its own process."""
    env = {**os.environ, "PYTHONPATH": str(Path(release_repo) / "src"), "IRON_GOD_ACCEPTED_SHA": release_sha}
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as log:
        return subprocess.Popen(
            [sys.executable, str(Path(release_repo) / "scripts" / "iron_god_decompose_author.py"), "--request",
             str(request_file), "--clone", str(clone), "--base", base, "--result", str(result)], cwd=str(release_repo),
            env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags).pid


def decompose_with_local_builder(lane: ProductLane, name: str, report: dict[str, Any], clone: Path, head: str,
                                 release: tuple[Path, str] | None, lease_pool: Any = None) -> None:
    """Plan (with the local model) the Level 3+ slices the local builder cannot take whole; never fatal."""
    if release is None:
        return
    release_repo, release_sha = release

    def reserve_model() -> str | None:
        if lease_pool is None:
            return None
        try:
            return lease_pool.acquire(WORKER_LEASE_RUNTIME, WORKER_LEASE_ID, owner_pid=os.getpid()).lease_id
        except Exception:
            return None

    try:
        outcomes = task_decomposer.advance(
            lane.root, report.get("capable_requests", []), clone, head,
            spawn=lambda request_file, tree, base, out: spawn_decompose_author(
                release_repo, release_sha, request_file, tree, base, out, lane.reports / f"decompose-{out.stem}.log"),
            may_start=(lane.active() is None and not local_drafter.drafting_in_progress(lane.root)
                       and not roadmap_progress.verifying(lane.workspaces / "progress")),
            reserve=reserve_model, release=(lambda lease_id: lease_pool.release(WORKER_LEASE_ID, lease_id))
            if lease_pool is not None else None)
    except Exception as exc:  # decomposition is best-effort; the stronger builder keeps the slice
        outcomes = [{"id": name, "status": "ERROR", "reason": f"{type(exc).__name__}: {str(exc)[:200]}"}]
    log_draft_outcomes(lane, name, outcomes, prefix="LOCAL_DECOMPOSE_")


def log_draft_outcomes(lane: ProductLane, name: str | None, outcomes: list[dict[str, Any]],
                       prefix: str = "LOCAL_DRAFT_") -> None:
    """Ledger + working memory for draft outcomes; ``name`` None means each outcome names its own repository."""
    recent = roadmap_refill.load_store(lane.root)["ledger"][-100:]
    for outcome in outcomes:
        repository = outcome.get("repository") or name or "<portfolio>"  # a harvested job belongs to ITS repository
        kind = prefix + outcome["status"]
        standing_ask = {"NEEDS_ACCEPTANCE_EXAMPLES", "NEEDS_INDEPENDENT_ACCEPTANCE_EVIDENCE"}
        if outcome["status"] in standing_ask and any(
                e["kind"] == kind and e["id"] == outcome["id"] and e["detail"].get("reason") == outcome.get("reason")
                for e in recent):
            continue  # standing blockers are logged once, not on every supervisor pass
        roadmap_refill.log_event(lane.root, kind, repository, outcome["id"], outcome)
        working_memory.record(lane.state_root, repository, kind, detail=f"{outcome['id']}: {outcome.get('reason', '')}"[:200],
                              outcome="BLOCKED" if outcome["status"] in {"FAILED", "ERROR", *standing_ask}
                              else None)
    if any(o.get("status") == "WAITING_FOR_MEMORY" for o in outcomes):
        # The local model could not start the roadmap's decomposition or drafting for lack of memory: that is a development
        # stall too, so the owner's standing Dev Mode rule must see it (it asks only whether closing programs would help).
        model = default_ollama_model().split("/", 1)[-1]
        stall = {"required_gib": model_routing.required_gib(model), "available_gib": available_gib()}
        lane.planning_memory_wait = stall  # carried to this pass's final report so the stall clock is not reset
        _dev_mode_tick(lane, {"status": "WAITING_FOR_MEMORY", "work_waiting": True, "route": stall})


def spawn_progress_preflight(release_repo: Path, release_sha: str, worktree: Path, result: Path,
                              log_path: Path) -> int:
    """Launch the progress preflight runner exactly like a product worker: release-bound, its own process."""
    env = {**os.environ, "PYTHONPATH": str(Path(release_repo) / "src"), "IRON_GOD_ACCEPTED_SHA": release_sha}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with log_path.open("ab") as log:
        from .iron_god_progress_process import launch

        def check() -> None:
            if evaluate_execution_authority(release_sha=release_sha).permitted is not True:
                raise RuntimeError("EXECUTION_AUTHORITY_REVOKED")

        return launch(
            [sys.executable, str(Path(release_repo) / "scripts" / "iron_god_progress_preflight.py"),
             "--worktree", str(worktree), "--result", str(result)], worktree, result, check=check,
            cwd=str(release_repo), env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=flags)


def runtime_lease(lease_pool: Any) -> tuple[Callable[[], str | None], Callable[[str], None]]:
    """Reserve/release callables for the shared runtime lease a worker uses (reserve gives None if it is taken)."""

    def reserve() -> str | None:
        if lease_pool is None:
            return None
        try:
            return lease_pool.acquire(WORKER_LEASE_RUNTIME, WORKER_LEASE_ID, owner_pid=os.getpid()).lease_id
        except Exception:
            return None

    def release(lease_id: str) -> None:
        lease_pool.release(WORKER_LEASE_ID, lease_id)

    return reserve, release


def record_roadmap_progress(lane: ProductLane, name: str, clone: Path, head: str, items: list[dict[str, Any]],
                            state: dict[str, Any], release: tuple[Path, str] | None = None,
                            lease_pool: Any = None) -> None:
    """Advance the mechanical graph-progress job for ``name``; outcomes are logged, never fatal.

    The repository's native preflight runs in its own process and only while no worker is active, so the supervisor
    heartbeat never stalls and heavy checks stay serial. Without a release identity nothing is started.
    """
    if release is None:
        return
    release_repo, release_sha = release
    reserve, give_back = runtime_lease(lease_pool)
    try:
        result = roadmap_progress.record_progress(
            lane.root, lane.state_root, name, clone, head, items=items, state=state,
            publications=lane.publications()["items"], workspace=lane.workspaces / "progress",
            spawn=lambda tree, out: spawn_progress_preflight(release_repo, release_sha, tree, out,
                                                             lane.reports / f"progress-{out.stem}.log"),
            may_start=lane.active() is None and not local_drafter.drafting_in_progress(lane.root),
            reserve=reserve if lease_pool is not None else None, release=give_back,
            dependency_inputs=roadmap_progress.dependency_context(release_repo, clone))
    except Exception as exc:  # recording progress is best-effort; the overlay already lets the engine continue
        result = {"status": "ERROR", "reason": f"{type(exc).__name__}: {str(exc)[:200]}"}
    if result["status"] in {"OPENED", "BLOCKED", "ERROR"}:
        roadmap_refill.log_event(lane.root, "PROGRESS_" + result["status"], name, result.get("branch") or name, result)
        working_memory.record(lane.state_root, name, "ROADMAP_PROGRESS_" + result["status"],
                              detail=str(result.get("pr") or result.get("reason") or ""),
                              outcome=None if result["status"] == "OPENED" else "BLOCKED")


def harvest_existing_planning_jobs(lane: ProductLane, *, release: tuple[Path, str] | None,
                                   lease_pool: Any, draft_locally: bool,
                                   reconcile_capable: bool) -> None:
    """Observe existing jobs and settle their exact leases without starting new work."""
    if release is not None:
        harvest_godot_jobs(lane, lease_pool, release_sha=release[1])
    for failure in roadmap_progress.harvest(lane.workspaces / "progress", release=runtime_lease(lease_pool)[1]
                                            if lease_pool is not None else None):
        # every turn, before any repository is synced: a finished or hung preflight must not hold the lease and the
        # portfolio-wide exclusion just because its repository cannot be reached
        roadmap_refill.log_event(lane.root, "PROGRESS_BLOCKED", failure["repository"], failure.get("branch", ""), failure)
        working_memory.record(lane.state_root, failure["repository"], "ROADMAP_PROGRESS_BLOCKED",
                              detail=str(failure.get("reason", "")), outcome="BLOCKED")
    if draft_locally:  # finished draft jobs are harvested every turn, whichever repository is being refilled
        log_draft_outcomes(lane, None, task_decomposer.harvest(
            lane.root, release=(lambda lease_id: lease_pool.release(WORKER_LEASE_ID, lease_id))
            if lease_pool is not None else None), prefix="LOCAL_DECOMPOSE_")
        log_draft_outcomes(lane, None, local_drafter.harvest(
            lane.root, release=(lambda lease_id: lease_pool.release(WORKER_LEASE_ID, lease_id))
            if lease_pool is not None else None))
    if reconcile_capable:
        try:
            capable_builder.reconcile(lane.root, release=(
                lambda lease_id: lease_pool.release(WORKER_LEASE_ID, lease_id)) if lease_pool is not None else None)
        except Exception as exc:  # observing GitHub is best-effort; the attempt cap still bounds retries
            working_memory.record(lane.state_root, "<portfolio>", "CAPABLE_RECONCILE_FAILED", outcome="SKIPPED",
                                  blocker=f"{type(exc).__name__}: {str(exc)[:200]}")


def explain_idle_backlog(lane: ProductLane, approved: list[dict[str, Any]], state: dict[str, Any],
                           sync: Callable[[ProductLane, str], tuple[Path, str]], *, max_level: int, select_level: int,
                           ) -> list[dict[str, Any]]:
    """Report current exclusions with best-effort fetched main-presence evidence.

    Best effort and read-only: a repository that cannot be fetched keeps its original reason. It never
    marks work complete, restores attempts or dispatches anything.
    """
    try:
        wanted = main_presence.repositories_to_check(approved, state, max_level=max_level)
    except Exception:  # an odd backlog row must not stop the lane
        return backlog.explain_candidates(approved, state, max_level=select_level)
    head_files: dict[str, frozenset[str]] = {}
    for name in sorted(wanted):
        try:
            clone, head = sync(lane, name)
            listed = _git(clone, "ls-tree", "-r", "--name-only", head)
            if listed.returncode == 0:
                head_files[name] = frozenset(listed.stdout.splitlines())
        except Exception as exc:
            working_memory.record(lane.state_root, name, "MAIN_PRESENCE_CHECK_FAILED", outcome="SKIPPED",
                                  blocker=f"{type(exc).__name__}: {str(exc)[:200]}")
    if not head_files:
        return backlog.explain_candidates(approved, state, max_level=select_level)
    # The fetch can take time. Re-evaluate the current snapshot once, at the actual
    # selection ceiling; do not reuse a pre-fetch decision or check it twice.
    return main_presence.explain_failed_slices(approved, state, head_files, max_level=select_level)


def refill_from_roadmaps(lane: ProductLane, repos: list[str], busy: set[str], static: list[dict[str, Any]],
                         state: dict[str, Any], level: int, sync: Callable[[ProductLane, str], tuple[Path, str]],
                         owned_paths: Callable[[str], list[str]],
                         capable: dict[str, Any] | None = None, record_progress: bool = False,
                         release: tuple[Path, str] | None = None, draft_locally: bool = False,
                         lease_pool: Any = None, godot_checkpoint_workflows: dict[str, str] | None = None,
                         publication_state: LocalFirstState | None = None,
                         publication_observer: RoadmapReleaseObserver | None = None) -> list[dict[str, Any]]:
    """Backlog plus runtime-admitted roadmap items; a repository with no dispatchable item gets one planning pass.

    Owner delegation 2026-11-01 (issue #594): the owner-approved roadmap authorizes development, so an
    exhausted backlog is refilled from it instead of idling. A failure here never stops the rotation.
    """
    approved = [*static, *roadmap_refill.admitted_items(lane.root, static)]
    confirmed: dict[str, dict[str, Any]] = {}

    def selectable() -> list[dict[str, Any]]:
        # The original admission/backlog stays intact. Only the per-pass
        # selection view can reflect independently observed completion.
        held = roadmap_refill.publication_replay_holds(lane.root, approved, publication_state)
        return [{**item, "status": "done"} if item["id"] in confirmed else item
                for item in approved
                if (item["id"] in confirmed and item == confirmed[item["id"]] and item["id"] in held)
                or (item["id"] not in confirmed and item["id"] not in held)]

    binding = {} if publication_state is None else {
        "publication_state": publication_state, "publication_observer": publication_observer,
    }
    capable = {**(capable or {"enabled": False, "daily_limit": capable_builder.DEFAULT_DAILY_LIMIT}),
               "release": release, "lease_pool": lease_pool}  # what an in-engine capable build is bound to
    clean_finished_worktrees(lane)
    harvest_existing_planning_jobs(lane, release=release, lease_pool=lease_pool,
                                   draft_locally=draft_locally, reconcile_capable=capable["enabled"])
    planning_later: list[tuple[str, dict[str, Any], Path, str]] = []
    capable_queue: list[dict[str, Any]] = []
    for name in repos:
        dispatchable, _conflicts = microtask_progress.filter_replay_conflicted_items(
            lane.root, selectable(), state,
        )
        if name in busy or backlog.next_item(dispatchable, state, name, max_level=level) is not None:
            continue
        if not roadmap_refill.due(lane.root, name) and not (draft_locally and local_drafter.has_result_ready(lane.root)):
            continue
        try:
            clone, head = sync(lane, name)
            report = roadmap_refill.refill_repository(
                lane.root, lane.state_root, name, clone, head, items=approved, state=state,
                reserved={path.replace("\\", "/") for path in owned_paths(name)}, max_level=level,
                unsupported=repository_unsupported, **binding)
            if publication_state is not None:
                confirmed.update({item["id"]: copy.deepcopy(item) for item in approved
                                  if item["repository"] == name
                                  and item["id"] in report.get("durable_publication_done", [])})
        except Exception as exc:  # planning is best-effort; dispatch of other work continues
            working_memory.record(lane.state_root, name, "ROADMAP_REFILL_FAILED", outcome="SKIPPED",
                                  blocker=f"{type(exc).__name__}: {str(exc)[:200]}")
            continue
        if local_escalation_authorized(capable, draft_locally=draft_locally):
            # Local-first policy: an unavailable optional capable builder must never drain LOCAL work.
            # Escalation requires an explicit per-run authorization; a time window alone is not one.
            # Only the autonomous local-draft pipeline may escalate work
            # that it cannot verify. With local_draft_author disabled an
            # approved external planner may submit a LOCAL draft on the next
            # pass; rerouting on this first pass would create spurious
            # CAPABLE_NOT_DISPATCHED events even when that draft merges.
            # A previously accepted local task may be revisited on later
            # passes without producing a new "admitted" event. Never
            # re-route such a task to the cloud-capable builder.
            known_local = frozenset(
                str(item["id"]) for item in roadmap_refill.admitted_items(lane.root, static)
            )
            for moved in reroute_slices_the_local_lane_cannot_verify(
                report, already_local=known_local
            ):
                roadmap_refill.log_event(lane.root, "LOCAL_REROUTED_TO_CAPABLE", name, moved["id"],
                                         {"reason": moved["route"]["reason"], "slice": moved.get("slice")})
        hand_to_capable_builder(lane, name, report, capable, hold_for_local=draft_locally and release is not None,
                                queue=capable_queue, clone=clone)
        build_native_requests(lane, name, report, clone, head, release)
        if godot_checkpoint_workflows:
            build_godot_requests(lane, name, report, clone, head, release, lease_pool,
                                 checkpoint_workflows=godot_checkpoint_workflows)
        else:
            build_godot_requests(lane, name, report, clone, head, release, lease_pool)
        if draft_locally:
            draft_with_local_builder(lane, name, report, clone, head, release, lease_pool)
            planning_later.append((name, report, clone, head))
        if record_progress:
            record_roadmap_progress(lane, name, clone, head, approved, state, release, lease_pool)
        working_memory.record(lane.state_root, name, "ROADMAP_REFILL", detail=roadmap_refill.summarize(report),
                              outcome="DIRECTION_REQUIRED" if report["direction_required"] and not report["requests"] else None)
        approved = [*static, *roadmap_refill.admitted_items(lane.root, static)]
    admit_capable_requests(lane, capable_queue, capable)
    # Planning is the lowest-priority use of the one local model: it starts only when no repository has an admitted item
    # waiting for a worker and every repository's ready drafting has had its turn.
    dispatchable, _conflicts = microtask_progress.filter_replay_conflicted_items(
        lane.root, selectable(), state,
    )
    work_waiting = any(backlog.next_item(dispatchable, state, repo, max_level=level) is not None for repo in repos) or (
        task_decomposer.local_work_waiting(lane.root, [r for _n, rep, _c, _h in planning_later
                                                       for r in rep.get('local_requests', [])]))
    for name, report, clone, head in [] if work_waiting else planning_later:
        decompose_with_local_builder(lane, name, report, clone, head, release, lease_pool)
    return selectable()


def dispatch(lane: ProductLane, release_repo: Path, ledger: dict[str, Any], repo: str, *, release_sha: str,
             spawn: Callable[..., dict[str, Any]], sync: Callable[[ProductLane, str], tuple[Path, str]],
             owned_paths: Callable[[str], list[str]], lease_id: str,
             item: dict[str, Any] | None = None, model: str | None = None,
             route: dict[str, Any] | None = None, expected_base: str | None = None,
             slot_proof: dict | None = None, authority_check: Callable | None = None,
             held_paths: set[str] | None = None, continuation: dict | None = None,
             continuation_guard: Callable[[], bool] | None = None,
             early_test_checkpoints: bool = False, interrupted_checkpoints: bool = False,
             coding_pool: RuntimeLeasePool | None = None) -> dict[str, Any]:
    if coding_pool is not None and (slot_proof is None or item is None or continuation is not None or authority_check is None):
        raise ValueError("PACKET_CODING_DISPATCH_NOT_ADMITTED")
    name = repo.split("/", 1)[-1]
    packet_id = allocate_product_packet_id(
        repo, occupied=ledger["packets"], packets=lane.packets,
        handbacks=lane.handbacks, worktrees=lane.worktrees,
        now=datetime.now(UTC),
    )
    try:
        clone, base = sync(lane, repo)
        avoid = owned_paths(repo)
    except Exception as exc:  # This repository is skipped for this turn; the rotation still advances.
        _advance_cursor(lane, repo, packet_id)
        working_memory.record(lane.state_root, repo, "SYNC_FAILED", packet_id=packet_id, outcome="SKIPPED",
                              blocker=f"{type(exc).__name__}: {str(exc)[:200]}")
        return _report(lane, {"status": "REPOSITORY_SYNC_FAILED", "repository": repo,
                              "detail": f"{type(exc).__name__}: {str(exc)[:300]}"})
    if expected_base is not None and base != expected_base:
        return _report(lane, {"status": "MVE_TARGET_BASE_CHANGED", "repository": repo,
                              "expected_base": expected_base, "observed_base": base})
    # Recheck live reservations after synchronization, including the legacy
    # single-worker route. Report the observed held paths, not invented aliases.
    scope = {"allowed_paths": sorted(backlog.edit_files(item))} if item is not None else None
    held = sorted({path for path in avoid
                   if scope is not None and mutation_scopes_conflict(scope, {"allowed_paths": [path]})})
    if slot_proof is not None and avoid and not disjoint_milestone_candidates(
            [(repo, item)], reserved_paths=set(avoid), capacity=1):
        return _report(lane, {"status": "MILESTONE_PATHS_HELD_OR_UNVERIFIED", "repository": repo})
    if held:
        # 2026-10-28: KEC-6's one attempt was spent refusing a file under another developer's open pull
        # request. A conflict is not an attempt: the item waits, and is re-checked on its next turn.
        _advance_cursor(lane, repo, packet_id)
        backlog.record_block(lane.root, item["id"], outcome=f"BLOCKED_CONFLICT: open pull request on {', '.join(held)}")
        return _report(lane, {"status": "BLOCKED_CONFLICT", "repository": repo, "backlog_item": item["id"],
                              "files": held})
    reserved_paths = sorted(backlog.edit_files(item)) if item is not None else []
    if held_paths and (item is None or not disjoint_milestone_candidates(
            [(repo, item)], reserved_paths=held_paths, capacity=1)):
        return _report(lane, {"status": "MILESTONE_PATHS_HELD", "repository": repo})
    if slot_proof is not None and not disjoint_milestone_candidates(
            [(repo, item)], reserved_paths=set(), capacity=1):
        return _report(lane, {"status": "MILESTONE_PATHS_UNVERIFIED", "repository": repo})
    if slot_proof is not None and (authority_check is None or not slots.same_authority(authority_check(), slot_proof)):
        return _report(lane, {"status": "WAITING_FOR_OWNER_AUTHORITY", "repository": repo})
    roots = scope_envelope(clone, base)
    if not roots or not python_packages(clone, base, roots):
        # Product slices add a module to an existing Python package; a repository without
        # one (e.g. an Unreal/C++ game with loose tools) is not eligible for this slice type.
        _advance_cursor(lane, repo, packet_id)
        record_readiness(lane, repo, base, ready=False, reason="NO_PYTHON_PACKAGE")
        return _report(lane, {"status": "NOT_ELIGIBLE_NO_PYTHON_PACKAGE", "repository": repo})
    if continuation is not None and (slot_proof is None or continuation_guard is None or not continuation_guard()):
        return _report(lane, {"status": "CHECKPOINT_CONTINUATION_DEFERRED", "repository": repo})
    worktree = lane.worktrees / packet_id
    branch = f"iron-god/{name.lower()}/{packet_id.lower()}"
    added = _git(clone, "worktree", "add", "-b", branch, str(worktree), base)
    if added.returncode != 0:
        _advance_cursor(lane, repo, packet_id)
        return _report(lane, {"status": "WORKTREE_PROVISION_FAILED", "repository": repo,
                              "detail": added.stderr[-300:]})
    packet = build_product_packet(repo, packet_id=packet_id, base=base, worktree=worktree, branch=branch,
                                  roots=roots, avoid=avoid, memory_text=working_memory.excerpt(lane.state_root, repo),
                                  attempted=working_memory.attempted_functions(lane.state_root, repo),
                                  project=memory_project(release_repo, repo), item=item)
    if early_test_checkpoints and slot_proof is not None:
        packet["early_test_checkpoints"] = True
    if interrupted_checkpoints and slot_proof is not None:
        packet["interrupted_checkpoints"] = True
    if continuation is not None:
        packet["continuation"] = copy.deepcopy(continuation)
    if slot_proof is not None:
        packet["development_slot"] = {**slot_proof, "lease_id": lease_id, "reserved_paths": reserved_paths,
                                      "lane_root": str(lane.root.resolve())}
    milestone = milestone_worker_context(task_decomposer.load_plans(lane.root), item, repository=repo, base=base)
    if milestone is not None:
        packet["milestone_context"] = milestone
    if item is not None:
        try:
            prior = backlog.load_state(lane.root).get("items", {}).get(item["id"], {})
            revision = failure_strategy.recovery_strategy(lane.root, item, prior)
            if revision is not None:
                # Advisory only. The worker's approved spec and test oracle are
                # unchanged; the code prompt gets only pre-reviewed guidance.
                packet["recovery_strategy"] = revision
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            pass  # absent evidence must never block an otherwise permitted turn
    if slot_proof is not None and not slots.same_authority(authority_check(), slot_proof):
        return _report(lane, {"status": "WAITING_FOR_OWNER_AUTHORITY", "repository": repo})
    if continuation is not None and not continuation_guard():
        return _report(lane, {"status": "CHECKPOINT_CONTINUATION_DEFERRED", "repository": repo})
    packet_path = lane.packets / f"{packet_id}.json"
    handback_path = lane.handbacks / f"{packet_id}.json"
    # Reserve the exact branch, base, scope and unfinished criteria BEFORE a
    # worker can exist. A crash between Popen and PID recording must never
    # silently free this slice for a duplicate dispatch.
    reservation = {"packet_id": packet_id, "repository": repo,
                   "branch": branch, "worktree": str(worktree),
                   "dispatched_at_utc": _now(), "base_sha": base, "lease_id": lease_id,
                   "task_id": item["id"] if item is not None else None,
                   "title": item["title"] if item is not None else None,
                   "capability_level": (item or {}).get("level") or (item or {}).get("capability_level"),
                   "unfinished_criteria": list(packet["planning"]["acceptance_criteria"]),
                   "next_action": "RECONCILE_WORKER_IDENTITY_BEFORE_RETRY",
                   "launch_state": "SPAWN_UNCONFIRMED",
                   "model": f"ollama/{model}" if model else default_ollama_model(), "route": route}
    if milestone is not None:
        reservation["milestone_context"] = copy.deepcopy(milestone)
    if slot_proof is not None:
        reservation.update(development_slot=True, reserved_paths=reserved_paths, slot_proof=slot_proof)
    if continuation is not None:
        reservation["continuation"] = copy.deepcopy(continuation)
    if coding_pool is not None:
        return launch_coding_packet(lane, release_repo, ledger, packet, reservation, coding_pool,
                                    release_sha=release_sha, spawn=spawn, authority_check=authority_check,
                                    model=model, roots=roots)
    updated = dispatch_canonical_slice(ledger, packet, transport="local_idle_worker")
    lane.save(updated, ledger)
    atomic_json(packet_path, packet)
    handback_path.unlink(missing_ok=True)
    atomic_json(lane.active_path, reservation)
    if continuation is not None:
        checkpoints.reserve_resume(lane, continuation, packet_id)
    if slot_proof is not None and not slots.same_authority(authority_check(), slot_proof):
        lane.save(transition_packet(updated, packet_id, state="CANCELLED",
                                    evidence_ref="owner-controller:revoked-before-spawn"), updated)
        lane.active_path.unlink()
        return _report(lane, {"status": "WAITING_FOR_OWNER_AUTHORITY", "repository": repo})
    worker = spawn(release_repo, packet_path, handback_path, release_sha=release_sha,
                   log_path=lane.reports / f"{packet_id}-worker.log", **({"model": model} if model else {}))
    if not confirmed_worker_identity(worker):
        # Record the claimed identity without treating an unverified process
        # as dead. The supervisor must not harvest it or launch a replacement.
        atomic_json(lane.active_path, {**reservation, "worker": worker if isinstance(worker, dict) else None})
        return _report(lane, {"status": "WORKER_LAUNCH_UNCONFIRMED", "packet_id": packet_id,
                              "repository": repo, "branch": branch,
                              "next_action": reservation["next_action"]})
    atomic_json(lane.active_path, {**reservation, "worker": worker,
                                   "launch_state": "SPAWN_CONFIRMED",
                                   "next_action": "WAIT_FOR_WORKER_THEN_VERIFY_EXACT_HEAD"})
    _advance_cursor(lane, repo, packet_id)
    if item is not None:
        backlog.record_item(lane.root, item["id"], packet_id=packet_id, outcome="DISPATCHED")
    working_memory.record(lane.state_root, repo, "DISPATCHED", packet_id=packet_id, detail=f"base {base}",
                          active={"packet_id": packet_id, "repository": repo, "worker_pid": worker["pid"],
                                  "started_at_utc": _now()})
    return _report(lane, {"status": "DISPATCHED", "packet_id": packet_id, "repository": repo, "base_sha": base,
                          "worker_pid": worker["pid"], "scope": roots,
                          "backlog_item": item["id"] if item is not None else None})


def launch_coding_packet(lane: ProductLane, release_repo: Path, ledger: dict, packet: dict, reservation: dict,
                         pool: RuntimeLeasePool, *, release_sha: str, spawn: Callable, authority_check: Callable,
                         model: str | None, roots: list[str]) -> dict:
    """Issue the already-planned packet using an independent existing runtime lease.

    Persist packet, ownership and backlog admission before Popen. An ambiguous
    launch retains its reservation and cannot be retried as fresh work.
    """
    pid, repo = packet["packet_id"], packet["repository"]
    if not slots.same_authority(authority_check(), reservation["slot_proof"]):
        return _report(lane, {"status": "WAITING_FOR_OWNER_AUTHORITY", "repository": repo})
    try:
        lease = pool.acquire(WORKER_LEASE_RUNTIME, coding.worker_id(pid), owner_pid=os.getpid())
    except RuntimeError as exc:
        return _report(lane, {"status": "WAITING_FOR_RUNTIME_LEASE", "repository": repo, "detail": str(exc)[:200]})
    path = coding.path_for(lane.root, pid)
    packet["development_slot"].update(lease_id=lease.lease_id, lease_worker_id=lease.worker_id)
    reservation.update(lease_id=lease.lease_id, lease_worker_id=lease.worker_id, spawn_intent=False)
    packet_path = lane.packets / (pid + ".json")
    handback_path = lane.handbacks / (pid + ".json")
    try:
        updated = dispatch_canonical_slice(ledger, packet, transport="local_idle_worker")
        atomic_json(packet_path, packet)
        handback_path.unlink(missing_ok=True)
        coding.reserve(lane.root, reservation, pool, limit=lane.slot_limit, supervisor_pid=os.getpid(), authority=authority_check)
        lane.save(updated, ledger)
        claimed = backlog.record_item(lane.root, reservation["task_id"], packet_id=pid, outcome="DISPATCHED")
        if claimed.get("outcome") != "DISPATCHED" or (claimed.get("packets") or [None])[-1] != pid:
            raise ValueError("CODING_BACKLOG_CLAIM_UNVERIFIED")
        if not slots.same_authority(authority_check(), reservation["slot_proof"]):
            lane.save(transition_packet(updated, pid, state="CANCELLED", evidence_ref="owner-controller:revoked-before-spawn"), updated)
            backlog.record_item(lane.root, reservation["task_id"], packet_id=pid, outcome="ENVIRONMENT_FAILURE: EXECUTION_AUTHORITY_REVOKED")
            pool.release(lease.worker_id, lease.lease_id)
            path.unlink()
            return _report(lane, {"status": "WAITING_FOR_OWNER_AUTHORITY", "repository": repo})
        pool.assert_fence(lease.worker_id, lease.lease_id)
        reservation = coding.arm_spawn(lane.root, reservation)
        worker = spawn(release_repo, packet_path, handback_path, release_sha=release_sha,
                       log_path=lane.reports / f"{pid}-worker.log", **({"model": model} if model else {}))
        if not confirmed_worker_identity(worker):
            return _report(lane, {"status": "WORKER_LAUNCH_UNCONFIRMED", "packet_id": pid, "repository": repo})
        coding.confirm(lane.root, reservation, worker)
    except BaseException:
        # No reservation means no process could have been started. An unreadable
        # or present claim is not permission to release its resource generation.
        try:
            if slots._read(path) is None:
                pool.release(lease.worker_id, lease.lease_id)
        except (OSError, ValueError, RuntimeError):
            pass
        raise
    _advance_cursor(lane, repo, pid)
    working_memory.record(lane.state_root, repo, "DISPATCHED", packet_id=pid, detail=f"base {packet['base_sha']}",
                          active={"packet_id": pid, "repository": repo, "worker_pid": worker["pid"], "started_at_utc": _now()})
    # This hint is only a request for another ordinary resident pass. No
    # dispatch occurs here, and every next pass must recheck owner, memory,
    # backlog, capacity and scope. A failed probe cannot undo a real launch.
    refill = False
    try:
        snapshot = pool.snapshot()
        refill = (slots.same_authority(authority_check(), reservation["slot_proof"])
                  and slots.active_count(lane.root) < lane.slot_limit
                  and slots.coding_count(lane.root) < lane.coding_dispatch_limit
                  and snapshot["running"][WORKER_LEASE_RUNTIME] < snapshot["capacities"][WORKER_LEASE_RUNTIME])
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError):
        pass
    return _report(lane, {"status": "DISPATCHED", "packet_id": pid, "repository": repo, "base_sha": packet["base_sha"],
                          "worker_pid": worker["pid"], "scope": roots, "backlog_item": reservation["task_id"],
                          "parallel_refill_hint": refill})


def _repair_stamp(clone: Path) -> str:
    """Short unique suffix for a repair's branch and worktree.

    One-second resolution collided when two repairs of the same publication started within a second (a fast CI host:
    ``worktree add -b`` failed, REVIEW_REPAIR_NOT_DISPATCHED, full Preflight red on PR #622, 2026-11-02), so a second
    stamp inside the same second gets a counter instead of reusing the name.
    """
    base = datetime.now(UTC).strftime("%d%H%M%S")
    stamp, n = base, 0
    while _git(clone, "branch", "--list", f"igr/*-{stamp}").stdout.strip():
        n += 1
        stamp = f"{base}{n}"
    return stamp


def continuation_identity_problem(repository: str, branch: str, number: int, head: str,
                                  observed: dict[str, Any], *, require_draft: bool = False) -> str | None:
    """Compare a live PR with its existing claim, not with its title or author alone.

    The same predicate supports incomplete draft adoption: a fork, retargeted branch, stale
    head, missing field, or closed PR is never a valid continuation target.
    """
    if (not isinstance(branch, str) or not branch or type(number) is not int or number <= 0
            or not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head)):
        return "CONTINUATION_RECORD_INVALID"
    if observed.get("number") != number or observed.get("state") != "OPEN":
        return "CONTINUATION_PR_NOT_OPEN_OR_MISMATCHED"
    if observed.get("baseRefName") != "main":
        return "CONTINUATION_BASE_CHANGED"
    source = observed.get("headRepository")
    if (observed.get("isCrossRepository") is not False or not isinstance(source, dict)
            or source.get("nameWithOwner") != repository or observed.get("headRefName") != branch):
        return "CONTINUATION_BRANCH_IDENTITY_UNVERIFIED"
    if observed.get("headRefOid") != head:
        return "CONTINUATION_HEAD_CHANGED"
    if require_draft and observed.get("isDraft") is not True:
        return "CONTINUATION_NOT_DRAFT"
    return None


def dispatch_repair(lane: ProductLane, release_repo: Path, ledger: dict[str, Any], publication_id: str,
                    publications: dict[str, Any], *, release_sha: str, spawn: Callable[..., dict[str, Any]],
                    owned_paths: Callable[[str], list[str]], lease_id: str,
                    github: GitHub, authority_check: Callable[[], Any]) -> dict[str, Any]:
    """Dispatch one bounded review repair: a directed edit of the slice's module on the exact PR head."""
    item = publications[publication_id]
    repo, head = item["repository"], item["head_sha"]
    clone = lane.clone(repo)
    attempt = int(item.get("repair_attempts", 0)) + 1
    # Unique (a cancelled repair keeps its worktree) but short: the branch already carries the packet id,
    # and a long ref under canon-workspaces/products/<repo>/.git/refs/heads hit Windows MAX_PATH (2026-10-31).
    stamp = _repair_stamp(clone)
    repair_id = f"{publication_id}-R{attempt}-{stamp}"
    # local-only name: the repaired head is pushed to the pull request's own branch (item["branch"])
    branch = f"igr/{hashlib.sha256(publication_id.encode()).hexdigest()[:8]}-{attempt}-{stamp}"
    worktree = lane.worktrees / repair_id

    def block(reason: str) -> dict[str, Any]:
        item.update(state="BLOCKED", reason=reason[:300], repair_attempts=attempt)
        _save_publications(lane, publications)
        _record_slice_outcome(lane, publication_id, "PR_BLOCKED")
        working_memory.record(lane.state_root, repo, "REVIEW_REPAIR_BLOCKED", packet_id=publication_id,
                              outcome="BLOCKED", blocker=reason[:200])
        return _report(lane, {"status": "REVIEW_REPAIR_NOT_DISPATCHED", "packet_id": publication_id,
                              "reason": reason[:300]})

    def defer(reason: str, *, stale: bool = False) -> dict[str, Any]:
        # An observation failure or an externally moved branch is not a failed
        # model attempt. A stale candidate needs reconciliation, not blind edits.
        if stale:
            item.update(state="BLOCKED", reason=reason)
            _save_publications(lane, publications)
            _record_slice_outcome(lane, publication_id, "PR_BLOCKED")
        return _report(lane, {"status": "REVIEW_REPAIR_NOT_DISPATCHED", "packet_id": publication_id,
                              "repository": repo, "reason": reason})

    def current_problem() -> str | None:
        try:
            observed = github.pull_request(repo, item["pr"]["number"])
            return continuation_identity_problem(repo, item["branch"], item["pr"]["number"], head, observed)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, subprocess.TimeoutExpired):
            return "CONTINUATION_PR_OBSERVATION_UNAVAILABLE"

    problem = current_problem()
    if problem:
        return defer(problem, stale=problem != "CONTINUATION_PR_OBSERVATION_UNAVAILABLE")
    if getattr(authority_check(), "permitted", False) is not True:
        return defer("WAITING_FOR_OWNER_AUTHORITY")
    module, test = item.get("repair_module"), item.get("repair_test")
    if not module or not test or not item.get("findings"):
        return block("REPAIR_RECORD_INCOMPLETE")
    if _git(clone, "cat-file", "-e", f"{head}^{{commit}}").returncode != 0:
        _git(clone, "fetch", "-q", "origin", item["branch"])
        if _git(clone, "cat-file", "-e", f"{head}^{{commit}}").returncode != 0:
            return block("REPAIR_HEAD_UNAVAILABLE")
    added = _git(clone, "worktree", "add", "-b", branch, str(worktree), head)
    if added.returncode != 0:
        return block("REPAIR_WORKTREE_PROVISION_FAILED: " + added.stderr[-200:])
    original = json.loads((lane.packets / f"{publication_id}.json").read_text(encoding="utf-8"))
    avoid = [p for p in owned_paths(repo) if p not in {module, test}]
    packet = build_product_packet(repo, packet_id=repair_id, base=head, worktree=worktree, branch=branch,
                                  roots=original["paths"], avoid=avoid, memory_text="", project=original["project"])
    objective = (f"Repair the code-review findings on pull request #{item['pr']['number']} by editing only "
                 f"{module}; the slice's tests in {test} stay unchanged and must keep passing.")
    packet["task"] = objective
    packet["planning"].update(
        objective=objective,
        acceptance_criteria=[f"only {module} changes", f"the slice's tests in {test} pass unchanged",
                             "the builder change gates pass", "the canonical preflight passes at the exact head",
                             "fresh CI passes and review settles with no unresolved finding before merge"],
        handoff_instructions="Address the recorded review findings in the module only, run the canonical preflight, "
                             "and hand back exact evidence.")
    packet["repair"] = {"publication": publication_id, "attempt": attempt, "pr": item["pr"], "module_path": module,
                        "test_path": test, "findings": item.get("findings", []), "slice": original.get("slice")}
    problem = current_problem()
    if problem:
        return defer(problem, stale=problem != "CONTINUATION_PR_OBSERVATION_UNAVAILABLE")
    if getattr(authority_check(), "permitted", False) is not True:
        return defer("WAITING_FOR_OWNER_AUTHORITY")
    # The resident and runtime lease already serialize product dispatch. Never
    # overwrite another claim if a direct caller or recovery has left one.
    try:
        if lane.active_path.exists() or slots.verification_slots(lane.root):
            return defer("CONTINUATION_OWNERSHIP_BUSY")
    except (OSError, ValueError):
        return defer("CONTINUATION_OWNERSHIP_UNVERIFIED")
    updated = dispatch_canonical_slice(ledger, packet, transport="local_idle_worker")
    lane.save(updated, ledger)
    packet_path = lane.packets / f"{repair_id}.json"
    handback_path = lane.handbacks / f"{repair_id}.json"
    atomic_json(packet_path, packet)
    handback_path.unlink(missing_ok=True)
    # Same durable pre-spawn boundary as ordinary product workers. A
    # review repair is not proof of non-execution if process launch fails.
    reservation = {"packet_id": repair_id, "repository": repo, "branch": branch,
                   "worktree": str(worktree), "dispatched_at_utc": _now(), "base_sha": head,
                   "lease_id": lease_id, "repair_of": publication_id,
                   "unfinished_criteria": list(packet["planning"]["acceptance_criteria"]),
                   "launch_state": "SPAWN_UNCONFIRMED",
                   "next_action": "RECONCILE_WORKER_IDENTITY_BEFORE_RETRY"}
    atomic_json(lane.active_path, reservation)
    item.update(state="REPAIRING", repair_attempts=attempt, repair_packet=repair_id)
    _save_publications(lane, publications)
    worker = spawn(release_repo, packet_path, handback_path, release_sha=release_sha,
                   log_path=lane.reports / f"{repair_id}-worker.log")
    if not confirmed_worker_identity(worker):
        atomic_json(lane.active_path, {**reservation, "worker": worker if isinstance(worker, dict) else None})
        return _report(lane, {"status": "WORKER_LAUNCH_UNCONFIRMED", "packet_id": repair_id,
                              "repository": repo, "branch": branch, "repair_of": publication_id,
                              "next_action": reservation["next_action"]})
    atomic_json(lane.active_path, {**reservation, "worker": worker,
                                   "launch_state": "SPAWN_CONFIRMED",
                                   "next_action": "WAIT_FOR_WORKER_THEN_VERIFY_EXACT_HEAD"})
    working_memory.record(lane.state_root, repo, "REVIEW_REPAIR_DISPATCHED", packet_id=repair_id,
                          detail=f"attempt {attempt} for pull request #{item['pr']['number']}",
                          active={"packet_id": repair_id, "repository": repo, "worker_pid": worker["pid"],
                                  "started_at_utc": _now()})
    return _report(lane, {"status": "DISPATCHED", "packet_id": repair_id, "repository": repo, "base_sha": head,
                          "worker_pid": worker["pid"], "repair_of": publication_id})


def _release(pool: RuntimeLeasePool, active: dict[str, Any]) -> None:
    lease_id = active.get("lease_id")
    if lease_id:
        try:
            pool.release(WORKER_LEASE_ID, lease_id)
        except Exception:
            pass  # A stale generation is reclaimed by the pool's dead-owner recovery.



def release_failed_dispatch(lane: ProductLane, pool: RuntimeLeasePool, lease_id: str) -> None:
    """A bookkeeping exception is not evidence that a launched worker is gone."""
    try:
        reservation = lane.active()
        if reservation is not None:
            owner = reservation.get("lease_id")
            if not isinstance(owner, str) or not owner or owner == lease_id:
                return
        else:
            # active() intentionally maps malformed/unreadable JSON to None.
            # Only a genuinely absent reservation permits releasing here.
            try:
                lane.active_path.stat()
            except FileNotFoundError:
                pass
            else:
                return
    except (OSError, ValueError, TypeError):
        return  # uncertain ownership: leave the fence intact for reconciliation
    _release(pool, {"lease_id": lease_id})
