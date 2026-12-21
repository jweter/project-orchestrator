"""Retry/backoff policy for publication-pipeline transport failures.

Given a prior-attempt count, decides the next retry delay (exponential
backoff with a cap) or that the retry budget is exhausted and the job
should be deferred for longer-term attention instead. Pure decision
logic -- no sleep, no actual retry, no network operation.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

BASE_DELAY_SECONDS = 30.0
MAX_DELAY_SECONDS = 3600.0
MAX_ATTEMPTS = 6


@dataclass(frozen=True)
class RetryDecision:
    should_retry: bool
    delay_seconds: float | None
    attempt_number: int
    reason: str


def next_retry_delay(attempt_number: int) -> float:
    """Exponential backoff capped at MAX_DELAY_SECONDS. `attempt_number`
    is 1-indexed: the first retry is attempt_number=1."""
    if type(attempt_number) is not int or attempt_number < 1:
        raise ValueError("attempt_number must be a positive integer")
    # Saturate before exponentiation, including corrupted attempt counts.
    max_exponent = math.ceil(math.log2(MAX_DELAY_SECONDS / BASE_DELAY_SECONDS))
    exponent = min(attempt_number - 1, max_exponent)
    return min(BASE_DELAY_SECONDS * (2 ** exponent), MAX_DELAY_SECONDS)


def decide_retry(
    prior_attempts: int, *, max_attempts: int = MAX_ATTEMPTS
) -> RetryDecision:
    """Decide whether another retry attempt is permitted, and if so,
    with what delay. Once `max_attempts` is exceeded, refuses rather
    than retrying forever."""
    if type(prior_attempts) is not int or prior_attempts < 0:
        raise ValueError("prior_attempts must be a nonnegative integer")
    if type(max_attempts) is not int or max_attempts < 0:
        raise ValueError("max_attempts must be a nonnegative integer")

    attempt_number = prior_attempts + 1
    if attempt_number > max_attempts:
        return RetryDecision(
            should_retry=False,
            delay_seconds=None,
            attempt_number=attempt_number,
            reason=(
                f"exhausted retry budget ({max_attempts} attempts); "
                "defer for longer-term attention"
            ),
        )

    return RetryDecision(
        should_retry=True,
        delay_seconds=next_retry_delay(attempt_number),
        attempt_number=attempt_number,
        reason=f"attempt {attempt_number} of {max_attempts}; retrying with exponential backoff",
    )


@dataclass(frozen=True)
class RetryEligibility:
    decision: RetryDecision
    eligible: bool
    next_retry_at: float | None


def _timestamp(value: float, name: str) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{name} must be a finite nonnegative UTC timestamp")
    try:
        valid = math.isfinite(value) and value >= 0
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f"{name} must be a finite nonnegative UTC timestamp")
    # Persisted integers must survive conversion without moving the clock.
    timestamp = float(value)
    if timestamp != value:
        raise ValueError(f"{name} cannot be represented exactly")
    return timestamp


def retry_eligibility(
    prior_attempts: int,
    *,
    failed_at: float,
    now: float,
    max_attempts: int = MAX_ATTEMPTS,
) -> RetryEligibility:
    """Recompute a retry deadline from persisted UTC failure evidence.

    The caller supplies the durable prior retry count and last failure time
    (seconds since the Unix epoch). No sleep, lease, network call or authority
    is implied. Repeated evaluation or process restart cannot reset backoff;
    a wall-clock rollback leaves the retry ineligible until the deadline.
    """
    failed_at = _timestamp(failed_at, "failed_at")
    now = _timestamp(now, "now")
    decision = decide_retry(prior_attempts, max_attempts=max_attempts)
    if not decision.should_retry:
        return RetryEligibility(decision, False, None)
    assert decision.delay_seconds is not None
    deadline = failed_at + decision.delay_seconds
    if not math.isfinite(deadline) or deadline <= failed_at:
        raise ValueError("retry deadline cannot be represented")
    return RetryEligibility(decision, now >= deadline, deadline)


def changed_context_eligible(
    prior_attempts: int,
    *,
    failed_at: float,
    now: float,
    failed_digest: bytes,
    current_digest: bytes,
) -> bool:
    """Filter retries using verified SHA-256 snapshots of the same scoped inputs.

    Caller owns provenance, atomic reservation and all authorization checks.
    Changed evidence never replenishes the durable attempt budget.
    """
    for digest in (failed_digest, current_digest):
        if type(digest) is not bytes or len(digest) != 32:
            return False
    return failed_digest != current_digest and retry_eligibility(
        prior_attempts, failed_at=failed_at, now=now
    ).eligible

def scoped_retry_eligible(
    prior_attempts: int,
    *,
    failed_at: float,
    now: float,
    failed: dict[str, bytes],
    current: dict[str, bytes],
) -> bool:
    """Compare complete, caller-verified snapshots keyed by canonical input ID.

    Reject scope drift and missing evidence. No lease or authority is granted.
    """
    import hashlib

    snapshots = (failed.copy(), current.copy())
    if not snapshots[0] or snapshots[0].keys() != snapshots[1].keys():
        return False
    for snapshot in snapshots:
        for key, value in snapshot.items():
            if type(key) is not str or not key.strip() or type(value) is not bytes:
                return False

    return changed_context_eligible(
        prior_attempts,
        failed_at=failed_at,
        now=now,
        failed_digest=snapshot_digest(snapshots[0]),
        current_digest=snapshot_digest(snapshots[1]),
    )


def snapshot_digest(inputs: dict[str, bytes]) -> bytes:
    import hashlib

    result = hashlib.sha256()
    for name, content in sorted(inputs.items()):
        result.update(hashlib.sha256(name.encode("utf-8", "surrogatepass")).digest())
        result.update(hashlib.sha256(content).digest())
    return result.digest()
