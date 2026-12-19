from __future__ import annotations

import pytest

from project_orchestrator.iron_god_retry_policy import (
    BASE_DELAY_SECONDS,
    MAX_ATTEMPTS,
    MAX_DELAY_SECONDS,
    decide_retry,
    next_retry_delay,
    retry_eligibility,
)


def test_next_retry_delay_doubles_per_attempt():
    assert next_retry_delay(1) == BASE_DELAY_SECONDS
    assert next_retry_delay(2) == BASE_DELAY_SECONDS * 2
    assert next_retry_delay(3) == BASE_DELAY_SECONDS * 4


def test_next_retry_delay_caps_at_max():
    assert next_retry_delay(20) == MAX_DELAY_SECONDS


def test_next_retry_delay_rejects_attempt_below_one():
    with pytest.raises(ValueError):
        next_retry_delay(0)


def test_decide_retry_permits_within_budget():
    decision = decide_retry(0)
    assert decision.should_retry is True
    assert decision.attempt_number == 1
    assert decision.delay_seconds == BASE_DELAY_SECONDS


def test_decide_retry_permits_at_exact_boundary():
    decision = decide_retry(MAX_ATTEMPTS - 1)
    assert decision.should_retry is True
    assert decision.attempt_number == MAX_ATTEMPTS


def test_decide_retry_refuses_once_budget_exceeded():
    decision = decide_retry(MAX_ATTEMPTS)
    assert decision.should_retry is False
    assert decision.delay_seconds is None
    assert decision.attempt_number == MAX_ATTEMPTS + 1


def test_decide_retry_rejects_negative_prior_attempts():
    with pytest.raises(ValueError):
        decide_retry(-1)


def test_huge_attempt_count_saturates_without_overflow():
    assert next_retry_delay(10**1000) == MAX_DELAY_SECONDS


@pytest.mark.parametrize("bad", [True, 1.5, "1", None])
def test_invalid_attempt_count_rejected(bad):
    with pytest.raises(ValueError):
        next_retry_delay(bad)
    with pytest.raises(ValueError):
        decide_retry(bad)


@pytest.mark.parametrize("bad", [-1, True, 2.5, "6", None])
def test_invalid_budget_rejected(bad):
    with pytest.raises(ValueError):
        decide_retry(0, max_attempts=bad)


def test_retry_deadline_survives_repeated_evaluation_and_clock_rollback():
    failure = 1_700_000_000.0
    delay = BASE_DELAY_SECONDS * 2
    for now in (failure - 100, failure, failure + 1, failure + delay - 0.01):
        result = retry_eligibility(1, failed_at=failure, now=now)
        assert result.next_retry_at == failure + delay
        assert not result.eligible
    result = retry_eligibility(1, failed_at=failure, now=failure + delay)
    assert result.eligible
    assert result.decision.attempt_number == 2


def test_exhausted_budget_has_no_eligible_deadline():
    result = retry_eligibility(MAX_ATTEMPTS, failed_at=1000, now=100000)
    assert not result.eligible
    assert result.next_retry_at is None
    assert not result.decision.should_retry


@pytest.mark.parametrize("bad", [True, None, -1, float("nan"), float("inf"), 10**1000])
def test_invalid_timestamps_fail_closed(bad):
    with pytest.raises(ValueError):
        retry_eligibility(0, failed_at=bad, now=1000)
    with pytest.raises(ValueError):
        retry_eligibility(0, failed_at=1000, now=bad)


def test_unrepresentable_deadline_fails_closed():
    with pytest.raises(ValueError, match="deadline"):
        retry_eligibility(0, failed_at=1e308, now=1e308)


@pytest.mark.parametrize("field", ["failed_at", "now"])
@pytest.mark.parametrize("offset", [1, 3])
def test_lossy_persisted_clock_is_rejected(field, offset):
    # Both rounding directions can invalidate a durable deadline.
    clocks = {"failed_at": 0, "now": 0}
    clocks[field] = 2**53 + offset
    with pytest.raises(ValueError, match=field):
        retry_eligibility(0, **clocks)


def test_exact_large_clock_preserves_retry_boundary():
    failure = 2**53
    deadline = failure + int(BASE_DELAY_SECONDS)
    before = retry_eligibility(0, failed_at=failure, now=deadline - 2)
    due = retry_eligibility(0, failed_at=failure, now=deadline)
    assert not before.eligible
    assert due.eligible
    assert before.next_retry_at == due.next_retry_at == deadline


def test_context_change_preserves_budget_and_backoff() -> None:
    from project_orchestrator.iron_god_retry_policy import changed_context_eligible

    def allowed(count: int, now: float, digest: bytes) -> bool:
        return changed_context_eligible(
            count, failed_at=0, now=now, failed_digest=b"a" * 32, current_digest=digest
        )

    changed = b"b" * 32
    assert not allowed(0, BASE_DELAY_SECONDS, b"a" * 32)
    assert not allowed(0, BASE_DELAY_SECONDS, b"")
    assert not allowed(1, BASE_DELAY_SECONDS, changed)
    assert allowed(1, next_retry_delay(2), changed)
    assert not allowed(MAX_ATTEMPTS, MAX_DELAY_SECONDS, changed)

def test_scoped_retry_requires_identical_scope_and_changed_content() -> None:
    from project_orchestrator.iron_god_retry_policy import scoped_retry_eligible

    def allowed(current: dict[str, bytes], count: int = 0) -> bool:
        return scoped_retry_eligible(
            count,
            failed_at=0,
            now=BASE_DELAY_SECONDS,
            failed={"a": b"ab", "b": b"c"},
            current=current,
        )

    assert not allowed({"b": b"c", "a": b"ab"})
    assert not allowed({"a": b"changed"})
    assert not allowed({"a": b"a", "c": b"bc"})
    changed = {"a": b"a", "b": b"bc"}
    assert allowed(changed)
    assert not allowed(changed, 1)
    assert not allowed(changed, MAX_ATTEMPTS)
