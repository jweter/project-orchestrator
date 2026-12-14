from __future__ import annotations

import pytest

from project_orchestrator.iron_god_checkpoint_controller import (
    UnknownCheckpointEventError,
    classify_checkpoint_event,
)


@pytest.mark.parametrize(
    "event_kind,expected_class",
    [
        ("worker_commit", 1),
        ("candidate_commit", 2),
        ("accepted_milestone", 3),
        ("recovery_checkpoint", 4),
        ("release", 5),
    ],
)
def test_classifies_each_known_event_kind(event_kind, expected_class):
    result = classify_checkpoint_event(event_kind)
    assert result.checkpoint_class == expected_class


def test_unknown_event_kind_raises():
    with pytest.raises(UnknownCheckpointEventError):
        classify_checkpoint_event("mystery_event")


def test_worker_commit_is_reclaimable_and_not_protected():
    result = classify_checkpoint_event("worker_commit")
    assert result.eventually_reclaimable is True
    assert result.must_survive_worker_cleanup is False
    assert result.protected_indefinitely is False


def test_candidate_commit_must_survive_but_is_not_indefinite():
    result = classify_checkpoint_event("candidate_commit")
    assert result.must_survive_worker_cleanup is True
    assert result.protected_indefinitely is False
    assert result.eventually_reclaimable is False


@pytest.mark.parametrize(
    "event_kind", ["accepted_milestone", "recovery_checkpoint", "release"]
)
def test_classes_three_and_above_are_protected_indefinitely(event_kind):
    result = classify_checkpoint_event(event_kind)
    assert result.must_survive_worker_cleanup is True
    assert result.protected_indefinitely is True
    assert result.eventually_reclaimable is False


from project_orchestrator.iron_god_checkpoint_controller import protect_local_checkpoint
from project_orchestrator.local_git_refs import LocalGitRefError
from test_local_git_refs import repo, git, next_commit
from tests.owner_authority import revoke_owner_authority


@pytest.mark.parametrize("event_kind,kind", [
    ("candidate_commit", "candidate"), ("recovery_checkpoint", "recovery"),
])
def test_local_checkpoint_survives_branch_removal_and_restart(repo, event_kind, kind):
    working, owner, refs = repo
    original = git(working, "branch", "--show-current")
    git(working, "checkout", "-qb", "temporary-checkpoint")
    commit = next_commit(working, "checkpoint bytes\n")
    result = protect_local_checkpoint(refs, event_kind=event_kind,
                                      checkpoint_id="cp-1", commit_sha=commit)
    assert result.created is True
    assert result.ref_kind == kind
    assert result.offdevice_verified is False
    git(working, "checkout", "-q", original)
    git(working, "branch", "-D", "temporary-checkpoint")
    git(working, "gc", "--prune=now")
    reopened = type(refs)(working, owner_state_root=owner)
    result = protect_local_checkpoint(reopened, event_kind=event_kind,
                                      checkpoint_id="cp-1", commit_sha=commit)
    assert result.created is False
    assert reopened.get(kind, "cp-1") == commit
    assert git(working, "show", f"{commit}:source.txt") == "checkpoint bytes"


@pytest.mark.parametrize("event_kind", ["worker_commit", "accepted_milestone", "release"])
def test_checkpoint_controller_cannot_grant_other_authority(repo, event_kind):
    working, owner, refs = repo
    before = git(working, "for-each-ref", "refs/iron-god")
    with pytest.raises(UnknownCheckpointEventError, match="SEPARATE_AUTHORITY"):
        protect_local_checkpoint(refs, event_kind=event_kind,
                                 checkpoint_id="cp-1", commit_sha=git(working, "rev-parse", "HEAD"))
    assert git(working, "for-each-ref", "refs/iron-god") == before


def test_checkpoint_conflict_and_owner_veto_preserve_anchor(repo):
    working, owner, refs = repo
    commit = git(working, "rev-parse", "HEAD")
    protect_local_checkpoint(refs, event_kind="candidate_commit",
                             checkpoint_id="cp-1", commit_sha=commit)
    later = next_commit(working, "later\n")
    with pytest.raises(LocalGitRefError, match="PROTECTED_REF_CONFLICT"):
        protect_local_checkpoint(refs, event_kind="candidate_commit",
                                 checkpoint_id="cp-1", commit_sha=later)
    revoke_owner_authority(owner)
    with pytest.raises(LocalGitRefError, match="OWNER_CONTROL_VETO"):
        protect_local_checkpoint(refs, event_kind="recovery_checkpoint",
                                 checkpoint_id="cp-2", commit_sha=later)
    assert refs.get("candidate", "cp-1") == commit
    assert refs.get("recovery", "cp-2") is None
