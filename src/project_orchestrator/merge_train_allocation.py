"""Advisory admission of independent stack roots using existing resource limits.

Selection is not a lease, execution grant, merge decision or permission to
modify a branch. Callers must atomically acquire existing worker authority.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from .iron_god_capacity_model import ResourceCapacity, available_resources, can_admit_resources
from .iron_god_conflict_detector import detect_conflict, footprint
from .iron_god_portfolio_merger import PORTFOLIO_REPOS
from .merge_train import Frontier

_SHA = re.compile(r"[0-9a-f]{40}")
_DIMENSIONS = ("logical", "inference", "compile", "test")


@dataclass(frozen=True)
class Work:
    repository: str
    number: int
    head: str
    paths: tuple[str, ...]
    contracts: tuple[str, ...]
    complete: bool
    demand: ResourceCapacity

    @property
    def key(self) -> str:
        return f"{self.repository}#{self.number}"


@dataclass(frozen=True)
class Decision:
    key: str
    head: str
    status: str
    blockers: tuple[str, ...] = ()


def _valid_path(path: str) -> bool:
    return (isinstance(path, str) and bool(path)
            and not any(c in path for c in ("\\", ":", "\x00", "*", "?"))
            and all(p not in ("", ".", "..") and p == p.strip()
                    and not p.endswith(".") for p in path.split("/")))


def _valid(work: Work) -> bool:
    return (
        work.repository in PORTFOLIO_REPOS and type(work.number) is int
        and work.number > 0 and isinstance(work.head, str)
        and _SHA.fullmatch(work.head) is not None and work.complete is True
        and bool(work.paths) and all(_valid_path(p) for p in work.paths)
        and all(isinstance(c, str) and bool(c) and c == c.strip()
                for c in work.contracts)
        and work.demand.logical == 1
    )


def _tokens(work: Work):
    # Case-fold conservatively for Windows checkouts. Explicit shared contracts
    # are portfolio-wide rather than namespaced by repository.
    return footprint(work.key, [
        *(f"path:{work.repository.casefold()}:{p.casefold()}" for p in work.paths),
        *(f"contract:{c.casefold()}" for c in work.contracts),
    ])


def _conflict(a: Work, b: Work) -> bool:
    if a.key == b.key:
        return True
    if detect_conflict(_tokens(a), _tokens(b)).conflicts:
        return True
    if a.repository == b.repository:
        return any(
            x.casefold().startswith(y.casefold() + "/")
            or y.casefold().startswith(x.casefold() + "/")
            for x in a.paths for y in b.paths
        )
    return False


def allocate(
    ranked: list[Work], frontier: dict[str, list[Frontier]],
    active: list[Work], limits: ResourceCapacity, occupied: ResourceCapacity,
) -> tuple[Decision, ...]:
    """Ranked, conservative choices against active and selected footprints.

    Occupancy and declared footprints must cover every active logical slot.
    Any incomplete active footprint blocks all new admissions. All resource
    limits come from the existing runtime; no new slot count is invented.
    """
    available_resources(limits, occupied)
    keys = [w.key for w in ranked]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate candidate identity")
    active_keys = [w.key for w in active]
    if (len(set(active_keys)) != len(active_keys)
            or len(active) != occupied.logical
            or any(not _valid(w) for w in active)):
        return tuple(Decision(w.key, w.head, "BLOCK_ACTIVE_SCOPE_UNKNOWN") for w in ranked)
    zero = ResourceCapacity(0, 0, 0, 0)
    for w in active:
        available_resources(w.demand, zero)
    if any(sum(getattr(w.demand, name) for w in active) != getattr(occupied, name)
           for name in _DIMENSIONS):
        return tuple(Decision(w.key, w.head, "BLOCK_ACTIVE_SCOPE_UNKNOWN") for w in ranked)
    observed = {}
    for repository, rows in frontier.items():
        for row in rows:
            key = (repository, row.number)
            if key in observed:
                raise ValueError("duplicate observed frontier identity")
            observed[key] = row
    selected = list(active)
    used = occupied
    results = []
    for work in ranked:
        def result(status: str, blockers: tuple[str, ...] = ()) -> None:
            results.append(Decision(work.key, work.head, status, blockers))

        if not _valid(work):
            result("BLOCK_INCOMPLETE_SCOPE")
            continue
        available_resources(work.demand, zero)
        row = observed.get((work.repository, work.number))
        if row is None or row.head_sha != work.head:
            result("BLOCK_STALE_FRONTIER")
            continue
        if row.action != "CHECK_EXISTING_GATES" or row.root != work.number or row.parent is not None:
            result("WAIT_DEPENDENCY", (row.action,))
            continue
        conflicts = tuple(w.key for w in selected if _conflict(work, w))
        if conflicts:
            result("WAIT_CONFLICT", conflicts)
            continue
        if not can_admit_resources(limits, used, work.demand):
            free = available_resources(limits, used)
            result("WAIT_CAPACITY", tuple(n for n in _DIMENSIONS
                                         if getattr(work.demand, n) > getattr(free, n)))
            continue
        selected.append(work)
        used = ResourceCapacity(*(getattr(used, n) + getattr(work.demand, n)
                                  for n in _DIMENSIONS))
        result("SELECTED_FOR_EXISTING_ADMISSION")
    return tuple(results)
