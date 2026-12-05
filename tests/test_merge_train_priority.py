import pytest

from project_orchestrator.merge_train import Frontier, Pull, plan
from project_orchestrator.merge_train_priority import Failure, rank


def stack():
    return plan([Pull(1, "a", "main", "1" * 40),
                 Pull(2, "b", "a", "2" * 40),
                 Pull(3, "c", "b", "3" * 40),
                 Pull(4, "d", "a", "4" * 40),
                 Pull(5, "e", "main", "5" * 40)], "main")


def test_structural_impact_and_branch_depth():
    result = rank(stack())
    assert [r.number for r in result[:2]] == [1, 5]
    assert (result[0].downstream, result[0].depth) == (3, 2)
    assert result[0].action == "CHECK_EXISTING_GATES"
    assert next(r for r in result if r.number == 2).downstream == 1


def test_root_failure_blocks_only_its_descendants():
    result = rank(stack(), (Failure(1, "1" * 40, "TEST"),))
    assert result[0].action == "INVESTIGATE_EXACT_HEAD_FAILURE"
    assert result[1].number == 5 and result[1].action == "CHECK_EXISTING_GATES"
    assert all(r.action == "WAIT_FAILED_ANCESTOR" and r.blocked_by == (1,)
               for r in result if r.number in {2, 3, 4})


def test_child_failure_does_not_block_sibling_or_root():
    result = {r.number: r for r in rank(stack(), (Failure(2, "2" * 40, "CODE"),))}
    assert result[1].action == "CHECK_EXISTING_GATES"
    assert result[2].action == "INVESTIGATE_EXACT_HEAD_FAILURE"
    assert result[3].blocked_by == (2,)
    assert result[4].action == "WAIT_FOR_PARENT"


def test_multiple_failures_do_not_route_repair_behind_failed_parent():
    result = {r.number: r for r in rank(stack(), (
        Failure(1, "1" * 40, "QUALITY"), Failure(2, "2" * 40, "TEST")))}
    assert result[2].action == "WAIT_FAILED_ANCESTOR"
    assert result[3].blocked_by == (2, 1)


@pytest.mark.parametrize("failure", [
    Failure(1, "f" * 40, "TEST"), Failure(1, "1" * 40, "ENVIRONMENT"),
    Failure(1, "1" * 40, "UNKNOWN"), Failure(99, "f" * 40, "CODE"),
])
def test_stale_or_non_deterministic_failure_not_repair_authority(failure):
    assert rank(stack(), (failure,)) == rank(stack())


def test_invalid_topology_not_ranked_as_actionable():
    rows = plan([Pull(1, "a", "b", "1" * 40), Pull(2, "b", "a", "2" * 40)], "main")
    assert all(r.action == "BLOCK_DEPENDENCY_CYCLE" and r.downstream == 0 for r in rank(rows))


@pytest.mark.parametrize("rows", [
    [Frontier(1, "1" * 40, "WAIT_FOR_PARENT", 9, 9)],
    [Frontier(1, "1" * 40, "WAIT_FOR_PARENT", 1, 1)],
    [Frontier(1, "1" * 40, "CHECK_EXISTING_GATES", None, 2)],
])
def test_inconsistent_observations_rejected(rows):
    with pytest.raises(ValueError):
        rank(rows)


def test_ten_slice_frontier_counts_nine_descendants():
    rows = plan([Pull(i, f"b{i}", "main" if i == 1 else f"b{i-1}", f"{i:040x}")
                 for i in range(1, 11)], "main")
    assert (rank(rows)[0].downstream, rank(rows)[0].depth) == (9, 9)
