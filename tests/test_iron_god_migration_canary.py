from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from project_orchestrator.iron_god_migration_canary import (
    CanaryEvidenceError, CanaryObservation, recommend_publication_canary, assess_stage_d_canary,
)
from project_orchestrator.iron_god_migration_readiness import (
    ControllerState, STAGE_C_LOCAL_ACCEPTANCE, STAGE_D_PUBLICATION_CANARY,
)


NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)
VOICE = "jweter/VoiceStudio"
CORE = "jweter/knowledge-engine-core"
HEADS = {VOICE: "a"*40, CORE: "b"*40}
WINDOW = timedelta(hours=1)


def observation(repo=VOICE, **changes):
    row = CanaryObservation(repo, HEADS[repo], NOW, "fixture-receipt",
                            True, True, True, 4, 1, 1)
    return replace(row, **changes)


def choose(*rows):
    return recommend_publication_canary(HEADS, rows, as_of=NOW, max_age=WINDOW)


def test_no_evidence_does_not_assume_roadmap_order():
    result = choose()
    assert result.status == "EVIDENCE_INSUFFICIENT"
    assert result.recommended_repository is None
    assert len(result.held) == 2


def test_actual_comparison_can_reverse_likely_order():
    result = choose(observation(), observation(CORE, deterministic_strength=5))
    assert result.status == "ADVISORY_RECOMMENDATION"
    assert result.recommended_repository == CORE


@pytest.mark.parametrize("strength,burden", [(4, 1), (5, 2)])
def test_tied_or_incomparable_needs_choice(strength, burden):
    result = choose(observation(), observation(CORE, deterministic_strength=strength,
                                               external_runtime_burden=burden))
    assert result.status == "COMPARISON_UNRESOLVED"
    assert result.recommended_repository is None
    assert set(result.comparable_repositories) == set(HEADS)


@pytest.mark.parametrize("changes,reason", [
    ({"candidate_sha": "c"*40}, "CANDIDATE_CHANGED"),
    ({"observed_at": NOW-timedelta(hours=2)}, "EVIDENCE_OUTSIDE_WINDOW"),
    ({"observed_at": NOW+timedelta(seconds=1)}, "EVIDENCE_OUTSIDE_WINDOW"),
    ({"full_preflight_passed": False}, "FULL_PREFLIGHT_UNPROVEN"),
    ({"product_reality_passed": False}, "PRODUCT_REALITY_UNPROVEN"),
    ({"rollback_verified": False}, "ROLLBACK_UNPROVEN"),
])
def test_held_repository_does_not_block_qualified_peer(changes, reason):
    result = choose(observation(**changes), observation(CORE))
    assert result.recommended_repository == CORE
    assert result.held == ((VOICE, reason),)


@pytest.mark.parametrize("changes", [
    {"full_preflight_passed": 1}, {"destructive_risk": -1},
    {"deterministic_strength": True}, {"observed_at": NOW.replace(tzinfo=None)},
    {"evidence_ref": ""}, {"candidate_sha": "0"*40},
])
def test_malformed_observation_refused(changes):
    with pytest.raises(CanaryEvidenceError):
        choose(observation(**changes))


def test_duplicate_and_unscoped_observation_refused():
    with pytest.raises(CanaryEvidenceError):
        choose(observation(), observation())
    with pytest.raises(CanaryEvidenceError):
        choose(replace(observation(), repository="jweter/Other"))


def test_stage_d_requires_prior_stage_evidence_as_well_as_comparison():
    args = dict(controller=ControllerState("candidate_mode", True, STAGE_C_LOCAL_ACCEPTANCE),
                required_capabilities_by_stage={STAGE_D_PUBLICATION_CANARY: frozenset({"shadow-parity"})},
                expected_heads=HEADS, observations=(observation(),), as_of=NOW, max_age=WINDOW)
    assert assess_stage_d_canary(evidence_capabilities=frozenset(), **args).status == "STAGE_REQUIREMENTS_UNMET"
    result = assess_stage_d_canary(evidence_capabilities=frozenset({"shadow-parity"}), **args)
    assert result.status == "ADVISORY_RECOMMENDATION"
    assert result.recommended_repository == VOICE
