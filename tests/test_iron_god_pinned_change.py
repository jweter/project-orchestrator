import subprocess
from pathlib import Path

from project_orchestrator.iron_god_pinned_change import verified_change


def test_requires_two_verified_snapshots(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    pins = []
    for value in (b"old", b"new"):
        (tmp_path / "input").write_bytes(value)
        git("add", "input")
        git("-c", "user.name=Test", "-c", "user.email=test@example.org",
            "commit", "-qm", "fixture")
        pins.append(git("rev-parse", "HEAD"))
    args = (tmp_path, frozenset({"input"}), pins[0], pins[1])
    old, new = {"input": b"old"}, {"input": b"new"}
    assert verified_change(*args, old, new) == new
    assert verified_change(*args, {"input": b"fake"}, new) is None
    assert verified_change(*args, old, {"input": b"fake"}) is None
    assert verified_change(*args, old, old) is None
    assert verified_change(*args, old, {}) is None
    from typing import cast

    mutable = cast(bytes, bytearray(b"new"))
    assert verified_change(*args, old, {"input": mutable}) is None
    assert verified_change(*args, {"input": cast(bytes, bytearray(b"old"))}, new) is None
