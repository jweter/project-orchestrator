from __future__ import annotations

import pytest

from project_orchestrator.iron_god_duplicate_suppression import (
    DEFERRED,
    KEPT,
    SUPPRESSED,
    DuplicateSuppressionError,
    suppress_duplicate_work,
)
from project_orchestrator.iron_god_slicespec_generator import SliceSpec


def _spec(**overrides) -> SliceSpec:
    base = dict(
        slice_id="SLICE-1",
        repository="repo-a",
        objective="build the thing",
        capability_id="cap-a",
        exact_baseline_sha="a" * 40,
        dependencies=(),
        acceptance_criteria=(),
        allowed_paths=(),
        forbidden_paths=(),
        runner_requirements=(),
        runtime_requirements=(),
        resource_requirements=(),
        product_reality_requirements=(),
        expected_artifacts=(),
        risk_class="LOW",
        verification_policy="FULL_PREFLIGHT",
        estimated_conflict_scope=(),
    )
    base.update(overrides)
    return SliceSpec(**base)


def test_single_spec_is_kept():
    (result,) = suppress_duplicate_work((_spec(),))
    assert result.status == KEPT
    assert result.duplicate_of_slice_id is None


def test_second_spec_same_capability_and_repo_is_suppressed():
    first = _spec(slice_id="SLICE-1")
    second = _spec(slice_id="SLICE-2")

    results = suppress_duplicate_work((first, second))
    by_id = {r.slice_id: r for r in results}

    assert by_id["SLICE-1"].status == KEPT
    assert by_id["SLICE-2"].status == SUPPRESSED
    assert by_id["SLICE-2"].duplicate_of_slice_id == "SLICE-1"


def test_same_capability_in_different_repositories_both_kept():
    first = _spec(slice_id="SLICE-1", repository="repo-a")
    second = _spec(slice_id="SLICE-2", repository="repo-b")

    results = suppress_duplicate_work((first, second))
    assert all(r.status == KEPT for r in results)


def test_different_capability_same_repository_both_kept():
    first = _spec(slice_id="SLICE-1", capability_id="cap-a")
    second = _spec(slice_id="SLICE-2", capability_id="cap-b")

    results = suppress_duplicate_work((first, second))
    assert all(r.status == KEPT for r in results)


def test_duplicate_slice_id_raises():
    first = _spec(slice_id="SLICE-1", capability_id="cap-a")
    second = _spec(slice_id="SLICE-1", capability_id="cap-b")

    with pytest.raises(DuplicateSuppressionError):
        suppress_duplicate_work((first, second))


def test_empty_input_yields_empty_result():
    assert suppress_duplicate_work(()) == ()


def test_three_specs_same_pair_only_first_kept():
    specs = (
        _spec(slice_id="SLICE-1"),
        _spec(slice_id="SLICE-2"),
        _spec(slice_id="SLICE-3"),
    )
    results = suppress_duplicate_work(specs)
    statuses = [r.status for r in results]
    assert statuses == [KEPT, SUPPRESSED, SUPPRESSED]
    assert results[1].duplicate_of_slice_id == "SLICE-1"
    assert results[2].duplicate_of_slice_id == "SLICE-1"

@pytest.mark.parametrize("difference", [
    {"objective": "another increment"},
    {"exact_baseline_sha": "b" * 40},
    {"acceptance_criteria": ("different evidence",)},
    {"allowed_paths": ("src/another.py",)},
    {"dependencies": ("cap-other",)},
    {"verification_policy": "other"},
])
def test_distinct_contract_same_capability_is_deferred_not_lost(difference):
    first, second = _spec(), _spec(slice_id="SLICE-2", **difference)
    kept, deferred = suppress_duplicate_work((first, second))
    assert kept.status == KEPT
    assert deferred.status == DEFERRED
    assert deferred.duplicate_of_slice_id is None
    assert deferred.deferred_by_slice_id == first.slice_id
    # Once the first increment is removed, the later one can be selected.
    assert suppress_duplicate_work((second,))[0].status == KEPT


def test_duplicate_and_distinct_work_have_separate_trace():
    first = _spec()
    second = _spec(slice_id="SLICE-2", objective="different")
    third = _spec(slice_id="SLICE-3")
    results = suppress_duplicate_work((first, second, third))
    assert [r.status for r in results] == [KEPT, DEFERRED, SUPPRESSED]
    assert results[1].deferred_by_slice_id == first.slice_id
    assert results[2].duplicate_of_slice_id == first.slice_id


@pytest.mark.parametrize("overrides", [
    {"slice_id": ""}, {"repository": None}, {"capability_id": " cap-a"},
    {"slice_id": []},
])
def test_invalid_identities_are_not_dispatchable(overrides):
    with pytest.raises(DuplicateSuppressionError):
        suppress_duplicate_work((_spec(**overrides),))
