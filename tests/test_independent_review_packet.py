"""Review preparation cannot issue approval or silently use stale evidence."""
import hashlib
import subprocess

import pytest

from scripts import independent_review_packet as packet

REPO = "jweter/project-orchestrator"


@pytest.fixture
def history(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args]).decode().strip()
    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "core.autocrlf", "false")
    file = tmp_path / "example.py"
    file.write_text("value = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    file.write_text("value = 2\n", encoding="utf-8")
    git("commit", "-qam", "head")
    head = git("rev-parse", "HEAD")
    pr = {"number": 1, "state": "open", "user": {"login": "author"},
          "base": {"sha": base, "repo": {"full_name": REPO}}, "head": {"sha": head}}
    monkeypatch.setattr(packet.green_pr_merger, "gh_json", lambda args: pr)
    return tmp_path, pr


def test_packet_preserves_exact_patch_and_never_grants_authority(history):
    root, pr = history
    result = packet.build_packet(REPO, 1, root)
    assert result["head_sha"] == pr["head"]["sha"]
    assert result["merge_base_sha"] == pr["base"]["sha"]
    assert "+value = 2" in result["patch"]
    assert result["changed_paths"] == ["example.py"]
    assert result["patch_sha256"] == hashlib.sha256(result["patch"].encode()).hexdigest()
    assert result["merge_authorized"] is False
    assert result["advisory_only"] is True


def test_changed_remote_head_is_rejected(history, monkeypatch):
    root, pr = history
    changed = {**pr, "head": {"sha": "b" * 40}}
    observations = iter([pr, changed])
    monkeypatch.setattr(packet.green_pr_merger, "gh_json", lambda args: next(observations))
    with pytest.raises(ValueError, match="IDENTITY_CHANGED"):
        packet.build_packet(REPO, 1, root)


def test_oversized_patch_is_not_truncated(history, monkeypatch):
    monkeypatch.setattr(packet, "MAX_PATCH_BYTES", 1)
    with pytest.raises(ValueError, match="PATCH_EMPTY_OR_TOO_LARGE"):
        packet.build_packet(REPO, 1, history[0])


def test_wrong_repository_is_rejected(history):
    root, pr = history
    pr["base"]["repo"]["full_name"] = "other/repo"
    with pytest.raises(ValueError, match="REPOSITORY_MISMATCH"):
        packet.build_packet(REPO, 1, root)


def test_shallow_history_is_rejected(history, monkeypatch):
    monkeypatch.setattr(packet, "_git", lambda *args: b"true\n")
    with pytest.raises(ValueError, match="HISTORY_INCOMPLETE"):
        packet.build_packet(REPO, 1, history[0])

def test_inherited_submodule_ignore_cannot_hide_gitlink(history):
    root, pr = history
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args]).decode().strip()
    git("config", "diff.ignoreSubmodules", "all")
    git("update-index", "--add", "--cacheinfo", "160000," + pr["base"]["sha"] + ",module")
    git("commit", "-qm", "add gitlink")
    pr["head"]["sha"] = git("rev-parse", "HEAD")
    result = packet.build_packet(REPO, 1, root)
    assert "module" in result["changed_paths"]
    assert "Subproject commit " + pr["base"]["sha"] in result["patch"]
