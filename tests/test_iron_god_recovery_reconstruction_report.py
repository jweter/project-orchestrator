from __future__ import annotations

import json
import subprocess
from pathlib import Path

from project_orchestrator.iron_god_candidate_refs import set_candidate
from project_orchestrator.iron_god_milestone_refs import create_milestone
from project_orchestrator.iron_god_recovery_reconstruction_report import (
    RecoveryReconstructionReport,
    SliceReconstructionRequest,
    build_recovery_reconstruction_report,
)
from tests.owner_authority import (
    UNSAFE_OWNER_SCENARIOS,
    apply_owner_scenario,
    grant_owner_authority,
    revoke_owner_authority,
    tamper_owner_authority,
)


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    # Scanner intentionally ignores system Git configuration; pin the
    # disposable repository line-ending policy for deterministic status.
    _git(path, "config", "core.autocrlf", "false")
    (path / "README.md").write_text("root\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-q", "-m", "init")
    return path


def _commit(path: Path, name: str) -> str:
    (path / name).write_text("x\n", encoding="utf-8")
    _git(path, "add", name)
    _git(path, "commit", "-q", "-m", name)
    return _git(path, "rev-parse", "HEAD")


def _authorized_state_root(tmp_path: Path) -> Path:
    state_root = tmp_path / "flow-state"
    state_root.mkdir(parents=True, exist_ok=True)
    grant_owner_authority(state_root)
    return state_root


def _add_worktree(repo: Path, wt_path: Path, branch: str) -> Path:
    _git(repo, "worktree", "add", "-b", branch, str(wt_path), "HEAD")
    return wt_path


def test_clean_scenario_has_no_ambiguity_or_orphans(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    wt = _add_worktree(repo, tmp_path / "wt-known", "known-branch")

    report = build_recovery_reconstruction_report(
        repo,
        _authorized_state_root(tmp_path),
        (SliceReconstructionRequest(slice_id="slice-x", milestone_id="M-x"),),
        known_worktree_names=frozenset({repo.name, wt.name}),
    )

    assert report.clean is True
    assert report.has_ambiguous_slice is False
    assert report.has_orphaned_worktree is False
    assert report.slice_states[0].status == "NO_CANDIDATE"


def test_ambiguous_slice_is_surfaced_not_resolved(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    wt = _add_worktree(repo, tmp_path / "wt-known", "known-branch")

    first = _git(repo, "rev-parse", "HEAD")
    second = _commit(repo, "b.txt")
    set_candidate(repo, "slice-x", second, expected_current_sha=None)
    create_milestone(repo, "M-x", first)

    report = build_recovery_reconstruction_report(
        repo,
        _authorized_state_root(tmp_path),
        (SliceReconstructionRequest(slice_id="slice-x", milestone_id="M-x"),),
        known_worktree_names=frozenset({repo.name, wt.name}),
    )

    assert report.slice_states[0].status == "AMBIGUOUS"
    assert report.has_ambiguous_slice is True
    assert report.clean is False
    assert report.has_orphaned_worktree is False


def test_unregistered_worktree_is_orphaned_not_silently_dropped(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    _add_worktree(repo, tmp_path / "wt-stray", "stray-branch")

    report = build_recovery_reconstruction_report(
        repo,
        _authorized_state_root(tmp_path),
        (SliceReconstructionRequest(slice_id="slice-x", milestone_id="M-x"),),
        known_worktree_names=frozenset({repo.name}),
    )

    assert report.has_orphaned_worktree is True
    assert report.clean is False
    orphaned_names = {
        entry.worktree_name
        for entry in report.worktree_bootstrap
        if entry.classification == "ORPHANED"
    }
    assert "wt-stray" in orphaned_names


def test_fully_empty_report_is_not_clean():
    """2026-10-16 fail-closed regression: a report built from zero
    evidence (nothing requested, nothing scanned) must never report
    clean=True -- checking nothing is not the same as checking
    everything and finding it clean."""
    report = RecoveryReconstructionReport(
        slice_states=(), worktree_bootstrap=(), worktree_classifications=()
    )
    assert report.has_coverage is False
    assert report.clean is False


def test_zero_slice_requests_with_real_worktree_scan_is_not_clean(tmp_path):
    """Even when a real worktree scan ran, zero slice_requests means
    no candidate/milestone/accepted-baseline evidence was ever
    checked -- still incomplete, not clean."""
    repo = _init_repo(tmp_path / "repo")

    report = build_recovery_reconstruction_report(
        repo,
        _authorized_state_root(tmp_path),
        (),
        known_worktree_names=frozenset({repo.name}),
    )

    assert report.slice_states == ()
    assert report.has_coverage is False
    assert report.clean is False


def test_known_dirty_worktree_prevents_clean_recovery_report(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    wt = _add_worktree(repo, tmp_path / "wt-known", "known-branch")
    (wt / "unresolved.py").write_text("unfinished = True\n", encoding="utf-8")
    report = build_recovery_reconstruction_report(
        repo, _authorized_state_root(tmp_path),
        (SliceReconstructionRequest(slice_id="slice-x", milestone_id="M-x"),),
        known_worktree_names=frozenset({repo.name, wt.name}),
    )
    assert report.has_quarantined_worktree is True
    assert report.clean is False
    assert (wt / "unresolved.py").exists()

def test_unrequested_protected_ref_is_not_silently_omitted(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    sha = _git(repo, "rev-parse", "HEAD")
    set_candidate(repo, "unregistered", sha, expected_current_sha=None)
    report = build_recovery_reconstruction_report(
        repo, _authorized_state_root(tmp_path),
        (SliceReconstructionRequest("requested", "M-requested"),),
        frozenset({repo.name}),
    )
    assert not report.clean
    assert "UNCLASSIFIED_PROTECTED_REF:refs/iron-god/candidate/unregistered" in report.inventory_issues
    assert _git(repo, "rev-parse", "refs/iron-god/candidate/unregistered") == sha


def test_missing_registered_worktree_is_incomplete_coverage(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    report = build_recovery_reconstruction_report(
        repo, _authorized_state_root(tmp_path),
        (SliceReconstructionRequest("requested", "M-requested"),),
        frozenset({repo.name, "missing-worker"}),
    )
    assert not report.clean
    assert "REGISTERED_WORKTREE_NOT_OBSERVED:missing-worker" in report.inventory_issues


def test_duplicate_requests_cannot_establish_clean_inventory(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    request = SliceReconstructionRequest("requested", "M-requested")
    report = build_recovery_reconstruction_report(
        repo, _authorized_state_root(tmp_path), (request, request), frozenset({repo.name}),
    )
    assert not report.clean
    assert "DUPLICATE_SLICE_REQUEST" in report.inventory_issues
    assert "DUPLICATE_MILESTONE_REQUEST" in report.inventory_issues


def test_new_ref_during_reconstruction_is_not_clean(tmp_path, monkeypatch):
    from project_orchestrator import iron_god_recovery_reconstruction_report as module

    repo = _init_repo(tmp_path / "repo")
    original = module.scan_worktrees
    sha = _git(repo, "rev-parse", "HEAD")

    def scan(*args):
        set_candidate(repo, "new-worker", sha, expected_current_sha=None)
        return original(*args)

    monkeypatch.setattr(module, "scan_worktrees", scan)
    report = build_recovery_reconstruction_report(
        repo, _authorized_state_root(tmp_path),
        (SliceReconstructionRequest("requested", "M-requested"),),
        frozenset({repo.name}),
    )
    assert not report.clean
    assert "REF_INVENTORY_CHANGED" in report.inventory_issues

def test_transient_slice_observation_cannot_hide_behind_equal_inventories(tmp_path, monkeypatch):
    from project_orchestrator import iron_god_recovery_reconstruction_report as module

    repo = _init_repo(tmp_path / "repo")
    original = module.reconstruct_slice_state
    first = _git(repo, "rev-parse", "HEAD")
    second = _commit(repo, "next.txt")
    ref = "refs/iron-god/candidate/requested"
    _git(repo, "update-ref", ref, first)

    def observe(*args):
        _git(repo, "update-ref", ref, second, first)
        try:
            return original(*args)
        finally:
            _git(repo, "update-ref", ref, first, second)

    monkeypatch.setattr(module, "reconstruct_slice_state", observe)
    report = build_recovery_reconstruction_report(
        repo, _authorized_state_root(tmp_path),
        (SliceReconstructionRequest("requested", "M-requested"),), frozenset({repo.name}),
    )
    assert not report.clean
    assert "REF_INVENTORY_CHANGED" not in report.inventory_issues
    assert "SLICE_INVENTORY_MISMATCH:requested" in report.inventory_issues
    assert _git(repo, "rev-parse", ref) == first


def test_symbolic_protected_inventory_is_not_clean(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    _git(repo, "symbolic-ref", "refs/iron-god/candidate/requested", _git(repo, "symbolic-ref", "HEAD"))
    report = build_recovery_reconstruction_report(
        repo, _authorized_state_root(tmp_path),
        (SliceReconstructionRequest("requested", "M-requested"),), frozenset({repo.name}),
    )
    assert not report.clean
    assert "REF_INVENTORY_UNAVAILABLE" in report.inventory_issues

def test_mixed_orphan_and_quarantine_stay_visible_until_evidence_changes(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    known = _add_worktree(repo, tmp_path / "wt-known", "known-branch")
    stray = _add_worktree(repo, tmp_path / "wt-stray", "stray-branch")
    state = _authorized_state_root(tmp_path)
    path = known / "unresolved.py"
    path.write_text("unfinished = True\n", encoding="utf-8")
    requests = (SliceReconstructionRequest("slice-x", "M-x"),)
    names = frozenset({repo.name, known.name})

    def observe(registry):
        return build_recovery_reconstruction_report(
            repo, state, requests, known_worktree_names=registry,
        )

    for _ in range(2):
        report = observe(names)
        assert report.has_orphaned_worktree and report.has_quarantined_worktree
        assert not report.clean
        by_name = {entry.worktree_name: entry for entry in report.worktree_bootstrap}
        assert by_name[known.name].classification == "QUARANTINED"
        assert by_name[stray.name].classification == "ORPHANED"
        assert path.read_text(encoding="utf-8") == "unfinished = True\n"

    # Simulate reviewed resolution in a disposable fixture, never automatic cleanup.
    _git(known, "add", "unresolved.py")
    _git(known, "commit", "-qm", "reviewed fixture work")
    report = observe(names)
    assert not report.has_quarantined_worktree
    assert report.has_orphaned_worktree and not report.clean
    report = observe(names | {stray.name})
    assert report.clean
    assert path.exists() and stray.exists()
