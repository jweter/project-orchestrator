"""Recovery ladder must never invent approval, acceptance or cloud authority."""
import pytest

from project_orchestrator.iron_god_stall_recovery import recovery_decision as decide


TASK = {"id": "A", "route": {"builder": "LOCAL"}, "capability_level": 1}
LARGE = {"id": "A", "route": {"builder": "CAPABLE"}, "capability_level": 3,
         "allowed_paths": ["knowledge_engine/**"], "slice_acceptance": ["Must return the approved result"],
         "repository": "jweter/knowledge-engine-core", "slice": "approved-feature"}
ALT = [{"id": "B", "eligible": True, "owner_approved": True}]


def check(task=TASK, *, reason="TEST_FAILURE", attempts=2, alternatives=ALT,
          authorized=True, memory=True):
    return decide(task, reason=reason, attempts=attempts,
                  eligible_alternatives=alternatives,
                  owner_authorized=authorized, memory_available=memory)


def test_owner_pause_and_memory_floor_precede_all_recovery():
    assert check(authorized=False)["action"] == "PAUSE"
    assert check(memory=False)["action"] == "WAIT"


def test_transient_retries_are_bounded_and_local():
    assert check(reason="MODEL_TIMEOUT", attempts=0)["action"] == "RETRY_LOCAL"
    assert check(reason="MODEL_TIMEOUT", attempts=2)["action"] == "CONTINUE_OTHER_LOCAL"


def test_large_eligible_work_can_decompose_without_cloud():
    assert check(LARGE, attempts=0)["action"] == "DECOMPOSE_LOCAL"
    assert check(LARGE, attempts=2)["action"] == "CONTINUE_OTHER_LOCAL"


def test_missing_independent_acceptance_never_becomes_fabricated():
    assert check(LARGE, reason="NEEDS_ACCEPTANCE_EXAMPLES", attempts=0)["action"] == "CONTINUE_OTHER_LOCAL"


def test_unapproved_alternatives_are_not_dispatched():
    assert check(alternatives=[{"id": "B", "eligible": True}])["action"] == "BLOCK"
    assert check(alternatives=[])["action"] == "BLOCK"


def test_invalid_request_and_attempts_fail_closed():
    assert check({"route": {}}, attempts=0)["action"] == "BLOCK"
    assert check(attempts=-1)["reason"] == "INVALID_ATTEMPT_COUNT"
    assert check({**LARGE, "route": "CAPABLE"}, attempts=0)["action"] == "CONTINUE_OTHER_LOCAL"
    assert check({**LARGE, "route": ["CAPABLE"]}, attempts=0, alternatives=[])["action"] == "BLOCK"


def test_decomposition_must_match_executors_actual_eligibility():
    """Reject false-positive decompositions instead of stranding local work."""
    from project_orchestrator import iron_god_roadmap_refill as refill

    blocked = [
        {**LARGE, "allowed_paths": ["unreal/Source/**"]},
        {**LARGE, "force_builder": "CAPABLE"},
        {**LARGE, "allowed_paths": []},
        {**LARGE, "slice_acceptance": []},
        {**LARGE, "slice": refill.PLANNING_SLICE},
        {**LARGE, "id": "some-job" + refill.ESCALATION_SUFFIX},
    ]
    for task in blocked:
        assert check(task, attempts=0)["action"] == "CONTINUE_OTHER_LOCAL"
        assert check(task, attempts=0, alternatives=[])["action"] == "BLOCK"


def test_decomposition_is_allowed_only_when_existing_predicate_accepts_request():
    from project_orchestrator import iron_god_task_decomposer as decomposer
    assert decomposer.decomposable(LARGE)
    assert check(LARGE, attempts=0)["action"] == "DECOMPOSE_LOCAL"


@pytest.mark.parametrize("reason", [
    "NOT_APPROVED", "ATTEMPTS_EXHAUSTED", "REPEATED_FAILED_SOURCE",
    "DIRECTED_ATTEMPT_SPENT", "ENVIRONMENT_ATTEMPTS_EXHAUSTED",
])
def test_q5_hard_exclusion_does_not_become_another_attempt(reason):
    # A size-qualified plan is not authority to reopen an excluded item.
    result = check(LARGE, reason=reason, attempts=0)
    assert result == {"action": "CONTINUE_OTHER_LOCAL", "request_id": "B",
                      "blocked_request_id": "A", "reason": reason}
    assert check(LARGE, reason=reason, attempts=0, alternatives=[])["action"] == "BLOCK"


@pytest.mark.parametrize("reason", [
    "NEEDS_DIFFERENT_CAPABILITY", "ATTEMPTS_EXHAUSTED",
    "REPEATED_FAILED_SOURCE", "DIRECTED_ATTEMPT_SPENT", "NOT_APPROVED",
])
def test_q5_alternate_must_be_different_lineage_and_unambiguous(reason):
    task = {**TASK, "id": "A-r2"}
    candidates = [
        {"id": "A", "eligible": True, "owner_approved": True},
        {"id": "A-r3", "eligible": True, "owner_approved": True},
        {"id": "", "eligible": True, "owner_approved": True},
        {"id": "B", "eligible": True, "owner_approved": True},
        {"id": "B", "eligible": False, "owner_approved": True},
        {"id": "C", "eligible": True, "owner_approved": True},
    ]
    first = check(task, reason=reason, alternatives=candidates)
    assert first == {"action": "CONTINUE_OTHER_LOCAL", "request_id": "C",
                     "blocked_request_id": "A-r2", "reason": reason}
    assert check(task, reason=reason, alternatives=candidates) == first
    assert check(task, reason=reason, alternatives=candidates[:-1])["action"] == "BLOCK"


def test_q5_size_recovery_keeps_existing_decomposition_path():
    assert check(LARGE, reason="NEEDS_DIFFERENT_CAPABILITY", attempts=0)["action"] == "DECOMPOSE_LOCAL"


@pytest.mark.parametrize("ident", [" ", " A-r2", "A-r2 ", "-r2"])
def test_q5_recovery_rejects_noncanonical_request_identity(ident):
    assert check({**LARGE, "id": ident}, attempts=0) == {
        "action": "BLOCK", "reason": "INVALID_REQUEST",
    }


@pytest.mark.parametrize("reason", [
    "NEEDS_DIFFERENT_CAPABILITY", "ATTEMPTS_EXHAUSTED",
    "REPEATED_FAILED_SOURCE", "DIRECTED_ATTEMPT_SPENT", "NOT_APPROVED",
])
def test_q5_recovery_rejects_ambiguous_alternate_identity(reason):
    candidates = [
        {"id": "A-r3 ", "eligible": True, "owner_approved": True},
        {"id": " B", "eligible": True, "owner_approved": True},
        {"id": "B", "eligible": True, "owner_approved": True},
        {"id": "-r3", "eligible": True, "owner_approved": True},
        {"id": "C", "eligible": True, "owner_approved": True},
    ]
    result = check({**TASK, "id": "A-r2"}, reason=reason, alternatives=candidates)
    assert result["request_id"] == "C"
    assert result["blocked_request_id"] == "A-r2"
    assert check({**TASK, "id": "A-r2"}, reason=reason, alternatives=candidates[:-1])["action"] == "BLOCK"


@pytest.mark.parametrize("reason", [
    "IMPLEMENTATION_ALREADY_ON_MAIN",
    "WAITING_FOR_CORE_DEPENDENCY", "CORE_DEPENDENCY_OUTAGE_TIME_UNVERIFIED",
    "WAITING_FOR_LOCAL_OLLAMA", "LOCAL_OLLAMA_OUTAGE_TIME_UNVERIFIED",
    "WAITING_FOR_TEST_ENVIRONMENT", "TEST_ENVIRONMENT_OUTAGE_TIME_UNVERIFIED",
])
def test_q5_canonical_hold_cannot_be_reopened_by_fresh_planning_counter(reason):
    # A request may be size-decomposable yet still under a canonical hold.
    # Advice must not change its scope or defeat the existing retry cooldown.
    expected = {"action": "CONTINUE_OTHER_LOCAL", "request_id": "B",
                "blocked_request_id": "A", "reason": reason}
    assert check(LARGE, reason=reason, attempts=0) == expected
    assert check(LARGE, reason=reason, attempts=0) == expected
    assert check(LARGE, reason=reason, attempts=0, alternatives=[]) == {
        "action": "BLOCK", "request_id": "A", "reason": reason,
    }
    assert check(LARGE, reason=reason, attempts=0, authorized=False)["action"] == "PAUSE"
    assert check(LARGE, reason=reason, attempts=0, memory=False)["action"] == "WAIT"

@pytest.mark.parametrize("duplicate_ids", [("B", "B-r1"), ("B-r1", "B-r2"), (" B-r1 ", "B-r2")])
@pytest.mark.parametrize("second_eligible", [True, False])
def test_q5_alternate_revisions_are_one_ambiguous_lineage(duplicate_ids, second_eligible):
    candidates = [
        {"id": duplicate_ids[0], "eligible": True, "owner_approved": True},
        {"id": duplicate_ids[1], "eligible": second_eligible, "owner_approved": True},
        {"id": "C-r2", "eligible": True, "owner_approved": True},
    ]
    expected = {"action": "CONTINUE_OTHER_LOCAL", "request_id": "C-r2",
                "blocked_request_id": "A", "reason": "ATTEMPTS_EXHAUSTED"}
    for rows in (candidates, list(reversed(candidates))):
        assert check(reason="ATTEMPTS_EXHAUSTED", alternatives=rows) == expected
    assert check(reason="ATTEMPTS_EXHAUSTED", alternatives=candidates[:-1])["action"] == "BLOCK"
    # A single independently eligible repaired revision remains usable.
    assert check(reason="ATTEMPTS_EXHAUSTED", alternatives=candidates[-1:]) == expected
