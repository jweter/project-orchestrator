"""Where every roadmap slice is in the road from the owner's roadmap to merged code, and exactly what is stopping it.

The owner's roadmap says WHAT to build; the engine derives slices, routes them, decomposes the big ones with the local model,
builds the pieces and delivers them. Any stage can stall for a reason nobody predicted. This module reads what the engine already
records (the request files, the decomposition plans and jobs, the capable-builder dispatches, the ledger) and, for each
roadmap slice, says:

* its STAGE (routed, decomposing, decomposed, dispatched, local build, ...),
* its STATUS (progressing, waiting, blocked, stuck, done),
* the named BLOCKER with plain-language text and the evidence it rests on.

Named triggers are emitted ONCE when they first occur (and again only if the reason changes) to ``pipeline-events.jsonl``, so a gap
is reported by the engine at the moment it happens instead of discovered later. A request that has not moved for ``STUCK_AFTER_S``
and that no named rule explains is reported as ``UNEXPLAINED_NO_PROGRESS`` together with everything the engine knows about it, so
an unknown gap still produces evidence.

Read-only with respect to the work: it never changes a request, a plan or a job.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import iron_god_backlog as backlog
from . import iron_god_roadmap_refill as refill
from . import iron_god_task_decomposer as decomposer
from . import iron_god_local_drafter as drafter
from . import iron_god_gdscript_lane as godot_lane
from . import iron_god_capable_builder as capable_builder
from .recovery_manager import worker_liveness
from .state_io import atomic_json

REPORT = "pipeline-report.json"
EVENTS = "pipeline-events.jsonl"
STUCK_AFTER_S = 30 * 60  # no recorded movement for this long, with nothing explaining it, is reported as unexplained
EVENT_LOG_LIMIT = 400

# plain-language meaning of every named blocker; the code is what the engine emits, the text is what the owner reads
BLOCKERS = {
    "SLICE_CAPABILITY_LEVEL_UNDECLARED": "The capability graph declares no capability_level for this slice, so it cannot be routed. The graph needs a level.",
    "DECOMPOSITION_NOT_STARTED": "A big slice is waiting for the local model to break it into small pieces, but no decomposition job has started.",
    "DECOMPOSITION_WAITING_FOR_MEMORY": "Decomposition needs the local model and there is not enough free memory to load it yet.",
    "DECOMPOSITION_PLAN_REJECTED": "The local model's breakdown was rejected by the plan validator; the reason is in the evidence.",
    "DECOMPOSITION_ATTEMPTS_EXHAUSTED": "The local model's breakdown failed every allowed attempt.",
    "DECOMPOSITION_NOT_POSSIBLE": "The slice cannot be decomposed locally (a terminal reason is recorded).",
    "DECOMPOSITION_PLAN_BLOCKED": "The local plan for this slice stopped (a step spent its attempts); the slice is back with the stronger builder.",
    "DECOMPOSITION_PARTIAL": "The local model delivered part of this slice; the residual it could not plan waits for the stronger builder.",
    "NATIVE_SLICE_NEEDS_CPP_SPEC": "This slice is native (C++) code. The free local C++ lane can build it once the slice's capability graph declares a cpp section; until then only the stronger builder can.",
    "WAITING_FOR_CAPABLE_BUILDER_BUDGET": "The slice needs the stronger builder and today's budget is used up.",
    "CAPABLE_BUILDER_DISPATCHED": "The slice was handed to the stronger builder and is in progress there.",
    "CAPABLE_DISPATCH_UNVERIFIED": "A dispatch is recorded but its current liveness is not established; preserve ownership and reconcile it.",
    "CAPABLE_PR_PENDING": "A product pull request is recorded but merge is not confirmed.",
    "CAPABLE_ATTEMPTS_EXHAUSTED": "The stronger builder has used its allowed attempts; no live dispatch is recorded.",
    "LOCAL_DRAFT_ATTEMPTS_SPENT": "The draft attempt policy permits no further draft now; no draft is running.",
    "LOCAL_DRAFT_OUTAGE_RECOVERY_QUEUED": "Exact pre-plan outage receipts permit one bounded recovery attempt, subject to endpoint, ownership and resource admission. No draft is running.",
    "DECOMPOSITION_ENVIRONMENT_EXHAUSTED": "The active decomposition holds ownership of a child whose environment attempts are exhausted. Engineering recovery is required; no retry or paid offload is authorized.",
    "GODOT_WORKER_UNVERIFIED": "A Godot worker is recorded but its exact process identity or base needs reconciliation.",
    "GODOT_BUILD_QUEUED": "A graph-declared Godot build is waiting for admission or retry.",
    "GODOT_ATTEMPTS_EXHAUSTED": "The Godot worker spent its allowed attempts.",
    "GODOT_PUBLICATION_PENDING": "The Godot lane recorded a build or publication; final merge is not yet confirmed.",
    "LOCAL_DRAFT_QUEUED": "This slice has an independent acceptance contract but no observed running draft.",
    "LOCAL_BUILD_QUEUED": "This slice has an admitted draft but no verified live product worker.",
    "DECOMPOSITION_CHILDREN_UNOBSERVED": "The plan is recorded as active, but no current child requests are visible. Reconcile the plan before claiming progress.",
    "LOCAL_BUILD_EXHAUSTED": "The local builder spent every allowed attempt on this slice.",
    "ENGINEERING_RECOVERY_REQUIRED": "Repeated failures of an engineering category hold this slice across revisions. Diagnose the cited packets and verify changed evidence before re-admission; no retry or paid offload is authorized.",
    "DECOMPOSITION_ENGINEERING_RECOVERY_REQUIRED": "An active decomposition owns a child held for engineering recovery. Preserve the parent, diagnose the cited child, and do not retry or offload it automatically.",
    "LOCAL_NEEDS_DRAFT": "Routed to the local builder, but it cannot start: a Level 1 slice needs at least two independently authored acceptance examples and a Level 2 slice needs a complete directed edit. Until a stronger agent supplies them in the graph or as a draft, no builder will take it.",
    "REPOSITORY_HEAD_MOVED": "The repository moved on since this request was derived; it is being re-derived.",
    "UNEXPLAINED_NO_PROGRESS": "Nothing has moved for a long time and no known rule explains it. The evidence is attached so it can be diagnosed.",
}
DONE_EVENTS = {"PROGRESS_OPENED", "MERGED"}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _epoch(stamp: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def refill_can_start(request: dict[str, Any]) -> bool:
    """Whether the local drafter can take this LOCAL-routed request (same rule the refill uses for its lookahead)."""
    return refill.can_start_locally({**request, "route": {**(request.get("route") or {}), "builder": refill.LOCAL}})


def _godot_jobs(root: Path) -> list[dict[str, Any]]:
    folder = root / godot_lane.JOB_DIR
    jobs = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        if path.name.endswith((".request.json", ".result.json")):
            continue
        job = _read_json(path)
        if isinstance(job, dict) and isinstance(job.get("id"), str) and isinstance(job.get("repository"), str):
            if path == godot_lane.job_path(root, job):
                jobs.append(job)
    return jobs


def gather(lane_root: Path, *, now: float | None = None) -> dict[str, Any]:
    """Everything the classifier needs, read once. Nothing here changes any state."""
    root = Path(lane_root)
    now = time.time() if now is None else now
    checked = refill.load_store(root).get("checked", {})
    in_flight = _in_flight_ids(root)
    requests = []
    superseded: list[dict[str, Any]] = []
    for path in sorted((root / refill.REQUESTS).glob("*.json")) if (root / refill.REQUESTS).is_dir() else []:
        data = _read_json(path)
        if isinstance(data, dict) and data.get("id"):
            data["_file_mtime"] = path.stat().st_mtime
            if is_superseded(data, checked) and str(data["id"]) not in in_flight:
                superseded.append({"id": str(data["id"]), "repository": data.get("repository"), "slice": data.get("slice"),
                                   "exact_head": data.get("exact_head")})
            else:
                requests.append(data)
    jobs: dict[str, list[dict[str, Any]]] = {}
    try:
        for row in decomposer._jobs(root):
            jobs.setdefault(str(row.get("id")), []).append(row)
    except Exception:  # noqa: BLE001 - an unreadable job table is itself reported as "no jobs"
        pass
    plans: dict[str, str] = {}
    for r in requests:
        record = _read_json(decomposer.plan_path(root, r["id"]))
        if isinstance(record, dict):
            plans[r["id"]] = str(record.get("status") or "ACTIVE")
    events: dict[str, list[dict[str, Any]]] = {}
    for event in refill.load_store(root).get("ledger", []):
        if isinstance(event, dict):
            events.setdefault(str(event.get("id")), []).append(event)
    dispatched: dict[str, str] = {}
    unverified_dispatches: set[str] = set()
    pending_prs: set[str] = set()
    merged_prs: set[str] = set()
    directory = root / "capable-dispatches"
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        data = _read_json(path)
        if not isinstance(data, dict):
            continue
        key = str(data.get("task_key") or data.get("request_id") or "").split("#", 1)[0]
        if not key:
            continue
        if data.get("pr_state") == "MERGED":
            merged_prs.add(key)
        elif data.get("outcome_kind") == "PRODUCT_PR" and data.get("pr_state") in (None, "OPEN"):
            pending_prs.add(key)
        if data.get("status") == "DISPATCHED":
            started = data.get("started_at")
            if type(started) in (int, float) and 0 <= now - started < capable_builder.STALE_SECONDS:
                dispatched[key] = str(data.get("at") or data.get("dispatched_at_utc") or started)
            else:
                unverified_dispatches.add(key)
    draft_jobs: dict[str, list[dict[str, Any]]] = {}
    for job in drafter._jobs(root):
        draft_jobs.setdefault(str(job.get("id")), []).append(job)
    draft_spent = {rid: drafter.spent_attempts(root, rows) for rid, rows in draft_jobs.items()}
    # Use the scheduler's own bounded-attempt rule. Endpoint readiness is a
    # separate admission predicate; scanning must never start the service.
    draft_kinds = {
        r["id"]: drafter.draft_attempt_kind(root, draft_jobs.get(r["id"], []),
                                           directed=r.get("capability_level") == drafter.DIRECTED_LEVEL,
                                           require_endpoint=False)
        for r in requests if refill_can_start(r)
    }
    active = _read_json(root / "active.json")
    active_local = None
    if isinstance(active, dict) and active.get("launch_state") == "SPAWN_CONFIRMED":
        worker = active.get("worker")
        if (isinstance(worker, dict) and worker.get("process_start_fingerprint")
                and worker_liveness(worker) == "ALIVE"):
            active_local = active.get("task_id")
    godot_jobs = {(j["repository"], j["id"]): j for j in _godot_jobs(root)}
    godot_live = set()
    for key, job in godot_jobs.items():
        worker = job.get("worker")
        if (job.get("state") == "RUNNING" and isinstance(worker, dict)
                and worker.get("process_start_fingerprint") and worker_liveness(worker) == "ALIVE"):
            godot_live.add(key)
    backlog_state = _read_json(root / "backlog-state.json") or {}
    items = refill.admitted_items(root)
    # A parent can have zero visible children because its admitted child
    # exhausted environmental attempts. Reuse the same child status predicate
    # that settlement uses, not a second interpretation of retry counts.
    environment_children = {}
    engineering_children = {}
    for plan in decomposer.load_plans(root):
        if plan.get("status") != "ACTIVE":
            continue
        exhausted = []
        engineering = []
        for sub in plan["subtasks"]:
            if not isinstance(sub, dict) or not isinstance(sub.get("key"), str):
                continue
            status, ident = decomposer.child_slice_status(
                f"{plan['parent_id']}-{sub['key']}", items, backlog_state)
            if status == "ENVIRONMENT_EXHAUSTED":
                exhausted.append(ident)
            elif status == "ENGINEERING_RECOVERY_REQUIRED":
                verdict = backlog.engineering_recovery_required(backlog_state, ident)
                if verdict:
                    category, count = verdict
                    engineering.append({"id": ident, "failure_class": category,
                                        "distinct_failed_packets": count,
                                        "evidence_packets": list(backlog.engineering_failure_evidence(
                                            backlog_state, ident)[category])})
        if exhausted:
            environment_children[plan["parent_id"]] = exhausted
        if engineering:
            engineering_children[plan["parent_id"]] = engineering
    return {"requests": requests, "superseded": superseded, "jobs": jobs, "plans": plans, "events": events,
            "dispatched": dispatched, "capable_spent": capable_builder.spent_request_ids(root),
            "unverified_dispatches": unverified_dispatches, "pending_prs": pending_prs, "merged_prs": merged_prs,
            "draft_jobs": draft_jobs, "draft_spent": draft_spent, "draft_kinds": draft_kinds,
            "environment_children": environment_children, "engineering_children": engineering_children,
            "active_local": active_local,
            "godot_jobs": godot_jobs, "godot_live": godot_live, "godot_merged": godot_lane.merged_request_ids(root),
            "backlog": backlog_state.get("items", {}) if isinstance(backlog_state, dict) else {}}


def _in_flight_ids(root: Path) -> set[str]:
    """Requests that are being worked right now, whatever head their file carries.

    The refill does not re-derive a request that is already open (a capable dispatch, a running planning or drafting job, an
    ACTIVE plan holding the parent), so such a file keeps its old head while the work is live. Those must stay visible.
    """
    ids: set[str] = set()
    directory = root / "capable-dispatches"
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        data = _read_json(path)
        if isinstance(data, dict) and str(data.get("status")) == "DISPATCHED":
            key = str(data.get("task_key") or data.get("request_id") or "").split("#", 1)[0]
            if key:
                ids.add(key)
    for reader in (decomposer._jobs, decomposer.drafter._jobs):
        try:
            for row in reader(root):
                if row.get("stage") in {"PLANNING", "DRAFTING", "VERIFYING"}:
                    ids.add(str(row.get("id")))
        except Exception:  # noqa: BLE001 - an unreadable job table must not hide live work: it just adds nothing here
            pass
    plans = root / decomposer.PLANS
    for path in sorted(plans.glob("*.json")) if plans.is_dir() else []:
        record = _read_json(path)
        if isinstance(record, dict) and str(record.get("status") or "ACTIVE") == "ACTIVE":
            ids.add(str(record.get("parent_id") or path.stem))
    ids.update(j["id"] for j in _godot_jobs(root)
               if j.get("state") in {"STARTING", "RUNNING", "NEEDS_RECONCILIATION", "BUILT", "PUBLISHED"})
    return ids


def is_superseded(request: dict[str, Any], checked: Any) -> bool:
    """True when the request was derived at a repository head the refill has since moved past.

    Every refill pass rewrites each request it still derives at the repository's current head and records that head, so a
    request file carrying an older ``exact_head`` is history, not live work. File age is NOT used: an unchanged live request
    can be many hours old. Without a recorded head or without an ``exact_head`` the request is kept (fail visible).

    Known limits, both in the visible direction: a request still at the current head stays listed even if the latest pass
    stopped deriving it, and ``gather`` additionally keeps every in-flight request (see ``_in_flight_ids``).
    """
    row = checked.get(request.get("repository")) if isinstance(checked, dict) else None
    head, current = request.get("exact_head"), row.get("head") if isinstance(row, dict) else None
    return bool(head and current and head != current)


def _level(request: dict[str, Any]) -> int | None:
    value = (request.get("route") or {}).get("level", request.get("capability_level"))
    return value if type(value) is int else None


def _last_movement(request: dict[str, Any], ctx: dict[str, Any]) -> float:
    stamps = [float(request.get("_file_mtime") or 0.0)]
    stamps += [t for e in ctx["events"].get(str(request["id"]), []) if (t := _epoch(e.get("at"))) is not None]
    stamps += [float(j.get("updated_at") or j.get("at_epoch") or 0.0) for j in ctx["jobs"].get(str(request["id"]), [])]
    return max(stamps)


def classify(request: dict[str, Any], ctx: dict[str, Any], *, now: float, free_gib: float | None = None,
             need_gib: float | None = None) -> dict[str, Any]:
    """One roadmap request -> {stage, status, blocker, evidence}. Pure: all inputs are passed in."""
    rid = str(request["id"])
    route = request.get("route") if isinstance(request.get("route"), dict) else {}
    level = _level(request)
    builder = route.get("builder")
    events = ctx["events"].get(rid, [])
    last_kind = events[-1].get("kind") if events else None
    jobs = ctx["jobs"].get(rid, [])
    row: dict[str, Any] = {"id": rid, "repository": request.get("repository"), "slice": request.get("slice"), "level": level,
                           "builder": builder, "route_reason": route.get("reason"), "stage": "ROUTED", "status": "WAITING",
                           "blocker": None, "evidence": {}}

    def block(code: str, stage: str, status: str = "BLOCKED", **evidence: Any) -> dict[str, Any]:
        row.update(stage=stage, status=status, blocker={"code": code, "text": BLOCKERS[code]}, evidence=evidence)
        return row

    planning = request.get("slice") == refill.PLANNING_SLICE or str(route.get("reason")) == "ROADMAP_PLANNING_TASK"
    if level is None and not planning:
        return block("SLICE_CAPABILITY_LEVEL_UNDECLARED", "ROUTING", route_reason=route.get("reason"))
    if request.get("head_is_current") is False:
        return block("REPOSITORY_HEAD_MOVED", "ROUTING", "WAITING")
    if builder == refill.CAPABLE or planning:
        stage = "PLANNING_TASK" if planning else "CAPABLE_BUILDER"
        if rid in ctx.get("merged_prs", set()):
            row.update(stage=stage, status="DONE", evidence={"recorded_pr_state": "MERGED"})
            return row
        if rid in ctx.get("pending_prs", set()):
            return block("CAPABLE_PR_PENDING", stage, "WAITING")
        if rid not in ctx["dispatched"] and rid in ctx.get("unverified_dispatches", set()):
            return block("CAPABLE_DISPATCH_UNVERIFIED", stage, "WAITING")
    if planning:
        row.update(stage="PLANNING_TASK")
        if rid in ctx["dispatched"]:
            row.update(status="PROGRESSING", blocker={"code": "CAPABLE_BUILDER_DISPATCHED", "text": BLOCKERS["CAPABLE_BUILDER_DISPATCHED"]},
                       evidence={"dispatched_at": ctx["dispatched"][rid]})
        elif rid in ctx.get("capable_spent", set()):
            return block("CAPABLE_ATTEMPTS_EXHAUSTED", "PLANNING_TASK")
        elif any((e.get("detail") or {}).get("reason") == "DAILY_BUDGET_EXHAUSTED" for e in events if isinstance(e.get("detail"), dict)):
            return block("WAITING_FOR_CAPABLE_BUILDER_BUDGET", "PLANNING_TASK", "WAITING")
        return row

    if builder == refill.LOCAL and isinstance(request.get("gdscript"), dict):
        stage = "GODOT_BUILD"
        if rid in ctx.get("godot_merged", set()):
            row.update(stage=stage, status="DONE", evidence={"recorded_pr_state": "MERGED"})
            return row
        key = (request.get("repository"), rid)
        job = ctx.get("godot_jobs", {}).get(key, {})
        state = job.get("state", "NEW")
        if job and job.get("base") != request.get("exact_head"):
            return block("GODOT_WORKER_UNVERIFIED", stage, "WAITING", job_state=state)
        if state == "RUNNING" and key in ctx.get("godot_live", set()):
            row.update(stage=stage, status="PROGRESSING", evidence={"worker_liveness": "ALIVE"})
            return row
        if state in {"STARTING", "RUNNING", "NEEDS_RECONCILIATION"}:
            return block("GODOT_WORKER_UNVERIFIED", stage, "WAITING", job_state=state)
        if state in {"BUILT", "PUBLISHED"}:
            return block("GODOT_PUBLICATION_PENDING", stage, "WAITING", job_state=state)
        attempts = job.get("attempts", 0)
        if type(attempts) is int and attempts >= godot_lane.MAX_ATTEMPTS:
            return block("GODOT_ATTEMPTS_EXHAUSTED", stage, attempts=attempts)
        return block("GODOT_BUILD_QUEUED", stage, "WAITING", job_state=state)

    if builder == refill.LOCAL:
        row.update(stage="LOCAL_BUILD", status="WAITING")
        state = ctx["backlog"].get(rid, {}) if isinstance(ctx["backlog"], dict) else {}
        if ctx.get("active_local") == rid:
            row.update(status="PROGRESSING", evidence={"worker_liveness": "ALIVE"})
            return row
        canonical_state = {"items": ctx["backlog"]}
        if (state.get("outcome") not in backlog.IN_FLIGHT
                and state.get("outcome") != "MERGED"
                and not str(state.get("outcome") or "").startswith(backlog.EXTERNAL)):
            engineering = backlog.engineering_recovery_required(canonical_state, rid)
            if engineering:
                category, count = engineering
                return block("ENGINEERING_RECOVERY_REQUIRED", "LOCAL_BUILD",
                             failure_class=category, distinct_failed_packets=count,
                             lineage=backlog.lineage_base(rid),
                             evidence_packets=list(backlog.engineering_failure_evidence(
                                 canonical_state, rid)[category]), retry_authorized=False)
        if int(state.get("attempts", 0) or 0) >= 3 or last_kind == "EXHAUSTED":
            return block("LOCAL_BUILD_EXHAUSTED", "LOCAL_BUILD", attempts=state.get("attempts"), outcome=str(state.get("outcome"))[:200])
        if rid in ctx["backlog"] or any(e.get("kind") == "ADMITTED" for e in events):
            return block("LOCAL_BUILD_QUEUED", "LOCAL_BUILD", "WAITING", outcome=str(state.get("outcome") or "")[:200])
        if not refill_can_start(request):
            return block("LOCAL_NEEDS_DRAFT", "LOCAL_BUILD", "WAITING", level=level,
                         missing="directed_edit" if level == 2 else "acceptance_examples")
        draft_rows = ctx.get("draft_jobs", {}).get(rid, [])
        for job in draft_rows:
            started = job.get("started_at")
            if (job.get("stage") == "DRAFTING" and type(started) in (float, int)
                    and 0 <= now - started < drafter.DRAFT_TIMEOUT_S):
                row.update(stage="LOCAL_DRAFT", status="WAITING", evidence={"recorded_job_stage": "DRAFTING"})
                return row
        spent = ctx.get("draft_spent", {}).get(rid, 0)
        kinds = ctx.get("draft_kinds", {})
        if kinds.get(rid) == "OUTAGE_RECOVERY":
            return block("LOCAL_DRAFT_OUTAGE_RECOVERY_QUEUED", "LOCAL_DRAFT", "WAITING",
                         attempts=spent, attempt_kind="OUTAGE_RECOVERY", endpoint_verified=False)
        if (rid in kinds and kinds[rid] is None) or spent >= (1 if level == 2 else drafter.MAX_ATTEMPTS):
            return block("LOCAL_DRAFT_ATTEMPTS_SPENT", "LOCAL_DRAFT", "WAITING", attempts=spent)
        return block("LOCAL_DRAFT_QUEUED", "LOCAL_DRAFT", "WAITING")

    # a plan that stopped (BLOCKED) or delivered only part of the slice (PARTIAL) hands the slice back to the stronger
    # builder: report that, never "decomposed, progressing"
    plans = ctx["plans"] if isinstance(ctx["plans"], dict) else {p: "ACTIVE" for p in ctx["plans"]}
    plan_status = plans.get(rid)
    budget_out = any(isinstance(e.get("detail"), dict) and e["detail"].get("reason") == "DAILY_BUDGET_EXHAUSTED" for e in events)
    if plan_status in {"BLOCKED", "PARTIAL"} and rid not in ctx["dispatched"] and not budget_out:
        if rid in ctx.get("capable_spent", set()):
            return block("CAPABLE_ATTEMPTS_EXHAUSTED", "CAPABLE_BUILDER", plan_status=plan_status)
        code = "DECOMPOSITION_PARTIAL" if plan_status == "PARTIAL" else "DECOMPOSITION_PLAN_BLOCKED"
        return block(code, "CAPABLE_BUILDER", "WAITING", plan_status=plan_status)

    # a slice routed to the stronger builder because of its size is decomposed locally first
    if decomposer.decomposable({**request, "capability_level": level}) and plan_status not in {"BLOCKED", "PARTIAL"}:
        if plan_status is not None:
            row.update(stage="DECOMPOSED", status="DONE" if plan_status == "DONE" else "PROGRESSING")
            children = [c for c in ctx["requests"] if str(c.get("parent") or c.get("parent_id") or "") == rid]
            row["evidence"] = {"children": len(children)}
            if plan_status != "DONE" and not children:
                engineering = ctx.get("engineering_children", {}).get(rid, [])
                if engineering:
                    return block("DECOMPOSITION_ENGINEERING_RECOVERY_REQUIRED", "DECOMPOSED", "WAITING",
                                 children=0, engineering_recovery_children=engineering,
                                 retry_authorized=False)
                exhausted = ctx.get("environment_children", {}).get(rid, [])
                if exhausted:
                    return block("DECOMPOSITION_ENVIRONMENT_EXHAUSTED", "DECOMPOSED", "WAITING",
                                 children=0, environment_exhausted_children=exhausted)
                return block("DECOMPOSITION_CHILDREN_UNOBSERVED", "DECOMPOSED", "WAITING", children=0)
            return row
        if jobs:
            last = jobs[-1]
            reason = str(last.get("reason") or "")
            spent = sum(1 for j in jobs if j.get("stage") != "INTERRUPTED")
            if any(m in reason for m in decomposer.TERMINAL_MARKERS):
                return block("DECOMPOSITION_NOT_POSSIBLE", "DECOMPOSITION", reason=reason[:300])
            if spent >= decomposer.MAX_PLAN_ATTEMPTS and last.get("stage") == "FAILED":
                return block("DECOMPOSITION_ATTEMPTS_EXHAUSTED", "DECOMPOSITION", attempts=spent, last_reason=reason[:300])
            if "ModelNotAdmitted" in reason or "MEMORY" in reason:
                return block("DECOMPOSITION_WAITING_FOR_MEMORY", "DECOMPOSITION", "WAITING", free_gib=free_gib, needs_gib=need_gib)
            if last.get("stage") == "FAILED" and "REJECTED" in reason:
                return block("DECOMPOSITION_PLAN_REJECTED", "DECOMPOSITION", "BLOCKED", attempts=spent, last_reason=reason[:300])
            row.update(stage="DECOMPOSITION", status="PROGRESSING", evidence={"job_stage": last.get("stage")})
            return row
        if free_gib is not None and need_gib is not None and free_gib < need_gib:
            return block("DECOMPOSITION_WAITING_FOR_MEMORY", "DECOMPOSITION", "WAITING", free_gib=free_gib, needs_gib=need_gib)
        stuck_for = now - _last_movement(request, ctx)
        return block("DECOMPOSITION_NOT_STARTED", "DECOMPOSITION", "STUCK" if stuck_for > STUCK_AFTER_S else "WAITING",
                     idle_minutes=round(stuck_for / 60.0, 1))

    # everything else is the stronger builder's: dispatched, or waiting on its budget
    if rid in ctx["dispatched"]:
        row.update(stage="CAPABLE_BUILDER", status="PROGRESSING",
                   blocker={"code": "CAPABLE_BUILDER_DISPATCHED", "text": BLOCKERS["CAPABLE_BUILDER_DISPATCHED"]},
                   evidence={"dispatched_at": ctx["dispatched"][rid]})
        return row
    if rid in ctx.get("capable_spent", set()):
        return block("CAPABLE_ATTEMPTS_EXHAUSTED", "CAPABLE_BUILDER")
    if any(isinstance(e.get("detail"), dict) and e["detail"].get("reason") == "DAILY_BUDGET_EXHAUSTED" for e in events):
        return block("WAITING_FOR_CAPABLE_BUILDER_BUDGET", "CAPABLE_BUILDER", "WAITING")
    if decomposer.native_scope(request) and not isinstance(request.get("cpp"), dict):
        return block("NATIVE_SLICE_NEEDS_CPP_SPEC", "ROUTING", "WAITING", allowed_paths=list(request.get("allowed_paths") or [])[:6])
    stuck_for = now - _last_movement(request, ctx)
    if stuck_for > STUCK_AFTER_S:  # nothing we know of explains it: report everything we know, once
        return block("UNEXPLAINED_NO_PROGRESS", "UNKNOWN", "STUCK", idle_minutes=round(stuck_for / 60.0, 1), builder=builder,
                     route=route, last_events=[{"kind": e.get("kind"), "at": e.get("at")} for e in events[-5:]],
                     has_plan=rid in ctx["plans"], jobs=len(jobs), decomposable=False,
                     allowed_paths=bool(request.get("allowed_paths")), has_acceptance=bool(request.get("slice_acceptance")))
    return row


def scan(lane_root: Path, *, now: float | None = None, free_gib: float | None = None, need_gib: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    ctx = gather(lane_root, now=now)
    rows = [classify(request, ctx, now=now, free_gib=free_gib, need_gib=need_gib) for request in ctx["requests"]]
    counts: dict[str, int] = {}
    for row in rows:
        key = (row["blocker"] or {}).get("code") or row["status"]
        counts[key] = counts.get(key, 0) + 1
    return {"schema_version": 1, "observed_at_utc": _now_iso(), "requests": len(rows), "by_blocker": dict(sorted(counts.items())),
            "superseded_requests": len(ctx["superseded"]), "superseded": ctx["superseded"][:50], "slices": rows}


def emit_new_triggers(lane_root: Path, report: dict[str, Any]) -> list[dict[str, Any]]:
    """Append an event the FIRST time each (request, blocker) appears, and again only if its reason changes."""
    root = Path(lane_root)
    path = root / EVENTS
    seen: dict[str, str] = {}
    lines: list[str] = []
    if path.is_file():
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-EVENT_LOG_LIMIT:]
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            seen[str(row.get("id"))] = f'{row.get("code")}|{row.get("fingerprint")}'
    fresh = []
    for row in report["slices"]:
        blocker = row.get("blocker")
        if not blocker or blocker["code"] in {"CAPABLE_BUILDER_DISPATCHED"}:
            continue
        fingerprint = json.dumps(row.get("evidence"), sort_keys=True, default=str)[:300]
        key = f'{blocker["code"]}|{fingerprint}'
        if seen.get(str(row["id"])) == key:
            continue
        fresh.append({"at_utc": _now_iso(), "id": row["id"], "repository": row["repository"], "slice": row["slice"], "level": row["level"],
                      "stage": row["stage"], "status": row["status"], "code": blocker["code"], "text": blocker["text"],
                      "fingerprint": fingerprint, "evidence": row["evidence"]})
    if fresh:
        root.mkdir(parents=True, exist_ok=True)
        kept = lines + [json.dumps(e, default=str) for e in fresh]
        path.write_text("\n".join(kept[-EVENT_LOG_LIMIT:]) + "\n", encoding="utf-8")
    return fresh


def refresh(lane_root: Path, *, free_gib: float | None = None, need_gib: float | None = None, now: float | None = None) -> dict[str, Any]:
    """Scan, write ``pipeline-report.json`` for the dashboard, and emit any new trigger events. Best effort for the caller."""
    report = scan(lane_root, now=now, free_gib=free_gib, need_gib=need_gib)
    report["new_triggers"] = [{"id": e["id"], "code": e["code"]} for e in emit_new_triggers(lane_root, report)]
    atomic_json(Path(lane_root) / REPORT, report)
    return report
