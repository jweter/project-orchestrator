from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from project_orchestrator import iron_god_coding_slots as coding
from project_orchestrator import iron_god_product_slots as slots
from project_orchestrator.runtime_leases import RuntimeLeasePool
from project_orchestrator.state_io import atomic_json

OWNER = SimpleNamespace(permitted=True, generation=3, supervisor_instance_id="fixture")


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "lane"
    pool = RuntimeLeasePool({coding.RUNTIME: 19}, tmp_path / "runtime-leases.json",
                            fingerprint=lambda pid: f"fixture:{pid}", pid_alive=lambda _: True)
    def row(n, *, repo="jweter/Project-Everward", paths=None):
        pid = f"packet-{n:02d}"
        lease = pool.acquire(coding.RUNTIME, coding.worker_id(pid), owner_pid=os.getpid())
        return {"packet_id": pid, "repository": repo, "base_sha": "a"*40, "branch": f"iron-god/{pid}",
                "worktree": str(tmp_path / pid), "development_slot": True, "lease_worker_id": lease.worker_id,
                "lease_id": lease.lease_id, "reserved_paths": paths or [f"pkg/module_{n}.py", f"tests/test_{n}.py"],
                "launch_state": "SPAWN_UNCONFIRMED", "slot_proof": {"generation": 3,
                    "supervisor_instance_id": "fixture", "release_sha": "b"*40}}
    def reserve(item, limit=19, authority=lambda: OWNER):
        return coding.reserve(root, item, pool, limit=limit, supervisor_pid=os.getpid(), authority=authority)
    return root, pool, row, reserve


def test_nineteen_distinct_coding_claims_share_existing_lease_pool(world):
    root, pool, row, reserve = world
    items = []
    for n in range(19):
        item = row(n)
        reserve(item)
        items.append(coding.confirm(root, item, {"pid": 100+n, "host": "fixture", "process_start_fingerprint": str(n)}))
    assert len(coding.records(root)) == 19 and pool.running(coding.RUNTIME) == 19
    with pytest.raises(RuntimeError, match="RUNTIME_SATURATED"):
        row(19)
    first = items[0]
    head = "c"*40
    slots.mark_verification_ready(root, {**first, "development_slot": {"lease_id": first["lease_id"]}}, head, 100)
    moved = coding.move_to_verification(root, first, pool, authority=lambda: OWNER, exact_git=lambda r,h: r == first and h == head)
    assert len(coding.records(root)) == 18 and len(slots.verification_slots(root)) == 1
    assert pool.running(coding.RUNTIME) == 18
    replacement = row(19)
    with pytest.raises(ValueError, match="SLOTS_OCCUPIED"):
        reserve(replacement)
    pool.release(replacement["lease_worker_id"], replacement["lease_id"])
    replacement = pool.acquire(coding.RUNTIME, first["lease_worker_id"], owner_pid=os.getpid())
    assert coding.release_moved(root, moved, pool) is False
    assert pool.assert_fence(replacement.worker_id, replacement.lease_id) == replacement


@pytest.mark.parametrize("mode", ["same_path", "case_path", "directory", "other_repo", "legacy", "wrong_lease", "revoked", "verification", "bad_path"])
def test_reservation_scope_and_ownership(world, mode):
    root, pool, row, reserve = world
    first = row(1, paths=["pkg/module.py"])
    if mode == "legacy":
        atomic_json(root / "active.json", first)
    elif mode == "verification":
        atomic_json(root / "verifying" / "packet-01.json", first)
    else:
        reserve(first)
    path = {"case_path": "PKG/MODULE.PY", "directory": "pkg", "bad_path": "pkg/../module.py"}.get(mode, "pkg/module.py")
    second = row(2, repo="jweter/VoiceStudio" if mode == "other_repo" else first["repository"], paths=[path])
    if mode == "wrong_lease":
        second["lease_id"] = first["lease_id"]
    if mode == "other_repo":
        reserve(second)
        assert len(coding.records(root)) == 2
        return
    with pytest.raises((ValueError, RuntimeError)):
        reserve(second, authority=lambda: SimpleNamespace(permitted=False) if mode == "revoked" else OWNER)
    assert not coding.path_for(root, second["packet_id"]).exists()


def test_mismatched_worker_receipt_cannot_move_or_release(world):
    root, pool, row, reserve = world
    first = row(1)
    reserve(first)
    worker = {"pid": 100, "host": "fixture", "process_start_fingerprint": "start"}
    confirmed = coding.confirm(root, first, worker)
    slots.mark_verification_ready(root, {**first, "development_slot": {"lease_id": first["lease_id"]}}, "c"*40, 999)
    with pytest.raises(ValueError, match="RECEIPT_MISMATCH"):
        coding.move_to_verification(root, confirmed, pool, authority=lambda: OWNER, exact_git=lambda *_: True)
    assert pool.running(coding.RUNTIME) == 1 and coding.path_for(root, first["packet_id"]).exists()


def test_packet_bound_worker_lookup_and_worktree_retention(world):
    root, pool, row, reserve = world
    first, second = row(1), row(2)
    reserve(first)
    reserve(second)
    def packet(item):
        return {**item, "development_slot": {**item["slot_proof"], "lease_id": item["lease_id"],
                "lease_worker_id": item["lease_worker_id"], "reserved_paths": item["reserved_paths"]}}
    bound = packet(first)
    assert slots.worker_reservation(root, bound) == first
    assert slots.coding_count(root) == slots.active_count(root) == 2
    assert slots.owns_worktree(root, first["packet_id"]) and slots.owns_worktree(root, second["packet_id"])
    assert slots.worker_reservation(root, {**bound, "development_slot": {**bound["development_slot"],
        "lease_worker_id": second["lease_worker_id"]}}) is None
    assert slots.worker_reservation(root, {**bound, "development_slot": {**bound["development_slot"],
        "lease_id": second["lease_id"]}}) is None
    confirmed = coding.confirm(root, first, {"pid": 101, "host": "fixture", "process_start_fingerprint": "first"})
    slots.mark_verification_ready(root, bound, "c"*40, 101)
    moved = coding.move_to_verification(root, confirmed, pool, authority=lambda: OWNER, exact_git=lambda *_: True)
    assert slots.worker_reservation(root, bound) == moved
    assert slots.coding_count(root) == 1 and slots.active_count(root) == 2
    assert slots.owns_worktree(root, first["packet_id"])


def test_default_runtime_capacity_is_not_overridden_by_slots(world):
    from project_orchestrator.runtime_leases import DEFAULT_RUNTIME_CAPACITIES
    root, _, _, _ = world
    pool = RuntimeLeasePool(DEFAULT_RUNTIME_CAPACITIES, root / "default-leases.json",
                            fingerprint=lambda _: "fixture", pid_alive=lambda _: True)
    pool.acquire(coding.RUNTIME, coding.worker_id("first"), owner_pid=os.getpid())
    with pytest.raises(RuntimeError, match="RUNTIME_SATURATED"):
        pool.acquire(coding.RUNTIME, coding.worker_id("second"), owner_pid=os.getpid())


def test_move_releases_lease_only_after_durable_phase_change(world, monkeypatch):
    root, pool, row, reserve = world
    item = row(1)
    reserve(item)
    confirmed = coding.confirm(root, item, {"pid": 101, "host": "fixture", "process_start_fingerprint": "first"})
    slots.mark_verification_ready(root, {**item, "development_slot": {"lease_id": item["lease_id"]}}, "c"*40, 101)
    with monkeypatch.context() as patch:
        def unavailable(*_):
            raise OSError("fixture lease store unavailable")
        patch.setattr(pool, "release", unavailable)
        with pytest.raises(OSError, match="lease store unavailable"):
            coding.move_to_verification(root, confirmed, pool, authority=lambda: OWNER, exact_git=lambda *_: True)
    assert pool.running(coding.RUNTIME) == 1 and not coding.path_for(root, item["packet_id"]).exists()
    moved = slots.verification_slots(root)[0][1]
    assert coding.release_moved(root, moved, pool) is True
    assert pool.running(coding.RUNTIME) == 0
    assert coding.release_moved(root, moved, pool) is False


def test_multiple_commit_receipts_wake_once_each(world):
    from project_orchestrator.iron_god_resident_wake import ProductCommitHint
    root, pool, row, reserve = world
    state = root.parent
    actual = state / "iron-god-products"
    first, second = row(1), row(2)
    for item in (first, second):
        coding.reserve(actual, item, pool, limit=19, supervisor_pid=os.getpid(), authority=lambda: OWNER)
        coding.confirm(actual, item, {"pid": 101 if item is first else 102, "host": "fixture", "process_start_fingerprint": item["packet_id"]})
    hint = ProductCommitHint()
    assert not hint(state)
    slots.mark_verification_ready(actual, {**first, "development_slot": {"lease_id": first["lease_id"]}}, "c"*40, 101)
    assert hint(state) and not hint(state)
    slots.mark_verification_ready(actual, {**second, "development_slot": {"lease_id": second["lease_id"]}}, "d"*40, 102)
    assert hint(state) and not hint(state)
    assert len(slots.pending_verification_identities(actual)) == 2


@pytest.mark.parametrize("first_coder", [True, False])
def test_parallel_coding_excludes_legacy_model_cohort_under_shared_lease_lock(tmp_path, first_coder):
    from project_orchestrator.runtime_leases import RuntimeLeasePool
    caps = {coding.RUNTIME: 19, "native-windows": 6}
    path = tmp_path / "leases.json"
    first, second = (coding.worker_id("packet"), "legacy") if first_coder else ("legacy", coding.worker_id("packet"))
    pool = RuntimeLeasePool(caps, path)
    lease = pool.acquire(coding.RUNTIME, first)
    other = RuntimeLeasePool(caps, path)
    with pytest.raises(RuntimeError, match="RUNTIME_OLLAMA_COHORT_CONFLICT"):
        other.acquire(coding.RUNTIME, second)
    if first_coder:
        with pytest.raises(RuntimeError, match="RUNTIME_OLLAMA_COHORT_CONFLICT"):
            other.acquire_worker("native-windows", "legacy-builder", (coding.RUNTIME,))
    assert pool.running(coding.RUNTIME) == 1
    assert pool.release(first, lease.lease_id)
    other.acquire(coding.RUNTIME, second)


@pytest.mark.parametrize("alias", ["branch_case", "worktree_dot_segment", "worktree_case"])
def test_parallel_claim_rejects_equivalent_branch_or_worktree_identity(world, alias):
    root, pool, row, reserve = world
    first = row(1)
    reserve(first)
    # Distinct file scopes do not make an alias of a held worktree or ref safe.
    second = row(2)
    if alias == "branch_case":
        second["branch"] = first["branch"].upper()
    elif alias == "worktree_dot_segment":
        from pathlib import Path
        worktree = Path(first["worktree"])
        worktree.mkdir(parents=True)
        (worktree / "nested").mkdir()
        second["worktree"] = str(worktree / "nested" / "..")
        second["repository"] = "jweter/VoiceStudio"
    else:
        from pathlib import Path
        worktree = Path(first["worktree"])
        second["worktree"] = str(worktree.with_name(worktree.name.upper()))
        second["repository"] = "jweter/VoiceStudio"
    expected = "CODING_SCOPE_ALREADY_HELD" if alias == "branch_case" else "CODING_RESERVATION_ALREADY_HELD"
    with pytest.raises(ValueError, match=expected):
        reserve(second)
    assert coding.records(root) == [(coding.path_for(root, first["packet_id"]), first)]
    assert pool.assert_fence(first["lease_worker_id"], first["lease_id"]).lease_id == first["lease_id"]
    assert not coding.path_for(root, second["packet_id"]).exists()
    # The caller still owns its exact pre-admission lease and may release it.
    assert pool.release(second["lease_worker_id"], second["lease_id"])
    assert pool.running(coding.RUNTIME) == 1


@pytest.mark.parametrize("permitted", [False, True])
def test_invalid_parallel_capacity_does_not_skip_worker_reconciliation(tmp_path, monkeypatch, permitted):
    from project_orchestrator import iron_god_product_lane as lane

    events = []
    pool = SimpleNamespace(snapshot=lambda: {"capacities": {}, "leases": []})

    def reconcile_coding(*args, **kwargs):
        events.append(("coding", kwargs["permitted"]))
        return []

    def reconcile_verification(*args, **kwargs):
        events.append(("verification", kwargs["permitted"]))
        return [], []

    def forbidden_spawn(*args, **kwargs):
        pytest.fail("Unverified capacity must not admit a worker")

    monkeypatch.setattr(lane, "reconcile_coding_slots", reconcile_coding)
    monkeypatch.setattr(lane, "reconcile_verification_slots", reconcile_verification)
    monkeypatch.setattr(lane, "external_native_turn", lambda *args, **kwargs: None)
    monkeypatch.setattr(lane.checkpoints, "advance", lambda *args, **kwargs: [])
    monkeypatch.setattr(lane.checkpoints, "advance_resumes", lambda *args, **kwargs: [])
    monkeypatch.setattr(lane, "advance_publications", lambda *args, **kwargs: [])
    monkeypatch.setattr(lane.engine_temp, "configure", lambda *_: None)
    monkeypatch.setattr(lane, "_report", lambda _lane, payload: payload)
    result = lane.advance_product_lane(
        tmp_path / "state", tmp_path / "release", supervisor={}, release_sha="b" * 40,
        allow_dispatch=True, decide=lambda: SimpleNamespace(permitted=permitted, reasons=()),
        spawn=forbidden_spawn, lease_pool=pool, github=object(), gates=lambda *_: None,
        policy={"portfolio_rotation": {"enabled": True, "planning": "backlog",
                                      "development_slots": 19, "parallel_coding": True}},
    )
    assert events == [("coding", permitted), ("verification", permitted)]
    assert result["status"] == (
        "CODING_RUNTIME_CAPACITY_UNVERIFIED" if permitted else "WAITING_FOR_OWNER_AUTHORITY"
    )
