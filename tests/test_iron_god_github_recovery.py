"""Local transport fixtures only; never contact a real GitHub repository."""
import subprocess

import pytest

from project_orchestrator import iron_god_github_recovery as recovery
from project_orchestrator.iron_god_offdevice_checkpoint import OffDeviceCheckpointAdapter
from project_orchestrator.iron_god_checkpoint_publication import CheckpointPublicationError
from test_local_git_refs import repo, git, next_commit
from tests.owner_authority import revoke_owner_authority

REPO = "jweter/project-orchestrator"


@pytest.fixture
def adapter(repo, tmp_path, monkeypatch):
    working, owner, refs = repo
    remote = tmp_path / "remote.git"
    remote.mkdir()
    git(remote, "init", "--bare", "-q")
    git(working, "remote", "add", "origin", str(remote))
    # Only the destination identity check is substituted. Actual push and
    # ls-remote operate on this disposable local bare repository.
    monkeypatch.setattr(recovery.transport, "verify_origin", lambda clone, name: None)
    return recovery.GitHubRecoveryAdapter(REPO, refs), remote


def pin(adapter):
    refs = adapter.refs
    sha = git(refs.repo, "rev-parse", "HEAD")
    refs.protect("recovery", "backup-" + sha, sha)
    return sha


def test_real_git_backup_is_create_only_and_restart_stable(adapter):
    client, remote = adapter
    sha = pin(client)
    assert isinstance(client, OffDeviceCheckpointAdapter)
    assert client.list_backups(REPO) == ()
    receipt = client.backup_commit(REPO, sha)
    assert receipt.ok and receipt.backup_id == sha
    reopened = recovery.GitHubRecoveryAdapter(REPO, client.refs)
    assert reopened.backup_commit(REPO, sha) == receipt
    assert reopened.list_backups(REPO) == (sha,)
    assert reopened.verify_backup(REPO, sha)
    assert git(remote, "show", f"{sha}:source.txt") == "initial"
    assert len(git(remote, "for-each-ref", "refs/heads").splitlines()) == 1


def test_conflicting_remote_branch_is_never_overwritten(adapter):
    client, remote = adapter
    sha = pin(client)
    other = next_commit(client.refs.repo, "other\n")
    branch = recovery._BACKUP_PREFIX + sha
    git(client.refs.repo, "push", "origin", f"{other}:refs/heads/{branch}")
    assert not client.backup_commit(REPO, sha).ok
    assert not client.verify_backup(REPO, sha)
    assert git(remote, "rev-parse", f"refs/heads/{branch}") == other
    with pytest.raises(ValueError, match="INVENTORY_INVALID"):
        client.list_backups(REPO)


def test_missing_pin_and_revoked_owner_cannot_write(adapter):
    client, remote = adapter
    sha = git(client.refs.repo, "rev-parse", "HEAD")
    assert not client.backup_commit(REPO, sha).ok
    pin(client)
    revoke_owner_authority(client.refs.owner_state_root)
    assert not client.backup_commit(REPO, sha).ok
    assert client.list_backups(REPO) == ()


def test_revocation_after_observation_blocks_new_backup(adapter, monkeypatch):
    client, remote = adapter
    sha = pin(client)

    def revoke(*args):
        revoke_owner_authority(client.refs.owner_state_root)
        return None

    monkeypatch.setattr(recovery.transport, "remote_head", revoke)
    assert not client.backup_commit(REPO, sha).ok
    assert client.list_backups(REPO) == ()


def test_lost_push_response_reconciles_without_overwrite(adapter, monkeypatch):
    client, remote = adapter
    sha = pin(client)
    real = recovery.transport.create_branch

    def lost_response(*args):
        real(*args)
        raise CheckpointPublicationError("simulated response loss")

    monkeypatch.setattr(recovery.transport, "create_branch", lost_response)
    assert not client.backup_commit(REPO, sha).ok
    assert client.backup_commit(REPO, sha).ok
    assert client.list_backups(REPO) == (sha,)


@pytest.mark.parametrize("invalid", [None, "", "0" * 40, "A" * 40, "main"])
def test_invalid_sha_refused_without_transport(adapter, invalid):
    client, remote = adapter
    assert not client.backup_commit(REPO, invalid).ok
    assert not client.verify_backup(REPO, invalid)


def test_repository_mismatch_and_unavailable_inventory(adapter, monkeypatch):
    client, remote = adapter
    sha = pin(client)
    assert not client.backup_commit("other/repo", sha).ok
    assert not client.verify_backup("other/repo", sha)
    with pytest.raises(ValueError, match="REPOSITORY_MISMATCH"):
        client.list_backups("other/repo")
    def offline(*args):
        raise subprocess.TimeoutExpired("git", 1)
    monkeypatch.setattr(recovery.transport, "_run", offline)
    assert not client.backup_commit(REPO, sha).ok
    assert not client.verify_backup(REPO, sha)
    with pytest.raises(subprocess.TimeoutExpired):
        client.list_backups(REPO)
