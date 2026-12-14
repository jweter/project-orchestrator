"""Exhaustive cross-check of the two existing lifecycle tables."""
import pytest

from project_orchestrator.iron_god_state_projection import (
    COMPRESSED_EDGES, DURABLE_TO_DETAILED, StateProjectionError,
    describe_edge, project_state, unmapped_detailed_states,
)
from project_orchestrator.iron_god_publication_state_machine import ALLOWED_TRANSITIONS
from project_orchestrator.local_first_state import TRANSITIONS


def test_every_durable_state_has_explicit_projection():
    assert set(DURABLE_TO_DETAILED) == set(TRANSITIONS)
    assert set(DURABLE_TO_DETAILED.values()) <= set(ALLOWED_TRANSITIONS)
    assert unmapped_detailed_states() == {
        "BRANCH_PUBLISHED", "REVIEW_CHANGES_REQUIRED", "BASE_DIVERGED",
        "TRANSPORT_BLOCKED", "MANUAL_POLICY_GATE",
    }


@pytest.mark.parametrize("before,after", [(a,b) for a in TRANSITIONS for b in TRANSITIONS])
def test_all_state_pairs(before, after):
    if after not in TRANSITIONS[before]:
        with pytest.raises(StateProjectionError, match="ILLEGAL_DURABLE_EDGE"):
            describe_edge(before, after)
        return
    edge = describe_edge(before, after)
    assert edge.authorizes_mutation is False
    assert edge.detailed_before == project_state(before)
    assert edge.detailed_after == project_state(after)
    if (before, after) in COMPRESSED_EDGES:
        assert edge.representation == "COMPRESSED"
        assert edge.evidence_gap
    else:
        assert edge.representation == "DIRECT"
        assert edge.evidence_gap is None
        assert edge.detailed_after in ALLOWED_TRANSITIONS[edge.detailed_before]


def test_compressed_edges_are_exactly_non_direct_edges():
    expected = {(a,b) for a, targets in TRANSITIONS.items() for b in targets
                if project_state(b) not in ALLOWED_TRANSITIONS[project_state(a)]}
    assert set(COMPRESSED_EDGES) == expected


@pytest.mark.parametrize("value", [None, [], {}, 1, "BRANCH_PUBLISHED", "TRANSPORT_BLOCKED"])
def test_unknown_states_refused(value):
    with pytest.raises(StateProjectionError, match="UNKNOWN_DURABLE_STATE"):
        project_state(value)


def test_branch_creation_not_inferred():
    edge = describe_edge("PUSHING", "PR_OPEN")
    assert edge.evidence_gap == "BRANCH_AND_PULL_IDENTITY_REQUIRED"
    assert edge.authorizes_mutation is False
