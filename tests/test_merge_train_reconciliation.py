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
    with pytest.raises(ValueError, match="exact prior parent tip"):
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


@pytest.fixture
def bare_stack(stack, tmp_path):
    repo, args = stack
    bare = tmp_path / "isolated.git"
    git(repo, "clone", "--bare", str(repo), str(bare))
    return bare, prove(bare, **args)


def test_stage_candidate_preserves_heads_and_is_idempotent(bare_stack):
    from project_orchestrator.merge_train_executor import stage

    bare, proof = bare_stack
    heads = git(bare, "for-each-ref", "refs/heads")
    result = stage(bare, proof, guard=lambda: True, refresh=lambda: proof)
    assert result.status == "LOCAL_CANDIDATE_REQUIRES_FRESH_GATES"
    assert git(bare, "rev-parse", result.staging_ref) == result.commit
    assert git(bare, "rev-list", "--parents", "-n", "1", result.commit).split() == [
        result.commit, proof.child_head, proof.main_head,
    ]
    assert git(bare, "merge-base", proof.main_head, result.commit) == proof.main_head
    assert git(bare, "show", result.commit + ":game.txt") == "parent\nchild"
    assert git(bare, "show", result.commit + ":unrelated.txt") == "independent"
    assert git(bare, "for-each-ref", "refs/heads") == heads
    assert stage(bare, proof, guard=lambda: True, refresh=lambda: proof) == result


def test_stage_denied_and_revoked_never_create_ref(bare_stack):
    from project_orchestrator.merge_train_executor import stage

    bare, proof = bare_stack
    with pytest.raises(PermissionError):
        stage(bare, proof, guard=lambda: False, refresh=lambda: proof)
    decisions = iter([True, True, False])
    with pytest.raises(PermissionError):
        stage(bare, proof, guard=lambda: next(decisions), refresh=lambda: proof)
    assert not git(bare, "for-each-ref", "refs/merge-train")


def test_stage_rejects_drift_before_ref_write(bare_stack):
    from dataclasses import replace
    from project_orchestrator.merge_train_executor import stage

    bare, proof = bare_stack
    observations = iter([proof, replace(proof, main_head="f" * 40)])
    with pytest.raises(ValueError, match="changed before local staging"):
        stage(bare, proof, guard=lambda: True, refresh=lambda: next(observations))
    assert not git(bare, "for-each-ref", "refs/merge-train")


def test_stage_never_overwrites_existing_candidate_ref(bare_stack):
    from project_orchestrator.merge_train_executor import stage

    bare, proof = bare_stack
    ref = f"refs/merge-train/candidates/{proof.child}/{proof.child_head}/{proof.main_head}"
    git(bare, "update-ref", ref, proof.child_head)
    with pytest.raises(ValueError, match="collision"):
        stage(bare, proof, guard=lambda: True, refresh=lambda: proof)
    assert git(bare, "rev-parse", ref) == proof.child_head


def test_stage_rejects_nonbare_and_forged_proof(stack, bare_stack):
    from dataclasses import replace
    from project_orchestrator.merge_train_executor import stage

    repo, _ = stack
    bare, proof = bare_stack
    with pytest.raises(ValueError, match="isolated bare"):
        stage(repo, proof, guard=lambda: True, refresh=lambda: proof)
    forged = replace(proof, delta_sha256="f" * 64)
    with pytest.raises(ValueError, match="proof mismatch"):
        stage(bare, forged, guard=lambda: True, refresh=lambda: forged)
    assert not git(bare, "for-each-ref", "refs/merge-train")


def test_ten_slice_squash_train_preserves_every_slice(tmp_path):
    from project_orchestrator.merge_train_executor import stage

    repo = tmp_path / "train"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "core.autocrlf", "false")
    initial = commit(repo, "game.txt", "genesis\n")
    original = [initial]
    for number in range(1, 11):
        git(repo, "checkout", "-b", f"slice-{number}")
        original.append(commit(
            repo, "game.txt", "genesis\n" + "".join(f"slice-{n}\n" for n in range(1, number + 1)),
        ))
    bare = tmp_path / "train.git"
    git(repo, "clone", "--bare", str(repo), str(bare))
    git(bare, "config", "user.name", "Test")
    git(bare, "config", "user.email", "test@example.invalid")
    main = initial
    parent_head = original[1]
    for number in range(1, 11):
        tree = git(bare, "rev-parse", parent_head + "^{tree}")
        merged = git(bare, "commit-tree", tree, "-p", main, "-m", f"squash slice {number}")
        git(bare, "update-ref", "refs/heads/main", merged, main)
        main = merged
        assert git(bare, "show", main + ":game.txt").splitlines() == [
            "genesis", *(f"slice-{n}" for n in range(1, number + 1)),
        ]
        if number == 10:
            break
        proof = prove(
            bare, parent=number, child=number + 1, parent_head=parent_head,
            parent_merge=merged, child_head=original[number + 1], main_head=main,
        )
        assert proof.historical_base == original[number]
        staged = stage(bare, proof, guard=lambda: True, refresh=lambda: proof)
        assert git(bare, "merge-base", original[number + 1], staged.commit) == original[number + 1]
        assert git(bare, "merge-base", main, staged.commit) == main
        git(bare, "update-ref", f"refs/heads/slice-{number + 1}", staged.commit, original[number + 1])
        parent_head = staged.commit
    assert git(bare, "rev-list", "--count", "main") == "11"


def test_historical_base_preserves_unrelated_main_changes(stack):
    from project_orchestrator.merge_train_executor import stage

    repo, args = stack
    git(repo, "checkout", "child")
    grandchild = commit(repo, "game.txt", "parent\nchild\ngrandchild\n")
    git(repo, "branch", "grandchild", grandchild)
    git(repo, "checkout", "main")
    bare = repo.parent / "historical.git"
    git(repo, "clone", "--bare", str(repo), str(bare))
    git(bare, "config", "user.name", "Test")
    git(bare, "config", "user.email", "test@example.invalid")
    proof = prove(bare, **args)
    staged = stage(bare, proof, guard=lambda: True, refresh=lambda: proof)
    tree = git(bare, "rev-parse", staged.commit + "^{tree}")
    merged = git(bare, "commit-tree", tree, "-p", args["main_head"], "-m", "squash child")
    result = prove(
        bare, parent=2, child=3, parent_head=staged.commit,
        parent_merge=merged, child_head=grandchild, main_head=merged,
    )
    assert result.historical_base == args["child_head"]
    assert git(bare, "show", result.candidate_tree + ":unrelated.txt") == "independent"
    assert git(bare, "show", result.candidate_tree + ":game.txt").splitlines() == [
        "parent", "child", "grandchild",
    ]


def test_arbitrary_linear_parent_advance_is_blocked(stack):
    repo, args = stack
    git(repo, "checkout", "parent")
    advanced = commit(repo, "extra.txt", "unrelated parent advance\n")
    git(repo, "checkout", "main")
    prior = git(repo, "rev-parse", "HEAD")
    git(repo, "merge", "--squash", "parent")
    git(repo, "commit", "-m", "squash advanced parent")
    merged = git(repo, "rev-parse", "HEAD")
    # Construct exact equivalent squash on top of the older parent base.
    # The advanced parent lacks the unrelated main file, so use a fresh
    # pre-squash ancestor for the topology rejection itself.
    base = git(repo, "rev-parse", args["parent_head"] + "^")
    tree = git(repo, "rev-parse", advanced + "^{tree}")
    equivalent = git(repo, "commit-tree", tree, "-p", base, "-m", "exact squash")
    assert prior != merged
    with pytest.raises(ValueError, match="exact prior parent tip"):
        prove(repo, parent=1, child=2, parent_head=advanced, parent_merge=equivalent,
              child_head=args["child_head"], main_head=equivalent)
