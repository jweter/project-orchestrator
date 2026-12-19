import subprocess
from pathlib import Path

from project_orchestrator.iron_god_pinned_tree import pinned_snapshot


def test_pin_ignores_worktree_and_pathspec_magic(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    path = tmp_path / "a[1]"
    path.write_bytes(b"old")
    (tmp_path / "a1").write_bytes(b"other")
    git("add", ".")
    git("-c", "user.name=test", "-c", "user.email=test@example.org",
        "commit", "-qm", "fixture")
    pin = git("rev-parse", "HEAD")
    path.write_bytes(b"new")
    original = {path.name: b"old"}
    assert pinned_snapshot(tmp_path, pin, original) == original
    assert pinned_snapshot(tmp_path, pin, {path.name: b"new"}) is None
    assert pinned_snapshot(tmp_path, "HEAD", original) is None
    assert pinned_snapshot(tmp_path, pin[:12], original) is None
    assert pinned_snapshot(tmp_path, pin, {"missing": b""}) is None
