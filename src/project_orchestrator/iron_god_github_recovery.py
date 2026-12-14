"""Opt-in GitHub recovery adapter; not an engine activation or release path.

The caller must already have an owner-authorized protected recovery ref
named backup-<commit SHA>. Reuse the existing protected checkpoint branch
namespace and create-only transport. No pull requests, ref deletion, forced
updates of existing backups, accepted-baseline changes or release credit.
"""
from __future__ import annotations

import re
import subprocess

from . import iron_god_checkpoint_publication as transport
from .human_ownership import AUTHORIZED, owner_control_status
from .iron_god_offdevice_checkpoint import BackupResult
from .iron_god_portfolio_merger import PORTFOLIO_REPOS
from .local_git_refs import LocalGitRefs

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_BACKUP_PREFIX = transport.BRANCH_PREFIX + "recovery-"


def _valid_sha(value: object) -> bool:
    return isinstance(value, str) and bool(_SHA.fullmatch(value)) and value != "0" * 40


class GitHubRecoveryAdapter:
    """One repository-bound adapter using existing Git transport and authority."""

    def __init__(self, repository: str, refs: LocalGitRefs) -> None:
        if repository not in PORTFOLIO_REPOS or not isinstance(refs, LocalGitRefs):
            raise ValueError("RECOVERY_REPOSITORY_NOT_ADMITTED")
        self.repository = repository
        self.refs = refs

    def _observe_origin(self, repository: str) -> None:
        if repository != self.repository:
            raise ValueError("RECOVERY_REPOSITORY_MISMATCH")
        transport.verify_origin(self.refs.repo, repository)

    def _fence(self, repository: str, commit: str) -> None:
        self._observe_origin(repository)
        if owner_control_status(self.refs.owner_state_root) != AUTHORIZED:
            raise ValueError("OWNER_CONTROL_VETO")
        if self.refs.get("recovery", "backup-" + commit) != commit:
            raise ValueError("RECOVERY_LOCAL_PIN_UNVERIFIED")

    def backup_commit(self, repository: str, commit_sha: str) -> BackupResult:
        if not _valid_sha(commit_sha):
            return BackupResult(False, None, "RECOVERY_COMMIT_INVALID")
        branch = _BACKUP_PREFIX + commit_sha
        try:
            self._fence(repository, commit_sha)
            observed = transport.remote_head(self.refs.repo, branch)
            if observed not in (None, commit_sha):
                raise ValueError("RECOVERY_REMOTE_REF_CONFLICT")
            if observed is None:
                self._fence(repository, commit_sha)
                transport.create_branch(self.refs.repo, branch, commit_sha)
            self._observe_origin(repository)
            if transport.remote_head(self.refs.repo, branch) != commit_sha:
                raise ValueError("RECOVERY_REMOTE_REF_UNVERIFIED")
            return BackupResult(True, commit_sha, None)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            # Failure text must not disclose credentials from Git's stderr.
            return BackupResult(False, None, "RECOVERY_BACKUP_FAILED:" + type(exc).__name__)

    def list_backups(self, repository: str) -> tuple[str, ...]:
        """Raise on incomplete/unavailable inventory, not a misleading empty list."""
        self._observe_origin(repository)
        raw = transport._run("git", "-C", str(self.refs.repo), "ls-remote",
                             "--refs", "origin", "refs/heads/" + _BACKUP_PREFIX + "*")
        prefix = "refs/heads/" + _BACKUP_PREFIX
        found: set[str] = set()
        for line in raw.splitlines():
            fields = line.split()
            if len(fields) != 2 or not fields[1].startswith(prefix):
                raise ValueError("RECOVERY_INVENTORY_INVALID")
            sha = fields[1][len(prefix):]
            if not _valid_sha(sha) or fields[0] != sha or sha in found:
                raise ValueError("RECOVERY_INVENTORY_INVALID")
            found.add(sha)
        self._observe_origin(repository)
        return tuple(sorted(found))

    def verify_backup(self, repository: str, backup_id: str) -> bool:
        """Confirm the remote ref still names the exact backed-up commit.

        This is reachability evidence, not an independent full restore/fsck.
        """
        if not _valid_sha(backup_id):
            return False
        try:
            self._observe_origin(repository)
            result = transport.remote_head(self.refs.repo, _BACKUP_PREFIX + backup_id)
            self._observe_origin(repository)
            return result == backup_id
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
            return False
