from __future__ import annotations

from dataclasses import replace

import pytest

from project_orchestrator.iron_god_post_merge_sync import (
    PostMergeSyncError,
    synchronize_after_merge,
)
from project_orchestrator.iron_god_publication_job import validate_publication_job


REMOTE_MERGE_SHA = "f" * 40
LOCAL_ACCEPTED_SHA = "a" * 40
BASE_SHA = "b" * 40
TREE_SHA = "c" * 40
NEXT_SHA = "d" * 40


def _job(publication_id, repository, current_state, github_base_sha=None):
    return validate_publication_job(
        dict(
            publication_id=publication_id,
            repository=repository,
            milestone_id=f"M-{publication_id}",
            accepted_sha=LOCAL_ACCEPTED_SHA if current_state == "MERGED" else NEXT_SHA,
            parent_accepted_sha=None if current_state == "MERGED" else LOCAL_ACCEPTED_SHA,
            github_base_sha=BASE_SHA if current_state == "MERGED" else github_base_sha,
            verification_receipt_ref="receipt-001",
            product_reality_receipt_ref=None,
            required_ci=("build",),
            required_review_policy="one-approval",
            publication_branch=f"iron-god/publication/{publication_id}",
            current_state=current_state,
        )
    )


def _sync(merged, queued, **kwargs):
    evidence = dict(
        observed_remote_merged_sha=REMOTE_MERGE_SHA,
        observed_remote_default_sha=REMOTE_MERGE_SHA,
        verified_accepted_tree_sha=TREE_SHA,
        observed_remote_merged_tree_sha=TREE_SHA,
    )
    evidence.update(kwargs)
    return synchronize_after_merge(merged, queued, **evidence)


def test_rejects_job_not_merged():
    merged = _job("PUB-001", "demo-repo", "READY_TO_PUBLISH")
    with pytest.raises(PostMergeSyncError):
        _sync(merged, (), observed_remote_merged_sha=REMOTE_MERGE_SHA)


def test_remote_sha_is_required():
    merged = _job("PUB-001", "demo-repo", "MERGED")
    with pytest.raises(TypeError):
        synchronize_after_merge(merged, ())


@pytest.mark.parametrize("remote", [None, "", "z" * 40, "A" * 40, "f" * 39])
def test_invalid_remote_sha_fails_closed(remote):
    merged = _job("PUB-001", "demo-repo", "MERGED")
    with pytest.raises(PostMergeSyncError, match="REMOTE_MERGED_SHA_UNVERIFIED"):
        _sync(merged, (), observed_remote_merged_sha=remote)


def test_rebases_to_observed_remote_sha_not_local_accepted_sha():
    merged = _job("PUB-001", "demo-repo", "MERGED")
    queued = _job("PUB-002", "demo-repo", "READY_TO_PUBLISH", github_base_sha="b" * 40)
    result = _sync(
        merged, (queued,), observed_remote_merged_sha=REMOTE_MERGE_SHA
    )
    assert result.new_released_sha == REMOTE_MERGE_SHA
    assert result.new_released_sha != merged.accepted_sha
    assert len(result.rebased_queued_jobs) == 1
    assert result.rebased_queued_jobs[0].github_base_sha == REMOTE_MERGE_SHA
    assert result.rebased_queued_jobs[0].publication_id == "PUB-002"
    assert queued.github_base_sha == "b" * 40


def test_excludes_other_repositories_and_nonqueued_jobs():
    merged = _job("PUB-001", "demo-repo", "MERGED")
    different_repo = _job("PUB-002", "other-repo", "READY_TO_PUBLISH")
    completed = _job("PUB-003", "demo-repo", "RELEASE_SYNCED")
    in_flight = _job("PUB-004", "demo-repo", "CI_PENDING")
    result = _sync(
        merged,
        (different_repo, completed, in_flight),
        observed_remote_merged_sha=REMOTE_MERGE_SHA,
    )
    assert result.rebased_queued_jobs == ()


@pytest.mark.parametrize(
    "state", ["READY_TO_PUBLISH", "PUBLICATION_DEFERRED", "MANUAL_POLICY_GATE"]
)
def test_actual_queued_states_remain_eligible_for_re_evaluation(state):
    merged = _job("PUB-001", "demo-repo", "MERGED")
    queued = _job("PUB-002", "demo-repo", state)
    result = _sync(
        merged, (queued,), observed_remote_merged_sha=REMOTE_MERGE_SHA
    )
    assert result.rebased_queued_jobs[0].current_state == state
    assert result.rebased_queued_jobs[0].github_base_sha == REMOTE_MERGE_SHA


def test_does_not_requeue_merged_job_itself():
    merged = _job("PUB-001", "demo-repo", "MERGED")
    result = _sync(
        merged, (merged,), observed_remote_merged_sha=REMOTE_MERGE_SHA
    )
    assert result.rebased_queued_jobs == ()


def test_empty_queue_returns_empty_result():
    merged = _job("PUB-001", "demo-repo", "MERGED")
    result = _sync(
        merged, (), observed_remote_merged_sha=REMOTE_MERGE_SHA
    )
    assert result.rebased_queued_jobs == ()


@pytest.mark.parametrize("evidence,error", [
    ({"observed_remote_default_sha": "e" * 40}, "REMOTE_DEFAULT_BRANCH_MOVED"),
    ({"observed_remote_merged_tree_sha": "e" * 40}, "REMOTE_MERGE_TREE_MISMATCH"),
    ({"verified_accepted_tree_sha": "0" * 40}, "REMOTE_MERGED_SHA_UNVERIFIED"),
    ({"observed_remote_merged_sha": BASE_SHA, "observed_remote_default_sha": BASE_SHA},
     "REMOTE_RELEASE_NOT_ADVANCED"),
])
def test_inconsistent_release_evidence_blocks_sync(evidence, error):
    with pytest.raises(PostMergeSyncError, match=error):
        _sync(_job("PUB-001", "demo-repo", "MERGED"), (), **evidence)


def test_only_immediate_successor_rebases():
    merged = _job("PUB-001", "demo-repo", "MERGED")
    next_job = _job("PUB-002", "DEMO-REPO", "READY_TO_PUBLISH")
    later = replace(_job("PUB-003", "demo-repo", "READY_TO_PUBLISH"),
                    accepted_sha="e" * 40, parent_accepted_sha=NEXT_SHA)
    result = _sync(merged, (later, next_job))
    assert [j.publication_id for j in result.rebased_queued_jobs] == ["PUB-002"]
    assert result.reconciliation_required_ids == ("PUB-003",)


def test_ambiguous_successors_require_reconciliation():
    merged = _job("PUB-001", "demo-repo", "MERGED")
    jobs = (_job("PUB-002", "demo-repo", "READY_TO_PUBLISH"),
            replace(_job("PUB-003", "demo-repo", "READY_TO_PUBLISH"), accepted_sha="e" * 40))
    result = _sync(merged, jobs)
    assert result.rebased_queued_jobs == ()
    assert result.reconciliation_required_ids == ("PUB-002", "PUB-003")


def test_conflicting_recorded_base_requires_reconciliation():
    merged = _job("PUB-001", "demo-repo", "MERGED")
    queued = _job("PUB-002", "demo-repo", "READY_TO_PUBLISH", github_base_sha="e" * 40)
    result = _sync(merged, (queued,))
    assert result.rebased_queued_jobs == ()
    assert result.reconciliation_required_ids == ("PUB-002",)


def test_duplicate_publication_identity_refused():
    merged = _job("PUB-001", "demo-repo", "MERGED")
    queued = _job("PUB-002", "demo-repo", "READY_TO_PUBLISH")
    with pytest.raises(PostMergeSyncError, match="DUPLICATE_PUBLICATION_IDENTITY"):
        _sync(merged, (queued, queued))

class ReleaseAPI:
    def __init__(self):
        self.repo = "jweter/project-orchestrator"
        self.parent = BASE_SHA
        self.head = LOCAL_ACCEPTED_SHA
        self.tree = TREE_SHA
        self.tip = REMOTE_MERGE_SHA
        self.merged = True
        self.repo_id = 42
        self.head_id = 42
        self.reads = 0
        self.change = False

    def __call__(self, args):
        assert args[:3] == ["api", "--method", "GET"]
        endpoint = args[-1]
        root = f"repos/{self.repo}"
        if endpoint == root:
            return {"full_name": self.repo, "id": self.repo_id, "default_branch": "main"}
        if endpoint == f"{root}/pulls/12":
            self.reads += 1
            return {"number": 12, "merged": self.merged, "state": "closed", "draft": False,
                    "merge_commit_sha": REMOTE_MERGE_SHA,
                    "head": {"repo": {"id": self.head_id}, "ref": "iron-god/publication/PUB-001",
                             "sha": self.head},
                    "base": {"repo": {"id": self.repo_id}, "ref": "main"}}
        if endpoint == f"{root}/commits/{REMOTE_MERGE_SHA}":
            return {"sha": REMOTE_MERGE_SHA, "parents": [{"sha": self.parent}],
                    "commit": {"tree": {"sha": self.tree}}}
        if endpoint == f"{root}/git/ref/heads/main":
            return {"ref": "refs/heads/main", "object": {"type": "commit",
                    "sha": NEXT_SHA if self.change and self.reads > 1 else self.tip}}
        raise AssertionError(endpoint)


@pytest.fixture
def release_observer(tmp_path, monkeypatch):
    from project_orchestrator import iron_god_post_merge_sync as module

    api = ReleaseAPI()
    clone = tmp_path
    pin = [LOCAL_ACCEPTED_SHA]

    def git(path, *args):
        assert path == clone
        if args == ("rev-parse", "--show-toplevel"):
            return str(clone)
        if args == ("remote", "get-url", "--all", "origin"):
            return f"https://github.com/{api.repo}.git"
        if args == ("for-each-ref", "--format=%(refname)|%(objectname)|%(symref)",
                    "refs/iron-god/milestone/M-PUB-001"):
            return f"refs/iron-god/milestone/M-PUB-001|{pin[0]}|"
        if args == ("rev-parse", "--verify", "refs/iron-god/milestone/M-PUB-001"):
            return pin[0]
        if args == ("cat-file", "-t", LOCAL_ACCEPTED_SHA):
            return "commit"
        if args == ("rev-parse", LOCAL_ACCEPTED_SHA + "^{tree}"):
            return TREE_SHA
        raise AssertionError(args)

    monkeypatch.setattr(module, "_git_read", git)
    return module.ReleaseSyncObserver(api), clone, api, pin


def test_release_observation_reconciles_successors_without_mutation(release_observer):
    observer, clone, api, _ = release_observer
    job = _job("PUB-001", api.repo, "MERGED")
    queued = _job("PUB-002", api.repo, "READY_TO_PUBLISH")
    result = observer.observe(clone, job, 12, (queued,))
    assert result.new_released_sha == REMOTE_MERGE_SHA
    assert result.rebased_queued_jobs == ()
    assert result.reconciliation_required_ids == ("PUB-002",)
    assert api.reads == 2


@pytest.mark.parametrize("field,value", [
    ("parent", NEXT_SHA), ("head", NEXT_SHA), ("tree", NEXT_SHA),
    ("tip", NEXT_SHA), ("merged", False), ("head_id", 99), ("change", True),
])
def test_release_observation_rejects_wrong_or_changing_identity(release_observer, field, value):
    observer, clone, api, _ = release_observer
    setattr(api, field, value)
    with pytest.raises(PostMergeSyncError):
        observer.observe(clone, _job("PUB-001", api.repo, "MERGED"), 12, ())


def test_release_observation_rejects_unpinned_local_candidate(release_observer):
    observer, clone, api, pin = release_observer
    pin[0] = NEXT_SHA
    with pytest.raises(PostMergeSyncError, match="LOCAL_MILESTONE_UNVERIFIED"):
        observer.observe(clone, _job("PUB-001", api.repo, "MERGED"), 12, ())
