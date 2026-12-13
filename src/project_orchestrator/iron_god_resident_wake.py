"""Process-local wake hints for the resident supervisor.

The authenticated resident loop owns the wait. A child exit only prompts
that loop to read the existing durable reservation and handback; it does not
release a lease, attest success, or authorize another worker.
"""

from __future__ import annotations

from subprocess import Popen
from threading import Event, Thread

_wake: Event | None = None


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
