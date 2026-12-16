"""Supervisor-side binding of the durable local-first store (Q1.1).

The legacy product lane could only learn that a slice was delivered through
its own backlog files. The local-first pipeline records acceptance and
publication in a durable SQLite ledger, and ``advance_product_lane`` already
accepts that ledger plus a release observer (Q1.1g/h) -- but no production
caller supplied them, so the two evidence lanes never met.

This module is that caller's discovery step. It is deliberately inert until
the ledger exists and deliberately incapable of granting anything:

* It only ever looks at ONE canonical path under the engine state root; it
  never searches, never follows symlinks and never creates or migrates a
  database (creation belongs to the owner-authorised bootstrap).
* A store is bound only after the same structural and integrity admission the
  dispatcher uses (``verify_acceptance_state_db``). Anything else -- absent,
  wrong schema, corrupt, unreadable, locked -- yields "no binding" and the
  lane behaves exactly as it did before this module existed.
* Binding is read-only evidence for the legacy refill: it can hold replay of
  already-delivered work and project verified delivery as done. It carries no
  owner control, no ``candidate_execution_authorized`` and no dispatch right.

The result is a self-contained status record so the engine can report why it
is or is not bound without anyone inspecting files.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .iron_god_roadmap_publication_evidence import RoadmapReleaseObserver
from .local_first_state import LocalFirstState
from .resident_dispatch_authority import ResidentDispatchBlocked, verify_acceptance_state_db

STATE_DB_RELATIVE = Path("local-first") / "acceptance-state.sqlite"
STATUS_FILE = Path("iron-god-products") / "local-first-binding.json"

ABSENT = "ABSENT_NOT_BOOTSTRAPPED"
BOUND = "BOUND_READ_ONLY_EVIDENCE"
REJECTED = "REJECTED_FAIL_CLOSED"


@dataclass(frozen=True)
class PublicationBinding:
    """The two objects ``advance_product_lane`` accepts, plus a status record."""

    status: str
    reason: str
    state: LocalFirstState | None = None
    observer: RoadmapReleaseObserver | None = None

    def lane_kwargs(self) -> dict[str, Any]:
        if self.state is None or self.observer is None:
            return {}
        return {"publication_state": self.state, "publication_observer": self.observer}

    def record(self, db: Path) -> dict[str, Any]:
        return {"schema_version": 1, "status": self.status, "reason": self.reason,
                "state_db": str(db), "authority": "READ_ONLY_EVIDENCE_NO_EXECUTION_RIGHT"}


def canonical_state_db(state_root: Path) -> Path:
    """The single location both the bootstrap and this binding agree on."""
    return Path(state_root) / STATE_DB_RELATIVE


def _redirected(state_root: Path, db: Path) -> bool:
    """True if any component below the state root is a link or junction.

    The canonical store must live physically under this engine's state root;
    a symlinked or junctioned ``local-first`` directory could expose another
    state root's acceptance records to replay suppression.
    """
    for part in (db.parent, db):
        if part.is_symlink() or getattr(part, "is_junction", lambda: False)():
            return True
    expected = state_root.resolve() / STATE_DB_RELATIVE
    return db.resolve() != expected


def discover_publication_binding(state_root: Path) -> PublicationBinding:
    """Bind the durable store if, and only if, it exists and is admitted."""
    db = canonical_state_db(state_root)
    try:
        if not db.parent.is_dir() or not (db.exists() or db.is_symlink()):
            return PublicationBinding(ABSENT, "STATE_DB_NOT_PRESENT")
        if _redirected(Path(state_root), db):
            return PublicationBinding(REJECTED, "STATE_DB_PATH_REDIRECTED")
        verify_acceptance_state_db(db)
    except ResidentDispatchBlocked as exc:
        return PublicationBinding(REJECTED, str(exc))
    except OSError as exc:
        return PublicationBinding(REJECTED, f"STATE_DB_UNREADABLE:{type(exc).__name__}")
    try:
        # Version already verified equal to SCHEMA_VERSION: opening cannot
        # migrate. A busy or failing open is an unbound turn, not an error.
        state = LocalFirstState(db)
    except Exception as exc:  # noqa: BLE001 - any failure must fail closed to unbound
        return PublicationBinding(REJECTED, f"STATE_DB_OPEN_FAILED:{type(exc).__name__}")
    return PublicationBinding(BOUND, "ADMITTED_EXISTING_STORE", state, RoadmapReleaseObserver())


def bind_for_lane(state_root: Path) -> dict[str, Any]:
    """Discover the binding and publish its status; return lane keyword args.

    Never raises: the supervisor must keep running whatever this finds.
    """
    from .state_io import atomic_json

    try:
        binding = discover_publication_binding(state_root)
    except Exception as exc:  # noqa: BLE001
        binding = PublicationBinding(REJECTED, f"BINDING_ERROR:{type(exc).__name__}")
    try:
        record = binding.record(canonical_state_db(state_root))
        target = Path(state_root) / STATUS_FILE
        try:
            previous = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
        if previous != record:
            atomic_json(target, record)
    except Exception:  # noqa: BLE001 - observability must never stop development
        pass
    return binding.lane_kwargs()
