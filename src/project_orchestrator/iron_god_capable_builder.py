"""Hand roadmap requests the local builder cannot take to a stronger builder, within a budget (issue #594).

The roadmap refill (``iron_god_roadmap_refill``) routes each request by measured capability. A request routed
``CAPABLE`` needs a stronger implementer than the local 7B. Iron God already has one mechanism for that:
``claude_dispatch`` fires a Claude Code cloud routine (``portfolio_builder``) with a task prompt, keeps a
duplicate-dispatch lease per task and measures outcomes in a scorecard. This module only adapts a request to it:

* the routine implements the slice and opens an ordinary pull request in the product repository, so the work
  meets that repository's own CI and review - nothing the routine writes ever becomes engine input directly;
* dispatch is OFF unless the owner enables ``portfolio_rotation.capable_builder`` *and* the routine's token is
  configured; a missing token records a blocker and fires nothing;
* a daily budget, one open dispatch per repository and a per-request attempt cap bound the usage, and the
  specialist scorecard can demote a routine that drifts from its role;
* a request routed ``NONE`` (no builder exists for the repository) is never dispatched.

Completion is observed from GitHub (a pull request whose title names the request id) and fed to the existing
``ingest_session_result`` measurements; a dispatch with no pull request after ``STALE_SECONDS`` is recorded as a
failure so the attempt cap, not a hung session, ends the attempt.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import iron_god_capable_engine as engine_builder
from .claude_dispatch import ROUTINES, _dispatch_id, dispatch_if_warranted, ingest_session_result, specialist_scorecard

DISPATCH_DIR = "capable-dispatches"
DEFAULT_DAILY_LIMIT = 2
MAX_ATTEMPTS = 2  # a request that two capable attempts failed needs a human decision, not a third try
STALE_SECONDS = 12 * 3600
# Observed sessions open their pull request within minutes (Project-Everward #343 and #348: about 2-3 minutes after
# dispatch). After QUIET_SECONDS with no pull request and no session-branch commit a dispatch is only SUSPECTED_STALE:
# silence is not proof of failure, so nothing is failed, retried or re-requested. It is CONFIRMED_FAILED only by an
# authoritative signal; today that is the STALE_SECONDS hard timeout (a future session-status source would add another).
QUIET_SECONDS = 3 * 3600
SUSPECTED_STALE = "SUSPECTED_STALE"
CONFIRMED_FAILED = "CONFIRMED_FAILED"
LATE_DELIVERY_WINDOW = 48 * 3600  # a failed no-PR dispatch is re-checked for a late pull request this long
ROUTINE = "portfolio_builder"
ROUTINE_TRANSPORT = "ROUTINE"            # the cloud routine: fire a prompt, wait for a pull request
ENGINE_TRANSPORT = engine_builder.TRANSPORT  # the builder as an engine stage (owner decision 2026-11-14)
CLAUDE_CLI = "claude"


def cli_path() -> str | None:
    """Where the Claude Code CLI is on this machine, looked up at call time (tests replace this: none see the real one)."""
    return shutil.which(CLAUDE_CLI)


def dispatch_state(lane_root: Path) -> Path:
    return Path(lane_root) / DISPATCH_DIR


def _write_row(state_dir: Path, row: dict[str, Any]) -> None:
    (state_dir / f"{row['dispatch_id']}.json").write_text(json.dumps(row, sort_keys=True, indent=2), encoding="utf-8")


def _literal_prefix(pattern: str) -> tuple[str, ...]:
    parts: list[str] = []
    for part in str(pattern).replace(chr(92), "/").split("/"):
        if any(char in part for char in "*?["):
            break
        if part:
            parts.append(part)
    return tuple(parts)


def paths_overlap(left: list[str], right: list[str]) -> bool:
    """Conservative: two path scopes overlap unless their literal directory prefixes provably diverge."""
    for a in left:
        for b in right:
            pa, pb = _literal_prefix(a), _literal_prefix(b)
            size = min(len(pa), len(pb))
            if pa[:size] == pb[:size]:
                return True
    return False


def effective_scope(request: dict[str, Any]) -> list[str]:
    """Every file a session may touch: its allowed paths plus the capability graph the prompt permits it to edit."""
    graph = str(request.get("graph_path") or GRAPH_PATH)
    return [*(request.get("allowed_paths") or []), graph]


def releases_repository_for(row: dict[str, Any], request: dict[str, Any]) -> bool:
    """A SUSPECTED_STALE dispatch stops blocking unrelated work, never the same request or overlapping files.

    Fails closed: a row that does not record its allowed paths (older ledger rows) keeps blocking.
    """
    if row.get("suspicion") != SUSPECTED_STALE or request_of(row) == request.get("id"):
        return False
    held = row.get("allowed_paths")  # the dispatched request's effective scope, graph included
    wanted = effective_scope(request) if request.get("allowed_paths") else None
    return bool(held) and bool(wanted) and not paths_overlap(list(held), list(wanted))


def _rows(state_dir: Path) -> list[dict[str, Any]]:
    rows = []
    for path in sorted(state_dir.glob("*.json")) if state_dir.is_dir() else []:
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


NO_PR_NOTE = "STALE_NO_PULL_REQUEST_OBSERVED"
GRAPH_PATH = "engineering/capability-graph.json"
NO_LOCAL_BUILDER_PREFIX = "NO_PYTHON_PACKAGE"  # the refill's reason for a repository the local builder cannot build
PLANNING_SLICE = "extend-capability-graph"     # the refill's planning task: it writes slices already, by its own rules


def local_slice_contract(graph_path: str) -> str:
    """What makes a graph slice buildable by the free local model, as one paragraph a capable session can follow.

    The capable builder has a small daily budget and the local 7B is idle whenever no slice is small enough for it
    (measured 2026-11-13: one of seven repositories had any). The 7B builds; it does not plan. So the stronger session
    states the rule and computes the examples, and the 7B writes only the code that satisfies them. Every clause is a
    measured failure from docs/LOCAL_WORK_BACKLOG.md.
    """
    return (
        "A local slice is ONE new pure function in a NEW module of an existing Python package. Required fields: state PLANNED; "
        "capability_level 1; an objective of at most 580 characters whose FIRST sentence is the exact rule ('Return ...') and "
        "which states every edge rule (empty input, case, rounding, boundaries, duplicates), background last; acceptance; "
        "acceptance_examples with at least three items {\"call\": \"{fn}(literal arguments)\", \"expected\": literal, "
        "\"why\": one sentence}, the expected values COMPUTED by running a reference implementation you then discard, covering "
        "the edges, never two answers for one call; no file, path, stream, clock, random or network input (pass the data "
        "itself); allowed_paths = the package pattern and the tests pattern; forbidden_paths = the union of "
        "the forbidden_paths of EVERY existing slice in the graph (the merger refuses a new slice that omits any, and "
        "that refusal blocks this whole pull request); runner_requirements [\"code\", \"local\", \"offline\"]; depends_on to order slices that build on each other. "
        f"Append to {graph_path}; never edit or remove an existing slice.")


def local_follow_on(request: dict[str, Any], graph_path: str) -> str | None:
    """The instruction that turns one capable dispatch into work the local builder can do afterwards (None: not applicable)."""
    reason = str((request.get("route") or {}).get("reason") or "")
    if request.get("slice") == PLANNING_SLICE or reason.startswith(NO_LOCAL_BUILDER_PREFIX):
        return None
    return (
        "Leave work for the free local builder (it develops between your dispatches and is idle without slices of its size). "
        "In this same pull request, append all justified local slices for the next roadmap outcome (no fixed count limit) "
        "to the capability this slice "
        "belongs to, placed after it, for pure logic that the roadmap's NEXT outcome needs and that you did not build here. "
        "Small pieces of a bigger feature count; work that serves no stated roadmap outcome does not, and adding none is the "
        "correct result when no such logic exists (say so in the pull request description). Do not build these slices "
        "yourself and do not weaken this slice to create them. " + local_slice_contract(graph_path))


def render_prompt(request: dict[str, Any], *, prior_no_pr: int = 0, in_engine: bool = False) -> str:
    """The self-contained task for the builder: the roadmap slice, its fences and how to deliver it.

    ``in_engine`` is the builder running as an engine stage: it only edits files in the worktree it is started in, and
    the engine verifies, commits and opens the pull request, so every instruction about pull requests is replaced.

    ``prior_no_pr`` is how many earlier attempts at this very request ended with no pull request. Such an outcome used to
    look like a plain failure and the retry repeated the identical prompt (Knowledge Engine core/web/ai, 2026-11-03: all
    three slices had already been merged by another agent, the sessions found nothing to open, and a second attempt spent
    more of the daily budget). Now "already delivered" has an observable outcome and a retry says what happened before.
    """
    lines = [
        f"Iron God roadmap slice {request['id']} for {request['repository']} (baseline {request['exact_head']}).",
        f"Roadmap traceability: {request['roadmap_ref']}",
        f"Objective: {request['objective']}",
        "Acceptance criteria:", *[f"- {item}" for item in request.get("slice_acceptance", [])],
        f"Allowed paths: {', '.join(request['allowed_paths'])}",
        f"Forbidden paths (never touch): {', '.join(request['forbidden_paths']) or 'none'}",
    ]
    if request.get("prior_failures"):
        lines.append("Earlier attempts failed - do not repeat them: " + json.dumps(request["prior_failures"]))
    if request.get("development_rules"):
        lines.append("Verified development rules: " + json.dumps(request["development_rules"])[:1500])
    graph_path = str(request.get("graph_path") or GRAPH_PATH)  # the repository's declared graph, carried by the refill
    if in_engine:
        lines.append(
            "Before building, check whether this slice is ALREADY delivered at the baseline: read the files the objective "
            "names and the tests that satisfy each acceptance criterion. Other agents merge work into these repositories and "
            f"the graph can lag behind. If it is delivered, do not rebuild it: change only {graph_path} (permitted for this "
            "purpose even where it is outside the allowed paths), setting this slice's state to VERIFIED_COMPLETE and adding a "
            "verification list that cites the files and tests that satisfy each acceptance criterion.")
        follow_on = local_follow_on(request, graph_path)
        if follow_on:
            lines.append(follow_on)
        lines.append(
            "Delivery: you are running inside the Iron God engine, in a worktree of the repository at the baseline. Implement "
            "exactly this slice, with repository-native tests, by EDITING FILES in this directory. You have file tools only: "
            "you cannot run commands, tests, git or anything on the network, and you must not try. When you stop, the engine "
            "checks your changed paths against the fences above, runs the repository's canonical preflight, and comes back to "
            "you with the failure if there is one; then the engine commits and opens the pull request. Do not change "
            "workflows, owner controls or secrets, and do not widen scope. If the slice is materially ambiguous or cannot be "
            "done within the allowed paths, change NO files and reply with the exact question or blocker instead.")
        return "\n".join(lines)
    lines.append(
        "Before building, check whether this slice is ALREADY delivered at the baseline: read the merged history, the files the "
        "objective names, and the tests that satisfy each acceptance criterion. Other agents merge work into these repositories "
        "and the graph can lag behind. If it is delivered, do not rebuild it: open ONE pull request whose title starts with "
        f"'Iron God [{request['id']}]' that changes only {graph_path} (permitted for this purpose even where it is outside the "
        "allowed paths), setting this slice's state to VERIFIED_COMPLETE and adding a verification list that cites the merged "
        "pull requests, their merge commits, and the files and tests that satisfy each acceptance criterion. A session that "
        "opens no pull request is recorded as a failed attempt and spends the daily budget.")
    if prior_no_pr:
        lines.append(
            f"Earlier attempt(s) at this request ({prior_no_pr}) ended with no pull request. Unless there is a genuine blocker, "
            "that usually means the slice was already delivered: verify that first and record it with the evidence pull request above.")
    follow_on = local_follow_on(request, graph_path)
    if follow_on:
        lines.append(follow_on)
    lines += [
        "Delivery: implement exactly this slice, with repository-native tests, and open ONE pull request whose title "
        f"starts with 'Iron God [{request['id']}]'. Run the repository's canonical preflight before opening it. "
        "Do not merge, do not change branch protection, workflows, owner controls or secrets, and do not widen scope. "
        "If the slice is materially ambiguous or cannot be done within the allowed paths, open no pull request and "
        "report the exact question or blocker instead."]
    return "\n".join(lines)


def no_pr_attempts(state_dir: Path, request_id: str) -> int:
    return sum(1 for row in _rows(state_dir) if request_of(row) == request_id and row.get("notes") == NO_PR_NOTE)


def _records_for(state_dir: Path, request_id: str) -> list[dict[str, Any]]:
    return [row for row in _rows(state_dir) if str(row.get("task_key", "")).split("#a")[0] == request_id]


def attempts_for(state_dir: Path, request_id: str) -> int:
    """Attempts spent on this request. An in-engine build the owner's takeover cut short is recorded, not spent."""
    return sum(1 for row in _records_for(state_dir, request_id) if row.get("status") != engine_builder.INTERRUPTED)


def interruptions_for(state_dir: Path, request_id: str) -> int:
    return sum(1 for row in _records_for(state_dir, request_id) if row.get("status") == engine_builder.INTERRUPTED)


def spent_request_ids(lane_root: Path) -> set[str]:
    """Request ids whose capable attempts are used up: they need a human decision, not another try."""
    counts: dict[str, int] = {}
    interrupted: dict[str, int] = {}
    for row in _rows(dispatch_state(lane_root)):
        key = str(row.get("task_key", "")).split("#a")[0]
        tally = interrupted if row.get("status") == engine_builder.INTERRUPTED else counts
        tally[key] = tally.get(key, 0) + 1
    return ({key for key, count in counts.items() if count >= MAX_ATTEMPTS}
            | {key for key, count in interrupted.items() if count >= engine_builder.MAX_INTERRUPTIONS})


def decide(request: dict[str, Any], *, lane_root: Path, enabled: bool, daily_limit: int = DEFAULT_DAILY_LIMIT,
           now: float | None = None, environ: dict[str, str] | None = None,
           transport: str = ROUTINE_TRANSPORT, which: Callable[[str], str | None] | None = None) -> dict[str, Any]:
    """Whether this request may be dispatched right now, and if not exactly why (no side effects)."""
    now = time.time() if now is None else now
    environ = os.environ if environ is None else environ
    route = request.get("route") or {}
    if route.get("builder") != "CAPABLE":
        return {"dispatch": False, "reason": "NOT_ROUTED_TO_CAPABLE_BUILDER"}
    if request.get("reserved_conflicts"):
        # An open pull request already owns files this slice may touch; wait for it (this is not an attempt).
        return {"dispatch": False, "reason": "BLOCKED_CONFLICT", "files": list(request["reserved_conflicts"])}
    if not enabled:
        return {"dispatch": False, "reason": "CAPABLE_BUILDER_DISABLED"}
    token_env = ROUTINES[ROUTINE][1]
    if transport == ENGINE_TRANSPORT:
        if not (which(CLAUDE_CLI) if which is not None else cli_path()):  # the in-engine builder uses the Claude Code login on this machine, not a routine token
            return {"dispatch": False, "reason": "CAPABLE_BUILDER_UNCONFIGURED", "needs": "the Claude Code CLI on PATH"}
    elif not environ.get(token_env):
        return {"dispatch": False, "reason": "CAPABLE_BUILDER_UNCONFIGURED", "needs": token_env}
    state_dir = dispatch_state(lane_root)
    rows = _rows(state_dir)
    if attempts_for(state_dir, request["id"]) >= MAX_ATTEMPTS:
        return {"dispatch": False, "reason": "ATTEMPTS_EXHAUSTED"}
    if interruptions_for(state_dir, request["id"]) >= engine_builder.MAX_INTERRUPTIONS:
        return {"dispatch": False, "reason": "INTERRUPTIONS_EXHAUSTED"}
    if request["id"] in open_request_ids(lane_root, now=now) or request["id"] in merged_request_ids(lane_root):
        return {"dispatch": False, "reason": "REQUEST_ALREADY_DELIVERED_OR_PENDING"}
    holders = [r for r in rows if r.get("repository") == request["repository"] and r.get("status") == "DISPATCHED"]
    if any(not releases_repository_for(r, request) for r in holders):
        return {"dispatch": False, "reason": "REPOSITORY_HAS_OPEN_DISPATCH",
                "holders": [{"dispatch_id": r["dispatch_id"], "session_url": r.get("session_url"),
                             "state": r.get("suspicion") or "ACTIVE"} for r in holders]}
    if sum(1 for r in rows if now - float(r.get("started_at", 0)) < 24 * 3600) >= daily_limit:
        return {"dispatch": False, "reason": "DAILY_BUDGET_EXHAUSTED"}
    return {"dispatch": True, "reason": "WITHIN_BUDGET"}


def dispatch_in_engine(request: dict[str, Any], *, lane_root: Path, engine: dict[str, Any],
                       now: float | None = None) -> dict[str, Any]:
    """Start the builder as an engine stage. ``engine`` carries the lane's effects: clone, worktree, spawn, reserve,
    release and (optionally) model. The row is written before the runner starts, exactly like a routine's lease."""
    state_dir = dispatch_state(lane_root)
    state_dir.mkdir(parents=True, exist_ok=True)
    records = _records_for(state_dir, request["id"])
    task_key = f"{request['id']}#a{len(records)}"  # numbered over every record, so an interrupted one keeps its file
    ident = _dispatch_id(ROUTINE, request["repository"], task_key)
    if (state_dir / f"{ident}.json").exists():
        return {"dispatched": False, "reason": "DUPLICATE_DISPATCH_BLOCKED"}
    reserve, release = engine.get("reserve"), engine.get("release")
    lease = reserve() if reserve is not None else None
    if reserve is not None and lease is None:
        return {"dispatched": False, "reason": "LOCAL_RUNTIME_BUSY"}  # the single writer is busy: wait, nothing is spent
    row = {"dispatch_id": ident, "routine": ROUTINE, "repository": request["repository"], "task_key": task_key,
           "session_id": f"engine-{ident}", "started_at": time.time() if now is None else now, "status": "DISPATCHED",
           "allowed_paths": effective_scope(request) if request.get("allowed_paths") else []}
    try:
        prompt = render_prompt({**request, "prior_failures": [*(request.get("prior_failures") or []), *[
            {"attempt": r.get("task_key"), "outcome": str(r.get("notes", ""))[:300]}
            for r in records if r.get("status") == "FAIL" and r.get("notes")]]}, in_engine=True)
        row = engine_builder.start(row, request, prompt, lane_root=lane_root, clone=Path(engine["clone"]),
                                   worktree=Path(engine["worktrees"]) / f"capable-{ident}", spawn=engine["spawn"],
                                   lease_id=lease, model=engine.get("model"))
    except Exception:
        if release is not None and lease:
            release(lease)
        raise
    _write_row(state_dir, row)
    return {"dispatched": True, "reason": "DISPATCHED", "dispatch_id": ident, "session_id": row["session_id"],
            "task_key": task_key, "transport": ENGINE_TRANSPORT}


def dispatch_request(request: dict[str, Any], *, lane_root: Path, enabled: bool, daily_limit: int = DEFAULT_DAILY_LIMIT,
                     now: float | None = None, environ: dict[str, str] | None = None,
                     opener: Callable = urllib.request.urlopen, transport: str = ROUTINE_TRANSPORT,
                     engine: dict[str, Any] | None = None,
                     which: Callable[[str], str | None] | None = None,
                     local_only: bool = False) -> dict[str, Any]:
    # A measured zero-cloud development trial must not call Claude regardless
    # of the normal capable-builder setting, tokens, or transport. This is a
    # dispatch prohibition, not a new execution grant or an attempt refund.
    if local_only:
        return {"dispatched": False, "dispatch": False, "reason": "LOCAL_ONLY_PROVING_MODE"}
    if transport == ENGINE_TRANSPORT and engine is None:
        # no release-bound runner or no clone for this request: say so, never fall back to the cloud routine silently
        return {"dispatched": False, "dispatch": False, "reason": "ENGINE_BUILDER_UNAVAILABLE"}
    decision = decide(request, lane_root=lane_root, enabled=enabled, daily_limit=daily_limit, now=now, environ=environ,
                      transport=transport, which=which)
    if not decision["dispatch"]:
        return {"dispatched": False, **decision}
    if transport == ENGINE_TRANSPORT:
        return dispatch_in_engine(request, lane_root=lane_root, engine=engine or {}, now=now)
    state_dir = dispatch_state(lane_root)
    task = {"kind": "PRODUCT_SLICE", "repository": request["repository"],
            "task_key": f"{request['id']}#a{attempts_for(state_dir, request['id'])}",
            "prompt": render_prompt(request, prior_no_pr=no_pr_attempts(state_dir, request["id"])),
            "local_capability_verified": False}
    result = dispatch_if_warranted(task, state_dir, scorecard=specialist_scorecard(state_dir), opener=opener)
    if not result.get("dispatched"):
        return {"dispatched": False, "reason": "ROUTINE_DEMOTED", "detail": result.get("reason")}
    try:  # the scope lets a later SUSPECTED_STALE state release only unrelated work; absent scope keeps blocking
        row_path = state_dir / f"{result['dispatch_id']}.json"
        row = json.loads(row_path.read_text(encoding="utf-8"))
        row["allowed_paths"] = effective_scope(request) if request.get("allowed_paths") else []
        _write_row(state_dir, row)
    except (OSError, ValueError, KeyError):
        pass
    return {"dispatched": True, "reason": "DISPATCHED", "dispatch_id": result["dispatch_id"],
            "session_id": result["session_id"], "task_key": task["task_key"]}


def request_of(row: dict[str, Any]) -> str:
    return str(row.get("task_key", "")).split("#a")[0]


def open_request_ids(lane_root: Path, *, now: float | None = None) -> set[str]:
    """Request ids still being delivered: a live session, or an observed pull request that is not yet merged or closed.

    The refill treats them as pending and never re-requests them, so an open pull request keeps exactly one owner.
    """
    now = time.time() if now is None else now
    pending = set()
    for row in _rows(dispatch_state(lane_root)):
        live = row.get("status") == "DISPATCHED" and now - float(row.get("started_at", 0)) < STALE_SECONDS
        delivering = row.get("outcome_kind") == "PRODUCT_PR" and row.get("pr_state") in (None, "OPEN")
        if live or delivering:
            pending.add(request_of(row))
    return pending


def merged_request_ids(lane_root: Path) -> set[str]:
    """Requests whose capable-builder pull request was merged: the slice is complete, not merely delivered."""
    return {request_of(row) for row in _rows(dispatch_state(lane_root)) if row.get("pr_state") == "MERGED"}


def pull_request_state(url: str) -> str | None:
    """OPEN, MERGED or CLOSED for a pull request URL, or None when GitHub cannot be asked."""
    out = subprocess.run(["gh", "pr", "view", url, "--json", "state", "--jq", ".state"], capture_output=True,
                         text=True, check=False, timeout=60)
    value = out.stdout.strip()
    return value if out.returncode == 0 and value in {"OPEN", "MERGED", "CLOSED"} else None


class LookupUnavailable(RuntimeError):
    """GitHub could not be asked about a request's pull request: that is unknown, never proof that none exists."""


def find_pull_request(repository: str, request_id: str) -> str | None:
    """URL of a pull request titled for this request in the product repository, via the owner's gh login.

    None means GitHub answered and no such pull request exists; ``LookupUnavailable`` means it could not be asked.
    """
    try:
        out = subprocess.run(["gh", "pr", "list", "--repo", repository, "--state", "all", "--search",
                              f"Iron God [{request_id}] in:title", "--json", "url,title", "--limit", "5"],
                             capture_output=True, text=True, check=False, timeout=60)
        rows = json.loads(out.stdout or "[]") if out.returncode == 0 else None
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        raise LookupUnavailable(type(exc).__name__) from exc
    if rows is None:
        raise LookupUnavailable(f"gh exit {out.returncode}")
    for row in rows:
        if str(row.get("title", "")).startswith(f"Iron God [{request_id}]"):
            return str(row["url"])
    return None


def _late_delivery(state_dir: Path, row: dict[str, Any], now: float,
                   lookup: Callable[[str, str], str | None]) -> dict[str, Any] | None:
    """A no-PR failure whose pull request appears afterwards is a delivery: record it so the slice is not retried."""
    if row.get("notes") != NO_PR_NOTE or row.get("pr_url") or now - float(row.get("started_at", 0)) > LATE_DELIVERY_WINDOW:
        return None
    try:
        url = lookup(row["repository"], request_of(row))
    except LookupUnavailable:
        return None
    if not url:
        return None
    ingest_session_result(state_dir, row["dispatch_id"], outcome_kind="PRODUCT_PR", pr_url=url,
                          product_advancement=True, notes="pull request observed on GitHub after the dispatch timed out")
    return {"dispatch_id": row["dispatch_id"], "id": request_of(row), "outcome": "PRODUCT_PR", "pr_url": url, "late": True}


def session_activity_since(repository: str, since: float) -> bool | None:
    """Whether any ``claude/*`` session branch in the repository has a commit at or after ``since``.

    True/False when GitHub answered, None when it could not be asked: an unknown is never evidence of abandonment.
    """
    refs = subprocess.run(["gh", "api", f"repos/{repository}/git/matching-refs/heads/claude/", "--jq", ".[].ref"],
                          capture_output=True, text=True, check=False, timeout=60)
    if refs.returncode != 0:
        return None
    cutoff = datetime.fromtimestamp(since, tz=timezone.utc)
    for ref in refs.stdout.split():
        branch = ref.removeprefix("refs/heads/")
        out = subprocess.run(["gh", "api", f"repos/{repository}/commits/{branch}", "--jq", ".commit.committer.date"],
                             capture_output=True, text=True, check=False, timeout=60)
        if out.returncode != 0:
            return None
        try:
            when = datetime.fromisoformat(out.stdout.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if when >= cutoff:
            return True
    return False


RUNNER_SCRIPT = "iron_god_capable_engine_runner.py"


def process_command_line(pid: int) -> str | None:
    """The command line of a process on this machine, or None when no such process exists (tests replace this)."""
    out = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                          f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
                         capture_output=True, text=True, check=False, timeout=60)
    if out.returncode != 0:
        raise OSError(f"process lookup failed: exit {out.returncode}")
    return out.stdout.strip() or None


def kill_process_tree(pid: int) -> None:
    """Stop one process and its descendants (tests replace this: none may stop a real process)."""
    subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True, text=True, check=False, timeout=60)


def runner_alive(row: dict[str, Any]) -> bool:
    """Whether THIS dispatch's runner still exists. A reused process id belongs to something else: not our runner.

    An unanswerable lookup counts as alive: silence is never proof that the single writer is gone.
    """
    pid = row.get("pid")
    if not isinstance(pid, int):
        return False
    try:
        line = process_command_line(pid)
    except (OSError, subprocess.SubprocessError):
        return True
    return bool(line) and RUNNER_SCRIPT in line and str(row.get("dispatch_id")) in line


def terminate_runner(row: dict[str, Any]) -> bool:
    """Stop this dispatch's runner and everything under it; True only when it is confirmed gone.

    Only a process identified as this runner (script and dispatch id in its command line) is ever killed.
    """
    if not runner_alive(row):
        return True
    try:
        kill_process_tree(int(row["pid"]))
    except (OSError, subprocess.SubprocessError):
        return False
    return not runner_alive(row)


def reconcile(lane_root: Path, *, now: float | None = None,
              lookup: Callable[[str, str], str | None] = find_pull_request,
              state_of: Callable[[str], str | None] = pull_request_state,
              activity: Callable[[str, float], bool | None] = session_activity_since,
              alive: Callable[[dict[str, Any]], bool] | None = None,
              terminate: Callable[[dict[str, Any]], bool] | None = None,
              release: Callable[[str], None] | None = None) -> list[dict[str, Any]]:
    """Fold observed outcomes into the existing measurement ledger; returns what changed.

    Also follows each observed pull request to its end (OPEN -> MERGED or CLOSED) so delivery stays pending while it
    is open and a merge counts as completion.
    """
    now = time.time() if now is None else now
    state_dir = dispatch_state(lane_root)
    # in-engine builds first: their runner reports its own outcome, so nothing about them is inferred from silence
    changed = engine_builder.harvest(state_dir, _rows(state_dir), write=_write_row, ingest=ingest_session_result,
                                     alive=alive or runner_alive, terminate=terminate or terminate_runner,
                                     release=release, now=now)
    for row in _rows(state_dir):
        if row.get("transport") == ENGINE_TRANSPORT and row.get("status") == "DISPATCHED":
            continue  # still building in the engine
        if row.get("outcome_kind") == "PRODUCT_PR" and row.get("pr_state") not in ("MERGED", "CLOSED") and row.get("pr_url"):
            observed = state_of(str(row["pr_url"]))
            if observed and observed != row.get("pr_state"):
                row["pr_state"] = observed
                (state_dir / f"{row['dispatch_id']}.json").write_text(json.dumps(row, sort_keys=True, indent=2),
                                                                      encoding="utf-8")
                changed.append({"dispatch_id": row["dispatch_id"], "id": request_of(row), "pr_state": observed})
            continue
        if row.get("status") != "DISPATCHED":
            late = _late_delivery(state_dir, row, now, lookup)
            if late:
                changed.append(late)
            continue
        request_id = request_of(row)
        age = now - float(row.get("started_at", 0))
        try:
            url = lookup(row["repository"], request_id)
        except LookupUnavailable:
            continue  # unknown is not absent: keep the dispatch until GitHub can answer (never infer missing state)
        if url:
            ingest_session_result(state_dir, row["dispatch_id"], outcome_kind="PRODUCT_PR", pr_url=url,
                                  product_advancement=True, notes="pull request observed on GitHub")
            changed.append({"dispatch_id": row["dispatch_id"], "id": request_id, "outcome": "PRODUCT_PR", "pr_url": url})
        elif age >= STALE_SECONDS:
            done = ingest_session_result(state_dir, row["dispatch_id"], outcome_kind="FAIL", notes=NO_PR_NOTE)
            done.update(suspicion=None, confirmation=CONFIRMED_FAILED, confirmation_basis="STALE_TIMEOUT")
            _write_row(state_dir, done)
            changed.append({"dispatch_id": row["dispatch_id"], "id": request_id, "outcome": "FAIL",
                            "confirmation": CONFIRMED_FAILED})
        elif age >= QUIET_SECONDS:
            seen = activity(row["repository"], float(row.get("started_at", 0)))
            if seen is False and row.get("suspicion") != SUSPECTED_STALE:
                row.update(suspicion=SUSPECTED_STALE, suspected_at=now,
                           suspicion_basis="no pull request and no claude/* branch commit since dispatch")
                _write_row(state_dir, row)
                changed.append({"dispatch_id": row["dispatch_id"], "id": request_id, "suspicion": SUSPECTED_STALE})
            elif seen is True and row.get("suspicion") == SUSPECTED_STALE:
                row.update(suspicion=None, suspicion_cleared_at=now)  # activity reappeared: it is alive after all
                _write_row(state_dir, row)
                changed.append({"dispatch_id": row["dispatch_id"], "id": request_id, "suspicion": None})
    return changed
