"""Proves the real, in-place local_continuous_worker.py fix (2026-10-18,
owner directive 1): runnable_handoffs() and the repair-task builder
(queued_repair_handoffs()) now use the same trusted, repository-aware
REPOSITORY_SOURCE_ROOTS mapping already implemented in
accepted_event_dispatch_coordinator.py, instead of hard-coding "src/".

Loads the real, edited controller directly from its real, on-disk,
shared IronGodLocal path via importlib -- exercising the actual
deployed fix, not a disconnected copy. Every other proof test this
session uses this exact pattern for the same reason.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

CONTROLLER_PATH = Path(__file__).resolve().parents[1] / "scripts" / "iron_god_local" / "local_continuous_worker.py"

if str(CONTROLLER_PATH.parent) not in sys.path:
    sys.path.insert(0, str(CONTROLLER_PATH.parent))

DEFAULT_REPOSITORY = "test-proof-owner/test-proof-repo"
KE_CORE_REPOSITORY = "jweter/knowledge-engine-core"


@pytest.fixture()
def worker_module(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "controller_path_fix_proof_module", CONTROLLER_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    base = tmp_path / "base"
    base.mkdir()
    (base / "handoffs").mkdir()
    monkeypatch.setattr(module, "BASE", base)
    monkeypatch.setattr(module, "HANDOFF_DIR", base / "handoffs")
    monkeypatch.setattr(
        module, "CONTROLLER_STATE", base / "controller-handoff-state.json"
    )
    monkeypatch.setattr(module, "SLICE_LEASE_DB", base / "leases.sqlite")
    return module


def _write_controller_state(worker_module, *, slices: list[dict]) -> None:
    ledger = {
        "controller": "iron-god-handoff-v1",
        "mode": "shadow_state_only",
        "slices": slices,
    }
    worker_module.CONTROLLER_STATE.write_text(json.dumps(ledger), encoding="utf-8")


def _write_handoff(
    worker_module, *, slice_id: str, allowed_paths: list[str], repository: str
) -> None:
    packet = {
        "schema_version": 1,
        "slice_id": slice_id,
        "state": "ELIGIBLE",
        "worktree_name": slice_id.lower() + "-wt",
        "branch": "iron-god/" + slice_id.lower(),
        "exact_base_sha": "a" * 40,
        "objective": "proof objective",
        "allowed_paths": allowed_paths,
        "forbidden": [],
        "acceptance": [],
        "repository": repository,
    }
    (worker_module.HANDOFF_DIR / (slice_id + ".json")).write_text(
        json.dumps(packet), encoding="utf-8"
    )


def test_runnable_handoffs_default_src_layout_backward_compatible(worker_module):
    _write_controller_state(
        worker_module, slices=[{"id": "IG-DEFAULT", "state": "ELIGIBLE"}]
    )
    _write_handoff(
        worker_module,
        slice_id="IG-DEFAULT",
        allowed_paths=["src/proof.py", "tests/test_proof.py"],
        repository=DEFAULT_REPOSITORY,
    )
    tasks = worker_module.runnable_handoffs()
    assert len(tasks) == 1
    assert tasks[0]["source"] == "src/proof.py"
    assert tasks[0]["tests"] == "tests/test_proof.py"


def test_runnable_handoffs_knowledge_engine_core_layout(worker_module):
    _write_controller_state(
        worker_module, slices=[{"id": "IG-KE-CORE", "state": "ELIGIBLE"}]
    )
    _write_handoff(
        worker_module,
        slice_id="IG-KE-CORE",
        allowed_paths=[
            "knowledge_engine/hybrid_search.py",
            "tests/test_hybrid_search.py",
        ],
        repository=KE_CORE_REPOSITORY,
    )
    tasks = worker_module.runnable_handoffs()
    assert len(tasks) == 1
    assert tasks[0]["source"] == "knowledge_engine/hybrid_search.py"
    assert tasks[0]["tests"] == "tests/test_hybrid_search.py"


def test_runnable_handoffs_ke_core_rejects_wrong_src_prefix(worker_module):
    _write_controller_state(
        worker_module, slices=[{"id": "IG-KE-WRONG", "state": "ELIGIBLE"}]
    )
    _write_handoff(
        worker_module,
        slice_id="IG-KE-WRONG",
        allowed_paths=["src/hybrid_search.py", "tests/test_hybrid_search.py"],
        repository=KE_CORE_REPOSITORY,
    )
    with pytest.raises(RuntimeError, match="HANDOFF_PATH_SHAPE_UNSUPPORTED"):
        worker_module.runnable_handoffs()


def test_runnable_handoffs_rejects_symlink_escape(worker_module):
    _write_controller_state(
        worker_module, slices=[{"id": "IG-ESCAPE", "state": "ELIGIBLE"}]
    )
    _write_handoff(
        worker_module,
        slice_id="IG-ESCAPE",
        allowed_paths=["src/escaped.py", "tests/test_proof.py"],
        repository=DEFAULT_REPOSITORY,
    )
    work = worker_module.BASE / "ig-escape-wt"
    work.mkdir()
    outside = worker_module.BASE.parent / "outside-root"
    outside.mkdir()
    try:
        (work / "src").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("creating a symlink is not permitted in this environment")
    with pytest.raises(RuntimeError, match="HANDOFF_PATH_ESCAPES_WORKTREE"):
        worker_module.runnable_handoffs()


def test_queued_repair_handoffs_default_src_layout_backward_compatible(worker_module):
    _write_controller_state(
        worker_module, slices=[{"id": "IG-REPAIR-DEFAULT", "state": "ELIGIBLE"}]
    )
    _write_handoff(
        worker_module,
        slice_id="IG-REPAIR-DEFAULT",
        allowed_paths=["src/proof.py", "tests/test_proof.py"],
        repository=DEFAULT_REPOSITORY,
    )
    lease = worker_module.claim_slice_lease(
        slice_id="IG-REPAIR-DEFAULT",
        base_sha="a" * 40,
        owner_pid=1,
        ttl_seconds=1800,
        path=worker_module.SLICE_LEASE_DB,
        now=1_700_000_000.0,
    )
    worker_module.record_failure_and_queue_repair(
        parent_slice_id="IG-REPAIR-DEFAULT",
        attempt_id=lease["attempt_id"],
        generation=lease["generation"],
        failure_signature="sig-1",
        reproduce="pytest -q",
        assertion_trace="trace",
        sanitized_log="log",
        environment_fingerprint="env",
        candidate_head="b" * 40, finalize_base_sha="a" * 40,
        changed_paths=["src/proof.py"],
        suspected_root_cause="unknown",
        required_tests=["tests/test_proof.py"],
        path=worker_module.SLICE_LEASE_DB,
        now=1_700_000_000.0,
    )
    repairs = worker_module.queued_repair_handoffs(path=worker_module.SLICE_LEASE_DB)
    assert len(repairs) == 1
    assert repairs[0]["source"] == "src/proof.py"
    assert repairs[0]["tests"] == "tests/test_proof.py"
    assert repairs[0]["repair"] is True


def test_queued_repair_handoffs_knowledge_engine_core_layout(worker_module):
    _write_controller_state(
        worker_module, slices=[{"id": "IG-REPAIR-KE", "state": "ELIGIBLE"}]
    )
    _write_handoff(
        worker_module,
        slice_id="IG-REPAIR-KE",
        allowed_paths=[
            "knowledge_engine/hybrid_search.py",
            "tests/test_hybrid_search.py",
        ],
        repository=KE_CORE_REPOSITORY,
    )
    lease = worker_module.claim_slice_lease(
        slice_id="IG-REPAIR-KE",
        base_sha="a" * 40,
        owner_pid=1,
        ttl_seconds=1800,
        path=worker_module.SLICE_LEASE_DB,
        now=1_700_000_000.0,
    )
    worker_module.record_failure_and_queue_repair(
        parent_slice_id="IG-REPAIR-KE",
        attempt_id=lease["attempt_id"],
        generation=lease["generation"],
        failure_signature="sig-1",
        reproduce="pytest -q",
        assertion_trace="trace",
        sanitized_log="log",
        environment_fingerprint="env",
        candidate_head="b" * 40, finalize_base_sha="a" * 40,
        changed_paths=["knowledge_engine/hybrid_search.py"],
        suspected_root_cause="unknown",
        required_tests=["tests/test_hybrid_search.py"],
        path=worker_module.SLICE_LEASE_DB,
        now=1_700_000_000.0,
    )
    repairs = worker_module.queued_repair_handoffs(path=worker_module.SLICE_LEASE_DB)
    assert len(repairs) == 1
    assert repairs[0]["source"] == "knowledge_engine/hybrid_search.py"
    assert repairs[0]["tests"] == "tests/test_hybrid_search.py"
    assert repairs[0]["repair"] is True

def test_parent_repair_budget_survives_changing_signatures(worker_module):
    w=worker_module
    parent="IG-REPAIR-BOUND"
    current=parent
    for i in range(4):
        lease=w.claim_slice_lease(slice_id=current,base_sha="a"*40,owner_pid=1,
            ttl_seconds=1800,path=w.SLICE_LEASE_DB,now=1700000000.0)
        result=w.record_failure_and_queue_repair(parent_slice_id=parent,
            attempt_slice_id=current,attempt_id=lease["attempt_id"],generation=lease["generation"],
            failure_signature=f"distinct-{i}",reproduce="pytest -q",assertion_trace="trace",
            sanitized_log="log",environment_fingerprint="env",candidate_head="a"*40,
            changed_paths=["src/proof.py"],suspected_root_cause="unknown",
            required_tests=["tests/test_proof.py"],path=w.SLICE_LEASE_DB,now=1700000000.0)
        assert result["state"]==("REPAIR_QUEUED" if i<3 else "QUARANTINED")
        current=result["repair_id"]
    assert [r["state"] for r in w.repair_snapshot(w.SLICE_LEASE_DB)]==["FAILED"]*3+["QUARANTINED"]

@pytest.mark.parametrize("damage,reason", [
    ("missing", "REPAIR_HANDOFF_UNVERIFIED"),
    ("list", "REPAIR_HANDOFF_IDENTITY_INVALID"),
    ("identity", "REPAIR_HANDOFF_IDENTITY_INVALID"),
    ("scope", "REPAIR_PATH_SCOPE_INVALID"),
    ("tests", "REPAIR_TESTS_INVALID"),
    ("forbidden", "REPAIR_FORBIDDEN_INVALID"),
    ("base", "SLICE_BASE_SHA_INVALID"),
    ("json", "REPAIR_HANDOFF_UNVERIFIED"),
    ("quarantined", None),
    ("changed", "REPAIR_PATH_SCOPE_INVALID"),
])
def test_repair_queue_isolates_bad_parent_and_keeps_independent_work(worker_module, damage, reason):
    w = worker_module
    parents = ["IG-BAD", "IG-GOOD"]
    _write_controller_state(w, slices=[
        {"id": ident, "state": "ELIGIBLE"} for ident in [*parents, "IG-INDEPENDENT"]
    ])
    for ident in [*parents, "IG-INDEPENDENT"]:
        _write_handoff(w, slice_id=ident, allowed_paths=["src/proof.py", "tests/test_proof.py"],
                       repository=DEFAULT_REPOSITORY)
    for ident in parents:
        lease = w.claim_slice_lease(slice_id=ident, base_sha="a" * 40, owner_pid=1,
                                    ttl_seconds=1800, path=w.SLICE_LEASE_DB, now=1700000000.0)
        w.record_failure_and_queue_repair(
            parent_slice_id=ident, attempt_id=lease["attempt_id"], generation=lease["generation"],
            failure_signature="sig", reproduce="pytest -q", assertion_trace="trace",
            sanitized_log="log", environment_fingerprint="env", candidate_head="b" * 40, finalize_base_sha="a" * 40,
            changed_paths=["src/proof.py"], suspected_root_cause="unknown",
            required_tests=["tests/test_proof.py"], path=w.SLICE_LEASE_DB, now=1700000000.0)
    packet_path = w.HANDOFF_DIR / "IG-BAD.json"
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    if damage == "missing":
        packet_path.unlink()
    elif damage == "json":
        packet_path.write_text("{", encoding="utf-8")
    elif damage == "list":
        packet_path.write_text("[]", encoding="utf-8")
    elif damage in {"identity", "scope", "forbidden"}:
        key, value = {
            "identity": ("slice_id", "IG-OTHER"),
            "scope": ("allowed_paths", ["src/other.py", "tests/test_proof.py"]),
            "forbidden": ("forbidden", "not-a-list"),
        }[damage]
        packet[key] = value
        packet_path.write_text(json.dumps(packet), encoding="utf-8")
    else:
        db = w._lease_connect(w.SLICE_LEASE_DB)
        try:
            if damage == "tests":
                db.execute("UPDATE repair_slices SET required_tests_json='[1]' WHERE parent_slice_id='IG-BAD'")
            elif damage == "changed":
                db.execute("UPDATE repair_slices SET changed_paths_json='[{}]' WHERE parent_slice_id='IG-BAD'")
            elif damage == "quarantined":
                db.execute("UPDATE repair_slices SET state='QUARANTINED' WHERE parent_slice_id='IG-BAD'")
                packet_path.unlink()
            else:
                db.execute("UPDATE repair_slices SET candidate_head='invalid' WHERE parent_slice_id='IG-BAD'")
        finally:
            db.close()
    before = w.repair_snapshot(w.SLICE_LEASE_DB)
    assert [item["id"] for item in w.runnable_handoffs()] == ["IG-GOOD-R01", "IG-INDEPENDENT"]
    diagnostics = []
    queue = w.runnable_handoffs(repair_diagnostics=diagnostics)
    assert [item["id"] for item in queue] == ["IG-GOOD-R01", "IG-INDEPENDENT"]
    assert diagnostics == ([{"repair_id": "IG-BAD-R01", "parent_slice_id": "IG-BAD", "reason": reason}]
                           if reason else [])
    assert w.repair_snapshot(w.SLICE_LEASE_DB) == before
    assert w.repair_blocked_parents(w.SLICE_LEASE_DB) == set(parents)

    if damage == "missing":
        # Restoring the original handoff makes the same durable repair
        # eligible again without spending another attempt or reviving its parent.
        _write_handoff(w, slice_id="IG-BAD", allowed_paths=["src/proof.py", "tests/test_proof.py"],
                       repository=DEFAULT_REPOSITORY)
        diagnostics.clear()
        assert [item["id"] for item in w.runnable_handoffs(repair_diagnostics=diagnostics)] == [
            "IG-BAD-R01", "IG-GOOD-R01", "IG-INDEPENDENT"]
        assert diagnostics == []
        assert w.repair_snapshot(w.SLICE_LEASE_DB) == before


def test_repair_queue_database_failure_is_not_isolated(worker_module):
    w = worker_module
    w.SLICE_LEASE_DB.write_bytes(b"not a sqlite database")
    with pytest.raises(w.sqlite3.DatabaseError):
        w.queued_repair_handoffs(w.SLICE_LEASE_DB)

@pytest.mark.parametrize("blocked_write", ["repair_slices", "slice_outcomes", "slice_lease_events"])
def test_atomic_failure_routing_rolls_back_on_write_failure(worker_module, blocked_write):
    w = worker_module
    path = w.SLICE_LEASE_DB
    lease = w.claim_slice_lease(slice_id="IG-ATOMIC", base_sha="a" * 40, owner_pid=1,
                                ttl_seconds=1800, path=path, now=1700000000.0)
    args = dict(parent_slice_id="IG-ATOMIC", attempt_id=lease["attempt_id"],
                generation=lease["generation"], failure_signature="sig", reproduce="pytest",
                assertion_trace="trace", sanitized_log="log", environment_fingerprint="env",
                candidate_head="b" * 40, changed_paths=["src/proof.py"],
                suspected_root_cause="unknown", required_tests=["tests/test_proof.py"],
                finalize_base_sha="a" * 40, path=path, now=1700000001.0)
    db = w._lease_connect(path)
    try:
        when = " WHEN NEW.event_type='SLICE_RELEASED'" if blocked_write == "slice_lease_events" else ""
        db.execute(f"CREATE TRIGGER fail_route BEFORE INSERT ON {blocked_write}{when} "
                   "BEGIN SELECT RAISE(ABORT, 'injected route interruption'); END")
        with pytest.raises(w.sqlite3.IntegrityError, match="injected route interruption"):
            w.record_failure_and_queue_repair(**args)
        assert db.execute("SELECT COUNT(*) FROM repair_slices").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM failure_signatures").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM slice_outcomes").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM slice_leases").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM slice_lease_events").fetchone()[0] == 1
        db.execute("DROP TRIGGER fail_route")
        result = w.record_failure_and_queue_repair(**args)
        assert result["state"] == "REPAIR_QUEUED"
        assert db.execute("SELECT COUNT(*) FROM slice_leases").fetchone()[0] == 0
        outcome = db.execute("SELECT * FROM slice_outcomes").fetchone()
        assert outcome["state"] == "FAILED_ROUTED"
        assert json.loads(outcome["evidence_json"])["repair_id"] == result["repair_id"]
        assert w.record_failure_and_queue_repair(**args) == result
        assert db.execute("SELECT COUNT(*) FROM repair_slices").fetchone()[0] == 1
        assert db.execute("SELECT attempts FROM failure_signatures").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM slice_lease_events").fetchone()[0] == 4
        with pytest.raises(RuntimeError, match="FAILURE_ROUTE_IDENTITY_CONFLICT"):
            w.record_failure_and_queue_repair(**(args | {"sanitized_log": "different"}))
        assert db.execute("SELECT COUNT(*) FROM repair_slices").fetchone()[0] == 1
        db.execute("UPDATE repair_slices SET sanitized_log='changed after commit'")
        with pytest.raises(RuntimeError, match="FAILURE_ROUTE_IDENTITY_CONFLICT"):
            w.record_failure_and_queue_repair(**args)
    finally:
        db.close()

def test_atomic_failure_route_child_and_quarantine_keep_history(worker_module):
    w = worker_module
    path = w.SLICE_LEASE_DB
    parent = "IG-ROUTE"
    current = parent
    for i in range(4):
        lease = w.claim_slice_lease(slice_id=current, base_sha="a" * 40, owner_pid=1,
                                    ttl_seconds=1800, path=path, now=1700000000.0)
        args = dict(parent_slice_id=parent, attempt_slice_id=current,
                    attempt_id=lease["attempt_id"], generation=lease["generation"],
                    failure_signature=f"sig-{i}", reproduce="pytest", assertion_trace="trace",
                    sanitized_log="log", environment_fingerprint="env", candidate_head="b" * 40,
                    changed_paths=["src/proof.py"], suspected_root_cause="unknown",
                    required_tests=["tests/test_proof.py"], finalize_base_sha="a" * 40,
                    path=path, now=1700000001.0)
        result = w.record_failure_and_queue_repair(**args)
        assert result["state"] == ("REPAIR_QUEUED" if i < 3 else "QUARANTINED")
        assert w.record_failure_and_queue_repair(**args) == result
        current = result["repair_id"]
    assert [r["state"] for r in w.repair_snapshot(path)] == ["FAILED"] * 3 + ["QUARANTINED"]
    db = w._lease_connect(path)
    try:
        assert db.execute("SELECT COUNT(*) FROM slice_outcomes").fetchone()[0] == 4
        assert db.execute("SELECT COUNT(*) FROM slice_leases").fetchone()[0] == 0
    finally:
        db.close()


def test_atomic_failure_route_rejects_wrong_base_and_legacy_partial(worker_module):
    w = worker_module
    path = w.SLICE_LEASE_DB
    lease = w.claim_slice_lease(slice_id="IG-LEGACY", base_sha="a" * 40, owner_pid=1,
                                ttl_seconds=1800, path=path, now=1700000000.0)
    args = dict(parent_slice_id="IG-LEGACY", attempt_id=lease["attempt_id"],
                generation=lease["generation"], failure_signature="sig", reproduce="pytest",
                assertion_trace="trace", sanitized_log="log", environment_fingerprint="env",
                candidate_head="b" * 40, changed_paths=["src/proof.py"],
                suspected_root_cause="unknown", required_tests=["tests/test_proof.py"],
                path=path, now=1700000001.0)
    with pytest.raises(RuntimeError, match="FAILURE_ROUTE_BASE_MISMATCH"):
        w.record_failure_and_queue_repair(**args, finalize_base_sha="c" * 40)
    assert w.repair_snapshot(path) == []
    w.record_failure_and_queue_repair(**args)
    with pytest.raises(RuntimeError, match="LEGACY_PARTIAL_FAILURE_ROUTE_REQUIRES_RECONCILIATION"):
        w.record_failure_and_queue_repair(**args, finalize_base_sha="a" * 40)
    assert len(w.repair_snapshot(path)) == 1

@pytest.mark.parametrize("outcome_exists", [False, True])
def test_legacy_partial_route_reconciles_without_spending_retry(worker_module, outcome_exists):
    w = worker_module
    path = w.SLICE_LEASE_DB
    lease = w.claim_slice_lease(slice_id="IG-LEGACY", base_sha="a" * 40, owner_pid=12345,
                                ttl_seconds=10, path=path, now=100.0)
    args = dict(parent_slice_id="IG-LEGACY", attempt_id=lease["attempt_id"],
                generation=lease["generation"], failure_signature="sig", reproduce="pytest",
                assertion_trace="trace", sanitized_log="log", environment_fingerprint="env",
                candidate_head="b" * 40, changed_paths=["src/proof.py"],
                suspected_root_cause="unknown", required_tests=["tests/test_proof.py"],
                path=path, now=101.0)
    repair = w.record_failure_and_queue_repair(**args)
    if outcome_exists:
        w.record_slice_outcome(slice_id="IG-LEGACY", attempt_id=lease["attempt_id"],
                               generation=lease["generation"], base_sha="a" * 40,
                               candidate_sha="b" * 40, state="FAILED_ROUTED",
                               evidence={"repair_id": repair["repair_id"], "failure_signature": "sig"},
                               path=path, now=102.0)
    db = w._lease_connect(path)
    try:
        before = w.repair_snapshot(path)
        old_outcome = db.execute("SELECT * FROM slice_outcomes").fetchone()
        kwargs = dict(authorized_fn=lambda: True, pid_alive_fn=lambda pid: False, now=120.0)
        result = w.reconcile_legacy_failure_routes(path, **kwargs)
        assert result == [{"slice_id": "IG-LEGACY", "repair_id": repair["repair_id"],
                           "status": "LEGACY_FAILURE_RECONCILED"}]
        assert w.repair_snapshot(path) == before
        assert db.execute("SELECT attempts FROM failure_signatures").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM slice_leases").fetchone()[0] == 0
        outcome = db.execute("SELECT * FROM slice_outcomes").fetchone()
        assert outcome["state"] == "FAILED_ROUTED"
        assert json.loads(outcome["evidence_json"])["repair_id"] == repair["repair_id"]
        if old_outcome is not None:
            assert tuple(old_outcome) == tuple(outcome)
        assert w.reconcile_legacy_failure_routes(path, **kwargs) == []
        assert db.execute("SELECT COUNT(*) FROM slice_lease_events WHERE event_type='SLICE_RELEASED'").fetchone()[0] == 1
    finally:
        db.close()


def _legacy_fixture(w, ident):
    path = w.SLICE_LEASE_DB
    lease = w.claim_slice_lease(slice_id=ident, base_sha="a" * 40, owner_pid=12345,
                                ttl_seconds=10, path=path, now=100.0)
    return w.record_failure_and_queue_repair(
        parent_slice_id=ident, attempt_id=lease["attempt_id"], generation=lease["generation"],
        failure_signature="sig", reproduce="pytest", assertion_trace="trace",
        sanitized_log="log", environment_fingerprint="env", candidate_head="b" * 40,
        changed_paths=["src/proof.py"], suspected_root_cause="unknown",
        required_tests=["tests/test_proof.py"], path=path, now=101.0)


@pytest.mark.parametrize("now,alive,status", [
    (105.0, False, "LEGACY_LEASE_NOT_EXPIRED"),
    (120.0, True, "LEGACY_OWNER_UNVERIFIED"),
    (120.0, None, "LEGACY_OWNER_UNVERIFIED"),
])
def test_legacy_reconciliation_owner_proof(worker_module, now, alive, status):
    w = worker_module
    _legacy_fixture(w, "IG-OLD")
    path = w.SLICE_LEASE_DB
    assert w.reconcile_legacy_failure_routes(
        path, authorized_fn=lambda: True, pid_alive_fn=lambda pid: alive, now=now
    ) == [{"slice_id": "IG-OLD", "status": status}]
    db = w._lease_connect(path)
    try:
        assert db.execute("SELECT COUNT(*) FROM slice_leases").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM slice_outcomes").fetchone()[0] == 0
    finally:
        db.close()


def test_legacy_reconciliation_isolates_malformed_route(worker_module):
    w = worker_module
    _legacy_fixture(w, "IG-BAD")
    good = _legacy_fixture(w, "IG-GOOD")
    path = w.SLICE_LEASE_DB
    db = w._lease_connect(path)
    try:
        db.execute("UPDATE slice_lease_events SET occurred_at='invalid' "
                   "WHERE slice_id='IG-BAD' AND event_type='REPAIR_QUEUED'")
        result = w.reconcile_legacy_failure_routes(
            path, authorized_fn=lambda: True, pid_alive_fn=lambda pid: False, now=120.0)
        assert result == [
            {"slice_id": "IG-BAD", "status": "LEGACY_REPAIR_IDENTITY_CONFLICT"},
            {"slice_id": "IG-GOOD", "repair_id": good["repair_id"],
             "status": "LEGACY_FAILURE_RECONCILED"},
        ]
        assert db.execute("SELECT slice_id FROM slice_leases").fetchone()[0] == "IG-BAD"
    finally:
        db.close()


def test_legacy_reconciliation_atomic_rollback_and_owner_veto(worker_module):
    import sqlite3
    w = worker_module
    _legacy_fixture(w, "IG-OLD")
    path = w.SLICE_LEASE_DB
    db = w._lease_connect(path)
    try:
        gate = iter([True, False])
        with pytest.raises(RuntimeError, match="OWNER_OR_EXCLUSIVE_VETO"):
            w.reconcile_legacy_failure_routes(
                path, authorized_fn=lambda: next(gate), pid_alive_fn=lambda pid: False, now=120.0)
        db.execute("CREATE TRIGGER fail_release BEFORE INSERT ON slice_lease_events "
                   "WHEN NEW.event_type='SLICE_RELEASED' BEGIN SELECT RAISE(ABORT,'injected'); END")
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            w.reconcile_legacy_failure_routes(
                path, authorized_fn=lambda: True, pid_alive_fn=lambda pid: False, now=120.0)
        assert db.execute("SELECT COUNT(*) FROM slice_leases").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM slice_outcomes").fetchone()[0] == 0
        assert db.execute("SELECT attempts FROM failure_signatures").fetchone()[0] == 1
    finally:
        db.close()


@pytest.mark.parametrize("outcome_exists", [False, True])
def test_recovered_repair_dispatch_requires_settled_predecessor(worker_module, outcome_exists):
    w = worker_module
    path = w.SLICE_LEASE_DB
    parent = "IG-RECOVER"
    _write_controller_state(w, slices=[
        {"id": ident, "state": "ELIGIBLE"} for ident in [parent, "IG-INDEPENDENT"]
    ])
    for ident in [parent, "IG-INDEPENDENT"]:
        _write_handoff(w, slice_id=ident, allowed_paths=["src/proof.py", "tests/test_proof.py"],
                       repository=DEFAULT_REPOSITORY)
    repair = _legacy_fixture(w, parent)
    if outcome_exists:
        db = w._lease_connect(path)
        try:
            lease = db.execute("SELECT * FROM slice_leases WHERE slice_id=?", (parent,)).fetchone()
        finally:
            db.close()
        w.record_slice_outcome(slice_id=parent, attempt_id=lease["attempt_id"],
                               generation=lease["generation"], base_sha="a" * 40,
                               candidate_sha="b" * 40, state="FAILED_ROUTED",
                               evidence={"repair_id": repair["repair_id"], "failure_signature": "sig"},
                               path=path, now=102.0)
    before = w.repair_snapshot(path)
    diagnostics = []
    assert [task["id"] for task in w.runnable_handoffs(repair_diagnostics=diagnostics)] == [
        "IG-INDEPENDENT"]
    assert diagnostics[0]["reason"] == "REPAIR_LINEAGE_LEASE_UNSETTLED"
    assert w.reconcile_legacy_failure_routes(
        path, authorized_fn=lambda: True, pid_alive_fn=lambda pid: True, now=120.0
    )[0]["status"] == "LEGACY_OWNER_UNVERIFIED"
    assert [task["id"] for task in w.runnable_handoffs()] == ["IG-INDEPENDENT"]
    assert w.reconcile_legacy_failure_routes(
        path, authorized_fn=lambda: True, pid_alive_fn=lambda pid: False, now=120.0
    )[0]["status"] == "LEGACY_FAILURE_RECONCILED"
    for _ in range(2):
        assert [task["id"] for task in w.runnable_handoffs()] == [
            repair["repair_id"], "IG-INDEPENDENT"]
    assert w.repair_snapshot(path) == before
    db = w._lease_connect(path)
    try:
        assert db.execute("SELECT attempts FROM failure_signatures").fetchone()[0] == 1
        db.execute("DELETE FROM slice_lease_events WHERE event_type='SLICE_RELEASED'")
        assert [task["id"] for task in w.runnable_handoffs()] == ["IG-INDEPENDENT"]
    finally:
        db.close()
