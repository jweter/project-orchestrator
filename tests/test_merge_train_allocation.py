from dataclasses import replace

import pytest

from project_orchestrator.iron_god_capacity_model import ResourceCapacity
from project_orchestrator.merge_train import Frontier
from project_orchestrator.merge_train_allocation import Work, allocate

R = "jweter/Project-Everward"
O = "jweter/project-orchestrator"
Z = ResourceCapacity(0, 0, 0, 0)
LIMIT = ResourceCapacity(20, 4, 2, 3)


def work(n, path, *, repository=R, contracts=(), demand=ResourceCapacity(1, 1, 0, 0)):
    return Work(repository, n, f"{n:040x}", (path,), contracts, True, demand)


def frontier(*work_items):
    rows = {}
    for w in work_items:
        rows.setdefault(w.repository, []).append(Frontier(w.number, w.head, "CHECK_EXISTING_GATES", None, w.number))
    return rows


def test_independent_roots_admitted_and_shared_contract_blocked():
    a = work(1, "src/game.gd", contracts=("native-api",))
    b = work(2, "src/science.cpp")
    c = work(3, "tests/test_game.gd", contracts=("NATIVE-API",))
    d = work(4, "src/game.gd", repository=O)
    result = allocate([a, b, c, d], frontier(a, b, c, d), [], LIMIT, Z)
    assert [r.status for r in result] == [
        "SELECTED_FOR_EXISTING_ADMISSION", "SELECTED_FOR_EXISTING_ADMISSION",
        "WAIT_CONFLICT", "SELECTED_FOR_EXISTING_ADMISSION",
    ]
    assert result[2].blockers == (a.key,)


def test_descendants_and_stale_heads_not_selected():
    a, b, c = [work(n, f"src/{n}.gd") for n in (1, 2, 3)]
    rows = frontier(a, b, c)
    rows[R][1] = Frontier(2, b.head, "WAIT_FOR_PARENT", 1, 1)
    rows[R][2] = replace(rows[R][2], head_sha="f" * 40)
    result = allocate([a, b, c], rows, [], LIMIT, Z)
    assert [r.status for r in result] == [
        "SELECTED_FOR_EXISTING_ADMISSION", "WAIT_DEPENDENCY", "BLOCK_STALE_FRONTIER",
    ]


def test_active_path_conflicts_case_and_prefix():
    a = work(1, "SRC/Physics")
    b = work(2, "src/physics/body.cpp")
    c = work(3, "src/graphics.gd")
    result = allocate([b, c], frontier(b, c), [a], LIMIT, a.demand)
    assert result[0].status == "WAIT_CONFLICT"
    assert result[0].blockers == (a.key,)
    assert result[1].status == "SELECTED_FOR_EXISTING_ADMISSION"


def test_compile_capacity_blocks_only_compiling_candidate():
    a = work(1, "a.cpp", demand=ResourceCapacity(1, 0, 2, 0))
    b = work(2, "b.cpp", demand=ResourceCapacity(1, 0, 1, 0))
    c = work(3, "c.gd", demand=ResourceCapacity(1, 1, 0, 0))
    result = allocate([a, b, c], frontier(a, b, c), [], LIMIT, Z)
    assert result[1].status == "WAIT_CAPACITY"
    assert result[1].blockers == ("compile",)
    assert result[2].status == "SELECTED_FOR_EXISTING_ADMISSION"


def test_ranked_capacity_never_exceeds_existing_twenty_slots():
    items = [work(n, f"src/{n}.gd", demand=ResourceCapacity(1, 0, 0, 0)) for n in range(1, 26)]
    result = allocate(items, frontier(*items), [], LIMIT, Z)
    assert sum(r.status == "SELECTED_FOR_EXISTING_ADMISSION" for r in result) == 20
    assert all(r.blockers == ("logical",) for r in result[20:])


@pytest.mark.parametrize("path", ["../outside", "src\\a.cpp", "src//a.cpp", "/absolute", "src/*", "src/a."])
def test_ambiguous_paths_fail_closed(path):
    a = work(1, path)
    assert allocate([a], frontier(a), [], LIMIT, Z)[0].status == "BLOCK_INCOMPLETE_SCOPE"


def test_incomplete_active_scope_blocks_all():
    a, b = work(1, "a"), work(2, "b")
    for active, occupied in (
        ([], a.demand),
        ([replace(a, complete=False)], a.demand),
        ([a], ResourceCapacity(1, 0, 0, 0)),
    ):
        assert allocate([b], frontier(b), active, LIMIT, occupied)[0].status == "BLOCK_ACTIVE_SCOPE_UNKNOWN"


def test_duplicate_candidate_rejected():
    a = work(1, "a")
    with pytest.raises(ValueError, match="duplicate candidate"):
        allocate([a, a], frontier(a), [], LIMIT, Z)


def test_shared_contract_conflicts_across_repositories():
    a = work(1, "a", contracts=("save-schema-v1",))
    b = work(2, "b", repository=O, contracts=("save-schema-v1",))
    result = allocate([b], frontier(b), [a], LIMIT, a.demand)
    assert result[0].status == "WAIT_CONFLICT"


def test_unknown_footprint_is_not_independence():
    a = replace(work(1, "a"), complete=False)
    assert allocate([a], frontier(a), [], LIMIT, Z)[0].status == "BLOCK_INCOMPLETE_SCOPE"


@pytest.mark.parametrize("path", ["src/a\x01.cpp", "src/a\t.cpp", "src/a\n.cpp"])
def test_control_characters_cannot_describe_candidate_or_active_scope(path):
    a, b = work(1, path), work(2, "other.cpp", repository=O)
    assert allocate([a], frontier(a), [], LIMIT, Z)[0].status == "BLOCK_INCOMPLETE_SCOPE"
    assert allocate([b], frontier(b), [a], LIMIT, a.demand)[0].status == "BLOCK_ACTIVE_SCOPE_UNKNOWN"


def test_scope_comparison_agrees_with_conservative_shared_prefix_policy():
    a = work(1, "src/[variant].cpp")
    b = work(2, "src/normal.cpp")
    c = work(3, "other/normal.cpp")
    d = work(4, "src/normal.cpp", repository=O)
    result = allocate([a, b, c, d], frontier(a, b, c, d), [], LIMIT, Z)
    assert [r.status for r in result] == [
        "SELECTED_FOR_EXISTING_ADMISSION", "WAIT_CONFLICT",
        "SELECTED_FOR_EXISTING_ADMISSION", "SELECTED_FOR_EXISTING_ADMISSION",
    ]
    assert result[1].blockers == (a.key,)
