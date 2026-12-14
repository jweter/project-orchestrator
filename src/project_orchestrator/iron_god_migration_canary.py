"""Phase 10 Stage D: evidence-based, advisory selection of one canary.

Roadmap section 29 names a likely order, not a hard-coded rollout.
A recommendation never grants publication or worker authority.
All observations must come from the caller's independently verified evidence.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from .iron_god_migration_readiness import (
    STAGE_C_LOCAL_ACCEPTANCE,
    OWNER_ACTION_REQUIRED,
    ControllerState,
    assess_migration_readiness,
)


class CanaryEvidenceError(ValueError):
    """Ambiguous policy or malformed identity; cannot compare candidates."""


@dataclass(frozen=True)
class CanaryObservation:
    repository: str
    candidate_sha: str
    observed_at: datetime
    evidence_ref: str
    full_preflight_passed: bool
    product_reality_passed: bool
    rollback_verified: bool
    # Caller-assessed ordinal measures under a common comparison rubric.
    # Higher deterministic strength is better; lower burden/risk is better.
    deterministic_strength: int
    external_runtime_burden: int
    destructive_risk: int


@dataclass(frozen=True)
class CanaryDecision:
    status: str
    recommended_repository: str | None
    comparable_repositories: tuple[str, ...]
    held: tuple[tuple[str, str], ...]


def _identity(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", value,
    ) is not None


def _sha(value: object) -> bool:
    return isinstance(value, str) and value != "0"*40 and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def _aware(value: object) -> bool:
    return isinstance(value, datetime) and value.utcoffset() is not None


def recommend_publication_canary(
    expected_heads: dict[str, str],
    observations: tuple[CanaryObservation, ...],
    *,
    as_of: datetime,
    max_age: timedelta,
) -> CanaryDecision:
    """Compare only current, qualified exact-head evidence.

    No weighted score or assumed product order: a single Pareto-optimal
    candidate is recommended; incomparable or tied candidates need a choice.
    Missing or stale evidence holds that repository, not the entire portfolio.
    The comparison is limited to qualified observations, not every product.
    """
    if (not isinstance(expected_heads, dict) or not expected_heads
            or any(not _identity(repo) or not _sha(sha) for repo, sha in expected_heads.items())
            or len({repo.casefold() for repo in expected_heads}) != len(expected_heads)
            or not _aware(as_of) or not isinstance(max_age, timedelta)
            or max_age <= timedelta(0) or not isinstance(observations, tuple)):
        raise CanaryEvidenceError("INVALID_COMPARISON_SCOPE")
    rows: dict[str, CanaryObservation] = {}
    for row in observations:
        if (not isinstance(row, CanaryObservation) or not _identity(row.repository)
                or row.repository not in expected_heads or row.repository in rows
                or not _sha(row.candidate_sha) or not _aware(row.observed_at)
                or not isinstance(row.evidence_ref, str) or not row.evidence_ref.strip()
                or row.evidence_ref != row.evidence_ref.strip()
                or any(type(flag) is not bool for flag in (
                    row.full_preflight_passed, row.product_reality_passed, row.rollback_verified,
                ))
                or any(type(value) is not int or value < 0 for value in (
                    row.deterministic_strength, row.external_runtime_burden, row.destructive_risk,
                ))):
            raise CanaryEvidenceError("INVALID_OR_DUPLICATE_OBSERVATION")
        rows[row.repository] = row
    held: list[tuple[str, str]] = []
    qualified: list[CanaryObservation] = []
    for repo, sha in sorted(expected_heads.items()):
        row = rows.get(repo)
        if row is None:
            reason = "EVIDENCE_MISSING"
        elif row.candidate_sha != sha:
            reason = "CANDIDATE_CHANGED"
        elif row.observed_at > as_of or as_of - row.observed_at > max_age:
            reason = "EVIDENCE_OUTSIDE_WINDOW"
        elif not row.full_preflight_passed:
            reason = "FULL_PREFLIGHT_UNPROVEN"
        elif not row.product_reality_passed:
            reason = "PRODUCT_REALITY_UNPROVEN"
        elif not row.rollback_verified:
            reason = "ROLLBACK_UNPROVEN"
        else:
            qualified.append(row)
            continue
        held.append((repo, reason))

    def measures(row: CanaryObservation) -> tuple[int, int, int]:
        return (-row.deterministic_strength, row.external_runtime_burden, row.destructive_risk)

    def dominates(left: CanaryObservation, right: CanaryObservation) -> bool:
        a, b = measures(left), measures(right)
        return a != b and all(x <= y for x, y in zip(a, b, strict=True))

    frontier = tuple(row.repository for row in qualified
                     if not any(dominates(other, row) for other in qualified))
    if not frontier:
        return CanaryDecision("EVIDENCE_INSUFFICIENT", None, (), tuple(held))
    if len(frontier) != 1:
        return CanaryDecision("COMPARISON_UNRESOLVED", None, frontier, tuple(held))
    return CanaryDecision("ADVISORY_RECOMMENDATION", frontier[0], frontier, tuple(held))


def assess_stage_d_canary(
    controller: ControllerState,
    evidence_capabilities: frozenset[str],
    *,
    required_capabilities_by_stage: dict[str, frozenset[str]],
    expected_heads: dict[str, str],
    observations: tuple[CanaryObservation, ...],
    as_of: datetime,
    max_age: timedelta,
) -> CanaryDecision:
    """Combine existing stage readiness with comparative evidence, no writes."""
    readiness = assess_migration_readiness(
        STAGE_C_LOCAL_ACCEPTANCE, controller, evidence_capabilities,
        required_capabilities_by_stage=required_capabilities_by_stage,
    )
    if readiness.status != OWNER_ACTION_REQUIRED:
        return CanaryDecision("STAGE_REQUIREMENTS_UNMET", None, (), ())
    return recommend_publication_canary(expected_heads, observations, as_of=as_of, max_age=max_age)
