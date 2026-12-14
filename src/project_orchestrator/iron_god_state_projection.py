"""IG-005: explicit boundary between durable and detailed publication states.

Projection is diagnostic only: it cannot establish a branch, PR, CI result,
merge, release, or permission to mutate. A compressed edge never proves
its omitted intermediate evidence.
"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from .iron_god_publication_state_machine import ALLOWED_TRANSITIONS
from .local_first_state import TRANSITIONS


class StateProjectionError(ValueError):
    """Unknown or unsupported state/edge; retain the evidence and stop."""


DURABLE_TO_DETAILED = MappingProxyType({
    "READY": "READY_TO_PUBLISH",
    "DEFERRED": "PUBLICATION_DEFERRED",
    "PUSHING": "PUSHING",
    "PR_OPEN": "PR_OPEN",
    "CI_PENDING": "CI_PENDING",
    "CI_FAILED": "CI_FAILED",
    "REVIEW_PENDING": "REVIEW_PENDING",
    "MERGE_READY": "MERGE_READY",
    "MERGED": "MERGED",
    "RELEASE_SYNCED": "RELEASE_SYNCED",
})

# These edges have no single equivalent detailed-state transition. They
# require controller evidence, not automatic insertion of intermediate
# states. DEFERRED intentionally does not reconstruct a specific cause.
COMPRESSED_EDGES = MappingProxyType({
    ("READY", "DEFERRED"): "DEFERRAL_CAUSE_UNVERIFIED",
    ("DEFERRED", "PUSHING"): "RETRY_ELIGIBILITY_AND_FRESH_AUTHORITY_REQUIRED",
    ("PUSHING", "PR_OPEN"): "BRANCH_AND_PULL_IDENTITY_REQUIRED",
    ("PUSHING", "DEFERRED"): "DEFERRAL_CAUSE_UNVERIFIED",
    ("PR_OPEN", "DEFERRED"): "DEFERRAL_CAUSE_UNVERIFIED",
    ("CI_PENDING", "DEFERRED"): "DEFERRAL_CAUSE_UNVERIFIED",
    ("REVIEW_PENDING", "DEFERRED"): "DEFERRAL_CAUSE_UNVERIFIED",
    ("MERGE_READY", "DEFERRED"): "DEFERRAL_CAUSE_UNVERIFIED",
})


@dataclass(frozen=True)
class ProjectedEdge:
    durable_before: str
    durable_after: str
    detailed_before: str
    detailed_after: str
    representation: str
    evidence_gap: str | None

    @property
    def authorizes_mutation(self) -> bool:
        return False


def project_state(state: str) -> str:
    if not isinstance(state, str) or state not in DURABLE_TO_DETAILED:
        raise StateProjectionError("UNKNOWN_DURABLE_STATE")
    return DURABLE_TO_DETAILED[state]


def describe_edge(before: str, after: str) -> ProjectedEdge:
    source, target = project_state(before), project_state(after)
    if after not in TRANSITIONS.get(before, frozenset()):
        raise StateProjectionError("ILLEGAL_DURABLE_EDGE")
    gap = COMPRESSED_EDGES.get((before, after))
    if gap is not None:
        return ProjectedEdge(before, after, source, target, "COMPRESSED", gap)
    if target not in ALLOWED_TRANSITIONS.get(source, frozenset()):
        raise StateProjectionError("UNCLASSIFIED_DURABLE_EDGE")
    return ProjectedEdge(before, after, source, target, "DIRECT", None)


def unmapped_detailed_states() -> frozenset[str]:
    """Detailed states that cannot be recovered from a durable row alone."""
    return frozenset(ALLOWED_TRANSITIONS) - frozenset(DURABLE_TO_DETAILED.values())
