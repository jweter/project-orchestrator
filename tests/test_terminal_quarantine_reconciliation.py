import hashlib
import json

import pytest
from datetime import UTC, datetime

from project_orchestrator import recovery_manager
from project_orchestrator.recovery_manager import terminalize_abandoned_preclaim_quarantines
from project_orchestrator.grant_issuance import conflicting_nonterminal_grant
from tests.owner_authority import grant_owner_authority, revoke_owner_authority


def _write(path, grants):
    path.write_text(json.dumps({"schema_version": 1, "grants": grants}), encoding="utf-8")


def _conflicts(_left, _right):
    return True


def test_preclaim_abandoned_quarantine_becomes_non_owning(tmp_path):
    # Terminalization requires live, acknowledged owner authority.
    grant_owner_authority(tmp_path)
    lifecycle = tmp_path / "hands-off-grant-lifecycle.json"
    _write(lifecycle, {"g": {
        "state": "ABANDONED",
        "recovery_state": "QUARANTINED",
        "result_status": "BUILDER_EXITED_WITHOUT_CLAIM:1",
        "authorized_repositories": ["o/r"],
        "execution_slice": {"repository": "o/r", "slice_id": "s"},
    }})
    out = terminalize_abandoned_preclaim_quarantines(
        tmp_path, datetime(2026, 1, 1, tzinfo=UTC)
    )
    assert out == {"g": "TERMINALIZED_PRECLAIM_NO_PRODUCT_WORK"}
    saved = json.loads(lifecycle.read_text())["grants"]["g"]
    assert saved["state"] == "ABANDONED"
    assert saved["recovery_state"] == "RECOVERED"
    assert saved["recovery_result"] == "TERMINAL_PRECLAIM_NO_PRODUCT_WORK"
    assert conflicting_nonterminal_grant(
        tmp_path, "o/r", {"repository": "o/r"}, _conflicts
    ) is None


def test_preserved_dirty_quarantine_stays_owning(tmp_path):
    # Terminalization requires live, acknowledged owner authority.
    grant_owner_authority(tmp_path)
    lifecycle = tmp_path / "hands-off-grant-lifecycle.json"
    _write(lifecycle, {"g": {
        "state": "ABANDONED",
        "recovery_state": "QUARANTINED",
        "result_status": "CLAIM_LEASE_EXPIRED_WORKER_DEAD",
        "repository": "o/r",
        "branch": "actor/recovery",
        "preserved_work_evidence": {"capture_status": "CAPTURED"},
        "authorized_repositories": ["o/r"],
        "execution_slice": {"repository": "o/r", "slice_id": "s"},
    }})
    assert terminalize_abandoned_preclaim_quarantines(tmp_path) == {}
    saved = json.loads(lifecycle.read_text())["grants"]["g"]
    assert saved["recovery_state"] == "QUARANTINED"
    assert conflicting_nonterminal_grant(
        tmp_path, "o/r", {"repository": "o/r"}, _conflicts
    )["grant_id"] == "g"


def test_ambiguous_preclaim_with_branch_is_not_released(tmp_path):
    # Terminalization requires live, acknowledged owner authority.
    grant_owner_authority(tmp_path)
    lifecycle = tmp_path / "hands-off-grant-lifecycle.json"
    _write(lifecycle, {"g": {
        "state": "ABANDONED",
        "recovery_state": "QUARANTINED",
        "result_status": "BUILDER_EXITED_WITHOUT_CLAIM:1",
        "branch": "actor/unexpected",
        "authorized_repositories": ["o/r"],
        "execution_slice": {"repository": "o/r", "slice_id": "s"},
    }})
    out = terminalize_abandoned_preclaim_quarantines(tmp_path)
    assert out == {"g": "PRESERVED_OR_AMBIGUOUS_QUARANTINE"}
    assert json.loads(lifecycle.read_text())["grants"]["g"]["recovery_state"] == "QUARANTINED"


def _preserved_record(diff_text: str):
    payload = diff_text.encode("utf-8")
    return {
        "state": "ABANDONED",
        "recovery_state": "QUARANTINED",
        "result_status": "CLAIM_LEASE_EXPIRED_WORKER_DEAD",
        "repository": "jweter/test-repo",
        "base_sha": "a" * 40,
        "preserved_work_revalidation": "PRESERVED_WORK_EXACT",
        "preserved_work_evidence": {
            "capture_status": "CAPTURED",
            "diff_sha256": hashlib.sha256(payload).hexdigest(),
            "diff_bytes": len(payload),
            "changed_paths": ["file.py"],
            "status_porcelain": " M file.py\n",
            "untracked": [],
        },
        "authorized_repositories": ["jweter/test-repo"],
        "execution_slice": {"repository": "jweter/test-repo", "slice_id": "s"},
    }


@pytest.mark.parametrize("death_status", [
    "CLAIM_LEASE_EXPIRED_WORKER_DEAD", "CLAIM_WORKER_DEAD_FAST_RECOVERY",
    "CLAIM_LEASE_QUARANTINE_WORKER_DEAD",
])
def test_durable_remote_preservation_releases_old_ownership(tmp_path, monkeypatch, death_status):
    # Terminalization requires live, acknowledged owner authority.
    grant_owner_authority(tmp_path)
    lifecycle = tmp_path / "hands-off-grant-lifecycle.json"
    diff_text = "diff --git a/file.py b/file.py\n+preserved\n"
    _write(lifecycle, {"g": {**_preserved_record(diff_text), "result_status": death_status}})
    repo = tmp_path / "repo"
    repo.mkdir()
    commit = "b" * 40

    def fake_git(_repo, *args):
        if args == ("remote", "get-url", "origin"):
            return "https://github.com/jweter/test-repo.git\n"
        if args == ("check-ref-format", "refs/heads/recovery/quarantine-test"):
            return ""
        if args == ("ls-remote", "--exit-code", "--heads", "origin", "refs/heads/recovery/quarantine-test"):
            return commit + "\trefs/heads/recovery/quarantine-test\n"
        if args == ("rev-parse", f"{commit}^{{commit}}"):
            return commit + "\n"
        if args == ("rev-parse", "origin/recovery/quarantine-test"):
            return commit + "\n"
        if args == ("merge-base", "--is-ancestor", "a" * 40, commit):
            return ""
        if args == ("diff", "--binary", "a" * 40, commit):
            return diff_text
        if args == ("diff", "--name-only", "a" * 40, commit):
            return "file.py\n"
        raise AssertionError(args)

    monkeypatch.setattr(recovery_manager, "_git_text", fake_git)
    proof = {
        "repository_path": str(repo),
        "commit_sha": commit,
        "remote_ref": "origin/recovery/quarantine-test",
    }
    out = terminalize_abandoned_preclaim_quarantines(
        tmp_path,
        datetime(2026, 1, 1, tzinfo=UTC),
        {"g": proof},
    )
    assert out == {"g": "TERMINALIZED_DURABLY_PRESERVED_WORK"}
    saved = json.loads(lifecycle.read_text())["grants"]["g"]
    assert saved["recovery_state"] == "RECOVERED"
    assert saved["preserved_recovery_commit"] == commit
    assert saved["preserved_recovery_ref"] == "origin/recovery/quarantine-test"
    assert conflicting_nonterminal_grant(
        tmp_path, "jweter/test-repo", {"repository": "jweter/test-repo"}, _conflicts
    ) is None


def test_bad_preservation_proof_is_atomic_and_keeps_quarantine(tmp_path, monkeypatch):
    # Terminalization requires live, acknowledged owner authority.
    grant_owner_authority(tmp_path)
    lifecycle = tmp_path / "hands-off-grant-lifecycle.json"
    diff_text = "diff --git a/file.py b/file.py\n+preserved\n"
    grants = {
        "g": _preserved_record(diff_text),
        "preclaim": {
            "state": "ABANDONED",
            "recovery_state": "QUARANTINED",
            "result_status": "BUILDER_EXITED_WITHOUT_CLAIM:1",
            "authorized_repositories": ["o/r"],
            "execution_slice": {"repository": "o/r", "slice_id": "s2"},
        },
    }
    _write(lifecycle, grants)
    repo = tmp_path / "repo"
    repo.mkdir()
    commit = "b" * 40

    def fake_git(_repo, *args):
        if args == ("remote", "get-url", "origin"):
            return "https://github.com/jweter/test-repo.git\n"
        if args == ("check-ref-format", "refs/heads/recovery/quarantine-test"):
            return ""
        if args[0:2] == ("rev-parse", f"{commit}^{{commit}}"):
            return commit + "\n"
        if args == ("rev-parse", "origin/recovery/quarantine-test"):
            return "c" * 40 + "\n"
        raise AssertionError(args)

    monkeypatch.setattr(recovery_manager, "_git_text", fake_git)
    proof = {
        "repository_path": str(repo),
        "commit_sha": commit,
        "remote_ref": "origin/recovery/quarantine-test",
    }
    out = terminalize_abandoned_preclaim_quarantines(tmp_path, preserved_proofs={"g": proof})
    assert out == {"g": "PRESERVATION_PROOF_REJECTED"}
    saved = json.loads(lifecycle.read_text())["grants"]
    assert saved["g"]["recovery_state"] == "QUARANTINED"
    assert saved["preclaim"]["recovery_state"] == "QUARANTINED"


def test_owner_control_active_suppresses_terminalization(tmp_path):
    lifecycle = tmp_path / "hands-off-grant-lifecycle.json"
    _write(lifecycle, {"g": {
        "state": "ABANDONED",
        "recovery_state": "QUARANTINED",
        "result_status": "BUILDER_EXITED_WITHOUT_CLAIM:1",
        "authorized_repositories": ["o/r"],
        "execution_slice": {"repository": "o/r", "slice_id": "s"},
    }})
    grant_owner_authority(tmp_path)
    revoke_owner_authority(tmp_path)  # owner pressed Give Me Control
    assert terminalize_abandoned_preclaim_quarantines(tmp_path) == {}
    assert json.loads(lifecycle.read_text())["grants"]["g"]["recovery_state"] == "QUARANTINED"


def test_absent_owner_controller_fails_closed(tmp_path):
    lifecycle = tmp_path / "hands-off-grant-lifecycle.json"
    _write(lifecycle, {"g": {
        "state": "ABANDONED",
        "recovery_state": "QUARANTINED",
        "result_status": "BUILDER_EXITED_WITHOUT_CLAIM:1",
        "authorized_repositories": ["o/r"],
        "execution_slice": {"repository": "o/r", "slice_id": "s"},
    }})
    # The retired marker grants nothing; with no controller state nothing is released.
    (tmp_path / "human-mode.json").write_text('{"enabled": false}\n', encoding="utf-8")
    assert terminalize_abandoned_preclaim_quarantines(tmp_path) == {}
    assert json.loads(lifecycle.read_text())["grants"]["g"]["recovery_state"] == "QUARANTINED"


def _expired_issue():
    return {"state": "ABANDONED", "recovery_state": "QUARANTINED",
            "result_status": "ISSUE_LEASE_EXPIRED_ISSUER_DEAD", "issuer_liveness": "DEAD",
            "recovery_attempts": 5, "authorized_repositories": ["o/a", "o/b"],
            "execution_slice": {"repository": "o/a", "slice_id": "s"}}


def test_proven_unclaimed_expired_issuer_releases_without_spending_attempt(tmp_path):
    grant_owner_authority(tmp_path)
    lifecycle = tmp_path / "hands-off-grant-lifecycle.json"
    _write(lifecycle, {"g": _expired_issue()})
    assert terminalize_abandoned_preclaim_quarantines(tmp_path) == {
        "g": "TERMINALIZED_PRECLAIM_NO_PRODUCT_WORK"}
    row = json.loads(lifecycle.read_text())["grants"]["g"]
    assert row["state"] == "ABANDONED" and row["recovery_state"] == "RECOVERED"
    assert row["recovery_attempts"] == 5
    assert terminalize_abandoned_preclaim_quarantines(tmp_path) == {}


@pytest.mark.parametrize("extra", [
    {"issuer_liveness": "UNKNOWN"}, {"claimed_at": None}, {"worker_pid": 123},
    {"execution_stage": "EXECUTING"}, {"base_sha": "a"*40},
    {"branch": "actor/claimed"}, {"recovery_generation": "active"},
    {"preserved_work_evidence": {"capture_status": "CAPTURED"}},
])
def test_expired_issuer_with_ambiguous_execution_remains_quarantined(tmp_path, extra):
    grant_owner_authority(tmp_path)
    lifecycle = tmp_path / "hands-off-grant-lifecycle.json"
    _write(lifecycle, {"g": {**_expired_issue(), **extra}})
    before = lifecycle.read_bytes()
    terminalize_abandoned_preclaim_quarantines(tmp_path)
    assert lifecycle.read_bytes() == before


@pytest.mark.parametrize("advertised", [None, "", "c"*40+"\trefs/heads/recovery/quarantine-test\n"])
def test_cached_remote_ref_does_not_prove_live_preservation(tmp_path, monkeypatch, advertised):
    record = _preserved_record("diff")
    commit = "b"*40
    def fake_git(_root, *args):
        if args == ("remote", "get-url", "origin"):
            return "https://github.com/jweter/test-repo.git"
        if args[0] == "check-ref-format":
            return ""
        if args[0] == "rev-parse":
            return commit
        if args[0] == "ls-remote":
            return advertised
        raise AssertionError(args)
    monkeypatch.setattr(recovery_manager, "_git_text", fake_git)
    assert recovery_manager._verified_durable_preservation(record, {
        "repository_path": str(tmp_path), "commit_sha": commit,
        "remote_ref": "origin/recovery/quarantine-test"}) is None

@pytest.mark.parametrize("bad", [None, "unknown", "history_prefix", "symlink", "missing_untracked",
                                  "truncated", "nonancestor", "remote_moved", "active_generation"])
def test_existing_remote_recovery_commit_can_preserve_tracked_work_despite_workspace_drift(tmp_path, monkeypatch, bad):
    grant_owner_authority(tmp_path)
    lifecycle = tmp_path / "hands-off-grant-lifecycle.json"
    diff = "diff --git a/file.py b/file.py\n+preserved\n"
    record = _preserved_record(diff)
    record["preserved_work_revalidation"] = "PRESERVED_WORK_CHANGED"
    evidence = record["preserved_work_evidence"]
    entry = {"path": ".aider.chat.history.md", "kind": "file", "bytes": 42, "sha256": "a"*64}
    evidence["untracked"] = [entry]
    if bad == "unknown":
        entry["path"] = "new_product.py"
    elif bad == "history_prefix":
        entry["path"] = ".aider.chat.history.md-product.py"
    elif bad == "symlink":
        entry["kind"] = "symlink"
    elif bad == "missing_untracked":
        evidence.pop("untracked")
    elif bad == "truncated":
        evidence["status_porcelain"] = "x"*12000
    elif bad == "active_generation":
        record["recovery_generation"] = "other"
    _write(lifecycle, {"g": record})
    work = tmp_path / "work"
    repo = work / "test-repo"
    repo.mkdir(parents=True)
    commit = "b"*40
    ref = "refs/heads/recovery/old"
    tracking = "origin/recovery/old"

    def fake_git(_repo, *args):
        if args == ("remote", "get-url", "origin"):
            return "https://github.com/jweter/test-repo.git"
        if args == ("rev-parse", "--show-toplevel"):
            return str(repo)
        if args[0] == "for-each-ref":
            return f"refs/remotes/{tracking} {commit}\n"
        if args == ("check-ref-format", ref):
            return ""
        if args in (("rev-parse", f"{commit}^{{commit}}"), ("rev-parse", tracking)):
            return commit
        if args == ("ls-remote", "--exit-code", "--heads", "origin", ref):
            return f"{'c'*40 if bad == 'remote_moved' else commit}\t{ref}\n"
        if args == ("merge-base", "--is-ancestor", "a"*40, commit):
            return None if bad == "nonancestor" else ""
        if args == ("diff", "--binary", "a"*40, commit):
            return diff
        if args == ("diff", "--name-only", "a"*40, commit):
            return "file.py\n"
        raise AssertionError(args)

    monkeypatch.setattr(recovery_manager, "_git_text", fake_git)
    before = lifecycle.read_bytes()
    result = terminalize_abandoned_preclaim_quarantines(tmp_path, workspace_root=work)
    if bad is None:
        assert result == {"g": "TERMINALIZED_DURABLY_PRESERVED_WORK"}
        saved = json.loads(lifecycle.read_text())["grants"]["g"]
        assert saved["preserved_recovery_commit"] == commit
        assert saved["preserved_recovery_scope"] == "EXACT_TRACKED_DIFF_ONLY_PRIVATE_BOOKKEEPING_EXCLUDED"
        assert saved["preserved_work_evidence"]["untracked"] == [entry]
        assert terminalize_abandoned_preclaim_quarantines(tmp_path, workspace_root=work) == {}
    else:
        assert result == {}
        assert lifecycle.read_bytes() == before

@pytest.mark.parametrize("mode", ["unchanged", "changed", "revoked", "regranted", "explicit_changed"])
def test_preservation_probe_outside_lifecycle_lock_and_exact_record_cas(tmp_path, monkeypatch, mode):
    grant_owner_authority(tmp_path)
    lifecycle = tmp_path / "hands-off-grant-lifecycle.json"
    record = _preserved_record("diff")
    _write(lifecycle, {"g": record})
    proof = {"repository_path": str(tmp_path), "commit_sha": "b"*40,
             "remote_ref": "origin/recovery/old"}
    held = False
    real_acquire = recovery_manager.acquire_lifecycle_lock
    real_release = recovery_manager.release_lifecycle_lock

    def acquire(path):
        nonlocal held
        lock = real_acquire(path)
        held = True
        return lock

    def release(lock):
        nonlocal held
        real_release(lock)
        held = False

    def probe(*_):
        assert not held, "network probe under lifecycle lock"
        if mode in {"changed", "explicit_changed"}:
            _write(lifecycle, {"g": {**record, "recovery_generation": "new"}})
        elif mode in {"revoked", "regranted"}:
            revoke_owner_authority(tmp_path)
            if mode == "regranted":
                grant_owner_authority(tmp_path)
        return proof["commit_sha"] if mode == "explicit_changed" else proof

    monkeypatch.setattr(recovery_manager, "acquire_lifecycle_lock", acquire)
    monkeypatch.setattr(recovery_manager, "release_lifecycle_lock", release)
    if mode == "explicit_changed":
        monkeypatch.setattr(recovery_manager, "_verified_durable_preservation", probe)
        result = terminalize_abandoned_preclaim_quarantines(tmp_path, preserved_proofs={"g": proof})
    else:
        monkeypatch.setattr(recovery_manager, "discover_preserved_proof", probe)
        result = terminalize_abandoned_preclaim_quarantines(tmp_path, workspace_root=tmp_path)
    final = json.loads(lifecycle.read_text())["grants"]["g"]
    if mode == "unchanged":
        assert result == {"g": "TERMINALIZED_DURABLY_PRESERVED_WORK"}
        assert final["recovery_state"] == "RECOVERED"
    else:
        assert final["recovery_state"] == "QUARANTINED"
        if mode == "explicit_changed":
            assert result == {"g": "PRESERVATION_PROOF_REJECTED"}
        else:
            assert result == {}

@pytest.mark.parametrize("marker", [
    {"claimed_at": None}, {"worker_pid": 123}, {"execution_stage": "EXECUTING"},
    {"base_sha": "a"*40}, {"claim_token": "recorded"}, {"pr_number": 1},
])
def test_builder_exit_label_cannot_override_claim_evidence(tmp_path, marker):
    grant_owner_authority(tmp_path)
    path = tmp_path / "hands-off-grant-lifecycle.json"
    row = {**_expired_issue(), "result_status": "BUILDER_EXITED_WITHOUT_CLAIM:1", **marker}
    _write(path, {"g": row})
    before = path.read_bytes()
    assert terminalize_abandoned_preclaim_quarantines(tmp_path) == {"g": "PRECLAIM_IDENTITY_UNVERIFIED"}
    assert path.read_bytes() == before


def test_pending_owner_ack_cannot_terminalize_quarantine(tmp_path):
    from project_orchestrator import iron_god_owner_control as owner
    path = tmp_path / "hands-off-grant-lifecycle.json"
    _write(path, {"g": _expired_issue()})
    owner.issue_command(owner.control_root(tmp_path), owner.TAKE_THE_WHEEL,
                        release_sha="a"*40, origin_check=lambda: {"session_id": 1, "origin": "desktop-control"})
    before = path.read_bytes()
    assert terminalize_abandoned_preclaim_quarantines(tmp_path) == {}
    assert path.read_bytes() == before


def test_owner_regrant_immediately_before_write_rejects_reconciliation(tmp_path, monkeypatch):
    from project_orchestrator import iron_god_owner_control as owner
    grant_owner_authority(tmp_path)
    path = tmp_path / "hands-off-grant-lifecycle.json"
    _write(path, {"g": _expired_issue()})
    before = path.read_bytes()
    original = owner.evaluate
    calls = 0

    def evaluate(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 3:
            # Don't recurse through the monkeypatch in the fixture.
            with monkeypatch.context() as m:
                m.setattr(owner, "evaluate", original)
                revoke_owner_authority(tmp_path)
                grant_owner_authority(tmp_path)
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, "evaluate", evaluate)
    assert terminalize_abandoned_preclaim_quarantines(tmp_path) == {}
    assert calls == 3
    assert path.read_bytes() == before
