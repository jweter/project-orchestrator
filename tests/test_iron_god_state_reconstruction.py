from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from project_orchestrator.iron_god_candidate_refs import set_candidate
from project_orchestrator.iron_god_milestone_refs import create_milestone
from project_orchestrator.iron_god_state_reconstruction import (
    ACCEPTED,
    AMBIGUOUS,
    CANDIDATE_UNACCEPTED,
    NO_CANDIDATE,
    reconstruct_slice_state,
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
    (path / "a.txt").write_text("1\n", encoding="utf-8")
    _git(path, "add", "a.txt")
    _git(path, "commit", "-q", "-m", "c1")
    return path


def _commit(path: Path, name: str) -> str:
    (path / name).write_text("x\n", encoding="utf-8")
    _git(path, "add", name)
    _git(path, "commit", "-q", "-m", name)
    return _git(path, "rev-parse", "HEAD")


def test_no_refs_reconstructs_as_no_candidate(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    result = reconstruct_slice_state(repo, "IG-100", "M-100")
    assert result.status == NO_CANDIDATE
    assert result.candidate_sha is None
    assert result.milestone_sha is None


def test_candidate_without_milestone_is_unaccepted(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    head = _git(repo, "rev-parse", "HEAD")
    set_candidate(repo, "IG-100", head, expected_current_sha=None)

    result = reconstruct_slice_state(repo, "IG-100", "M-100")
    assert result.status == CANDIDATE_UNACCEPTED
    assert result.candidate_sha == head
    assert result.milestone_sha is None


def test_milestone_without_candidate_is_accepted(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    head = _git(repo, "rev-parse", "HEAD")
    create_milestone(repo, "M-100", head)

    result = reconstruct_slice_state(repo, "IG-100", "M-100")
    assert result.status == ACCEPTED
    assert result.candidate_sha is None
    assert result.milestone_sha == head


def test_matching_candidate_and_milestone_is_accepted(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    head = _git(repo, "rev-parse", "HEAD")
    set_candidate(repo, "IG-100", head, expected_current_sha=None)
    create_milestone(repo, "M-100", head)

    result = reconstruct_slice_state(repo, "IG-100", "M-100")
    assert result.status == ACCEPTED
    assert result.candidate_sha == head
    assert result.milestone_sha == head


def test_mismatched_candidate_and_milestone_is_ambiguous(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    first = _git(repo, "rev-parse", "HEAD")
    second = _commit(repo, "b.txt")
    set_candidate(repo, "IG-100", second, expected_current_sha=None)
    create_milestone(repo, "M-100", first)

    result = reconstruct_slice_state(repo, "IG-100", "M-100")
    assert result.status == AMBIGUOUS
    assert result.candidate_sha == second
    assert result.milestone_sha == first


def test_non_repository_is_ambiguous_not_empty(tmp_path):
    result = reconstruct_slice_state(tmp_path, "IG-100", "M-100")
    assert result.status == AMBIGUOUS


def test_nested_directory_is_not_repository_identity(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    nested = repo / "nested"
    nested.mkdir()
    assert reconstruct_slice_state(nested, "IG-100", "M-100").status == AMBIGUOUS


def test_noncommit_milestone_is_not_accepted(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    blob = _git(repo, "rev-parse", "HEAD:a.txt")
    _git(repo, "update-ref", "refs/iron-god/milestone/M-100", blob)
    assert reconstruct_slice_state(repo, "IG-100", "M-100").status == AMBIGUOUS


def test_symbolic_milestone_is_not_immutable_acceptance(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    branch = _git(repo, "symbolic-ref", "HEAD")
    _git(repo, "symbolic-ref", "refs/iron-god/milestone/M-100", branch)
    assert reconstruct_slice_state(repo, "IG-100", "M-100").status == AMBIGUOUS


def test_observation_change_is_quarantined(tmp_path, monkeypatch):
    from project_orchestrator import iron_god_state_reconstruction as reconstruction

    repo = _init_repo(tmp_path / "repo")
    head = _git(repo, "rev-parse", "HEAD")
    real = reconstruction._observe_refs
    calls = []

    def changed(path, names):
        observed = real(path, names)
        if not calls:
            create_milestone(repo, "M-100", head)
        calls.append(observed)
        return observed

    monkeypatch.setattr(reconstruction, "_observe_refs", changed)
    assert reconstruct_slice_state(repo, "IG-100", "M-100").status == AMBIGUOUS
    assert len(calls) == 2


def test_git_environment_cannot_redirect_reconstruction(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path / "repo")
    other = _init_repo(tmp_path / "other")
    create_milestone(other, "M-100", _git(other, "rev-parse", "HEAD"))
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    assert reconstruct_slice_state(repo, "IG-100", "M-100").status == NO_CANDIDATE


def test_broken_ref_is_ambiguous(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    ref = repo / ".git" / "refs" / "iron-god" / "milestone" / "M-100"
    ref.parent.mkdir(parents=True)
    ref.write_text("a" * 40 + "\n", encoding="ascii")
    assert reconstruct_slice_state(repo, "IG-100", "M-100").status == AMBIGUOUS

@pytest.mark.parametrize("failure", ["warning", "timeout", "missing-git"])
def test_reconstruction_transport_uncertainty_quarantines(tmp_path, monkeypatch, failure):
    repo = _init_repo(tmp_path / "repo")
    head = _git(repo, "rev-parse", "HEAD")
    create_milestone(repo, "M-100", head)
    real_run = subprocess.run

    def observed_run(args, **kwargs):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(args, 30)
        if failure == "missing-git":
            raise FileNotFoundError("git")
        result = real_run(args, **kwargs)
        return subprocess.CompletedProcess(args, result.returncode, result.stdout,
                                           "warning: uncertain Git observation\n")

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", observed_run)
        result = reconstruct_slice_state(repo, "IG-100", "M-100")
    assert result.status == AMBIGUOUS
    assert result.candidate_sha is None
    assert result.milestone_sha is None
    # A clean later observation recovers without rewriting the protected ref.
    assert reconstruct_slice_state(repo, "IG-100", "M-100").milestone_sha == head


def test_bare_repository_is_not_worktree_identity(tmp_path):
    repo = tmp_path / "bare"
    repo.mkdir()
    _git(repo, "init", "--bare", "-q")
    result = reconstruct_slice_state(repo, "IG-100", "M-100")
    assert result.status == AMBIGUOUS
    assert result.candidate_sha is result.milestone_sha is None


@pytest.mark.parametrize("slice_id,milestone_id", [("bad..ref", "M-100"), ("IG-100", "bad.lock")])
def test_invalid_ref_identity_is_not_missing_work(tmp_path, slice_id, milestone_id):
    repo = _init_repo(tmp_path / "repo")
    result = reconstruct_slice_state(repo, slice_id, milestone_id)
    assert result.status == AMBIGUOUS
    assert result.candidate_sha is result.milestone_sha is None


def test_annotated_tag_is_not_milestone_commit(tmp_path):
    from project_orchestrator.iron_god_milestone_refs import milestone_ref_name

    repo = _init_repo(tmp_path / "repo")
    _git(repo, "tag", "-a", "fixture", "-m", "annotated fixture")
    tag = _git(repo, "rev-parse", "refs/tags/fixture")
    assert _git(repo, "cat-file", "-t", tag) == "tag"
    ref = milestone_ref_name("M-100")
    _git(repo, "update-ref", ref, tag)
    result = reconstruct_slice_state(repo, "IG-100", "M-100")
    assert result.status == AMBIGUOUS
    assert result.candidate_sha is result.milestone_sha is None
    assert _git(repo, "rev-parse", ref) == tag
