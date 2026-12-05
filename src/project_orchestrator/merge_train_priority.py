"""Read-only dependency impact ranking and exact-head failure propagation.

This ranks investigation, not merge permission or execution authority. Counts
are structural downstream dependencies, not estimated hours or business value.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from .merge_train import Frontier

_SHA = re.compile(r"[0-9a-f]{40}")
_FAILURES = frozenset({"CODE", "TEST", "QUALITY"})


@dataclass(frozen=True)
class Failure:
    number: int
    head_sha: str
    failure_class: str


@dataclass(frozen=True)
class Priority:
    number: int
    head_sha: str
    action: str
    root: int | None
    downstream: int
    depth: int
    blocked_by: tuple[int, ...] = ()


def rank(rows: list[Frontier], failures: tuple[Failure, ...] = ()) -> tuple[Priority, ...]:
    by_id = {r.number: r for r in rows}
    if len(by_id) != len(rows):
        raise ValueError("duplicate frontier identity")
    failed = set()
    for item in failures:
        row = by_id.get(item.number)
        if (row is None or item.head_sha != row.head_sha
                or not _SHA.fullmatch(item.head_sha)
                or item.failure_class not in _FAILURES):
            # Stale, environmental, and unclassified failures are not code repair authority.
            continue
        failed.add(item.number)

    ancestry = {}
    for row in rows:
        if row.action not in {"CHECK_EXISTING_GATES", "WAIT_FOR_PARENT"}:
            continue
        chain = []
        node = row
        while node.parent is not None:
            if node.parent in chain or node.parent == row.number:
                raise ValueError("inconsistent frontier cycle")
            chain.append(node.parent)
            if node.parent not in by_id:
                raise ValueError("incomplete frontier ancestry")
            node = by_id[node.parent]
            if node.action not in {"CHECK_EXISTING_GATES", "WAIT_FOR_PARENT"}:
                raise ValueError("inconsistent frontier ancestor")
        if (row.root != node.number or node.root != node.number
                or node.action != "CHECK_EXISTING_GATES"
                or (row.action == "CHECK_EXISTING_GATES") != (not chain)):
            raise ValueError("inconsistent frontier root")
        ancestry[row.number] = tuple(chain)

    output = []
    for row in rows:
        chain = ancestry.get(row.number, ())
        descendants = [other for other, parents in ancestry.items() if row.number in parents]
        depth = max((ancestry[other].index(row.number) + 1 for other in descendants), default=0)
        blockers = tuple(parent for parent in chain if parent in failed)
        action = row.action
        if row.number in ancestry:
            if blockers:
                action = "WAIT_FAILED_ANCESTOR"
            elif row.number in failed:
                action = "INVESTIGATE_EXACT_HEAD_FAILURE"
        output.append(Priority(row.number, row.head_sha, action, row.root,
                               len(descendants), depth, blockers))
    # Prioritize investigation of actionable failures, then gate checks.
    # Preserve deterministic tie order without inventing duration estimates.
    order = {"INVESTIGATE_EXACT_HEAD_FAILURE": 0, "CHECK_EXISTING_GATES": 1}
    return tuple(sorted(output, key=lambda r: (
        order.get(r.action, 2), -r.downstream, -r.depth, r.number,
    )))
