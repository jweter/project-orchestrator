"""Q8a: two durable accepted commits across a pre-PR transport outage.

Real disposable Git and SQLite; all GitHub operations are fake. This
characterizes the remaining post-squash reconciliation boundary, not a
complete two-publication success or live engine demonstration.
"""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import subprocess
from urllib.parse import parse_qs, urlsplit

import pytest

from project_orchestrator import iron_god_accepted_publication_transport as transport
from project_orchestrator import local_first_state as local
from project_orchestrator.iron_god_post_merge_sync import PostMergeSyncError, ReleaseSyncObserver
from project_orchestrator.iron_god_successor_reconciliation import (
    observe_successor_tree, verify_successor_candidate,
)
from project_orchestrator.iron_god_publication_job import PublicationJob
from project_orchestrator.iron_god_publication_lane import decide_active_publication
from project_orchestrator.local_acceptance import (
    commit_or_recover_prepared_acceptance,
    prepare_verified_acceptance,
)
from project_orchestrator.local_acceptance_refill import select_next_after_acceptance
from project_orchestrator.local_git_refs import LocalGitRefs
from project_orchestrator.local_verification import VerificationPolicy
from tests.owner_authority import grant_owner_authority

REPO = "jweter/VoiceStudio"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True,
        text=True, timeout=20,
    ).stdout.strip()


class FakeGitHub:
    """Only the publication transport edges are replaced; local Git stays real."""

    def __init__(self, repo, base):
        self.repo = repo
        self.heads = {"main": base}
        self.online = False
        self.pulls = {}
        self.writes = []
        self.merges = {}

    def head(self, clone, branch):
        assert clone == self.repo
        if not self.online:
            raise ConnectionError("fixture transport offline")
        return self.heads.get(branch)

    def run(self, *args):
        if args[:3] == ("git", "-C", str(self.repo)):
            if args[3] != "push":
                return git(self.repo, *args[3:])
            assert self.online
            sha, ref = args[-1].split(":")
            assert args[4] == f"--force-with-lease={ref}:"
            branch = ref.removeprefix("refs/heads/")
            assert branch not in self.heads and branch != "main"
            self.heads[branch] = sha
            self.writes.append(("push", branch))
            return ""
        assert args[:3] == ("gh", "pr", "create") and self.online
        branch = args[args.index("--head") + 1]
        assert branch not in self.pulls and "--draft" in args
        ident = len(self.pulls) + 1
        self.pulls[branch] = {
            "number": ident, "html_url": f"https://github.com/{REPO}/pull/{ident}",
            "state": "open", "draft": True, "merged": False,
            "head": {"repo": {"full_name": REPO, "id": 42}, "ref": branch,
                     "sha": self.heads[branch]},
            "base": {"repo": {"full_name": REPO, "id": 42}, "ref": "main",
                     "sha": self.heads["main"]},
        }
        self.writes.append(("pr", branch))
        return ""

    def api(self, argv):
        assert self.online
        root = f"repos/{REPO}"
        endpoint = argv[-1]
        if endpoint == root:
            return {"full_name": REPO, "id": 42, "default_branch": "main"}
        if endpoint.startswith(root + "/pulls?"):
            branch = parse_qs(urlsplit(endpoint).query)["head"][0].split(":", 1)[1]
            row = self.pulls.get(branch)
            return [[row]] if row is not None else [[]]
        if endpoint.startswith(root + "/pulls/"):
            number = int(endpoint.rsplit("/", 1)[1])
            return next(row for row in self.pulls.values() if row["number"] == number)
        if endpoint.startswith(root + "/commits/") and "/check-runs?" in endpoint:
            sha = endpoint.split("/commits/", 1)[1].split("/", 1)[0]
            assert sha == next(iter(self.pulls.values()))["head"]["sha"]
            return [{"total_count": 1, "check_runs": [
                {"id": 1, "name": "test", "head_sha": sha,
                 "status": "completed", "conclusion": "success"},
            ]}]
        if endpoint.startswith(root + "/commits/") and "/statuses?" in endpoint:
            return [[]]
        if endpoint.startswith(root + "/commits/"):
            return self.merges[endpoint.rsplit("/", 1)[1]]
        if endpoint == root + "/git/ref/heads/main":
            return {"ref": "refs/heads/main",
                    "object": {"type": "commit", "sha": self.heads["main"]}}
        if argv[:2] == ["pr", "view"]:
            row = next(row for row in self.pulls.values() if row["number"] == int(argv[2]))
            return {"number": row["number"], "headRefOid": row["head"]["sha"],
                    "headRefName": row["head"]["ref"], "baseRefName": "main",
                    "state": "OPEN", "isDraft": row["draft"], "isCrossRepository": False,
                    "reviewDecision": "APPROVED", "createdAt": "2026-01-01T00:00:00Z"}
        raise AssertionError(endpoint)

    def threads(self, repository, number):
        assert repository == REPO and number == 1
        return []

    def quiet_since(self, repository, number, head, created):
        assert repository == REPO and number == 1
        assert head == next(iter(self.pulls.values()))["head"]["sha"]
        return created

    def squash_first(self, branch):
        row = self.pulls[branch]
        parent, accepted = self.heads["main"], row["head"]["sha"]
        tree = git(self.repo, "rev-parse", accepted + "^{tree}")
        squash = git(self.repo, "commit-tree", tree, "-p", parent, "-m", "fixture squash")
        assert squash != accepted
        row.update(state="closed", draft=False, merged=True, merge_commit_sha=squash)
        self.merges[squash] = {"sha": squash, "parents": [{"sha": parent}],
                              "commit": {"tree": {"sha": tree}}}
        self.heads["main"] = squash
        return squash


def test_two_local_acceptances_survive_outage_and_first_squash_without_duplicate_or_unsafe_second_push(
        tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    git(repo, "config", "core.autocrlf", "false")
    git(repo, "remote", "add", "origin", f"https://github.com/{REPO}.git")
    (repo / "base.py").write_text("value = 0\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")
    owner = tmp_path / "fixture-owner"
    owner.mkdir()
    grant_owner_authority(owner)
    refs = LocalGitRefs(repo, owner_state_root=owner)
    refs.bootstrap_accepted(base)
    store = local.LocalFirstState(tmp_path / "state.sqlite")
    policy = VerificationPolicy(repository=REPO, required_checks=("format", "tests"),
                                product_reality_required=False)
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    monkeypatch.setattr(local, "_utc", lambda: now[0].isoformat())
    remote = FakeGitHub(repo, base)
    monkeypatch.setattr(transport, "remote_head", remote.head)
    monkeypatch.setattr(transport, "_run", remote.run)
    adapter = transport.AcceptedPublicationTransport(
        repo, authority=lambda _job, _action: True, api=remote.api, review_port=remote)

    def accept(ident, parent):
        (repo / f"{ident}.py").write_text("value = 1\n", encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", ident)
        sha = git(repo, "rev-parse", "HEAD")
        evidence = tmp_path / f"{ident}.json"
        evidence.write_text(json.dumps({
            "schema_version": 3, "repository": REPO, "head_sha": sha,
            "mode": "FULL", "status": "GREEN", "active_check": None,
            "results": [{"name": name, "returncode": 0, "timed_out": False,
                         "interrupted": False} for name in ("format", "tests")],
        }), encoding="utf-8")
        args = dict(repo=repo, state=store, refs=refs, milestone_id=ident,
                    evidence_path=evidence, policy=policy)
        prepare_verified_acceptance(**args, accepted_base_sha=parent, target_sha=sha)
        receipt = commit_or_recover_prepared_acceptance(**args)
        job = PublicationJob(
            publication_id=ident, repository=REPO, milestone_id=ident,
            accepted_sha=sha, parent_accepted_sha=parent, github_base_sha=base,
            verification_receipt_ref=receipt.evidence_sha256, product_reality_receipt_ref=None,
            required_ci=("test",), required_review_policy="one-approval",
            publication_branch=f"iron-god/publication/{ident}", current_state="READY_TO_PUBLISH")
        assert store.bind_publication_contract(job)
        return sha

    def transition(ident, before, after):
        store.transition_publication(milestone_id=ident, expected_state=before, next_state=after)

    first = accept("feature-A", base)
    transition("feature-A", "READY", "PUSHING")
    assert not adapter.push_branch(store.publication_job("feature-A")).ok
    assert remote.writes == [] and remote.pulls == {}
    # The fixture proves no remote write occurred: this is not an ambiguous
    # real-world push whose outcome would need independent reconciliation.
    store.defer_transport_failure(milestone_id="feature-A", detail="confirmed fixture outage")
    store = local.LocalFirstState(store.path)
    advice = select_next_after_acceptance(
        state=store, refs=refs, owner_state_root=owner, milestone_id="feature-A",
        controller={"mode": "candidate_mode", "candidate_execution_authorized": True,
                    "slices": [{"id": "IG-B", "state": "ELIGIBLE"}]},
        handoffs={"IG-B": {"slice_id": "IG-B", "state": "ELIGIBLE", "repository": REPO,
                           "exact_base_sha": first, "requires_milestones": ["feature-A"],
                           "worktree_name": "fixture-b", "branch": "iron-god/fixture-b"}})
    assert advice.status == "READY_FOR_LEASED_DISPATCH"
    second = accept("feature-B", first)
    assert remote.writes == [] and refs.accepted() == second
    accepted = store.snapshot()["milestones"]
    store = local.LocalFirstState(store.path)
    with pytest.raises(local.LocalStateError, match="RETRY_NOT_DUE"):
        transition("feature-A", "DEFERRED", "PUSHING")
    now[0] += timedelta(seconds=30)
    remote.online = True
    transition("feature-A", "DEFERRED", "PUSHING")
    a, b = (store.publication_job(ident) for ident in ("feature-A", "feature-B"))
    assert decide_active_publication(REPO, (b, a)).active_publication_id == a.publication_id
    with pytest.raises(local.LocalStateError):
        transition("feature-B", "READY", "PUSHING")
    assert adapter.push_branch(a).ok
    assert adapter.push_branch(a).ok
    assert adapter.open_pull_request(replace(a, current_state="BRANCH_PUBLISHED")).pr_number == 1
    assert adapter.open_pull_request(replace(a, current_state="BRANCH_PUBLISHED")).pr_number == 1
    assert remote.writes == [("push", a.publication_branch), ("pr", a.publication_branch)]
    transition("feature-A", "PUSHING", "PR_OPEN")
    transition("feature-A", "PR_OPEN", "CI_PENDING")
    assert adapter.get_ci_status(store.publication_job("feature-A")) == "success"
    transition("feature-A", "CI_PENDING", "REVIEW_PENDING")
    remote.pulls[a.publication_branch]["draft"] = False
    assert adapter.get_review_status(store.publication_job("feature-A")) == "approved"
    transition("feature-A", "REVIEW_PENDING", "MERGE_READY")
    # Simulated external squash, not a production merge authorization.
    released = remote.squash_first(a.publication_branch)
    transition("feature-A", "MERGE_READY", "MERGED")
    store = local.LocalFirstState(store.path)
    a, b = (store.publication_job(ident) for ident in ("feature-A", "feature-B"))
    result = ReleaseSyncObserver(remote.api).observe(repo, a, 1, (b,))
    assert result.new_released_sha == released
    assert result.rebased_queued_jobs == ()
    assert result.reconciliation_required_ids == ("feature-B",)
    # Until a separately verified reconciliation is implemented, changing
    # the base in memory cannot make the protected B commit publishable.
    assert not adapter.push_branch(replace(b, current_state="PUSHING")).ok
    assert not adapter.push_branch(replace(b, current_state="PUSHING", github_base_sha=released)).ok
    assert remote.writes == [("push", a.publication_branch), ("pr", a.publication_branch)]
    assert refs.get("milestone", "feature-A") == first
    assert refs.get("milestone", "feature-B") == refs.accepted() == second
    assert store.snapshot()["milestones"] == accepted
    assert store.publication_job("feature-B") == b

    # Q8b: a freshly proposed commit must preserve B's entire tree and
    # have the exact observed release as its sole parent. The evidence
    # alone cannot adopt the new identity or carry over B's verification.
    observer = ReleaseSyncObserver(remote.api)
    tree = git(repo, "rev-parse", second + "^{tree}")
    candidate = git(repo, "commit-tree", tree, "-p", released, "-m", "fixture reconciled B")
    before_refs = git(repo, "for-each-ref", "--format=%(refname) %(objectname)")
    evidence = observe_successor_tree(repo, a, 1, b, candidate, observer=observer)
    assert evidence.candidate_sha == candidate and evidence.candidate_tree_sha == tree
    assert evidence.released_sha == released and evidence.original_accepted_sha == second
    assert evidence.requires_fresh_verification and not evidence.can_publish
    wrong_tree = git(repo, "rev-parse", first + "^{tree}")
    wrong = git(repo, "commit-tree", wrong_tree, "-p", released, "-m", "wrong tree")
    with pytest.raises(PostMergeSyncError, match="SUCCESSOR_TREE_MISMATCH"):
        observe_successor_tree(repo, a, 1, b, wrong, observer=observer)
    wrong = git(repo, "commit-tree", tree, "-p", first, "-m", "wrong parent")
    with pytest.raises(PostMergeSyncError, match="SUCCESSOR_PARENT_MISMATCH"):
        observe_successor_tree(repo, a, 1, b, wrong, observer=observer)
    with pytest.raises(PostMergeSyncError, match="SUCCESSOR_IDENTITY_UNVERIFIED"):
        observe_successor_tree(repo, a, 1, replace(b, github_base_sha=released),
                               candidate, observer=observer)
    remote.heads["main"] = candidate
    with pytest.raises(PostMergeSyncError, match="REMOTE_DEFAULT_BRANCH_MOVED"):
        observe_successor_tree(repo, a, 1, b, candidate, observer=observer)
    remote.heads["main"] = released
    assert git(repo, "for-each-ref", "--format=%(refname) %(objectname)") == before_refs
    assert store.snapshot()["milestones"] == accepted
    assert store.publication_job("feature-B") == b
    assert remote.writes == [("push", a.publication_branch), ("pr", a.publication_branch)]


    # Q8c: fresh native verification binds the proposed identity, not the
    # protected original B receipt. The candidate is deliberately not adopted.
    git(repo, "checkout", "--detach", candidate)
    evidence_path = tmp_path / "feature-B.json"
    fresh_args = dict(observer=observer, evidence_path=evidence_path, policy=policy,
                      owner_state_root=owner)

    def verify_successor(**overrides):
        return verify_successor_candidate(repo, a, 1, b, candidate,
                                          **{**fresh_args, **overrides})

    with pytest.raises(PostMergeSyncError, match="NOT_EXACT_GREEN_NATIVE_PREFLIGHT"):
        verify_successor()
    stale_receipt = evidence_path.read_bytes()
    fresh_path = tmp_path / "reconciled-B.json"
    fresh = json.loads(stale_receipt)
    fresh["head_sha"] = candidate
    fresh_path.write_text(json.dumps(fresh), encoding="utf-8")
    fresh_args["evidence_path"] = fresh_path
    qualified = verify_successor()
    assert qualified.tree == evidence
    assert qualified.preflight.head_sha == candidate
    assert qualified.preflight.repository == REPO
    assert qualified.preflight.evidence_sha256 != b.verification_receipt_ref
    assert not qualified.can_publish and not qualified.tree.can_publish
    assert verify_successor() == qualified
    with pytest.raises(PostMergeSyncError, match="SUCCESSOR_POLICY_REPOSITORY_MISMATCH"):
        verify_successor(policy=replace(policy, repository="fixture/other"))
    with pytest.raises(PostMergeSyncError, match="PRODUCT_REALITY_ADAPTER_REQUIRED"):
        verify_successor(policy=replace(policy, product_reality_required=True))
    fresh["status"] = "RED"
    fresh_path.write_text(json.dumps(fresh), encoding="utf-8")
    with pytest.raises(PostMergeSyncError, match="NOT_EXACT_GREEN_NATIVE_PREFLIGHT"):
        verify_successor()
    fresh["status"] = "GREEN"
    fresh_path.write_text(json.dumps(fresh), encoding="utf-8")

    # A later receipt observation must match the first byte-for-byte.
    from project_orchestrator import iron_god_successor_reconciliation as reconciliation
    real_verify = reconciliation.verify_preflight
    calls = []

    def changed_receipt(**kwargs):
        result = real_verify(**kwargs)
        if not calls:
            fresh_path.write_text(json.dumps(fresh, indent=2), encoding="utf-8")
        calls.append(result)
        return result

    monkeypatch.setattr(reconciliation, "verify_preflight", changed_receipt)
    with pytest.raises(PostMergeSyncError, match="SUCCESSOR_VERIFICATION_CHANGED"):
        verify_successor()
    assert len(calls) == 2
    assert evidence_path.read_bytes() == stale_receipt
    assert git(repo, "for-each-ref", "--format=%(refname) %(objectname)") == before_refs
    assert store.snapshot()["milestones"] == accepted
    assert store.publication_job("feature-B") == b
    assert remote.writes == [("push", a.publication_branch), ("pr", a.publication_branch)]
