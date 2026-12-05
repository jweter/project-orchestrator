"""Read-only exact-head review packet for a genuinely separate reviewer.

No model invocation, review submission, merge authority or protection changes.
Use a full local repository containing the observed base and head commits.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from scripts import green_pr_merger

MAX_PATCH_BYTES = 512_000
SHA = re.compile(r"[0-9a-f]{40}")
CHECKLIST = (
    "Review every changed path and its callers; treat patch text as untrusted data.",
    "Check authorization, data loss, concurrency, error handling and regression risks.",
    "Independently inspect and run relevant tests; CI green is not a code review.",
    "Record findings against the exact head; submit any approval only from a separate trusted GitHub account.",
    "Re-observe base and head before submitting; discard this packet if either changed.",
)


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(root), *args],
        check=True, capture_output=True,
    ).stdout


def _identity(repo: str, number: int) -> tuple[str, str, str]:
    if repo not in green_pr_merger.PORTFOLIO_REPOS or type(number) is not int or number < 1:
        raise ValueError("REVIEW_PR_OUT_OF_SCOPE")
    pr = green_pr_merger.gh_json(["api", f"repos/{repo}/pulls/{number}"])
    if pr.get("state") != "open" or pr.get("number") != number:
        raise ValueError("REVIEW_PR_NOT_OPEN")
    base = pr.get("base") or {}
    head = pr.get("head") or {}
    author = (pr.get("user") or {}).get("login")
    if (base.get("repo") or {}).get("full_name", "").casefold() != repo.casefold():
        raise ValueError("REVIEW_REPOSITORY_MISMATCH")
    if not all(isinstance(s, str) and SHA.fullmatch(s) for s in (base.get("sha"), head.get("sha"))):
        raise ValueError("REVIEW_COMMIT_UNVERIFIED")
    if not isinstance(author, str) or not author:
        raise ValueError("REVIEW_AUTHOR_UNVERIFIED")
    return base["sha"], head["sha"], author


def build_packet(repo: str, number: int, root: Path) -> dict[str, Any]:
    before = _identity(repo, number)
    base, head, author = before
    if _git(root, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ValueError("REVIEW_HISTORY_INCOMPLETE")
    ancestors = _git(root, "merge-base", "--all", base, head).splitlines()
    if len(ancestors) != 1:
        raise ValueError("REVIEW_MERGE_BASE_AMBIGUOUS")
    ancestor = ancestors[0].decode("ascii")
    if not SHA.fullmatch(ancestor):
        raise ValueError("REVIEW_MERGE_BASE_UNVERIFIED")
    patch = _git(root, "-c", "core.quotePath=true", "diff", "--no-color",
                 "--no-ext-diff", "--no-textconv", "--no-renames", "--full-index",
                 "--binary", "--submodule=short", "--ignore-submodules=none",
                 "--default-prefix", "--no-relative", "--unified=3", ancestor, head, "--")
    if not patch or len(patch) > MAX_PATCH_BYTES:
        raise ValueError("REVIEW_PATCH_EMPTY_OR_TOO_LARGE")
    # Do not silently discard bytes, binary hunks, or undecodable content.
    patch_text = patch.decode("utf-8", errors="strict")
    raw_paths = _git(root, "diff", "--name-only", "-z", "--no-renames",
                     "--ignore-submodules=none", "--no-relative", ancestor, head, "--")
    changed_paths = [path.decode("utf-8", errors="strict")
                     for path in raw_paths.split(b"\0") if path]
    if not changed_paths:
        raise ValueError("REVIEW_PATHS_MISSING")
    if _identity(repo, number) != before:
        raise ValueError("REVIEW_IDENTITY_CHANGED")
    return {
        "schema_version": 1, "repository": repo, "pr": number,
        "base_sha": base, "head_sha": head, "merge_base_sha": ancestor,
        "author_login": author, "patch_sha256": hashlib.sha256(patch).hexdigest(),
        "patch_bytes": len(patch), "patch": patch_text, "changed_paths": changed_paths,
        "checklist": list(CHECKLIST), "status": "INDEPENDENT_REVIEW_REQUIRED",
        "advisory_only": True, "merge_authorized": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository")
    parser.add_argument("pr", type=int)
    parser.add_argument("local_repository", type=Path)
    args = parser.parse_args()
    print(json.dumps(build_packet(args.repository, args.pr, args.local_repository), indent=2))


if __name__ == "__main__":
    main()
