"""Detect a backlog slice whose deliverable is already on the repository's main.

The product lane keeps retrying (and failing, and exhausting attempts on) slices
whose module was meanwhile merged by hand. A measured sample of the live backlog
found most exhausted slices already had their implementation file on main.
Attempts spent there are pure waste and the report reads as "failed" when the
work exists.

This module is a pure decision: given a slice request and a way to ask "does this
path exist at the repository head", say whether the slice is superseded. It reads
nothing itself, so the lane supplies the head tree and the decision is testable.
It is deliberately conservative: a slice counts as present only when every
concrete implementation path exists AND at least one concrete test path exists.
It never marks work complete; it explains an exclusion so the engine can rotate.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

REASON = "IMPLEMENTATION_ALREADY_ON_MAIN"
_GLOB = ("*", "?", "[")


def _concrete(path: object) -> str | None:
    if not isinstance(path, str):
        return None
    text = path.strip().replace("\\", "/")
    if not text or text.startswith(("/", "../")) or ".." in text.split("/"):
        return None
    if any(ch in text for ch in _GLOB):
        return None
    return text


def _is_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path.startswith("tests/") or "/tests/" in path or name.startswith("test_")


def _is_doc(path: str) -> bool:
    return path.startswith("docs/") or path.lower().endswith((".md", ".rst", ".txt"))


def already_on_main(
    request: Mapping[str, Any], exists_at_head: Callable[[str], bool],
) -> tuple[str, str] | None:
    """Return ``(REASON, detail)`` when the slice's files are already at head, else None."""
    implementation: list[str] = []
    tests: list[str] = []
    for raw in request.get("allowed_paths") or []:
        path = _concrete(raw)
        if path is None or _is_doc(path):
            continue
        (tests if _is_test(path) else implementation).append(path)
    if not implementation or not tests:
        return None
    try:
        if not all(exists_at_head(p) for p in implementation):
            return None
        present_tests = [p for p in tests if exists_at_head(p)]
    except Exception:  # an unreadable tree is "unknown", never "present"
        return None
    if not present_tests:
        return None
    return REASON, f"{', '.join(implementation)} and {present_tests[0]} already exist at repository head"


def deliverable_request(item: Mapping[str, Any]) -> dict[str, list[str]]:
    """The slice's own module and test (its deliverable), not every interface it may touch."""
    paths: list[str] = []
    for spec in (item.get("build"), item.get("direct")):
        if isinstance(spec, Mapping):
            paths += [str(spec[key]) for key in ("module_path", "test_path") if spec.get(key)]
    tests = item.get("tests")
    if item.get("level") == 1 and isinstance(tests, list):  # canonical level-one test destination (worker plan)
        paths += [path for path in tests if isinstance(path, str)]
    return {"allowed_paths": paths}


def annotate_failed_slices(
    items: list[dict[str, Any]], state: dict[str, Any], head_files: Mapping[str, frozenset[str] | set[str]],
    *, max_level: int,
) -> list[dict[str, Any]]:
    """Copies of ``items`` where an already spent/failed slice whose deliverable is on main carries ``main_presence``.

    Only an item the scheduler already excludes as failed is touched, so this can never remove work from the
    queue or add work to it; it makes the reported reason truthful. ``head_files`` maps repository to the file
    set at its fetched main; a repository missing from it is left alone.
    """
    from . import iron_god_backlog as backlog  # local import: backlog does not depend on this module

    items = _without_snapshot_evidence(items)
    done = {item["id"] for item in items if backlog.is_done(item, state)}
    out: list[dict[str, Any]] = []
    for item in items:
        files = head_files.get(item.get("repository"))
        verdict = (backlog.exclusion(item, state, items=items, done=done, max_level=max_level)
                   if files is not None else None)
        found = None
        if verdict is not None and verdict[0] in backlog.FAILED_REASONS:
            found = already_on_main(deliverable_request(item), files.__contains__)
        out.append({**item, "main_presence": {"detail": found[1]}} if found else item)
    return out


def repositories_to_check(
    items: list[dict[str, Any]], state: dict[str, Any], *, max_level: int,
) -> set[str]:
    """Repositories holding at least one spent/failed slice (only those need a fetched main)."""
    from . import iron_god_backlog as backlog

    items = _without_snapshot_evidence(items)
    done = {item["id"] for item in items if backlog.is_done(item, state)}
    return {item["repository"] for item in items
            if (verdict := backlog.exclusion(item, state, items=items, done=done, max_level=max_level)) is not None
            and verdict[0] in backlog.FAILED_REASONS}

def explain_failed_slices(
    items: list[dict[str, Any]], state: dict[str, Any],
    head_files: Mapping[str, frozenset[str] | set[str]], *, max_level: int,
) -> list[dict[str, Any]]:
    """Explain the current snapshot once, then relabel failed rows from observed main trees.

    The canonical exclusion remains the only eligibility decision. Presence is
    diagnostic evidence only: it cannot admit, complete or modify an item.
    """
    from . import iron_god_backlog as backlog

    items = _without_snapshot_evidence(items)
    rows = backlog.explain_candidates(items, state, max_level=max_level)
    for item, row in zip(items, rows, strict=True):
        files = head_files.get(item["repository"])
        if files is None or row["reason"] not in backlog.FAILED_REASONS:
            continue
        found = already_on_main(deliverable_request(item), files.__contains__)
        if found:
            row["reason"], row["detail"] = backlog._failed_reason(
                {**item, "main_presence": {"detail": found[1]}}, row["reason"], row["detail"])
    return rows


def _without_snapshot_evidence(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # A previous tree is not evidence for this fetch. Preserve attempt history.
    return [{k: v for k, v in item.items() if k != "main_presence"}
            if "main_presence" in item else item for item in items]
