"""Live GitHub observation for the existing merge-train publication contract.

No GitHub mutation is enabled. Neither a normal ref update nor an unconditional
PR base edit supplies the entire expected-state transaction required by the
publication contract. Do not substitute a check-then-write for that guarantee.
"""
from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import quote

from .merge_train import _gh_json
from .merge_train_publication import PORTFOLIO_REPOS, RemoteState, Target

_SHA = re.compile(r"[0-9a-f]{40}")
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


def _sha(value: Any) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise ValueError("missing or invalid live commit identity")
    return value


def _branch(value: Any) -> str:
    if not isinstance(value, str) or not value or value.startswith("-"):
        raise ValueError("missing or invalid live branch identity")
    return value


class GitHubStackObserver:
    """Read refs separately from PR metadata; fail closed on incomplete reads."""

    def __init__(self, api: Callable[[list[str]], Any] = _gh_json):
        self._api = api

    def _get(self, endpoint: str) -> Any:
        return self._api(["api", endpoint])

    def snapshot(self, repository: str, parent: int, child: int) -> RemoteState:
        if (not _REPO.fullmatch(repository) or repository not in PORTFOLIO_REPOS
                or type(parent) is not int or type(child) is not int
                or parent <= 0 or child <= 0 or parent == child):
            raise ValueError("invalid or unauthorized repository/pull identity")
        root = f"repos/{repository}"
        info = self._get(root)
        repo_id = info["id"]
        if type(repo_id) is not int or repo_id <= 0:
            raise ValueError("missing repository identity")
        default = _branch(info["default_branch"])
        p = self._get(f"{root}/pulls/{parent}")
        c = self._get(f"{root}/pulls/{child}")
        for row, number in ((p, parent), (c, child)):
            if row["number"] != number:
                raise ValueError("pull number mismatch")
            for side in ("head", "base"):
                if not row[side]["repo"] or row[side]["repo"]["id"] != repo_id:
                    raise ValueError("fork, deleted repository or identity mismatch")
        parent_branch = _branch(p["head"]["ref"])
        child_branch = _branch(c["head"]["ref"])
        if len({default, parent_branch, child_branch}) != 3:
            raise ValueError("stack branch collision")

        def ref(branch: str) -> str:
            row = self._get(f"{root}/git/ref/heads/{quote(branch, safe='/')}")
            if row["ref"] != "refs/heads/" + branch or row["object"]["type"] != "commit":
                raise ValueError("unexpected ref response")
            return _sha(row["object"]["sha"])

        parent_head = _sha(p["head"]["sha"])
        if ref(parent_branch) != parent_head:
            raise ValueError("parent metadata and remote branch disagree")
        child_head = ref(child_branch)
        pr_head = _sha(c["head"]["sha"])
        main = ref(default)
        parent_merged = (
            p["merged"] is True and p["state"] == "closed"
            and p["base"]["ref"] == default
        )
        merge_sha = _sha(p["merge_commit_sha"]) if parent_merged else ""
        # Explicitly require the REST auto_merge field; unknown is not disabled.
        child_draft = (
            c["state"] == "open" and c["draft"] is True
            and "auto_merge" in c and c["auto_merge"] is None
        )
        return RemoteState(
            repository, parent, child, default, parent_branch, child_branch,
            parent_head, merge_sha, main, child_head, pr_head,
            _branch(c["base"]["ref"]), parent_merged, child_draft, True,
        )

    def stable_snapshot(self, repository: str, parent: int, child: int) -> RemoteState:
        before = self.snapshot(repository, parent, child)
        if self.snapshot(repository, parent, child) != before:
            raise ValueError("remote state changed during observation")
        return before

    def observe(self, target: Target) -> RemoteState:
        p = target.staged.proof
        return self.stable_snapshot(target.repository, p.parent, p.child)

    def fast_forward(self, target: Target, expected: RemoteState) -> None:
        raise PermissionError("live expected-identity branch transport not enabled")

    def retarget(self, target: Target, expected: RemoteState) -> None:
        raise PermissionError("live expected-identity retarget transport not enabled")
