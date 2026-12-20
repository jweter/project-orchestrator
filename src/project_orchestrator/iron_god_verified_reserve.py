"""Gate a caller-owned atomic reservation; never dispatch work here."""

import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path
from types import MappingProxyType

from .iron_god_pinned_change import verified_change


def reserve_verified_change(
    repo: Path, scope: frozenset[str], failed_commit: str, current_commit: str,
    failed: dict[str, bytes], current: dict[str, bytes],
    compare_and_reserve: Callable[[str, str, Mapping[str, bytes]], bool],
) -> bool:
    """The transaction must recheck both pins, ownership and remaining budget."""
    snapshot = verified_change(repo, scope, failed_commit, current_commit, failed, current)
    if snapshot is None:
        return False
    return compare_and_reserve(
        failed_commit, current_commit, MappingProxyType(snapshot)
    ) is True


def sqlite_reserver(connection, compare_and_write):
    """Serialize a trusted ledger CAS on a dedicated idle SQLite connection.

    Callback must recheck pins, ownership and budget and write on this
    connection only, without transaction control or external side effects.
    """
    def reserve(old, new, snapshot):
        try:
            connection.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            # A competing writer exhausted the configured busy timeout.
            # No transaction acquired: never roll back caller-owned work.
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY:
                return False
            raise
        try:
            if compare_and_write(connection, old, new, snapshot) is not True:
                return False
            connection.execute("COMMIT")
            return True
        finally:
            if connection.in_transaction:
                connection.execute("ROLLBACK")

    return reserve
