from copy import deepcopy

import pytest

from project_orchestrator.merge_train_github import GitHubStackObserver

REPO = "jweter/Project-Everward"


def fixture():
    root = f"repos/{REPO}"
    def side(name, sha):
        return {"ref": name, "sha": sha, "repo": {"id": 7}}
    def ref(name, sha):
        return {"ref": f"refs/heads/{name}", "object": {"type": "commit", "sha": sha}}
    rows = {
        root: {"id": 7, "default_branch": "main"},
        f"{root}/pulls/1": {"number": 1, "head": side("stack/parent", "a" * 40),
                            "base": side("main", "b" * 40), "state": "closed",
                            "merged": True, "merge_commit_sha": "c" * 40},
        f"{root}/pulls/2": {"number": 2, "head": side("stack/child", "d" * 40),
                            "base": side("stack/parent", "a" * 40), "state": "open",
                            "draft": True, "auto_merge": None},
        f"{root}/git/ref/heads/main": ref("main", "b" * 40),
        f"{root}/git/ref/heads/stack/parent": ref("stack/parent", "a" * 40),
        f"{root}/git/ref/heads/stack/child": ref("stack/child", "e" * 40),
    }
    def api(args):
        assert args[0] == "api"
        assert len(args) == 2
        return deepcopy(rows[args[1]])
    return rows, api


def test_observe_independent_branch_and_pr_head():
    _, api = fixture()
    state = GitHubStackObserver(api).stable_snapshot(REPO, 1, 2)
    assert state.branch_head == "e" * 40
    assert state.pr_head == "d" * 40
    assert state.main_head == "b" * 40
    assert state.parent_merge == "c" * 40
    assert state.child_open_draft and state.parent_merged_to_default


def test_observe_open_parent_is_not_merge_evidence():
    rows, api = fixture()
    rows[f"repos/{REPO}/pulls/1"].update(state="open", merged=False)
    state = GitHubStackObserver(api).stable_snapshot(REPO, 1, 2)
    assert not state.parent_merged_to_default
    assert state.parent_merge == ""


@pytest.mark.parametrize("auto_merge", [True, {}, "missing"])
def test_auto_merge_or_unknown_disables_child_draft(auto_merge):
    rows, api = fixture()
    child = rows[f"repos/{REPO}/pulls/2"]
    if auto_merge == "missing":
        child.pop("auto_merge")
    else:
        child["auto_merge"] = auto_merge
    assert not GitHubStackObserver(api).stable_snapshot(REPO, 1, 2).child_open_draft


@pytest.mark.parametrize("defect", ["fork", "parent_drift", "wrong_ref", "bad_sha", "missing_ref"])
def test_observation_rejects_invalid_identity(defect):
    rows, api = fixture()
    root = f"repos/{REPO}"
    if defect == "fork":
        rows[f"{root}/pulls/2"]["head"]["repo"]["id"] = 8
    elif defect == "parent_drift":
        rows[f"{root}/git/ref/heads/stack/parent"]["object"]["sha"] = "f" * 40
    elif defect == "wrong_ref":
        rows[f"{root}/git/ref/heads/main"]["ref"] = "refs/heads/other"
    elif defect == "bad_sha":
        rows[f"{root}/git/ref/heads/main"]["object"]["sha"] = "abc"
    else:
        del rows[f"{root}/git/ref/heads/stack/child"]
    with pytest.raises((ValueError, KeyError)):
        GitHubStackObserver(api).stable_snapshot(REPO, 1, 2)


def test_stable_snapshot_rejects_drift():
    rows, api = fixture()
    endpoint = f"repos/{REPO}/git/ref/heads/main"
    def drifting(args):
        result = api(args)
        if args[-1] == endpoint:
            rows[endpoint]["object"]["sha"] = "f" * 40
        return result
    with pytest.raises(ValueError, match="changed during observation"):
        GitHubStackObserver(drifting).stable_snapshot(REPO, 1, 2)


def test_write_methods_refuse_without_transport():
    _, api = fixture()
    observer = GitHubStackObserver(api)
    with pytest.raises(PermissionError):
        observer.fast_forward(None, None)
    with pytest.raises(PermissionError):
        observer.retarget(None, None)


def test_unauthorized_repository_never_queried():
    def unexpected(args):
        raise AssertionError("network call must not happen")
    with pytest.raises(ValueError):
        GitHubStackObserver(unexpected).stable_snapshot("other/repo", 1, 2)
