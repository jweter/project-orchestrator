"""Q1.1 production binding: the supervisor supplies the durable store to the
legacy product lane only when a valid one exists, and never creates one."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from project_orchestrator import iron_god_local_first_binding as binding
from project_orchestrator import supervisor_runtime
from project_orchestrator.local_first_state import LocalFirstState


def _status(state: Path) -> dict:
    return json.loads((state / binding.STATUS_FILE).read_text(encoding="utf-8"))


def _make_store(state: Path) -> Path:
    db = binding.canonical_state_db(state)
    LocalFirstState(db)
    return db


def test_absent_store_is_unbound_and_nothing_is_created(tmp_path: Path) -> None:
    assert binding.bind_for_lane(tmp_path) == {}
    assert _status(tmp_path)["status"] == binding.ABSENT
    # Creation belongs to the owner-authorised bootstrap, never to the binding.
    assert not binding.canonical_state_db(tmp_path).parent.exists()


def test_admitted_store_binds_read_only_evidence_and_nothing_else(tmp_path: Path) -> None:
    db = _make_store(tmp_path)
    kwargs = binding.bind_for_lane(tmp_path)
    assert set(kwargs) == {"publication_state", "publication_observer"}
    assert isinstance(kwargs["publication_state"], LocalFirstState)
    assert kwargs["publication_state"].path == db
    record = _status(tmp_path)
    assert record["status"] == binding.BOUND
    assert record["authority"] == "READ_ONLY_EVIDENCE_NO_EXECUTION_RIGHT"


def test_binding_does_not_mutate_the_ledger(tmp_path: Path) -> None:
    db = _make_store(tmp_path)

    def snapshot() -> tuple:
        with closing(sqlite3.connect(db)) as conn:
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            counts = [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables]
            return conn.execute("PRAGMA user_version").fetchone()[0], tables, counts

    before = snapshot()
    binding.bind_for_lane(tmp_path)
    binding.bind_for_lane(tmp_path)
    assert snapshot() == before


def test_unchanged_status_is_not_rewritten(tmp_path: Path) -> None:
    _make_store(tmp_path)
    binding.bind_for_lane(tmp_path)
    stamp = os.stat(tmp_path / binding.STATUS_FILE).st_mtime_ns
    binding.bind_for_lane(tmp_path)
    assert os.stat(tmp_path / binding.STATUS_FILE).st_mtime_ns == stamp


def test_wrong_schema_is_rejected(tmp_path: Path) -> None:
    db = binding.canonical_state_db(tmp_path)
    db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE milestones (milestone_id TEXT)")
        conn.commit()
    assert binding.bind_for_lane(tmp_path) == {}
    assert _status(tmp_path)["status"] == binding.REJECTED


def test_old_schema_version_is_never_migrated_by_the_binding(tmp_path: Path) -> None:
    db = _make_store(tmp_path)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    assert binding.bind_for_lane(tmp_path) == {}
    assert _status(tmp_path)["reason"] == "ACCEPTANCE_STATE_SCHEMA_UNVERIFIED"
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1


def test_garbage_file_is_rejected(tmp_path: Path) -> None:
    db = binding.canonical_state_db(tmp_path)
    db.parent.mkdir(parents=True)
    db.write_bytes(b"this is not a database" * 50)
    assert binding.bind_for_lane(tmp_path) == {}
    assert _status(tmp_path)["status"] == binding.REJECTED


def test_symlinked_store_is_rejected(tmp_path: Path) -> None:
    real = tmp_path / "elsewhere" / "state.sqlite"
    LocalFirstState(real)
    link = binding.canonical_state_db(tmp_path)
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted on this host")
    assert binding.bind_for_lane(tmp_path) == {}
    assert _status(tmp_path)["reason"] == "STATE_DB_PATH_REDIRECTED"


def test_symlinked_ledger_directory_is_rejected(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    external = tmp_path / "other-state" / "local-first"
    LocalFirstState(external / "acceptance-state.sqlite")
    try:
        (state / "local-first").symlink_to(external, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted on this host")
    assert binding.bind_for_lane(state) == {}
    assert _status(state)["reason"] == "STATE_DB_PATH_REDIRECTED"


@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows-only")
def test_junctioned_ledger_directory_is_rejected(tmp_path: Path) -> None:
    import subprocess

    state = tmp_path / "state"
    state.mkdir()
    external = tmp_path / "other-state" / "local-first"
    LocalFirstState(external / "acceptance-state.sqlite")
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(state / "local-first"), str(external)],
                          capture_output=True, text=True)
    if made.returncode != 0:
        pytest.skip("junction creation unavailable")
    assert binding.bind_for_lane(state) == {}
    assert _status(state)["reason"] == "STATE_DB_PATH_REDIRECTED"


def test_unwritable_state_root_never_raises(tmp_path: Path) -> None:
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")
    assert binding.bind_for_lane(blocker) == {}


def test_open_failure_fails_closed_to_unbound(tmp_path: Path, monkeypatch) -> None:
    _make_store(tmp_path)

    def boom(_path):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(binding, "LocalFirstState", boom)
    assert binding.bind_for_lane(tmp_path) == {}
    assert _status(tmp_path)["reason"] == "STATE_DB_OPEN_FAILED:OperationalError"


@pytest.fixture
def lane_calls(tmp_path: Path, monkeypatch) -> list[dict]:
    from project_orchestrator import iron_god_canon_lane, iron_god_product_lane

    calls: list[dict] = []
    monkeypatch.setattr(iron_god_canon_lane, "load_policy", lambda _: {"policy": "fixture"})
    monkeypatch.setattr(iron_god_canon_lane, "advance_commissioning_lane",
                        lambda *a, **k: {"status": "IDLE_NO_READY_SLICE"})
    monkeypatch.setattr(iron_god_product_lane, "advance_product_lane",
                        lambda *a, **k: calls.append(k) or {})
    return calls


def test_supervisor_passes_no_binding_before_the_store_exists(tmp_path: Path, lane_calls) -> None:
    supervisor_runtime.commissioning_products(
        tmp_path, tmp_path, [], supervisor={}, release_sha="a" * 40)
    (kwargs,) = lane_calls
    assert "publication_state" not in kwargs and "publication_observer" not in kwargs
    assert kwargs["allow_dispatch"] is True


def test_supervisor_binds_automatically_once_the_store_appears(tmp_path: Path, lane_calls) -> None:
    supervisor_runtime.commissioning_products(
        tmp_path, tmp_path, [], supervisor={}, release_sha="a" * 40)
    _make_store(tmp_path)
    supervisor_runtime.commissioning_products(
        tmp_path, tmp_path, [], supervisor={}, release_sha="a" * 40)
    first, second = lane_calls
    assert "publication_state" not in first
    assert isinstance(second["publication_state"], LocalFirstState)
    assert second["publication_observer"] is not None


def test_a_binding_crash_cannot_stop_the_product_lane(tmp_path: Path, lane_calls, monkeypatch) -> None:
    def explode(_root):
        raise RuntimeError("binding bug")

    monkeypatch.setattr(binding, "discover_publication_binding", explode)
    supervisor_runtime.commissioning_products(
        tmp_path, tmp_path, [], supervisor={}, release_sha="a" * 40)
    (kwargs,) = lane_calls
    assert "publication_state" not in kwargs
    assert _status(tmp_path)["reason"] == "BINDING_ERROR:RuntimeError"


def test_generation_drain_harvests_without_dispatching_new_product_work(tmp_path: Path, lane_calls) -> None:
    supervisor_runtime.commissioning_products(
        tmp_path, tmp_path, [], supervisor={}, release_sha="a" * 40, draining=True)
    (kwargs,) = lane_calls
    assert kwargs["allow_dispatch"] is False
    assert kwargs["draining"] is True
