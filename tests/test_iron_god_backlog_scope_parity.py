"""Regression for Q2-ELIG-002: canonical backlog scope comparison."""
import pytest

from project_orchestrator import iron_god_backlog as backlog


def item(ident, paths, *, repo="fixture/repo", assignee=backlog.AGENT_ID, status="approved"):
    return dict(id=ident, repository=repo, status=status, assignee=assignee, interfaces=paths)


@pytest.mark.parametrize(("left", "right"), [
    ("pkg/Core.py", "pkg/core.py"),
    ("pkg", "pkg/core.py"),
    ("pkg/core.py", "pkg"),
    ("pkg/core.py", "pkg/core.py"),
    ("pkg./core.py", "pkg/other.py"),
])
def test_backlog_holds_overlapping_or_ambiguous_scopes(left, right):
    candidate = item("a", [left])
    reserved = item("b", [right], assignee="other")
    assert backlog.conflicts(candidate, [candidate, reserved]) == ["b"]


def test_backlog_preserves_independent_repository_and_status_boundaries():
    candidate = item("a", ["pkg/core.py"])
    others = [
        item("b", ["pkg/other.py"], assignee="other"),
        item("c", ["pkg/core.py"], repo="fixture/another", assignee="other"),
        item("d", ["pkg/core.py"], assignee="other", status="retired"),
        item("e", ["pkg/core.py"]),
    ]
    assert backlog.conflicts(candidate, [candidate, *others]) == []


def test_unknown_reserved_scope_fails_closed_without_blocking_empty_inventory():
    candidate = item("a", ["pkg/core.py"])
    assert backlog.conflicts(candidate, [candidate]) == []
    assert backlog.conflicts(candidate, [candidate, item("b", [], assignee="other")]) == ["b"]
