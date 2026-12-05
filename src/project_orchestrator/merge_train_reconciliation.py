"""Prove a squash-parent reconciliation using an isolated Git index.

No refs, worktrees, PRs, owner controls or live merge state are modified.
The resulting tree is evidence, not authorization to publish or merge.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import quote

from .merge_train import _gh_json

_SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class Reconciliation:
    parent: int
    child: int
    parent_head: str
    parent_merge: str
    child_head: str
    main_head: str
    candidate_tree: str
    delta_sha256: str
    action: str = "CANDIDATE_TREE_PROVEN_REQUIRES_FRESH_GATES"
    historical_base: str = ""


def _git(repo: Path, *args: str, data: bytes | None = None,
         index: Path | None = None, identity: dict[str, str] | None = None) -> bytes:
    env = os.environ.copy()
    # Do not inherit an external index/object database or repository override.
    for key in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE",
                "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE"):
        env.pop(key, None)
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    if identity is not None:
        env.update(identity)
    return subprocess.run(
        ["git", "--no-replace-objects", "-c", "core.autocrlf=false", "-C", str(repo), *args],
        input=data, capture_output=True, check=True, env=env, timeout=120,
    ).stdout


def _raw(repo: Path, old: str, new: str) -> bytes:
    return _git(repo, "diff", "--raw", "-z", "--no-renames", "--no-abbrev",
                "--no-ext-diff", "--no-textconv", "--no-color", "--no-relative",
                "--ignore-submodules=none", old, new, "--")


def _child_base(repo: Path, parent_head: str, child_head: str,
                pre_squash_main: str) -> str:
    """Recover an unchanged child base from one verified reconciliation topology.

    Never guess from a branch name, commit message or arbitrary common ancestor.
    The older tip must be the first parent of the merged parent head and the
    unique common ancestor with the child. Its second parent must already be
    present on pre-squash main. Exact raw delta comparison later proves that
    changes introduced by the child's old baseline are not lost or duplicated.
    """
    bases = _git(repo, "merge-base", "--all", parent_head, child_head).split()
    if len(bases) != 1:
        raise ValueError("ambiguous historical child base")
    base = bases[0].decode("ascii")
    if base == parent_head:
        return base
    lineage = _git(repo, "rev-list", "--parents", "-n", "1", parent_head).split()
    if len(lineage) != 3 or lineage[1].decode("ascii") != base:
        raise ValueError("child does not descend from the exact prior parent tip")
    upstream = lineage[2].decode("ascii")
    _git(repo, "merge-base", "--is-ancestor", upstream, pre_squash_main)
    # A child that independently incorporates the newer upstream is ambiguous:
    # it may contain changes other than the original slice.
    from subprocess import CalledProcessError

    try:
        _git(repo, "merge-base", "--is-ancestor", upstream, child_head)
    except CalledProcessError as exc:
        if exc.returncode != 1:
            raise
    else:
        raise ValueError("historical child already incorporates newer upstream")
    return base


def prove(repo: Path, *, parent: int, child: int, parent_head: str,
          parent_merge: str, child_head: str, main_head: str) -> Reconciliation:
    """Build an unreferenced candidate tree and require exact raw delta identity."""
    if parent <= 0 or child <= 0 or parent == child:
        raise ValueError("invalid pull identities")
    if not all(_SHA.fullmatch(s) for s in (parent_head, parent_merge, child_head, main_head)):
        raise ValueError("full commit identities required")
    for sha in (parent_head, parent_merge, child_head, main_head):
        if _git(repo, "cat-file", "-t", sha).strip() != b"commit":
            raise ValueError("identity is not a commit")
    _git(repo, "merge-base", "--is-ancestor", parent_merge, main_head)
    lineage = _git(repo, "rev-list", "--parents", "-n", "1", parent_merge).split()
    if len(lineage) != 2:
        raise ValueError("expected a single-parent squash commit")
    previous = lineage[1].decode("ascii")
    # Conservative: require the parent's full net delta onto the pre-merge
    # main tree to equal the recorded squash commit. Divergent parent
    # contents or concurrent changes needing reconciliation are blocked.
    if _raw(repo, previous, parent_head) != _raw(repo, previous, parent_merge):
        raise ValueError("parent squash delta is not exactly equivalent")
    historical_base = _child_base(repo, parent_head, child_head, previous)
    delta = _raw(repo, historical_base, child_head)
    if not delta:
        raise ValueError("child has no unique tree delta")
    patch = _git(repo, "diff", "--binary", "--full-index", "--no-renames",
                 "--no-ext-diff", "--no-textconv", "--ignore-submodules=none",
                 "--submodule=short", "--no-color", "--no-relative", "--default-prefix",
                 "--unified=3", "--output-indicator-new=+", "--output-indicator-old=-",
                 "--output-indicator-context= ", historical_base, child_head, "--")
    with tempfile.TemporaryDirectory(prefix="merge-train-index-") as tmp:
        index = Path(tmp) / "index"
        _git(repo, "read-tree", main_head, index=index)
        _git(repo, "apply", "--cached", "--binary", "--whitespace=nowarn", "-",
             data=patch, index=index)
        tree = _git(repo, "write-tree", index=index).strip().decode("ascii")
    if not _SHA.fullmatch(tree) or _raw(repo, main_head, tree) != delta:
        raise ValueError("candidate changes differ from child-only delta")
    return Reconciliation(parent, child, parent_head, parent_merge, child_head,
                          main_head, tree, hashlib.sha256(delta).hexdigest(),
                          historical_base=historical_base)


def observe_and_prove(repository: str, repo: Path, parent: int, child: int) -> Reconciliation:
    """Require current GitHub identities before and after local tree proof."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("invalid repository")
    if parent <= 0 or child <= 0 or parent == child:
        raise ValueError("invalid pull identities")
    remote = _git(repo, "remote", "get-url", "origin").decode().strip()
    if remote.removesuffix(".git").lower() != f"https://github.com/{repository}".lower():
        raise ValueError("checkout origin does not match GitHub repository")

    def snapshot() -> tuple[str, str, str, str]:
        info = _gh_json(["api", f"repos/{repository}"])
        default = info["default_branch"]
        repo_id = info["id"]
        p = _gh_json(["api", f"repos/{repository}/pulls/{parent}"])
        c = _gh_json(["api", f"repos/{repository}/pulls/{child}"])
        for row, number in ((p, parent), (c, child)):
            if row["number"] != number or any(
                not row[side]["repo"] or row[side]["repo"]["id"] != repo_id
                for side in ("head", "base")
            ):
                raise ValueError("pull repository identity mismatch")
        if (p["merged"] is not True or p["state"] != "closed"
                or p["base"]["ref"] != default or c["state"] != "open"
                or c["draft"] is not True or c["base"]["ref"] != p["head"]["ref"]
                or c["head"]["ref"] in (default, p["head"]["ref"])):
            raise ValueError("not a merged parent and its direct open draft child")

        def ref(name: str) -> str:
            result = _gh_json(["api", f"repos/{repository}/git/ref/heads/{quote(name, safe='/')}"])
            return result["object"]["sha"]

        if ref(p["head"]["ref"]) != p["head"]["sha"] or ref(c["head"]["ref"]) != c["head"]["sha"]:
            raise ValueError("stack branch moved or disappeared")
        return p["head"]["sha"], p["merge_commit_sha"], c["head"]["sha"], ref(default)

    before = snapshot()
    result = prove(repo, parent=parent, child=child, parent_head=before[0],
                   parent_merge=before[1], child_head=before[2], main_head=before[3])
    if snapshot() != before:
        raise ValueError("GitHub identities changed during proof")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository")
    parser.add_argument("checkout", type=Path)
    parser.add_argument("parent", type=int)
    parser.add_argument("child", type=int)
    args = parser.parse_args()
    result = observe_and_prove(args.repository, args.checkout, args.parent, args.child)
    print(json.dumps(asdict(result), indent=2))


if __name__ == "__main__":
    main()
