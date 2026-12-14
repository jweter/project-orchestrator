from __future__ import annotations

import pytest

from project_orchestrator.iron_god_capacity_model import (
    CapacityModelError,
    WorkerOccupancy,
    compute_available_capacity,
)


def test_no_occupancy_yields_full_capacity():
    result = compute_available_capacity(6, ())
    assert result.available_development_slots == 6
    assert result.occupied_development_slots == 0
    assert result.excluded_publication_lane_workers == ()


def test_development_worker_reduces_available_slots():
    occupancy = (WorkerOccupancy(worker_id="w1", lane="development"),)
    result = compute_available_capacity(6, occupancy)
    assert result.occupied_development_slots == 1
    assert result.available_development_slots == 5


def test_publication_worker_does_not_reduce_development_capacity():
    occupancy = (WorkerOccupancy(worker_id="w1", lane="publication"),)
    result = compute_available_capacity(6, occupancy)
    assert result.occupied_development_slots == 0
    assert result.available_development_slots == 6
    assert result.excluded_publication_lane_workers == ("w1",)


def test_mixed_lanes_only_development_counts_against_capacity():
    occupancy = (
        WorkerOccupancy(worker_id="w1", lane="development"),
        WorkerOccupancy(worker_id="w2", lane="publication"),
        WorkerOccupancy(worker_id="w3", lane="development"),
    )
    result = compute_available_capacity(6, occupancy)
    assert result.occupied_development_slots == 2
    assert result.available_development_slots == 4
    assert result.excluded_publication_lane_workers == ("w2",)


def test_negative_total_slots_raises():
    with pytest.raises(CapacityModelError):
        compute_available_capacity(-1, ())


def test_unknown_lane_raises():
    occupancy = (WorkerOccupancy(worker_id="w1", lane="idle"),)
    with pytest.raises(CapacityModelError):
        compute_available_capacity(6, occupancy)


def test_duplicate_worker_id_raises():
    occupancy = (
        WorkerOccupancy(worker_id="w1", lane="development"),
        WorkerOccupancy(worker_id="w1", lane="publication"),
    )
    with pytest.raises(CapacityModelError):
        compute_available_capacity(6, occupancy)


def test_occupied_exceeding_total_raises():
    occupancy = (
        WorkerOccupancy(worker_id="w1", lane="development"),
        WorkerOccupancy(worker_id="w2", lane="development"),
    )
    with pytest.raises(CapacityModelError):
        compute_available_capacity(1, occupancy)


def test_fully_occupied_yields_zero_available():
    occupancy = tuple(
        WorkerOccupancy(worker_id=f"w{i}", lane="development") for i in range(6)
    )
    result = compute_available_capacity(6, occupancy)
    assert result.available_development_slots == 0


from project_orchestrator.iron_god_capacity_model import (
    ResourceCapacity, available_resources, can_admit_resources,
)


def test_saturated_inference_does_not_block_deterministic_work():
    limits = ResourceCapacity(19, 1, 2, 2)
    occupied = ResourceCapacity(1, 1, 0, 0)
    assert available_resources(limits, occupied) == ResourceCapacity(18, 0, 2, 2)
    assert can_admit_resources(limits, occupied, ResourceCapacity(1, 0, 1, 0))
    assert not can_admit_resources(limits, occupied, ResourceCapacity(1, 1, 0, 0))


def test_logical_limit_applies_even_when_resources_are_idle():
    assert not can_admit_resources(ResourceCapacity(19, 1, 2, 2),
                                   ResourceCapacity(19, 0, 0, 0), ResourceCapacity(1, 0, 0, 0))


def test_reduced_resource_limit_allows_other_work_to_continue():
    limits = ResourceCapacity(19, 1, 1, 1)
    occupied = ResourceCapacity(3, 2, 1, 0)
    assert available_resources(limits, occupied) == ResourceCapacity(16, 0, 0, 1)
    assert can_admit_resources(limits, occupied, ResourceCapacity(1, 0, 0, 1))
    assert not can_admit_resources(limits, occupied, ResourceCapacity(1, 0, 1, 1))


@pytest.mark.parametrize("invalid", [-1, True, 1.5])
def test_invalid_resource_measurement_refused(invalid):
    with pytest.raises(CapacityModelError):
        available_resources(ResourceCapacity(19, 1, 1, 1), ResourceCapacity(0, invalid, 0, 0))


def test_zero_worker_demand_refused():
    with pytest.raises(CapacityModelError):
        can_admit_resources(ResourceCapacity(19, 1, 1, 1), ResourceCapacity(0, 0, 0, 0),
                            ResourceCapacity(0, 0, 0, 0))



from project_orchestrator.iron_god_capacity_model import plan_resource_transition


def test_phase_transition_keeps_existing_logical_slot_at_full_capacity():
    limits = ResourceCapacity(19, 1, 2, 1)
    occupied = ResourceCapacity(19, 1, 1, 0)
    result = plan_resource_transition(
        limits, occupied, ResourceCapacity(1, 1, 0, 0), ResourceCapacity(1, 0, 1, 0)
    )
    assert result.admitted
    assert result.blocked_resources == ()
    assert result.resulting_occupancy == ResourceCapacity(19, 0, 2, 0)


def test_blocked_phase_change_preserves_current_resource_demand():
    limits = ResourceCapacity(19, 1, 1, 0)
    occupied = ResourceCapacity(2, 1, 1, 0)
    result = plan_resource_transition(
        limits, occupied, ResourceCapacity(1, 1, 0, 0), ResourceCapacity(1, 0, 1, 1)
    )
    assert not result.admitted
    assert result.blocked_resources == ("compile", "test")
    assert result.resulting_occupancy == occupied


def test_phase_change_can_drain_overcommitted_resource_without_expansion():
    limits = ResourceCapacity(2, 1, 1, 1)
    occupied = ResourceCapacity(3, 2, 0, 0)
    result = plan_resource_transition(
        limits, occupied, ResourceCapacity(1, 1, 0, 0), ResourceCapacity(1, 0, 0, 1)
    )
    assert result.admitted
    assert result.resulting_occupancy == ResourceCapacity(3, 1, 0, 1)


@pytest.mark.parametrize("current, requested", [
    (ResourceCapacity(1, 2, 0, 0), ResourceCapacity(1, 0, 1, 0)),
    (ResourceCapacity(0, 1, 0, 0), ResourceCapacity(1, 0, 1, 0)),
    (ResourceCapacity(1, 1, 0, 0), ResourceCapacity(2, 0, 1, 0)),
    (ResourceCapacity(1, 1, 0, 0), ResourceCapacity(1, 0, -1, 0)),
])
def test_phase_transition_rejects_invalid_or_unaccounted_demand(current, requested):
    with pytest.raises(CapacityModelError):
        plan_resource_transition(
            ResourceCapacity(19, 1, 1, 1), ResourceCapacity(1, 1, 0, 0),
            current, requested,
        )

@pytest.mark.parametrize("invalid", [True, False, 1.5, "19", None, -1])
def test_malformed_logical_limit_refused(invalid):
    with pytest.raises(CapacityModelError):
        compute_available_capacity(invalid, ())


@pytest.mark.parametrize("snapshot", [
    None, [], ({},), (WorkerOccupancy("", "development"),),
    (WorkerOccupancy(" w1", "development"),),
    (WorkerOccupancy(None, "publication"),),
    (WorkerOccupancy("w1", []),),
])
def test_invalid_occupancy_never_reports_free_capacity(snapshot):
    with pytest.raises(CapacityModelError):
        compute_available_capacity(19, snapshot)


@pytest.mark.parametrize("active", range(20))
def test_nineteen_plus_one_publication_never_consumes_development_slot(active):
    workers = tuple(WorkerOccupancy(f"dev-{i}", "development") for i in range(active))
    without = compute_available_capacity(19, workers)
    with_publication = compute_available_capacity(19, workers + (
        WorkerOccupancy("publisher", "publication"),))
    assert with_publication.available_development_slots == without.available_development_slots == 19 - active
    assert with_publication.occupied_development_slots == active
    assert with_publication.excluded_publication_lane_workers == ("publisher",)


@pytest.mark.parametrize("invalid", [None, {}, (19, 1, 1, 1)])
def test_unknown_resource_snapshot_is_not_treated_as_headroom(invalid):
    valid = ResourceCapacity(19, 1, 1, 1)
    with pytest.raises(CapacityModelError):
        available_resources(valid, invalid)
    with pytest.raises(CapacityModelError):
        can_admit_resources(invalid, valid, ResourceCapacity(1, 0, 0, 0))
