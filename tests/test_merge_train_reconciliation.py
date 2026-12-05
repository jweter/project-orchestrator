import subprocess

import pytest

from project_orchestrator.merge_train_reconciliation import prove


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], stderr=subprocess.PIPE,
    ).decode().strip()


def commit(repo, name, text):
    (repo / name).write_bytes(text.encode("utf-8"))
    git(repo, "add", name)
    git(repo, "commit", "-m", name)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def stack(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "core.autocrlf", "false")
    commit(repo, "base.txt", "base\n")
    git(repo, "checkout", "-b", "parent")
    parent = commit(repo, "game.txt", "parent\n")
    git(repo, "checkout", "-b", "child")
    child = commit(repo, "game.txt", "parent\nchild\n")
    git(repo, "checkout", "main")
    git(repo, "merge", "--squash", "parent")
    git(repo, "commit", "-m", "squash parent")
    merged = git(repo, "rev-parse", "HEAD")
    main = commit(repo, "unrelated.txt", "independent\n")
    return repo, {
        "parent": 1, "child": 2, "parent_head": parent,
        "parent_merge": merged, "child_head": child, "main_head": main,
    }


def test_squash_reconciliation_keeps_unique_work_and_other_main_changes(stack):
    repo, args = stack
    refs = git(repo, "show-ref")
    status = git(repo, "status", "--porcelain")
    index = (repo / ".git" / "index").read_bytes()
    result = prove(repo, **args)
    assert result.action == "CANDIDATE_TREE_PROVEN_REQUIRES_FRESH_GATES"
    assert git(repo, "show", result.candidate_tree + ":game.txt") == "parent\nchild"
    assert git(repo, "show", result.candidate_tree + ":unrelated.txt") == "independent"
    assert git(repo, "show-ref") == refs
    assert git(repo, "status", "--porcelain") == status
    assert (repo / ".git" / "index").read_bytes() == index
    assert git(repo, "rev-parse", "HEAD") == args["main_head"]
    assert prove(repo, **args) == result


def test_same_file_main_change_blocks_reconciliation(stack):
    repo, args = stack
    args["main_head"] = commit(repo, "game.txt", "parent\nmain edit\n")
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        prove(repo, **args)


def test_wrong_parent_merge_is_rejected(stack):
    repo, args = stack
    args["parent_merge"] = args["main_head"]
    with pytest.raises(ValueError, match="parent squash delta"):
        prove(repo, **args)


def test_unmerged_parent_is_rejected(stack):
    repo, args = stack
    args["parent_merge"] = args["parent_head"]
    with pytest.raises(subprocess.CalledProcessError):
        prove(repo, **args)


def test_child_must_descend_from_exact_parent(stack):
    repo, args = stack
    args["child_head"] = args["main_head"]
    with pytest.raises(subprocess.CalledProcessError):
        prove(repo, **args)


def test_empty_child_and_short_sha_are_rejected(stack):
    repo, args = stack
    args["child_head"] = args["parent_head"]
    with pytest.raises(ValueError, match="no unique"):
        prove(repo, **args)
    args["child_head"] = args["parent_head"][:10]
    with pytest.raises(ValueError, match="full commit"):
        prove(repo, **args)


def test_binary_addition_is_preserved(stack):
    repo, args = stack
    git(repo, "checkout", "child")
    (repo / "data.bin").write_bytes(b"\x00\xff\x01")
    git(repo, "add", "data.bin")
    git(repo, "commit", "-m", "binary")
    args["child_head"] = git(repo, "rev-parse", "HEAD")
    result = prove(repo, **args)
    assert subprocess.check_output(
        ["git", "-C", str(repo), "show", result.candidate_tree + ":data.bin"],
    ) == b"\x00\xff\x01"


def test_live_snapshot_change_and_non_draft_block(stack, monkeypatch):
    from project_orchestrator import merge_train_reconciliation as module

    repo, args = stack
    git(repo, "remote", "add", "origin", "https://github.com/owner/repo.git")
    state = {"draft": True, "reads": 0}
    def api(command):
        endpoint = command[-1]
        if endpoint == "repos/owner/repo":
            return {"default_branch": "main", "id": 7}
        def side(ref, sha):
            return {"ref": ref, "sha": sha, "repo": {"id": 7}}
        if endpoint.endswith("/pulls/1"):
            return {"number": 1, "merged": True, "state": "closed",
                    "base": side("main", args["main_head"]),
                    "head": side("parent", args["parent_head"]),
                    "merge_commit_sha": args["parent_merge"]}
        if endpoint.endswith("/pulls/2"):
            return {"number": 2, "state": "open", "draft": state["draft"],
                    "base": side("parent", args["parent_head"]),
                    "head": side("child", args["child_head"])}
        if endpoint.endswith("/heads/main"):
            state["reads"] += 1
            return {"object": {"sha": args["main_head"] if state["reads"] == 1 else "f" * 40}}
        if endpoint.endswith("/heads/parent"):
            return {"object": {"sha": args["parent_head"]}}
        if endpoint.endswith("/heads/child"):
            return {"object": {"sha": args["child_head"]}}
        raise AssertionError(endpoint)
    monkeypatch.setattr(module, "_gh_json", api)
    with pytest.raises(ValueError, match="changed during proof"):
        module.observe_and_prove("owner/repo", repo, 1, 2)
    state["draft"] = False
    with pytest.raises(ValueError, match="direct open draft"):
        module.observe_and_prove("owner/repo", repo, 1, 2)


@pytest.mark.parametrize("format", ["log", "diff", "short"])
def test_gitlink_changes_preserved_despite_inherited_diff_configuration(stack, format):
    repo, args = stack
    # Use existing real commit IDs as gitlink targets; no network or
    # submodule checkout is required to verify the exact tree object.
    old_link = args["parent_head"]
    new_link = args["child_head"]
    git(repo, "checkout", "child")
    git(repo, "update-index", "--add", "--cacheinfo", "160000," + new_link + ",vendor")
    git(repo, "commit", "-m", "child adds gitlink")
    args["child_head"] = git(repo, "rev-parse", "HEAD")
    git(repo, "config", "diff.ignoreSubmodules", "all")
    git(repo, "config", "diff.submodule", format)
    result = prove(repo, **args)
    assert git(repo, "ls-tree", result.candidate_tree, "vendor") == (
        "160000 commit " + new_link + "\tvendor"
    )
    assert git(repo, "show", result.candidate_tree + ":game.txt") == "parent\nchild"
    # A gitlink change already on main is not interchangeable with the
    # child addition, even if the global diff setting hides it.
    git(repo, "checkout", "main")
    git(repo, "update-index", "--add", "--cacheinfo", "160000," + old_link + ",vendor")
    git(repo, "commit", "-m", "independent conflicting gitlink")
    args["main_head"] = git(repo, "rev-parse", "HEAD")
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        prove(repo, **args)


@pytest.mark.parametrize("settings", [
    {"color.ui": "always"},
    {"diff.noprefix": "true"},
    {"diff.mnemonicPrefix": "true"},
    {"diff.context": "0"},
    {"diff.outputIndicatorNew": ">", "diff.outputIndicatorOld": "<",
     "diff.outputIndicatorContext": "."},
    {"color.ui": "always", "diff.noprefix": "true", "diff.context": "0"},
])
def test_reconciliation_ignores_patch_presentation_config(stack, settings):
    repo, args = stack
    baseline = prove(repo, **args)
    for key, value in settings.items():
        git(repo, "config", key, value)
    assert prove(repo, **args) == baseline


@pytest.mark.parametrize("target", ["child_head", "parent_head", "parent_merge", "main_head"])
def test_reconciliation_uses_real_objects_despite_replace_refs(stack, target):
    repo, args = stack
    baseline = prove(repo, **args)
    git(repo, "checkout", "--detach", args[target])
    replacement = commit(repo, "game.txt", "replacement content\n")
    git(repo, "replace", args[target], replacement)
    assert prove(repo, **args) == baseline
    assert subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(repo), "show",
         baseline.candidate_tree + ":game.txt"],
    ) == b"parent\nchild\n"
