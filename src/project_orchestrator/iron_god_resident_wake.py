"""Process-local wake hints for the resident supervisor.

The authenticated resident loop owns the wait. A child exit only prompts
that loop to read the existing durable reservation and handback; it does not
release a lease, attest success, or authorize another worker.
"""

from __future__ import annotations

from pathlib import Path
from subprocess import Popen
from threading import Event, Thread

from .iron_god_product_slots import pending_verification_identities

_wake: Event | None = None


class ProductCommitHint:
    """Observe a persisted commit receipt once per identity in the existing wait loop.

    A child can still be alive in native preflight when this receipt appears.
    The normal resident pass rechecks Git, ownership and authority before moving
    its reservation. A repeated or malformed hint must not cause a busy loop.
    """

    def __init__(self) -> None:
        self._seen: set[tuple[str, str, str, int]] = set()

    def __call__(self, state_root: Path) -> bool:
        current = set(pending_verification_identities(state_root / "iron-god-products"))
        new = current - self._seen
        self._seen = current
        return bool(new)


def enable() -> Event:
    """Called once by the resident after it has acquired its instance lock."""
    global _wake
    _wake = Event()
    return _wake


def request_recheck() -> None:
    """Ask the resident to reread state after a transition was saved."""
    if _wake is not None:
        _wake.set()


def observe_child_exit(child: Popen) -> None:
    wake = _wake
    if wake is None:
        return

    def observe() -> None:
        try:
            child.wait()
        except (OSError, RuntimeError):
            return  # periodic reconciliation is still authoritative
        wake.set()

    try:
        Thread(target=observe, name="iron-god-child-exit", daemon=True).start()
    except RuntimeError:
        pass  # lack of a watcher cannot fail an already successful spawn
