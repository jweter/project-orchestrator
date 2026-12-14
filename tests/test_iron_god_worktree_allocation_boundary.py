"""Storage allocation must apply to the actual isolated candidate directory."""
import subprocess

import pytest

from project_orchestrator import iron_god_orchestration_caller as caller
from project_orchestrator.iron_god_allocation_gate import decide_allocation
from project_orchestrator.local_storage_pressure import DiskUsageProbe


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def layout(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    (repo / "file.txt").write_text("base", encoding="utf-8")
    git(repo, "add", "file.txt")
    git(repo, "commit", "-qm", "base")
    root = tmp_path / "worktrees"
    root.mkdir()
    probes = []

    def healthy(path):
        probes.append(path)
        return decide_allocation(path, probe=lambda _: DiskUsageProbe(100*1024**3, 50*1024**3, 50*1024**3))

    monkeypatch.setattr(caller, "decide_allocation", healthy)
    return repo, root, git(repo, "rev-parse", "HEAD"), probes


def provision(layout, name="candidate"):
    repo, root, head, _ = layout
    return caller.provision_candidate_worktree(
        repo, worktree_root=root, worktree_name=name, branch="iron-god/candidate", base_sha=head,
    )


@pytest.mark.parametrize("name", ["../escape", "nested/name", r"C:\escape", "D:other", "NUL",
                                 "CON.txt", "LPT9", "foo.", "foo ", "..", ".hidden", ""])
def test_invalid_names_never_probe_or_allocate(layout, name):
    repo, root, _, probes = layout
    before = git(repo, "worktree", "list", "--porcelain")
    with pytest.raises(caller.OrchestrationBlockedError, match="INVALID_WORKTREE_NAME"):
        provision(layout, name)
    assert not probes
    assert git(repo, "worktree", "list", "--porcelain") == before
    assert list(root.iterdir()) == []


def test_candidate_reuse_requires_exact_clean_repository(layout):
    repo, root, _, probes = layout
    candidate = provision(layout)
    assert candidate == root.resolve() / "candidate"
    assert provision(layout) == candidate
    assert probes == [root.resolve(), root.resolve()]
    (candidate / "unique.txt").write_text("preserve me", encoding="utf-8")
    with pytest.raises(caller.OrchestrationBlockedError, match="EXISTING_WORKTREE_UNVERIFIED"):
        provision(layout)
    assert (candidate / "unique.txt").read_text(encoding="utf-8") == "preserve me"


def test_unrelated_clone_with_same_head_and_branch_is_not_reused(layout):
    repo, root, _, _ = layout
    candidate = root / "candidate"
    git(repo, "clone", "-q", str(repo), str(candidate))
    git(candidate, "checkout", "-qb", "iron-god/candidate")
    with pytest.raises(caller.OrchestrationBlockedError, match="EXISTING_WORKTREE_UNVERIFIED"):
        provision(layout)
    assert (candidate / "file.txt").read_text(encoding="utf-8") == "base"


def test_nested_non_worktree_is_not_reused(layout):
    repo, root, _, _ = layout
    candidate = root / "candidate"
    candidate.mkdir()
    with pytest.raises(caller.OrchestrationBlockedError, match="EXISTING_WORKTREE_UNVERIFIED"):
        provision(layout)
    assert candidate.is_dir()


def test_redirected_target_is_rejected_before_probe(layout):
    repo, root, _, probes = layout
    try:
        (root / "candidate").symlink_to(repo, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation not permitted")
    with pytest.raises(caller.OrchestrationBlockedError, match="WORKTREE_LOCATION_UNVERIFIED"):
        provision(layout)
    assert not probes
