from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import re
from typing import Any

from .evidence_collector import COLLECTIBLE_REPOSITORIES
from .github_evidence import Transport
from .learning import validate_memory
from .timeseries import validate_store

_ALLOWED_FRICTION = {
    "repeat_ci_failure",
    "ci_latency",
    "repeat_preflight_failure",
    "branch_reconciliation_friction",
    "stale_branch_accumulation",
    "manual_intervention",
    "product_reality_false_freeze",
    "evidence_gap",
    "orchestration_control_failure",
}


def build_self_improvement_proposals(
    memory: dict[str, Any],
    store: dict[str, Any],
    friction_events: list[dict[str, Any]],
    *,
    minimum_recurrence: int = 2,
) -> dict[str, Any]:
    """Build bounded self-improvement proposals from verified recurring friction.

    This planner is proposal-only. It does not mutate repositories, open PRs,
    change policy, weaken gates, merge code, or claim predicted ROI.
    """
    normalized_memory = validate_memory(memory)
    normalized_store = validate_store(store)
    if not isinstance(friction_events, list):
        raise ValueError("friction_events must be a list")
    if not isinstance(minimum_recurrence, int) or isinstance(minimum_recurrence, bool) or minimum_recurrence < 2:
        raise ValueError("minimum_recurrence must be an integer >= 2")

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for event in friction_events:
        if not isinstance(event, dict):
            raise ValueError("each friction event must be an object")
        required = {"repository", "friction_type", "evidence_ref", "summary", "evidence_state"}
        missing = required - event.keys()
        if missing:
            raise ValueError("friction event missing fields: " + ", ".join(sorted(missing)))
        if event["friction_type"] not in _ALLOWED_FRICTION:
            raise ValueError(f"unsupported friction_type: {event['friction_type']}")
        if event["evidence_state"] != "VERIFIED":
            continue
        if not all(isinstance(event[k], str) and event[k].strip() for k in ("repository", "evidence_ref", "summary")):
            raise ValueError("repository, evidence_ref, and summary must be non-empty strings")
        grouped[(event["repository"], event["friction_type"])].append(event)

    proposals: list[dict[str, Any]] = []
    for (repository, friction_type), events in sorted(grouped.items()):
        refs = sorted({event["evidence_ref"] for event in events})
        if len(refs) < minimum_recurrence:
            continue

        related_lessons = [
            lesson
            for lesson in normalized_memory["entries"]
            if lesson["repository"] in {repository, "jweter/project-orchestrator"}
            and any(token in (lesson["symptom"] + " " + lesson["root_cause"] + " " + lesson["regression_protection"]).lower()
                    for token in _friction_tokens(friction_type))
        ]

        mechanism, verification = _mechanism_for(friction_type)
        proposals.append(
            {
                "repository": repository,
                "friction_type": friction_type,
                "recurrence_count": len(refs),
                "evidence_refs": refs,
                "observed_bottleneck": _summarize(events),
                "related_verified_lessons": sorted(lesson["lesson_id"] for lesson in related_lessons),
                "proposed_mechanism": mechanism,
                "verification_plan": verification,
                "expected_capability_unlock": _capability_unlock(friction_type),
                "predicted_roi": "UNKNOWN",
                "predicted_time_saved": "UNKNOWN",
                "predicted_success_probability": "UNKNOWN",
                "safety_boundaries": [
                    "normal branch -> exact-head preflight -> PR -> fresh CI promotion remains mandatory",
                    "never weaken tests, required checks, security, provenance, licensing, privacy, or Product Reality rules",
                    "never override product repository architecture or roadmap authority",
                    "no destructive or irreversible action is authorized by this proposal",
                    "measured evidence is advisory; UNKNOWN remains UNKNOWN",
                ],
            }
        )

    metrics = _measured_metric_summary(normalized_store)
    return {
        "schema_version": 1,
        "minimum_recurrence": minimum_recurrence,
        "verified_friction_events_considered": sum(len(v) for v in grouped.values()),
        "proposal_count": len(proposals),
        "proposals": proposals,
        "measured_portfolio_context": metrics,
        "execution_authority": "PROPOSAL_ONLY",
        "next_gate": "select only authorized reversible proposals and implement them through normal governed engineering",
    }


def _friction_tokens(friction_type: str) -> tuple[str, ...]:
    mapping = {
        "repeat_ci_failure": ("ci", "failure", "regression"),
        "ci_latency": ("ci", "test", "timing", "latency"),
        "repeat_preflight_failure": ("preflight", "format", "lint"),
        "branch_reconciliation_friction": ("branch", "reconcile", "stale"),
        "stale_branch_accumulation": ("branch", "stale", "cleanup"),
        "manual_intervention": ("manual", "intervention", "jeremy"),
        "product_reality_false_freeze": ("product reality", "freeze", "blocked"),
        "evidence_gap": ("evidence", "unknown", "measurement"),
        "orchestration_control_failure": ("orchestration", "control", "scheduler"),
    }
    return mapping[friction_type]


def _mechanism_for(friction_type: str) -> tuple[str, list[str]]:
    mechanisms = {
        "ci_latency": (
            "profile the longest successful CI critical path and propose a bounded workload optimization",
            ["collect exact-run job timings", "compare 3–5 matched baseline and candidate trials",
             "retain complete test coverage and every required gate", "measure elapsed time and total runner minutes",
             "independently review the exact candidate head"],
        ),
        "repeat_ci_failure": (
            "promote the recurring verified failure class into earlier repository-native regression prevention",
            ["reproduce the failure class", "add earlier deterministic detection/protection", "prove targeted regression coverage", "run full exact-head preflight and fresh PR CI"],
        ),
        "repeat_preflight_failure": (
            "move deterministic formatting/lint/preflight prevention earlier in the development loop",
            ["add or tighten repository-approved pre-edit/pre-commit prevention", "prove the known failure is caught before PR creation", "run full exact-head preflight and fresh PR CI"],
        ),
        "branch_reconciliation_friction": (
            "extend automated stale-branch modernization using the existing reconciliation and lifecycle planners",
            ["exercise representative diverged branches in dry-run classification", "verify no published history rewrite", "prove recovered work reaches exact-head preflight"],
        ),
        "stale_branch_accumulation": (
            "automate evidence-safe branch lifecycle auditing and cleanup candidate generation",
            ["classify all non-default branches", "prove deletion candidates have no open PR or unique work", "revalidate live refs immediately before any deletion"],
        ),
        "manual_intervention": (
            "identify the narrow repeatable human step and replace only the reversible deterministic portion with automation",
            ["document current human decision boundary", "automate only the deterministic subset", "prove reserved decisions still require Jeremy"],
        ),
        "product_reality_false_freeze": (
            "strengthen lane-scoped Product Reality dependency classification",
            ["construct dependent and independent lane fixtures", "prove only dependent work parks", "prove parallel-safe work remains eligible"],
        ),
        "evidence_gap": (
            "add a trustworthy evidence source or explicitly preserve UNKNOWN when no deterministic source exists",
            ["define provenance for the new evidence", "validate schema and freshness", "prove missing evidence remains UNKNOWN rather than zero/pass"],
        ),
        "orchestration_control_failure": (
            "repair the control-plane invariant or scheduler policy that allowed the recurring orchestration defect",
            ["reproduce the control failure", "add a fail-closed policy/test", "prove normal product execution remains unblocked", "run exact-head preflight and fresh PR CI"],
        ),
    }
    return mechanisms[friction_type]


def _capability_unlock(friction_type: str) -> str:
    return {
        "repeat_ci_failure": "fewer repeated repair cycles for the same known failure class",
        "ci_latency": "shorter verified development cycles without weakened checks",
        "repeat_preflight_failure": "earlier prevention before PR creation",
        "branch_reconciliation_friction": "more stale engineering capital recovered safely",
        "stale_branch_accumulation": "cleaner branch inventory without deleting valuable work",
        "manual_intervention": "lower routine human burden while preserving reserved decisions",
        "product_reality_false_freeze": "higher independent-project liveness during human acceptance waits",
        "evidence_gap": "more trustworthy automation decisions with less ambiguous state",
        "orchestration_control_failure": "higher scheduler reliability and throughput",
    }[friction_type]


def _summarize(events: list[dict[str, Any]]) -> str:
    counts = Counter(event["summary"].strip() for event in events)
    return "; ".join(f"{summary} ({count}x)" for summary, count in sorted(counts.items()))


def _measured_metric_summary(store: dict[str, Any]) -> dict[str, Any]:
    windows = store["windows"]
    measured = 0
    unknown = 0
    insufficient = 0
    for window in windows:
        for metric in window["metrics"].values():
            if metric["status"] == "MEASURED":
                measured += 1
            elif metric["status"] == "UNKNOWN":
                unknown += 1
            else:
                insufficient += 1
    return {
        "window_count": len(windows),
        "measured_metric_entries": measured,
        "unknown_metric_entries": unknown,
        "insufficient_metric_entries": insufficient,
    }


def _utc(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("missing CI timestamp")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.utcoffset() is None:
        raise ValueError("CI timestamp must include timezone")
    return result.astimezone(timezone.utc)


def collect_ci_latency_events(
    transport: Transport, repository: str, run_ids: list[int], *,
    target_seconds: int = 300, now: datetime | None = None,
) -> dict[str, Any]:
    """Observe recent successful CI attempts from GitHub; never authorize work.

    Recurrence is distinct run IDs, not retries or repeated polling. Job spans
    are observed elapsed/billed-time proxies, not a causal attribution or ROI.
    A completed run is not proof of matched experimental conditions.
    """
    if repository not in COLLECTIBLE_REPOSITORIES:
        raise ValueError("repository outside the registered portfolio")
    if (type(target_seconds) is not int or target_seconds <= 0
            or not 1 <= len(run_ids) <= 20
            or any(type(run_id) is not int or run_id <= 0 for run_id in run_ids)):
        raise ValueError("positive target and 1–20 positive run IDs required")
    as_of = now if now is not None else datetime.now(timezone.utc)
    if as_of.utcoffset() is None:
        raise ValueError("observation time must include timezone")
    events = []
    observations = []
    root = f"/repos/{repository}/actions/runs"
    for run_id in sorted(set(run_ids)):
        path = f"{root}/{run_id}"
        run = transport.get_json(path)
        if (not isinstance(run, dict) or run.get("id") != run_id
                or (run.get("repository") or {}).get("full_name") != repository
                or run.get("event") != "pull_request" or run.get("name") != "CI"
                or run.get("status") != "completed" or run.get("conclusion") != "success"
                or not re.fullmatch(r"[0-9a-f]{40}", str(run.get("head_sha", "")))
                or type(run.get("run_attempt")) is not int or run["run_attempt"] < 1):
            observations.append({"run_id": run_id, "state": "UNVERIFIED_RUN"})
            continue
        try:
            start, end = _utc(run.get("run_started_at")), _utc(run.get("updated_at"))
        except (ValueError, TypeError):
            observations.append({"run_id": run_id, "state": "UNVERIFIED_TIMESTAMPS"})
            continue
        if not as_of - timedelta(days=7) <= end <= as_of or start >= end:
            observations.append({"run_id": run_id, "state": "STALE_OR_INVALID_RUN"})
            continue
        attempt = run["run_attempt"]
        jobs_payload = transport.get_json(f"{path}/attempts/{attempt}/jobs?per_page=100")
        jobs = jobs_payload.get("jobs") if isinstance(jobs_payload, dict) else None
        if (not isinstance(jobs, list) or not jobs
                or jobs_payload.get("total_count") != len(jobs)):
            observations.append({"run_id": run_id, "state": "INCOMPLETE_JOB_EVIDENCE"})
            continue
        durations = []
        job_ids = set()
        valid = True
        for job in jobs:
            if (not isinstance(job, dict) or job.get("run_id") != run_id
                    or job.get("run_attempt") != attempt
                    or type(job.get("id")) is not int or job["id"] in job_ids
                    or job.get("head_sha") != run["head_sha"]
                    or job.get("status") != "completed" or job.get("conclusion") != "success"
                    or not isinstance(job.get("name"), str)):
                valid = False
                break
            try:
                job_start, job_end = _utc(job.get("started_at")), _utc(job.get("completed_at"))
            except (ValueError, TypeError):
                valid = False
                break
            if not start <= job_start <= job_end <= end:
                valid = False
                break
            job_ids.add(job["id"])
            durations.append({"name": job["name"], "seconds": (job_end - job_start).total_seconds()})
        if not valid:
            observations.append({"run_id": run_id, "state": "UNVERIFIED_JOB_EVIDENCE"})
            continue
        seconds = (end - start).total_seconds()
        ref = f"https://github.com/{repository}/actions/runs/{run_id}/attempts/{attempt}"
        longest = max(durations, key=lambda row: (row["seconds"], row["name"]))
        observations.append({"run_id": run_id, "state": "MEASURED", "head_sha": run["head_sha"],
                             "evidence_ref": ref, "elapsed_seconds": seconds,
                             "run_started_at": start.isoformat(), "run_completed_at": end.isoformat(),
                             "total_job_seconds": sum(row["seconds"] for row in durations),
                             "longest_job": longest, "over_target_seconds": max(0, seconds - target_seconds)})
        if seconds > target_seconds:
            events.append({"repository": repository, "friction_type": "ci_latency",
                           "evidence_ref": ref, "evidence_state": "VERIFIED",
                           "summary": f"successful CI exceeded {target_seconds}s target"})
    return {"observations": observations, "friction_events": events,
            "target_seconds": target_seconds, "authority": "OBSERVATION_ONLY"}


def build_fix_it_ci_plan(
    memory: dict[str, Any], store: dict[str, Any], transport: Transport,
    repository: str, run_ids: list[int], *, target_seconds: int = 300,
    now: datetime | None = None,
) -> dict[str, Any]:
    observed = collect_ci_latency_events(transport, repository, run_ids,
                                         target_seconds=target_seconds, now=now)
    plan = build_self_improvement_proposals(memory, store, observed["friction_events"])
    return {"fix_it_stage": "DESIGN" if plan["proposal_count"] else "OBSERVE",
            "ci_evidence": observed, **plan}


def collect_ci_experiment_trials(
    transport: Transport, request: dict[str, Any], *, now: datetime | None = None,
) -> dict[str, Any]:
    """Resolve requested trial measurements from GitHub, not caller timings.

    Workload/environment matching still requires independent attestation. Never
    equate authenticated run timing with verified experimental comparability.
    This produces evidence for the existing comparator, not a KEEP decision.
    """
    if not isinstance(request, dict) or request.get("schema_version") != 1:
        raise ValueError("invalid CI experiment request schema")
    repository = request.get("repository")
    if not isinstance(repository, str) or repository not in COLLECTIBLE_REPOSITORIES:
        raise ValueError("repository outside the registered portfolio")
    heads = [request.get("baseline_head"), request.get("candidate_head")]
    if (any(not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head) for head in heads)
            or heads[0] == heads[1]):
        raise ValueError("distinct exact baseline/candidate heads required")
    pairs = request.get("pairs")
    if not isinstance(pairs, list) or not 1 <= len(pairs) <= 5:
        raise ValueError("one to five trial pairs required")
    run_ids: set[int] = set()
    contexts = set()
    specs = []
    for pair in pairs:
        if not isinstance(pair, dict):
            raise ValueError("invalid trial pair")
        match_ref = pair.get("match_evidence_ref")
        if not isinstance(match_ref, str) or not match_ref.strip():
            raise ValueError("matching evidence reference required")
        arms = []
        for name, head in zip(("baseline", "candidate"), heads):
            arm = pair.get(name)
            if not isinstance(arm, dict):
                raise ValueError("invalid trial arm")
            run_id, attempt = arm.get("run_id"), arm.get("attempt")
            if (type(run_id) is not int or run_id <= 0 or run_id in run_ids
                    or type(attempt) is not int or attempt <= 0):
                raise ValueError("distinct run IDs and positive exact attempts required")
            run_ids.add(run_id)
            digests = tuple(arm.get(key) for key in ("workload_sha256", "environment_sha256"))
            if any(not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                   for digest in digests):
                raise ValueError("workload and environment digests required")
            contexts.add(digests)
            if len(contexts) != 1:
                raise ValueError("mixed workload or environment contexts")
            arms.append({"name": name, "head_sha": head, "run_id": run_id, "attempt": attempt,
                         "workload_sha256": digests[0], "environment_sha256": digests[1]})
        specs.append((match_ref.strip(), arms))
    observed = collect_ci_latency_events(transport, repository, sorted(run_ids), now=now)
    by_run = {row["run_id"]: row for row in observed["observations"]}
    blockers = []
    measured_pairs = []
    for match_ref, arms in specs:
        measured: dict[str, Any] = {"match_evidence_ref": match_ref}
        for spec in arms:
            run_id = spec["run_id"]
            row = by_run.get(run_id, {})
            ref = f"https://github.com/{repository}/actions/runs/{run_id}/attempts/{spec['attempt']}"
            if row.get("state") != "MEASURED":
                reason = row.get("state", "MISSING_OBSERVATION")
            elif row.get("head_sha") != spec["head_sha"] or row.get("evidence_ref") != ref:
                reason = "EXACT_HEAD_OR_ATTEMPT_MISMATCH"
            elif row["total_job_seconds"] <= 0:
                reason = "INVALID_JOB_DURATION"
            else:
                # Copy only live measurements and separately labeled context.
                measured[spec["name"]] = {
                    "run_id": run_id, "state": "MEASURED", "head_sha": row["head_sha"],
                    "evidence_ref": ref, "elapsed_seconds": row["elapsed_seconds"],
                    "total_job_seconds": row["total_job_seconds"],
                    "workload_sha256": spec["workload_sha256"],
                    "environment_sha256": spec["environment_sha256"],
                }
                continue
            blockers.append({"run_id": run_id, "arm": spec["name"], "reason": reason})
        if "baseline" in measured and "candidate" in measured:
            measured_pairs.append(measured)
    result: dict[str, Any] = {
        "schema_version": 1, "repository": repository, "authority": "OBSERVATION_ONLY",
        "timing_source": "GITHUB_RUN_AND_EXACT_ATTEMPT_JOBS", "matching": "CALLER_ATTESTED",
        "pair_count": len(pairs), "measured_pair_count": len(measured_pairs),
        "blockers": blockers, "observations": observed["observations"],
        "comparison_evidence": None,
    }
    if blockers or len(measured_pairs) < 3:
        return {**result, "state": "INSUFFICIENT_DATA"}
    return {**result, "state": "TIMINGS_COLLECTED", "comparison_evidence": {
        "schema_version": 1, "repository": repository, "baseline_head": heads[0],
        "candidate_head": heads[1], "pairs": measured_pairs,
    }}
