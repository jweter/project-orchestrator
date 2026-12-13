from pathlib import Path

import pytest

from project_orchestrator import iron_god_checkpoint_publication as cp


REPO = "jweter/VoiceStudio"
PID = "PRODUCT-VOICE-123"
HEAD, BASE = "a" * 40, "b" * 40
BRANCH = cp.branch_name(PID)


@pytest.fixture
def world(monkeypatch):
    row = {"repository": REPO, "packet_id": PID, "head_sha": HEAD, "base_sha": BASE,
           "kind": "INCOMPLETE_IMPLEMENTATION", "completion_verified": False, "preflight_passed": False,
           "published": False, "ref": f"refs/iron-god/checkpoints/{PID.lower()}",
           "remaining_criteria": ["native preflight passes"]}
    state = {"head": None, "prs": [], "pushes": 0, "creates": 0, "allowed": True, "protected": True, "claim": True}
    def run(*args):
        if "get-url" in args:
            return f"https://github.com/{REPO}.git"
        if "rev-parse" in args:
            return HEAD
        assert "merge-base" in args
        return ""
    monkeypatch.setattr(cp, "_run", run)
    def push(clone, branch, head):
        assert branch == BRANCH and head == HEAD and state["head"] is None
        state.update(head=head, pushes=state["pushes"] + 1)
    def create(repo, branch, title, body):
        assert repo == REPO and branch == BRANCH and "Incomplete implementation" in body
        state["creates"] += 1
        state["prs"] = [{"number": 4, "url": f"https://github.com/{REPO}/pull/4", "state": "OPEN",
                         "isDraft": True, "isCrossRepository": False, "headRefName": branch,
                         "headRefOid": HEAD, "headRepository": {"nameWithOwner": REPO}, "baseRefName": "main"}]
    def publish(**overrides):
        options = dict(authorized=lambda: state["allowed"], protection_ready=lambda repo: state["protected"],
                       current_claim=lambda: state["claim"], observe_head=lambda *_: state["head"],
                       observe_prs=lambda *_: state["prs"], push_new=push, open_draft=create)
        options.update(overrides)
        return cp.publish_checkpoint(Path("clone"), row, **options)
    return state, row, publish


def test_draft_creation_is_replayable_without_another_push_or_pr(world):
    state, _, publish = world
    result = publish()
    assert result == publish() and result["is_draft"] is True
    assert state["pushes"] == state["creates"] == 1


def test_recovers_existing_branch_after_interrupted_push(world):
    state, _, publish = world
    state["head"] = HEAD
    assert publish()["number"] == 4
    assert state["pushes"] == 0 and state["creates"] == 1


@pytest.mark.parametrize("key", ["allowed", "protected", "claim"])
def test_no_mutations_without_all_current_fences(world, key):
    state, _, publish = world
    state[key] = False
    with pytest.raises(cp.CheckpointPublicationError, match="NOT_AUTHORIZED"):
        publish()
    assert state["pushes"] == state["creates"] == 0


def test_moved_remote_branch_never_overwritten(world):
    state, _, publish = world
    state["head"] = BASE
    with pytest.raises(cp.CheckpointPublicationError, match="REMOTE_HEAD_CHANGED"):
        publish()
    assert state["pushes"] == state["creates"] == 0


@pytest.mark.parametrize("change", [{"isDraft": False}, {"state": "CLOSED"}, {"headRefOid": BASE},
                                     {"isCrossRepository": True}, {"baseRefName": "release"}])
def test_existing_wrong_pr_never_reopened_or_replaced(world, change):
    state, _, publish = world
    publish()
    state["prs"][0].update(change)
    with pytest.raises(cp.CheckpointPublicationError, match="PR_IDENTITY_CHANGED"):
        publish()
    assert state["pushes"] == state["creates"] == 1


def test_create_only_push_has_explicit_absence_fence(monkeypatch):
    calls = []
    monkeypatch.setattr(cp, "_run", lambda *args: calls.append(args))
    cp.create_branch(Path("clone"), BRANCH, HEAD)
    ref = "refs/heads/" + BRANCH
    assert calls == [("git", "-C", "clone", "push", f"--force-with-lease={ref}:", "origin", f"{HEAD}:{ref}")]


def test_create_only_lease_refuses_even_a_fast_forward_of_existing_branch(tmp_path):
    import subprocess
    def git(cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()
    git(tmp_path, "init", "--bare", "remote.git")
    git(tmp_path, "init", "-b", "main", "clone")
    clone = tmp_path / "clone"
    git(clone, "remote", "add", "origin", str(tmp_path / "remote.git"))
    for message in ("first", "second"):
        git(clone, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "commit", "--allow-empty", "-m", message)
        if message == "first":
            first = git(clone, "rev-parse", "HEAD")
            cp.create_branch(clone, BRANCH, first)
    second = git(clone, "rev-parse", "HEAD")
    assert cp.remote_head(clone, BRANCH) == first
    with pytest.raises(cp.CheckpointPublicationError):
        cp.create_branch(clone, BRANCH, second)
    assert cp.remote_head(clone, BRANCH) == first


def test_create_response_lost_after_github_accepts_it(world):
    state, _, publish = world
    def ambiguous(repo, branch, title, body):
        state["creates"] += 1
        state["prs"] = [{"number": 4, "url": f"https://github.com/{REPO}/pull/4", "state": "OPEN",
                         "isDraft": True, "isCrossRepository": False, "headRefName": branch,
                         "headRefOid": HEAD, "headRepository": {"nameWithOwner": REPO}, "baseRefName": "main"}]
        raise cp.CheckpointPublicationError("lost response")
    with pytest.raises(cp.CheckpointPublicationError, match="lost response"):
        publish(open_draft=ambiguous)
    assert publish()["number"] == 4
    assert state["pushes"] == state["creates"] == 1


def test_same_branch_update_uses_exact_prior_and_is_replayable(world, monkeypatch):
    state, _, publish = world
    pr = publish()
    new_head = "c" * 40
    def run(*args):
        if "get-url" in args:
            return f"https://github.com/{REPO}.git"
        if "rev-parse" in args:
            return new_head
        assert "merge-base" in args
        return ""
    monkeypatch.setattr(cp, "_run", run)
    def push(clone, branch, previous, head):
        assert branch == BRANCH and previous == HEAD and head == new_head
        state.update(head=head, pushes=state["pushes"] + 1)
        state["prs"][0]["headRefOid"] = head
    kwargs = dict(candidate_ref="refs/iron-god/accepted/continuation-1", authorized=lambda: state["allowed"],
                  current_claim=lambda: state["claim"], protection_ready=lambda _: state["protected"],
                  observe_head=lambda *_: state["head"], observe_prs=lambda *_: state["prs"], push=push)
    result = cp.update_draft(Path("clone"), REPO, PID, pr, new_head, **kwargs)
    assert result == cp.update_draft(Path("clone"), REPO, PID, pr, new_head, **kwargs)
    assert result["number"] == pr["number"] and result["is_draft"] is True and result["head_sha"] == new_head
    assert state["pushes"] == 2 and state["creates"] == 1
    state["head"] = BASE
    with pytest.raises(cp.CheckpointPublicationError, match="REMOTE_HEAD_CHANGED"):
        cp.update_draft(Path("clone"), REPO, PID, pr, new_head, **kwargs)
    assert state["pushes"] == 2


def test_advance_branch_is_fast_forward_and_compare_and_swap(tmp_path):
    import subprocess
    def git(cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()
    git(tmp_path, "init", "--bare", "remote.git")
    git(tmp_path, "init", "-b", "main", "clone")
    clone = tmp_path / "clone"
    git(clone, "remote", "add", "origin", str(tmp_path / "remote.git"))
    heads = []
    for message in ("first", "second", "third"):
        git(clone, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "commit", "--allow-empty", "-m", message)
        heads.append(git(clone, "rev-parse", "HEAD"))
    first, second, third = heads
    cp.create_branch(clone, BRANCH, first)
    cp.advance_branch(clone, BRANCH, first, second)
    with pytest.raises(cp.CheckpointPublicationError):
        cp.advance_branch(clone, BRANCH, first, third)
    with pytest.raises(cp.CheckpointPublicationError):
        cp.advance_branch(clone, BRANCH, second, first)
    assert cp.remote_head(clone, BRANCH) == second
    cp.advance_branch(clone, BRANCH, second, third)
    assert cp.remote_head(clone, BRANCH) == third


@pytest.mark.parametrize("changed", [False, True])
def test_other_pr_scope_excludes_only_owned_draft(world, monkeypatch, changed):
    state, _, publish = world
    pr = publish()
    own = {**state["prs"][0], "files": [{"path": "pkg/module.py"}], "changedFiles": 1}
    if changed:
        own["headRefOid"] = BASE
    foreign = {"number": 5, "files": [{"path": "pkg/module.py"}, {"path": "pkg/other.py"}], "changedFiles": 2}
    import json
    monkeypatch.setattr(cp, "_run", lambda *_: json.dumps([own, foreign]))
    if changed:
        with pytest.raises(cp.CheckpointPublicationError, match="PR_IDENTITY_CHANGED"):
            cp.other_pr_paths(REPO, PID, pr)
    else:
        assert cp.other_pr_paths(REPO, PID, pr) == ["pkg/module.py", "pkg/other.py"]


@pytest.mark.parametrize("mode", ["green", "pending", "failed", "denied", "stale", "already_ready"])
def test_ready_requires_exact_completed_draft_checks_and_current_claim(world, monkeypatch, mode):
    state, _, publish = world
    pr = publish()
    import json
    row = {**state["prs"][0], "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]}
    if mode == "pending":
        row["statusCheckRollup"][0]["status"] = "IN_PROGRESS"
    if mode == "failed":
        row["statusCheckRollup"][0].update(name="unit tests", conclusion="FAILURE")
    if mode == "stale":
        row["headRefOid"] = BASE
    if mode == "already_ready":
        row["isDraft"] = False
    calls = []
    def run(*args):
        if "ready" in args:
            calls.append(args)
            row["isDraft"] = False
            return ""
        return json.dumps(row)
    monkeypatch.setattr(cp, "_run", run)
    kwargs = dict(authorized=lambda: mode != "denied", current_claim=lambda: True, ready_intent=True)
    if mode in {"stale", "denied", "failed"}:
        with pytest.raises(cp.CheckpointPublicationError):
            cp.ready_checkpoint(REPO, PID, pr, **kwargs)
    else:
        assert cp.ready_checkpoint(REPO, PID, pr, **kwargs) is (mode != "pending")
    assert len(calls) == (1 if mode == "green" else 0)


def test_checkpoint_branch_runs_full_preflight_without_automatic_ready():
    root = Path(__file__).resolve().parents[1]
    preflight = (root / ".github/workflows/preflight.yml").read_text(encoding="utf-8")
    promotion = (root / ".github/workflows/promote-preflight-green.yml").read_text(encoding="utf-8")
    assert '"iron-god/checkpoint/**"' in preflight
    assert "iron-god/checkpoint/" in promotion and "Checkpoint draft requires explicit implementation completion." in promotion


def test_early_checkpoint_description_does_not_claim_native_preflight_ran(world):
    state, row, publish = world
    row.update(failure_stage="SLICE_TESTS", failure_returncode=1, preflight_returncode=None)
    bodies = []
    def create(repo, branch, title, body):
        bodies.append(body)
        state["creates"] += 1
        state["prs"] = [{"number": 4, "url": f"https://github.com/{REPO}/pull/4", "state": "OPEN",
                         "isDraft": True, "isCrossRepository": False, "headRefName": branch,
                         "headRefOid": HEAD, "headRepository": {"nameWithOwner": REPO}, "baseRefName": "main"}]
    assert publish(open_draft=create)["is_draft"]
    assert "Targeted slice tests failed; native preflight not run." in bodies[0]
    assert "Native preflight failed." not in bodies[0]


@pytest.mark.parametrize("mode", ["scoped", "outside", "cancelled", "stale", "no_annotation", "racing", "other_app", "pending"])
def test_scoped_ci_failure_only_exact_actions_annotations(world, monkeypatch, mode):
    import json
    state, _, publish = world
    pr = publish()
    rollup = [{"name": "tests", "status": "COMPLETED", "conclusion": "FAILURE"}]
    if mode == "cancelled":
        rollup[0]["conclusion"] = "CANCELLED"
    if mode == "pending":
        rollup.append({"name": "preflight", "status": "IN_PROGRESS", "conclusion": ""})
    row = {**state["prs"][0], "statusCheckRollup": rollup}
    run = {"id": 7, "name": "tests", "head_sha": BASE if mode == "stale" else HEAD, "status": "completed",
           "conclusion": "failure", "app": {"slug": "other" if mode == "other_app" else "github-actions"},
           "output": {"annotations_count": 0 if mode == "no_annotation" else 1}}
    ann = [{"path": "engineering/preflight.py" if mode == "outside" else "pkg/module.py",
            "annotation_level": "failure", "start_line": 2, "message": "assertion failed"}]
    reads = []
    def api(*args):
        if "view" in args:
            return json.dumps(row)
        if "commits/" in args[-1]:
            reads.append(1)
            return json.dumps({"total_count": 1, "check_runs": [{**run, "id": 8 if mode == "racing" and len(reads) > 1 else 7}]})
        assert "check-runs/7/annotations" in args[-1]
        return json.dumps(ann)
    monkeypatch.setattr(cp, "_run", api)
    result = cp.scoped_ci_failure(REPO, PID, pr, paths={"pkg/module.py", "tests/test_module.py"})
    if mode == "scoped":
        assert result == {"head_sha": HEAD, "pr_number": pr["number"], "findings": [
            {"check": "tests", "run_id": 7, "path": "pkg/module.py", "line": 2, "message": "assertion failed"}]}
    else:
        assert result is None
