"""Admit only an already declared, narrow Fix_It slice to normal planning.

This is an additional evidence gate, not a grant issuer. The capability graph,
owner controller, existing conflict checks, retry budget and worker admission
remain authoritative. No human is asked to approve each recurring observation.
"""
from __future__ import annotations

from typing import Any

from .github_evidence import GitHubError, UrllibGitHubTransport
from .self_improvement import collect_ci_latency_events

REPO = "jweter/project-orchestrator"
SLICE = "fix-it-ci-profile-candidate"
CAPABILITY = "iron-god-fix-it-profile-experiment"
PROFILE = "engineering/fixtures/ci-timing-profile.json"
GRAPH = "engineering/iron-god-capabilities.json"


def candidate_blocker(task: dict[str, Any], graph: dict[str, Any], repository: str,
                      head: str, *, transport=None) -> str | None:
    """Return None for ordinary slices; require fresh evidence for Fix_It."""
    if task.get("slice_id") != SLICE:
        return None
    authority = graph.get("authority", {})
    if (repository != REPO or task.get("repository") != REPO
            or task.get("exact_head") != head or not head
            or task.get("capability_id") != CAPABILITY
            or task.get("allowed_paths") != [PROFILE]
            or not isinstance(authority, dict)
            or authority.get("source") != GRAPH or authority.get("exact_head") != head
            or graph.get("repository") != REPO):
        return "FIX_IT_SCOPE_OR_AUTHORITY_UNVERIFIED"
    try:
        transport = transport if transport is not None else UrllibGitHubTransport.from_environment()
        payload = transport.get_json(
            f"/repos/{REPO}/actions/workflows/ci.yml/runs?event=pull_request&status=success&per_page=3"
        )
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        if not isinstance(runs, list) or len(runs) > 3 or any(
                not isinstance(row, dict) or type(row.get("id")) is not int
                or row["id"] <= 0 for row in runs):
            return "FIX_IT_EVIDENCE_UNAVAILABLE"
        ids = sorted({row["id"] for row in runs})
        if len(ids) < 2:
            return "FIX_IT_INSUFFICIENT_RECURRENCE"
        evidence = collect_ci_latency_events(transport, REPO, ids)
        refs = {row["evidence_ref"] for row in evidence["friction_events"]
                if row.get("evidence_state") == "VERIFIED"
                and row.get("repository") == REPO and row.get("friction_type") == "ci_latency"}
        if len(refs) < 2:
            return "FIX_IT_INSUFFICIENT_RECURRENCE"
    except (GitHubError, OSError, ValueError, TypeError, KeyError, AttributeError):
        return "FIX_IT_EVIDENCE_UNAVAILABLE"
    return None
