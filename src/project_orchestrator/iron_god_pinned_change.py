"""Evidence only: a changed snapshot does not authorize dispatch."""

from pathlib import Path

from .iron_god_pinned_tree import pinned_snapshot


def verified_change(
    repo: Path, scope: frozenset[str], failed_commit: str, current_commit: str,
    failed: dict[str, bytes], current: dict[str, bytes],
) -> dict[str, bytes] | None:
    """Require both authorized commits and the original trusted scope."""
    old, new = failed.copy(), current.copy()
    if not scope or old.keys() != scope or new.keys() != scope:
        return None
    # Shallow copies must not retain mutable buffers across verification.
    if any(type(value) is not bytes for snapshot in (old, new) for value in snapshot.values()):
        return None
    if failed_commit == current_commit or old == new:
        return None
    if pinned_snapshot(repo, failed_commit, old) is None:
        return None
    return pinned_snapshot(repo, current_commit, new)
