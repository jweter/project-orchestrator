"""Repository fairness policy (roadmap section 21: Capacity-Aware
Worker Allocation; Phase 7: Event-Driven Scheduler).

Allocates available development capacity
(iron_god_capacity_model.py, IG-070) fairly across repositories with
eligible work via deterministic round-robin (max-min) allocation, so
one repository with many eligible slices cannot starve another that
has fewer but still has at least one -- directly answering the
roadmap's own scenario: "one repo blocked while three others remain
actionable" must not mean the three actionable repos are denied
capacity. An optional per-repository max-concurrency cap is honored
and never exceeded. This module performs no scheduling or dispatch
itself -- it only decides how many slots each repository may claim
this round.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Callable, TypeVar


class FairnessPolicyError(RuntimeError):
    """Raised on invalid fairness-allocation inputs."""


@dataclass(frozen=True)
class RepositoryDemand:
    repository: str
    eligible_slice_count: int
    max_concurrency: int | None = None


@dataclass(frozen=True)
class RepositoryAllocation:
    repository: str
    allocated_slots: int


def allocate_capacity_fairly(
    available_slots: int,
    demands: tuple[RepositoryDemand, ...],
) -> tuple[RepositoryAllocation, ...]:
    """Allocate `available_slots` across `demands` via round-robin.

    Each repository with remaining eligible demand (and headroom
    under its own max_concurrency, if any) receives one slot per
    round until `available_slots` is exhausted or no repository has
    further eligible demand. Raises FairnessPolicyError on a negative
    slot count, a negative eligible_slice_count/max_concurrency, or a
    duplicate repository name.
    """
    if type(available_slots) is not int or available_slots < 0:
        raise FairnessPolicyError("available_slots must be a nonnegative integer")

    seen_repositories: set[str] = set()
    for demand in demands:
        if (not isinstance(demand, RepositoryDemand)
                or not isinstance(demand.repository, str)
                or not demand.repository.strip()
                or demand.repository != demand.repository.strip()):
            raise FairnessPolicyError("invalid repository demand")
        if demand.repository in seen_repositories:
            raise FairnessPolicyError(
                f"duplicate repository {demand.repository!r} in demands"
            )
        seen_repositories.add(demand.repository)
        if type(demand.eligible_slice_count) is not int or demand.eligible_slice_count < 0:
            raise FairnessPolicyError(
                f"eligible_slice_count must be >= 0 for {demand.repository!r}"
            )
        if demand.max_concurrency is not None and (
            type(demand.max_concurrency) is not int or demand.max_concurrency < 0
        ):
            raise FairnessPolicyError(
                f"max_concurrency must be >= 0 for {demand.repository!r}"
            )

    order = [demand.repository for demand in demands]
    allocated = {repository: 0 for repository in order}
    remaining_demand = {
        demand.repository: demand.eligible_slice_count for demand in demands
    }
    caps = {demand.repository: demand.max_concurrency for demand in demands}
    remaining_slots = available_slots

    progressed = True
    while remaining_slots > 0 and progressed:
        progressed = False
        for repository in order:
            if remaining_slots <= 0:
                break
            if remaining_demand[repository] <= 0:
                continue
            cap = caps[repository]
            if cap is not None and allocated[repository] >= cap:
                continue
            allocated[repository] += 1
            remaining_demand[repository] -= 1
            remaining_slots -= 1
            progressed = True

    return tuple(
        RepositoryAllocation(
            repository=demand.repository,
            allocated_slots=allocated[demand.repository],
        )
        for demand in demands
    )

_T = TypeVar("_T")


def select_fair_candidates(
    candidates: list[_T],
    limit: int,
    *,
    repository_of: Callable[[_T], str],
    conflicts: Callable[[_T, _T], bool],
    already_selected: tuple[_T, ...] = (),
) -> list[_T]:
    """Choose at most one legal candidate per repository per round.

    Input order is the caller's established priority/claim-history order.
    A rejected candidate consumes neither a slot nor its repository's turn.
    Previously selected higher-priority work remains protected. This is
    advisory selection only; existing grant and lease checks still authorize
    execution. Each candidate is considered at most once.
    """
    if type(limit) is not int or limit < 0:
        raise FairnessPolicyError("limit must be a nonnegative integer")
    queues: dict[str, deque[_T]] = {}
    for candidate in candidates:
        repository = repository_of(candidate)
        if not isinstance(repository, str) or not repository.strip():
            raise FairnessPolicyError("invalid candidate repository")
        queues.setdefault(repository, deque()).append(candidate)
    selected: list[_T] = []
    protected = list(already_selected)
    while queues and len(selected) < limit:
        for repository in tuple(queues):
            queue = queues[repository]
            while queue:
                candidate = queue.popleft()
                if any(conflicts(candidate, other) for other in protected):
                    continue
                selected.append(candidate)
                protected.append(candidate)
                break
            if not queue:
                del queues[repository]
            if len(selected) >= limit:
                break
    return selected
