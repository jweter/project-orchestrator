"""Deterministic local-first recovery decisions for stalled roadmap requests.

Advisory only: the existing owner controller, lease pool, backlog admission,
independent acceptance, and canonical preflight remain the execution gates.
No cloud transport is selected by this module.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from . import iron_god_backlog as backlog
from . import iron_god_task_decomposer as task_decomposer

TRANSIENT = frozenset({"WORKER_INTERRUPTED", "LEASE_EXPIRED", "TRANSIENT_IO", "MODEL_TIMEOUT"})
MISSING_ORACLE = frozenset({"NEEDS_ACCEPTANCE_EXAMPLES", "NEEDS_INDEPENDENT_ACCEPTANCE_EVIDENCE"})
# A fresh planning counter cannot reopen a canonical exclusion. A separate
# evidence-bound recovery contract may later authorize a different strategy;
# this generic advisory selector must not manufacture that contract.
SELF_RECOVERY_EXCLUDED = frozenset({
    "NOT_APPROVED", "ATTEMPTS_EXHAUSTED", "REPEATED_FAILED_SOURCE",
    "DIRECTED_ATTEMPT_SPENT", "ENVIRONMENT_ATTEMPTS_EXHAUSTED",
    "ENGINEERING_RECOVERY_REQUIRED", "ALREADY_COMPLETE", "ASSIGNED_ELSEWHERE",
    "FILES_RESERVED_BY_OTHER_DEVELOPER", "IN_FLIGHT", "WAITING_ON_DEPENDENCY",
    # Presence on main relabels an existing failed/spent exclusion; it is
    # not completion evidence or permission to generate another plan.
    backlog.MAIN_PRESENCE,
    "WAITING_FOR_CORE_DEPENDENCY", "CORE_DEPENDENCY_OUTAGE_TIME_UNVERIFIED",
    "WAITING_FOR_LOCAL_OLLAMA", "LOCAL_OLLAMA_OUTAGE_TIME_UNVERIFIED",
    "WAITING_FOR_TEST_ENVIRONMENT", "TEST_ENVIRONMENT_OUTAGE_TIME_UNVERIFIED",
})
MAX_RETRIES = 2


def recovery_decision(
    request: dict[str, Any], *, reason: str, attempts: int,
    eligible_alternatives: list[dict[str, Any]], owner_authorized: bool,
    memory_available: bool,
) -> dict[str, Any]:
    """Choose a safe *next step*, not permission to execute it.

    Repeated identical failures never trigger unbounded retries. Alternative
    tasks are already independently eligible according to the caller; this
    selector does not synthesize roadmap authority or acceptance examples.
    """
    ident = request.get("id")
    if (not isinstance(ident, str) or not ident.strip() or ident != ident.strip()
            or not backlog.lineage_base(ident)):
        return {"action": "BLOCK", "reason": "INVALID_REQUEST"}
    if not owner_authorized:
        return {"action": "PAUSE", "reason": "OWNER_CONTROL"}
    if not memory_available:
        return {"action": "WAIT", "reason": "MEMORY_FLOOR"}
    if type(attempts) is not int or attempts < 0:
        return {"action": "BLOCK", "reason": "INVALID_ATTEMPT_COUNT"}
    if reason in TRANSIENT and attempts < MAX_RETRIES:
        return {"action": "RETRY_LOCAL", "request_id": ident, "reason": reason}
    # Reuse the *same* eligibility predicate as the actual local decomposition
    # pipeline. A numerical level alone is not enough: forced builders, missing
    # acceptance/scope, planning tasks and unsupported native sources must not
    # get a recovery decision the executor can never carry out.
    if (attempts < MAX_RETRIES and reason not in MISSING_ORACLE
            and reason not in SELF_RECOVERY_EXCLUDED
            and isinstance(request.get("route"), dict)
            and task_decomposer.decomposable(request)):
        return {"action": "DECOMPOSE_LOCAL", "request_id": ident, "reason": reason}
    # Revisions of a failed task are not genuinely independent alternatives.
    # Duplicate lineages cannot be trusted as one authoritative eligibility
    # observation (even if the first row appears approved).
    counts = Counter(backlog.lineage_base(candidate["id"].strip()) for candidate in eligible_alternatives
                     if isinstance(candidate, dict) and isinstance(candidate.get("id"), str))
    lineage = backlog.lineage_base(ident)
    for candidate in eligible_alternatives:
        if (isinstance(candidate, dict) and isinstance(candidate.get("id"), str)
                and candidate["id"].strip() and candidate["id"] == candidate["id"].strip()
                and backlog.lineage_base(candidate["id"]) and counts[backlog.lineage_base(candidate["id"])] == 1
                and backlog.lineage_base(candidate["id"]) != lineage
                and candidate.get("eligible") is True
                and candidate.get("owner_approved") is True):
            return {"action": "CONTINUE_OTHER_LOCAL", "request_id": candidate["id"],
                    "blocked_request_id": ident, "reason": reason}
    return {"action": "BLOCK", "request_id": ident, "reason": reason or "NO_SAFE_LOCAL_PATH"}
