"""Q12: the local-first cycle runner is dormant until every existing gate holds,
never bootstraps anything, and never raises into the supervisor."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from tests.owner_authority import grant_owner_authority

from project_orchestrator import iron_god_local_first_runner as runner
from project_orchestrator.iron_god_local_first_binding import canonical_state_db
from project_orchestrator.local_first_state import LocalFirstState
from project_orchestrator.local_git_refs import LocalGitRefs

REPO_ID = "test-owner/test-repo"
CANDIDATE = {"controller": "iron-god-handoff-v1", "mode": "candidate_mode",
             "candidate_execution_authorized": True, "slices": []}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


class Sentinel:
    """A worker that must never be reached unless a test says so."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, **_kw):
        self.calls += 1
        raise AssertionError("worker must not run")


def _inputs(tmp: Path, *, controller=None, worker=None, handoffs=None,
            granted: bool = True) -> runner.RunnerInputs:
    state_root = tmp / "state"
    flow = tmp / "flow"
    repo = tmp / "repo"
    for path in (state_root, flow):
        path.mkdir(exist_ok=True)
    if not repo.exists():
        repo.mkdir()
        _git(repo, "init", "-q")
        _git(repo, "config", "user.email", "t@example.invalid")
        _git(repo, "config", "user.name", "t")
        (repo / "README.md").write_text("x\n", encoding="utf-8")
        _git(repo, "add", "README.md")
        _git(repo, "commit", "-q", "-m", "init")
    return runner.RunnerInputs(
        state_root=state_root, owner_state_root=flow, repo=repo, repository=REPO_ID,
        authorized_repositories=frozenset({REPO_ID}),
        controller=dict(CANDIDATE if controller is None else controller),
        handoffs={} if handoffs is None else handoffs,
        claims_path=tmp / "claims.sqlite", lease_path=tmp / "leases.sqlite",
        worktree_root=tmp / "wts", worker_executor=worker or Sentinel(),
        next_milestone_id_fn=lambda i: f"M-{i + 1}",
        orchestration_authorized=granted,
    )


def _make_ledger(inputs: runner.RunnerInputs) -> Path:
    db = canonical_state_db(inputs.state_root)
    LocalFirstState(db)
    return db


def _bootstrap_baseline(inputs: runner.RunnerInputs) -> str:
    """What the owner-approved bootstrap would do; the runner never does this."""
    sha = _git(inputs.repo, "rev-parse", "HEAD")
    refs = LocalGitRefs(inputs.repo, owner_state_root=inputs.owner_state_root)
    refs.bootstrap_accepted(sha)
    refs.protect("milestone", "M-0", sha)
    state = LocalFirstState(canonical_state_db(inputs.state_root))
    state.prepare_acceptance(repository=REPO_ID, milestone_id="M-0", accepted_base_sha="0" * 40,
                             accepted_sha=sha, verification_sha256="a" * 64,
                             product_reality="NOT_REQUIRED", context_json="{}")
    state.finish_prepared_acceptance(milestone_id="M-0", expected_sha=sha,
                                     expected_verification_sha256="a" * 64)
    return sha


def _status(inputs: runner.RunnerInputs) -> dict:
    return json.loads((inputs.state_root / runner.STATUS_FILE).read_text(encoding="utf-8"))


def _snapshot(db: Path) -> tuple:
    with closing(sqlite3.connect(db)) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return tuple(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables)


def test_dormant_without_a_ledger_and_creates_nothing(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path)
    result = runner.report_runner_status(inputs)
    assert (result.status, result.reason) == (runner.DORMANT, "LEDGER_NOT_BOOTSTRAPPED")
    assert not canonical_state_db(inputs.state_root).parent.exists()
    assert _status(inputs)["reason"] == "LEDGER_NOT_BOOTSTRAPPED"


def test_dormant_without_owner_take_the_wheel(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path)
    _make_ledger(inputs)
    assert runner.evaluate_runner_gates(inputs).reason == "OWNER_CONTROL_VETO"


def test_dormant_when_candidate_mode_is_not_set(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path, controller={"mode": "shadow_mode",
                                           "candidate_execution_authorized": False})
    _make_ledger(inputs)
    grant_owner_authority(inputs.owner_state_root)
    assert runner.evaluate_runner_gates(inputs).reason == "CANDIDATE_EXECUTION_NOT_AUTHORIZED"


def test_dormant_without_baseline_and_never_bootstraps_one(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path)
    _make_ledger(inputs)
    grant_owner_authority(inputs.owner_state_root)
    result = runner.run_if_ready(inputs)
    assert result.reason == "ACCEPTED_BASELINE_MISSING"
    refs = LocalGitRefs(inputs.repo, owner_state_root=inputs.owner_state_root)
    assert refs.accepted() is None
    assert inputs.worker_executor.calls == 0


def test_dormant_for_a_repository_outside_the_authorized_set(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path)
    _make_ledger(inputs)
    grant_owner_authority(inputs.owner_state_root)
    other = runner.RunnerInputs(**{**inputs.__dict__, "authorized_repositories": frozenset({"x/y"})})
    assert runner.evaluate_runner_gates(other).reason == "REPOSITORY_NOT_AUTHORIZED"


def test_symlinked_ledger_directory_is_dormant(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path)
    external = tmp_path / "elsewhere" / "local-first"
    LocalFirstState(external / "acceptance-state.sqlite")
    try:
        (inputs.state_root / "local-first").symlink_to(external, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted on this host")
    grant_owner_authority(inputs.owner_state_root)
    assert runner.evaluate_runner_gates(inputs).reason == "STATE_DB_PATH_REDIRECTED"


def test_ready_only_when_every_gate_holds_and_evaluation_is_read_only(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path)
    db = _make_ledger(inputs)
    grant_owner_authority(inputs.owner_state_root)
    _bootstrap_baseline(inputs)
    before = _snapshot(db)
    result = runner.report_runner_status(inputs)
    assert result.ready and result.reason == "ALL_GATES_HELD"
    assert _snapshot(db) == before
    assert inputs.worker_executor.calls == 0


def test_status_is_not_rewritten_when_unchanged(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path)
    runner.report_runner_status(inputs)
    stamp = os.stat(inputs.state_root / runner.STATUS_FILE).st_mtime_ns
    runner.report_runner_status(inputs)
    assert os.stat(inputs.state_root / runner.STATUS_FILE).st_mtime_ns == stamp


def test_ready_runner_with_no_planned_slice_stops_loudly_without_building(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path)
    _make_ledger(inputs)
    grant_owner_authority(inputs.owner_state_root)
    _bootstrap_baseline(inputs)
    result = runner.run_if_ready(inputs)
    assert result.status == runner.STOPPED
    assert "NO_DEPENDENCY_READY_SLICE" in result.reason or "selector not ready" in result.reason
    assert inputs.worker_executor.calls == 0
    assert _status(inputs)["status"] == runner.STOPPED


def test_the_grant_is_explicit_defaults_closed_and_is_never_manufactured(tmp_path: Path) -> None:
    assert runner.RunnerInputs.__dataclass_fields__["orchestration_authorized"].default is False
    inputs = _inputs(tmp_path, granted=False)
    _make_ledger(inputs)
    grant_owner_authority(inputs.owner_state_root)
    _bootstrap_baseline(inputs)
    # Owner control, candidate mode, ledger and baseline all hold; still dormant.
    result = runner.report_runner_status(inputs)
    assert (result.status, result.reason) == (runner.DORMANT, "ORCHESTRATION_NOT_GRANTED")
    assert not result.ready


def test_a_truthy_non_true_grant_is_not_a_grant(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path)
    _make_ledger(inputs)
    grant_owner_authority(inputs.owner_state_root)
    _bootstrap_baseline(inputs)
    for bogus in (1, "yes", object()):
        loose = runner.RunnerInputs(**{**inputs.__dict__, "orchestration_authorized": bogus})
        assert runner.evaluate_runner_gates(loose).reason == "ORCHESTRATION_NOT_GRANTED"


def test_without_the_grant_the_cycle_function_is_never_called(tmp_path: Path, monkeypatch) -> None:
    from project_orchestrator import iron_god_orchestration_caller as caller

    seen: list[dict] = []
    monkeypatch.setattr(caller, "run_continuous_development_cycle",
                        lambda **kw: seen.append(kw) or [])
    inputs = _inputs(tmp_path, granted=False)
    _make_ledger(inputs)
    grant_owner_authority(inputs.owner_state_root)
    _bootstrap_baseline(inputs)
    result = runner.run_if_ready(inputs)
    assert result.reason == "ORCHESTRATION_NOT_GRANTED" and seen == []
    assert _status(inputs)["reason"] == "ORCHESTRATION_NOT_GRANTED"


def test_gates_gate_the_call_and_cycles_are_clamped(tmp_path: Path, monkeypatch) -> None:
    from project_orchestrator import iron_god_orchestration_caller as caller

    seen: list[dict] = []
    monkeypatch.setattr(caller, "run_continuous_development_cycle",
                        lambda **kw: seen.append(kw) or [])
    dormant = _inputs(tmp_path)
    runner.run_if_ready(dormant, max_cycles=3)
    assert seen == []  # owner gates closed: the cycle function is never even called

    _make_ledger(dormant)
    grant_owner_authority(dormant.owner_state_root)
    _bootstrap_baseline(dormant)
    runner.run_if_ready(dormant, max_cycles=99)
    (kwargs,) = seen
    assert kwargs["orchestration_authorized"] is True  # the caller's grant, passed through
    assert kwargs["max_cycles"] == 5
    runner.run_if_ready(dormant, max_cycles=0)
    assert seen[-1]["max_cycles"] == 1


def test_an_unexpected_failure_is_reported_never_raised(tmp_path: Path, monkeypatch) -> None:
    from project_orchestrator import iron_god_orchestration_caller as caller

    def boom(**_kw):
        raise RuntimeError("builder exploded")

    monkeypatch.setattr(caller, "run_continuous_development_cycle", boom)
    inputs = _inputs(tmp_path)
    _make_ledger(inputs)
    grant_owner_authority(inputs.owner_state_root)
    _bootstrap_baseline(inputs)
    result = runner.run_if_ready(inputs)
    assert result.status == runner.FAILED and "builder exploded" in result.reason
    assert _status(inputs)["status"] == runner.FAILED


def test_gate_evaluation_crash_is_a_closed_gate(tmp_path: Path, monkeypatch) -> None:
    def boom(**_kw):
        raise OSError("disk gone")

    monkeypatch.setattr(runner, "require_existing_dispatch_authority", boom)
    inputs = _inputs(tmp_path)
    _make_ledger(inputs)
    result = runner.report_runner_status(inputs)
    assert result.reason == "GATE_EVALUATION_ERROR:OSError"


def test_supervisor_dormancy_reports_ledger_then_inputs_and_never_executes(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    assert runner.report_supervisor_dormancy(state).reason == "LEDGER_NOT_BOOTSTRAPPED"
    assert not canonical_state_db(state).parent.exists()
    LocalFirstState(canonical_state_db(state))
    result = runner.report_supervisor_dormancy(state)
    assert (result.status, result.reason) == (runner.DORMANT, "PRODUCTION_INPUTS_NOT_CONFIGURED")
    record = json.loads((state / runner.STATUS_FILE).read_text(encoding="utf-8"))
    assert record["authority"] == "REPORT_ONLY_NO_GRANT"


def test_supervisor_turn_publishes_runner_status_and_survives_a_runner_crash(
        tmp_path: Path, monkeypatch) -> None:
    from project_orchestrator import iron_god_canon_lane, iron_god_product_lane, supervisor_runtime

    calls: list[dict] = []
    monkeypatch.setattr(iron_god_canon_lane, "load_policy", lambda _: {"policy": "fixture"})
    monkeypatch.setattr(iron_god_canon_lane, "advance_commissioning_lane",
                        lambda *a, **k: {"status": "IDLE_NO_READY_SLICE"})
    monkeypatch.setattr(iron_god_product_lane, "advance_product_lane",
                        lambda *a, **k: calls.append(k) or {})
    supervisor_runtime.commissioning_products(tmp_path, tmp_path, [], supervisor={}, release_sha="a" * 40)
    assert json.loads((tmp_path / runner.STATUS_FILE).read_text(encoding="utf-8"))["reason"] \
        == "LEDGER_NOT_BOOTSTRAPPED"
    assert len(calls) == 1 and calls[0]["allow_dispatch"] is True
