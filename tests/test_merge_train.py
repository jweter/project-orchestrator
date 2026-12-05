import pytest

from project_orchestrator.merge_train import Pull, observe, plan


def pull(number, head, base="main", **kwargs):
    return Pull(number, head, base, "a" * 40, **kwargs)


def test_independent_roots_and_transitive_dependents():
    rows = plan([
        pull(630, "tip", "second"), pull(621, "first"),
        pull(622, "second", "first"), pull(700, "science"),
    ], "main")
    assert [(r.number, r.action, r.parent, r.root) for r in rows] == [
        (621, "CHECK_EXISTING_GATES", None, 621),
        (622, "WAIT_FOR_PARENT", 621, 621),
        (630, "WAIT_FOR_PARENT", 622, 621),
        (700, "CHECK_EXISTING_GATES", None, 700),
    ]


def test_parent_missing_requires_reconciliation_even_if_branch_exists():
    rows = plan([pull(2, "child", "old-parent")], "main")
    assert rows[0].action == "BLOCK_PARENT_NOT_OPEN"


def test_ambiguous_parent_blocks_descendant():
    rows = plan([pull(1, "parent"), pull(2, "parent"), pull(3, "child", "parent")], "main")
    assert [r.action for r in rows] == [
        "BLOCK_AMBIGUOUS_HEAD", "BLOCK_AMBIGUOUS_HEAD", "BLOCK_AMBIGUOUS_PARENT",
    ]


def test_cycle_and_fork_fail_closed():
    rows = plan([
        pull(1, "first", "second"), pull(2, "second", "first"),
        pull(3, "fork", same_repository=False), pull(4, "child", "fork"),
    ], "main")
    assert [r.action for r in rows] == [
        "BLOCK_DEPENDENCY_CYCLE", "BLOCK_DEPENDENCY_CYCLE",
        "BLOCK_INVALID_IDENTITY", "BLOCK_PARENT_NOT_OPEN",
    ]


def test_invalid_sha_blocks_chain():
    rows = plan([Pull(1, "parent", "main", "bad"), pull(2, "child", "parent")], "main")
    assert all(r.action == "BLOCK_INVALID_IDENTITY" for r in rows)


def test_duplicate_numbers_rejected():
    with pytest.raises(ValueError):
        plan([pull(1, "first"), pull(1, "second")], "main")


def test_observe_reads_all_pages_and_actual_default(monkeypatch):
    def row(number, head, base):
        return {
            "number": number, "state": "open",
            "head": {"ref": head, "sha": "b" * 40, "repo": {"id": 5}},
            "base": {"ref": base, "repo": {"id": 5}},
        }

    calls = iter([
        {"default_branch": "trunk", "id": 5},
        [[row(1, "a", "trunk")], [row(2, "b", "a")]],
    ])
    monkeypatch.setattr("project_orchestrator.merge_train._gh_json", lambda args: next(calls))
    assert [r.action for r in observe("owner/repo")] == [
        "CHECK_EXISTING_GATES", "WAIT_FOR_PARENT",
    ]


def test_observe_rejects_partial_inventory(monkeypatch):
    calls = iter([{"default_branch": "main", "id": 5}, [None]])
    monkeypatch.setattr("project_orchestrator.merge_train._gh_json", lambda args: next(calls))
    with pytest.raises(ValueError):
        observe("owner/repo")
