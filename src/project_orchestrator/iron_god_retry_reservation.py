"""Offline retry accounting only. A reservation never authorizes execution."""

import sqlite3

from .iron_god_retry_policy import scoped_retry_eligible, snapshot_digest


def reserve_retry(
    db: sqlite3.Connection,
    scope: str,
    *,
    expected_attempts: int,
    failed_at: float,
    now: float,
    failed: dict[str, bytes],
    current: dict[str, bytes],
) -> bool:
    """Reserve once per failure generation using caller-verified snapshots.

    Caller owns schema and transaction. Only publish a win after commit.
    Never bootstrap missing history or reset the counter on context change.
    """
    if type(scope) is not str or not scope.strip():
        raise ValueError("missing retry scope")
    # Surrogate-escaped filesystem names cannot bind as SQLite TEXT.
    try:
        scope.encode("utf-8")
    except UnicodeEncodeError:
        return False
    # A bare autocommit UPDATE cannot be rolled back by the caller.
    mode = getattr(db, "autocommit", -1)
    if not db.in_transaction and (
        mode is True or (mode == -1 and db.isolation_level is None)
    ):
        return False
    failed = failed.copy()
    if not scoped_retry_eligible(
        expected_attempts, failed_at=failed_at, now=now, failed=failed, current=current
    ):
        return False
    result = db.execute(
        "UPDATE retry_history SET attempts = attempts + 1, reserved = 1 "
        "WHERE typeof(scope) = 'text' AND scope COLLATE BINARY = ? "
        "AND typeof(attempts) = 'integer' AND attempts = ? "
        "AND typeof(failed_at) IN ('integer', 'real') AND failed_at = ? "
        "AND typeof(reserved) = 'integer' AND reserved = 0 "
        "AND failed_digest = ? "
        "AND (SELECT COUNT(*) FROM retry_history "
        "WHERE typeof(scope) = 'text' AND scope COLLATE BINARY = ?) = 1",
        (scope, expected_attempts, failed_at, snapshot_digest(failed), scope),
    )
    # count_changes emits a row; SQLite finalizes rowcount only at DONE.
    if result.description is not None:
        # Internal count rows are not application records.
        result.row_factory = None
        result.fetchall()
    return result.rowcount == 1
