"""Read-only, dependency-aware PR frontier for the existing merge controller.

GitHub branch targets are dependency edges, not permission to merge. No write,
promotion, merge, rebase, branch deletion or owner-control action lives here.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from dataclasses import dataclass
from typing import Any

_SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class Pull:
    number: int
    head: str
    base: str
    sha: str
    same_repository: bool = True


@dataclass(frozen=True)
class Frontier:
    number: int
    head_sha: str
    action: str
    parent: int | None = None
    root: int | None = None


def plan(pulls: list[Pull], default_branch: str) -> list[Frontier]:
    """Return gate-check candidates and blocked descendants; never merge permission."""
    if not default_branch or len({p.number for p in pulls}) != len(pulls):
        raise ValueError("invalid repository or duplicate pull numbers")
    by_head: dict[str, list[Pull]] = {}
    for p in pulls:
        if p.same_repository:
            by_head.setdefault(p.head, []).append(p)

    def inspect(p: Pull) -> Frontier:
        seen: set[int] = set()
        parent = None
        node = p
        while True:
            if (
                not node.same_repository
                or node.number <= 0
                or not node.head
                or not node.base
                or node.head == default_branch
                or not _SHA.fullmatch(node.sha)
            ):
                return Frontier(p.number, p.sha, "BLOCK_INVALID_IDENTITY", parent)
            if node.number in seen:
                return Frontier(p.number, p.sha, "BLOCK_DEPENDENCY_CYCLE", parent)
            seen.add(node.number)
            if len(by_head[node.head]) != 1:
                return Frontier(p.number, p.sha, "BLOCK_AMBIGUOUS_HEAD", parent)
            if node.base == default_branch:
                action = "CHECK_EXISTING_GATES" if node == p else "WAIT_FOR_PARENT"
                return Frontier(p.number, p.sha, action, parent, node.number)
            choices = by_head.get(node.base, [])
            if not choices:
                return Frontier(p.number, p.sha, "BLOCK_PARENT_NOT_OPEN", parent)
            if len(choices) != 1:
                return Frontier(p.number, p.sha, "BLOCK_AMBIGUOUS_PARENT", parent)
            node = choices[0]
            if parent is None:
                parent = node.number

    return [inspect(p) for p in sorted(pulls, key=lambda p: p.number)]


def _gh_json(args: list[str]) -> Any:
    result = subprocess.run(
        ["gh", *args], capture_output=True, text=True, encoding="utf-8",
        check=True, timeout=120,
    )
    return json.loads(result.stdout)


def observe(repository: str) -> list[Frontier]:
    """Read every page; incomplete or invalid evidence raises instead of reporting ready."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("invalid repository")
    info = _gh_json(["api", f"repos/{repository}"])
    default = info["default_branch"]
    repo_id = info["id"]
    pages = _gh_json([
        "api", "--paginate", "--slurp",
        f"repos/{repository}/pulls?state=open&per_page=100",
    ])
    if not isinstance(pages, list) or not pages or any(not isinstance(page, list) for page in pages):
        raise ValueError("incomplete pull inventory")
    pulls: list[Pull] = []
    for page in pages:
        for row in page:
            if row["state"] != "open":
                raise ValueError("unexpected pull state")
            head, base = row["head"], row["base"]
            pulls.append(Pull(
                row["number"], head["ref"], base["ref"], head["sha"],
                bool(head["repo"] and base["repo"]
                     and head["repo"]["id"] == repo_id == base["repo"]["id"]),
            ))
    return plan(pulls, default)


def main() -> None:
    from dataclasses import asdict

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository")
    args = parser.parse_args()
    print(json.dumps([asdict(item) for item in observe(args.repository)], indent=2))


if __name__ == "__main__":
    main()
