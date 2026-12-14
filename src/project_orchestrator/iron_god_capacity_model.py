"""Capacity model (roadmap section 21: Capacity-Aware Worker
Allocation; Phase 7: Event-Driven Scheduler, first deliverable).

Computes available development worker capacity from total worker
slots and current worker occupancy. Per the roadmap: "An occupied
GitHub publication lane must not consume a development slot" -- a
worker occupying the publication lane is counted and reported
separately, never subtracted from development capacity. This module
performs no scheduling or dispatch itself; it only answers how much
development capacity is free right now. This module performs no file
or state mutation.
"""

from __future__ import annotations

from dataclasses import dataclass

DEVELOPMENT = "development"
PUBLICATION = "publication"
KNOWN_LANES = frozenset({DEVELOPMENT, PUBLICATION})


class CapacityModelError(RuntimeError):
    """Raised on invalid capacity inputs."""


@dataclass(frozen=True)
class WorkerOccupancy:
    worker_id: str
    lane: str


@dataclass(frozen=True)
class CapacityDecision:
    total_worker_slots: int
    occupied_development_slots: int
    available_development_slots: int
    excluded_publication_lane_workers: tuple[str, ...]


def compute_available_capacity(
    total_worker_slots: int,
    occupancy: tuple[WorkerOccupancy, ...],
) -> CapacityDecision:
    """Decide how much development capacity is free right now.

    Raises CapacityModelError if `total_worker_slots` is invalid, if
    any occupancy entry names an unrecognized lane, if two entries
    share a worker_id, or if the occupied development slot count
    exceeds `total_worker_slots`.
    """
    if type(total_worker_slots) is not int or total_worker_slots < 0:
        raise CapacityModelError("total_worker_slots must be a nonnegative integer")
    if not isinstance(occupancy, tuple):
        raise CapacityModelError("occupancy must be an immutable worker snapshot")

    seen_worker_ids: set[str] = set()
    for worker in occupancy:
        if (not isinstance(worker, WorkerOccupancy)
                or not isinstance(worker.worker_id, str)
                or not worker.worker_id.strip()
                or worker.worker_id != worker.worker_id.strip()):
            raise CapacityModelError("invalid worker identity")
        if not isinstance(worker.lane, str) or worker.lane not in KNOWN_LANES:
            raise CapacityModelError(
                f"unknown lane {worker.lane!r} for worker {worker.worker_id!r}"
            )
        if worker.worker_id in seen_worker_ids:
            raise CapacityModelError(
                f"duplicate worker_id {worker.worker_id!r} in occupancy"
            )
        seen_worker_ids.add(worker.worker_id)

    development_workers = tuple(
        worker.worker_id for worker in occupancy if worker.lane == DEVELOPMENT
    )
    publication_workers = tuple(
        worker.worker_id for worker in occupancy if worker.lane == PUBLICATION
    )

    occupied_development_slots = len(development_workers)
    if occupied_development_slots > total_worker_slots:
        raise CapacityModelError(
            f"occupied development slots ({occupied_development_slots}) exceed "
            f"total_worker_slots ({total_worker_slots})"
        )

    return CapacityDecision(
        total_worker_slots=total_worker_slots,
        occupied_development_slots=occupied_development_slots,
        available_development_slots=total_worker_slots - occupied_development_slots,
        excluded_publication_lane_workers=publication_workers,
    )


@dataclass(frozen=True)
class ResourceCapacity:
    """Independent, already-qualified resource limits; never raises live limits."""

    logical: int
    inference: int
    compile: int
    test: int


def available_resources(limits: ResourceCapacity, occupied: ResourceCapacity) -> ResourceCapacity:
    """Report headroom independently; overcommitted resources admit no new work.

    Existing work can drain after a limit reduction. Resource occupancy is not
    interchangeable with logical worker occupancy.
    """
    names = ("logical", "inference", "compile", "test")
    for snapshot in (limits, occupied):
        if not isinstance(snapshot, ResourceCapacity):
            raise CapacityModelError("resource capacity snapshot is missing or malformed")
        for name in names:
            value = getattr(snapshot, name)
            if type(value) is not int or value < 0:
                raise CapacityModelError(f"invalid {name} capacity: {value!r}")
    return ResourceCapacity(*(max(0, getattr(limits, name) - getattr(occupied, name))
                              for name in names))


def can_admit_resources(limits: ResourceCapacity, occupied: ResourceCapacity,
                        demand: ResourceCapacity) -> bool:
    """Check a proposed task against all dimensions without granting a lease."""
    available = available_resources(limits, occupied)
    available_resources(demand, ResourceCapacity(0, 0, 0, 0))
    if demand.logical != 1:
        raise CapacityModelError("each task must occupy exactly one logical worker")
    return all(getattr(demand, name) <= getattr(available, name)
               for name in ("logical", "inference", "compile", "test"))



@dataclass(frozen=True)
class ResourceTransition:
    """Advisory decision for an already admitted logical worker."""
    admitted: bool
    blocked_resources: tuple[str, ...]
    resulting_occupancy: ResourceCapacity


def plan_resource_transition(
    limits: ResourceCapacity,
    occupied: ResourceCapacity,
    current: ResourceCapacity,
    requested: ResourceCapacity,
) -> ResourceTransition:
    """Evaluate explicit phase demands without counting the worker twice.

    Occupancy must include the worker's current demand. Only positive
    increments need spare capacity; unchanged or reduced demand can drain
    after a limit reduction. Denial preserves the entire previous demand.
    This is arithmetic, not an atomic lease transfer or execution authority.
    """
    headroom = available_resources(limits, occupied)
    zero = ResourceCapacity(0, 0, 0, 0)
    available_resources(current, zero)
    available_resources(requested, zero)
    if current.logical != 1 or requested.logical != 1:
        raise CapacityModelError("phase transition requires one existing logical worker")
    names = ("logical", "inference", "compile", "test")
    if any(getattr(current, name) > getattr(occupied, name) for name in names):
        raise CapacityModelError("current phase demand exceeds recorded occupancy")
    blocked = tuple(
        name for name in names
        if getattr(requested, name) - getattr(current, name) > getattr(headroom, name)
    )
    if blocked:
        return ResourceTransition(False, blocked, occupied)
    result = ResourceCapacity(*(
        getattr(occupied, name) - getattr(current, name) + getattr(requested, name)
        for name in names
    ))
    return ResourceTransition(True, (), result)
