"""Check supplied retry inputs against an authorized local commit."""

import os
import re
import subprocess
from pathlib import Path

from .iron_god_retry_snapshot import snapshot_from_tree


def pinned_snapshot(
    repo: Path, commit: str, inputs: dict[str, bytes]
) -> dict[str, bytes] | None:
    """Caller supplies trusted repository, authorized commit and scope."""
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit):
        return None
    scoped = inputs.copy()
    if not scoped or any(not name or "\0" in name for name in scoped):
        return None
    git = ["git", "--no-replace-objects", "--literal-pathspecs"]
    env = os.environ.copy()
    for key in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        env.pop(key, None)
    try:
        def read(*args: str) -> bytes:
            return subprocess.check_output(
                [*git, *args], cwd=repo, env=env, timeout=10, stderr=subprocess.PIPE
            )

        # Git otherwise walks up to an unrelated enclosing checkout.
        if read("rev-parse", "--show-prefix") not in (b"\n", b"\r\n"):
            return None
        if read("rev-parse", "--verify", commit + "^{commit}").strip() != commit.encode():
            return None
        rows = read("ls-tree", "--full-tree", "-z", commit, "--", *scoped)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return snapshot_from_tree(rows, scoped)
