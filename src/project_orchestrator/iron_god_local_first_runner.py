"""Dormant, owner-gated runner for the local-first development cycle (Q12).

``run_continuous_development_cycle`` is the integration layer that turns an
accepted milestone into the next verified one. Nothing in production called it.
This module is the single door to it, and the door is shut by default.

Design rules (each one is pinned by a test):

* **No new authority.** Readiness is decided by the *same* gate the dispatcher
  uses (``require_existing_dispatch_authority``: owner Take-the-Wheel grant,
  candidate mode, admitted ledger). Nothing here re-implements or loosens it.
* **No bootstrapping.** A missing ledger, a missing protected baseline ref or a
  repository with no committed milestone is reported as dormant. This module
  never creates a database, never calls ``bootstrap_accepted`` and never writes
  a ref. The first baseline is an owner-approved act.
* **Evaluation is read-only.** ``evaluate_runner_gates`` opens nothing
  writable and may be called every supervisor turn.
* **Execution is bounded and loud.** ``run_if_ready`` runs at most
  ``max_cycles`` cycles, stops at the first blocker (the cycle already refuses
  to retry through another route), never raises into the supervisor, and always
  leaves a status record saying what happened and why.
* **Never manufactures authorization.** ``orchestration_authorized`` is an
  independent, explicit grant carried in ``RunnerInputs`` (default ``False``).
  The runner never sets it from owner control, candidate mode or any other
  gate; without it the runner reports ``ORCHESTRATION_NOT_GRANTED`` and stays
  dormant.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from .iron_god_local_first_binding import canonical_state_db, _redirected
from .local_first_state import LocalFirstState
from .local_git_refs import LocalGitRefs
from .resident_dispatch_authority import (
    ResidentDispatchBlocked,
    require_existing_dispatch_authority,
)

STATUS_FILE = Path("iron-god-products") / "local-first-runner.json"
DEFAULT_MAX_CYCLES = 1

DORMANT = "DORMANT"
READY = "READY_FOR_BOUNDED_CYCLE"
COMPLETED = "CYCLES_COMPLETED"
STOPPED = "STOPPED_AT_BLOCKER"
FAILED = "RUNNER_ERROR"


@dataclass(frozen=True)
class RunnerInputs:
    """Everything the cycle needs, supplied by the resident entrypoint.

    Kept explicit so the runner can be proven hermetically and so a future
    production factory is the only place that touches the live machine.
    """

    state_root: Path
    owner_state_root: Path
    repo: Path
    repository: str
    authorized_repositories: frozenset[str]
    controller: Mapping[str, Any]
    handoffs: dict[str, dict[str, Any]]
    claims_path: Path
    lease_path: Path
    worktree_root: Path
    worker_executor: Callable[..., Any]
    next_milestone_id_fn: Callable[[int], str]
    dispatch_fn: Callable[..., Any] | None = None
    handoff_planner_fn: Callable[..., None] | None = None
    product_reality_adapter: Any = None
    product_reality_required: bool = False
    # The independent orchestration grant. It is NOT derived from owner control,
    # candidate mode or any other gate; absent (the default) the runner is dormant.
    orchestration_authorized: bool = False


@dataclass(frozen=True)
class RunnerReadiness:
    status: str
    reason: str
    details: Mapping[str, Any] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        return self.status == READY

    def record(self) -> dict[str, Any]:
        return {"schema_version": 1, "status": self.status, "reason": self.reason,
                "details": dict(self.details),
                "authority": "REPORT_ONLY_NO_GRANT"}


def _dormant(reason: str, **details: Any) -> RunnerReadiness:
    return RunnerReadiness(DORMANT, reason, details)


def evaluate_runner_gates(inputs: RunnerInputs) -> RunnerReadiness:
    """Read-only: say whether a bounded cycle may start, and if not, why."""
    db = canonical_state_db(inputs.state_root)
    try:
        if not db.parent.is_dir() or not (db.exists() or db.is_symlink()):
            return _dormant("LEDGER_NOT_BOOTSTRAPPED")
        if _redirected(Path(inputs.state_root), db):
            return _dormant("STATE_DB_PATH_REDIRECTED")
        # The dispatcher's own gate, unmodified: owner control, controller
        # mode + candidate flag, existing ledger, schema and integrity.
        require_existing_dispatch_authority(
            controller=inputs.controller,
            owner_state_root=inputs.owner_state_root,
            expected_owner_state_root=inputs.owner_state_root,
            state_db=db,
            repo=inputs.repo,
        )
        if inputs.repository not in inputs.authorized_repositories:
            return _dormant("REPOSITORY_NOT_AUTHORIZED", repository=inputs.repository)
        # Read-only probe of the protected baseline: no bootstrap, no write.
        refs = LocalGitRefs(Path(inputs.repo), owner_state_root=Path(inputs.owner_state_root))
        if refs.accepted() is None:
            return _dormant("ACCEPTED_BASELINE_MISSING")
        # Candidate execution is not orchestration. The repeating cycle needs its
        # own explicit grant, which this module can only read, never manufacture.
        if inputs.orchestration_authorized is not True:
            return _dormant("ORCHESTRATION_NOT_GRANTED")
    except ResidentDispatchBlocked as exc:
        return _dormant(str(exc))
    except Exception as exc:  # noqa: BLE001 - an unreadable gate is a closed gate
        return _dormant(f"GATE_EVALUATION_ERROR:{type(exc).__name__}")
    return RunnerReadiness(READY, "ALL_GATES_HELD", {"state_db": str(db)})


def _publish(state_root: Path, readiness: RunnerReadiness) -> None:
    import json

    from .state_io import atomic_json

    try:
        target = Path(state_root) / STATUS_FILE
        record = readiness.record()
        try:
            previous = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
        if previous != record:
            atomic_json(target, record)
    except Exception:  # noqa: BLE001 - observability must never stop development
        pass


def report_runner_status(inputs: RunnerInputs) -> RunnerReadiness:
    """Evaluate and publish status. Executes nothing. Safe every turn."""
    try:
        readiness = evaluate_runner_gates(inputs)
    except Exception as exc:  # noqa: BLE001
        readiness = _dormant(f"GATE_EVALUATION_ERROR:{type(exc).__name__}")
    _publish(inputs.state_root, readiness)
    return readiness


def report_supervisor_dormancy(state_root: Path) -> RunnerReadiness:
    """Status for the supervisor turn, from what the supervisor itself knows.

    The supervisor has no owner root, controller or worker, so it cannot build
    ``RunnerInputs``. It still tells the owner why nothing runs. Never raises,
    never creates anything, never executes.
    """
    try:
        db = canonical_state_db(state_root)
        if not db.parent.is_dir() or not (db.exists() or db.is_symlink()):
            readiness = _dormant("LEDGER_NOT_BOOTSTRAPPED")
        elif _redirected(Path(state_root), db):
            readiness = _dormant("STATE_DB_PATH_REDIRECTED")
        else:
            readiness = _dormant("PRODUCTION_INPUTS_NOT_CONFIGURED")
    except Exception as exc:  # noqa: BLE001
        readiness = _dormant(f"GATE_EVALUATION_ERROR:{type(exc).__name__}")
    _publish(Path(state_root), readiness)
    return readiness


def run_if_ready(inputs: RunnerInputs, *, max_cycles: int = DEFAULT_MAX_CYCLES) -> RunnerReadiness:
    """Run a bounded number of cycles only if every gate holds right now."""
    from .iron_god_orchestration_caller import (
        OrchestrationBlockedError,
        run_continuous_development_cycle,
    )
    from .resident_dispatch_binding import dispatch_existing_accepted_event

    gate = evaluate_runner_gates(inputs)
    if not gate.ready:
        _publish(inputs.state_root, gate)
        return gate
    try:
        db = canonical_state_db(inputs.state_root)
        outcomes = run_continuous_development_cycle(
            # Passed through from the caller's explicit grant; the gate above has
            # already refused to reach here unless it is exactly True.
            orchestration_authorized=inputs.orchestration_authorized,
            dispatch_fn=inputs.dispatch_fn or dispatch_existing_accepted_event,
            worker_executor=inputs.worker_executor,
            state=LocalFirstState(db),
            state_db_path=db,
            refs=LocalGitRefs(Path(inputs.repo), owner_state_root=Path(inputs.owner_state_root)),
            repo=Path(inputs.repo),
            repository=inputs.repository,
            authorized_repositories=inputs.authorized_repositories,
            owner_state_root=Path(inputs.owner_state_root),
            controller=dict(inputs.controller),
            handoffs=inputs.handoffs,
            claims_path=Path(inputs.claims_path),
            lease_path=Path(inputs.lease_path),
            worktree_root=Path(inputs.worktree_root),
            next_milestone_id_fn=inputs.next_milestone_id_fn,
            product_reality_adapter=inputs.product_reality_adapter,
            product_reality_required=inputs.product_reality_required,
            max_cycles=max(1, min(int(max_cycles), 5)),
            handoff_planner_fn=inputs.handoff_planner_fn,
        )
        result = RunnerReadiness(COMPLETED, f"CYCLES={len(outcomes)}",
                                 {"slices": [o.slice_id for o in outcomes]})
    except OrchestrationBlockedError as exc:
        result = RunnerReadiness(STOPPED, str(exc)[:300],
                                 {"completed_before_stop": len(exc.outcomes)})
    except Exception as exc:  # noqa: BLE001 - never raise into the supervisor
        result = RunnerReadiness(FAILED, f"{type(exc).__name__}:{str(exc)[:200]}")
    _publish(inputs.state_root, result)
    return result
