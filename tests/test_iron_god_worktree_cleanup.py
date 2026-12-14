"""Product worktree cleanup: archive and verify evidence first; keep anything active, open or unclassifiable."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from project_orchestrator import iron_god_worktree_cleanup as cleanup


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


def lane(tmp_path: Path):
    state = tmp_path / "EE" / "flow-state"
    root = state / "iron-god-products"
    (root / "packets").mkdir(parents=True)
    (root / "handbacks").mkdir()
    clone = tmp_path / "EE" / "canon-workspaces" / "products" / "repo"
    clone.mkdir(parents=True)
    git(clone, "init", "-q", "-b", "main")
    git(clone, "config", "user.email", "o@example.com")
    git(clone, "config", "user.name", "Owner")
    (clone / "a.py").write_text("x = 1\n", encoding="utf-8")
    git(clone, "add", ".")
    git(clone, "commit", "-q", "-m", "base")
    return state, root, clone, git(clone, "rev-parse", "HEAD")


def turn(state, root, clone, base, pid, *, handback=True, commit=False, dirty=False, publication=None):
    worktree = clone.parent / "worktrees" / pid
    branch = f"iron-god/repo/{pid.lower()}"
    git(clone, "worktree", "add", "-q", "-b", branch, str(worktree), base)
    (root / "packets" / f"{pid}.json").write_text(json.dumps({"branch": branch, "base_sha": base}), encoding="utf-8")
    if handback:
        (root / "handbacks" / f"{pid}.json").write_text(json.dumps({"status": "FAIL"}), encoding="utf-8")
    if commit:
        (worktree / "b.py").write_text("y = 2\n", encoding="utf-8")
        git(worktree, "add", ".")
        git(worktree, "-c", "user.name=w", "-c", "user.email=w@x", "commit", "-q", "-m", "work")
    if dirty:
        (worktree / "a.py").write_text("x = 3\n", encoding="utf-8")
        (worktree / "new.py").write_text("z = 4\n", encoding="utf-8")
    if publication:
        path = root / "publications.json"
        items = json.loads(path.read_text(encoding="utf-8"))["items"] if path.exists() else {}
        items[pid] = {"state": publication}
        path.write_text(json.dumps({"items": items}), encoding="utf-8")
    return worktree


def test_only_finished_turns_are_eligible_and_open_or_unknown_work_is_kept(tmp_path):
    state, root, clone, base = lane(tmp_path)
    turn(state, root, clone, base, "P-FAILED")
    turn(state, root, clone, base, "P-ACTIVE")
    (root / "active.json").write_text(json.dumps({"packet_id": "P-ACTIVE"}), encoding="utf-8")
    turn(state, root, clone, base, "P-CI", commit=True, publication="AWAITING_CI")
    turn(state, root, clone, base, "P-REVIEW", publication="AWAITING_OWNER_REVIEW")
    turn(state, root, clone, base, "P-NOHANDBACK", handback=False)
    classes = {row["packet_id"]: row["class"] for row in cleanup.plan(state)}
    assert classes == {"P-FAILED": "FAILED_NO_COMMITS", "P-ACTIVE": "ACTIVE", "P-CI": "PUBLICATION_OPEN",
                       "P-REVIEW": "PUBLICATION_OPEN", "P-NOHANDBACK": "UNKNOWN"}
    assert {k for k, v in classes.items() if v in cleanup.REMOVABLE} == {"P-FAILED"}


def test_uncommitted_work_is_archived_and_verified_before_removal(tmp_path):
    state, root, clone, base = lane(tmp_path)
    worktree = turn(state, root, clone, base, "P-DIRTY", dirty=True)
    row = next(r for r in cleanup.plan(state) if r["packet_id"] == "P-DIRTY")
    assert row["class"] == "UNCOMMITTED_CHANGES"
    exact = (worktree / "new.py").read_bytes()  # archive keeps exact bytes (CRLF on Windows)
    result = cleanup.remove_one(state, row)
    assert result["result"] == "REMOVED" and not worktree.exists()
    archive = json.loads(Path(result["archive"]).read_text(encoding="utf-8"))
    assert "-x = 1" in archive["diff_against_head"] and "+x = 3" in archive["diff_against_head"]
    assert archive["untracked"] == {"new.py": exact.decode("utf-8")}


def test_committed_work_stays_reachable_on_its_branch_after_removal(tmp_path):
    state, root, clone, base = lane(tmp_path)
    worktree = turn(state, root, clone, base, "P-COMMIT", commit=True)
    row = next(r for r in cleanup.plan(state) if r["packet_id"] == "P-COMMIT")
    assert row["class"] == "UNPUBLISHED_COMMITS" and row["commits_ahead"] == 1
    result = cleanup.remove_one(state, row)
    assert result["result"] == "REMOVED" and not worktree.exists()
    assert git(clone, "rev-parse", f"refs/heads/{row['branch']}") == row["head_sha"]


def test_committed_work_without_a_branch_ref_is_kept(tmp_path):
    state, root, clone, base = lane(tmp_path)
    worktree = turn(state, root, clone, base, "P-DETACHED", commit=True)
    row = next(r for r in cleanup.plan(state) if r["packet_id"] == "P-DETACHED")
    git(worktree, "checkout", "-q", "--detach")
    git(clone, "branch", "-D", row["branch"])
    assert cleanup.remove_one(state, row)["result"] == "KEPT_BRANCH_REF_DOES_NOT_HOLD_THE_COMMITS"
    assert worktree.exists()


def test_apply_refuses_unless_the_owner_holds_control(tmp_path, monkeypatch, capsys):
    state, root, clone, base = lane(tmp_path)
    worktree = turn(state, root, clone, base, "P-FAILED")
    from project_orchestrator import iron_god_owner_control as owner_controller
    monkeypatch.setattr(owner_controller, "owner_status", lambda _root: "AUTHORIZED")
    assert cleanup.main(["--state-root", str(state), "--apply"]) == 3
    assert "OWNER_MUST_HOLD_CONTROL" in capsys.readouterr().out and worktree.exists()


def test_binary_work_is_archived_losslessly_before_removal(tmp_path):
    """Regression (PR #586 review): binary untracked files and binary edits of tracked
    files must be recoverable from the archive, not reduced to a placeholder."""
    import base64

    state, root, clone, base = lane(tmp_path)
    worktree = turn(state, root, clone, base, "P-BINARY")
    blob = bytes(range(256)) * 4
    (worktree / "model.bin").write_bytes(blob)
    (worktree / "a.py").write_bytes(b"\xff\xfe binary edit \x00\x01")
    row = next(r for r in cleanup.plan(state) if r["packet_id"] == "P-BINARY")
    result = cleanup.remove_one(state, row)
    assert result["result"] == "REMOVED" and not worktree.exists()
    archive = json.loads(Path(result["archive"]).read_text(encoding="utf-8"))
    assert base64.b64decode(archive["untracked"]["model.bin"]["base64"]) == blob
    assert "GIT binary patch" in archive["diff_against_head"]
    assert archive["unreadable"] == []


def test_unreadable_untracked_file_keeps_the_worktree(tmp_path, monkeypatch):
    state, root, clone, base = lane(tmp_path)
    worktree = turn(state, root, clone, base, "P-LOCKED")
    (worktree / "locked.dat").write_bytes(b"cannot be archived")
    original = Path.read_bytes

    def refuse(self):
        if self.name == "locked.dat":
            raise PermissionError("locked")
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", refuse)
    row = next(r for r in cleanup.plan(state) if r["packet_id"] == "P-LOCKED")
    result = cleanup.remove_one(state, row)
    assert result["result"] == "KEPT_UNREADABLE_UNTRACKED_FILE"
    assert result["unreadable"] == ["locked.dat"] and worktree.exists()


# ---- the engine cleans up after itself (owner, 2026-11-14) ---------------------------------------------------------------

def test_auto_clean_removes_finished_turns_keeps_the_rest_and_waits_for_its_interval(tmp_path):
    state, root, clone, base = lane(tmp_path)
    failed = turn(state, root, clone, base, "P-FAILED", dirty=True)
    active = turn(state, root, clone, base, "P-ACTIVE")
    (root / "active.json").write_text(json.dumps({"packet_id": "P-ACTIVE"}), encoding="utf-8")
    review = turn(state, root, clone, base, "P-CI", commit=True, publication="AWAITING_CI")

    report = cleanup.auto_clean(state, now=1000.0)

    assert report["removed"] == 1 and report["results"] == {"P-FAILED": "REMOVED"}
    assert report["kept"] == {"P-ACTIVE": "ACTIVE", "P-CI": "PUBLICATION_OPEN"}
    assert not failed.exists() and active.exists() and review.exists()
    assert (root / "reports" / "worktree-archive" / "P-FAILED.json").is_file()   # evidence first, as with --apply

    later = turn(state, root, clone, base, "P-LATER")
    assert cleanup.auto_clean(state, now=1000.0 + cleanup.AUTO_INTERVAL_S - 1) is None and later.exists()
    assert cleanup.auto_clean(state, now=1000.0 + cleanup.AUTO_INTERVAL_S)["removed"] == 1 and not later.exists()


def test_auto_clean_is_bounded_per_run_and_finishes_on_later_runs(tmp_path):
    state, root, clone, base = lane(tmp_path)
    trees = [turn(state, root, clone, base, f"P-{n}") for n in range(3)]

    first = cleanup.auto_clean(state, now=1.0, interval=0, limit=2)
    assert first["removed"] == 2 and first["left_for_next_run"] == 1 and sum(t.exists() for t in trees) == 1
    assert cleanup.auto_clean(state, now=2.0, interval=0, limit=2)["removed"] == 1 and not any(t.exists() for t in trees)


def _capable(state, root, clone, base, ident, status, *, dirty=True, job=True):
    worktree = clone.parent / "worktrees" / f"capable-{ident}"
    branch = f"iron-god/capable/{ident}"
    git(clone, "worktree", "add", "-q", "-b", branch, str(worktree), base)
    if dirty:
        (worktree / "half.py").write_text("unfinished = True\n", encoding="utf-8")
    if job:
        (root / "capable-engine-jobs").mkdir(exist_ok=True)
        (root / "capable-engine-jobs" / f"{ident}.job.json").write_text(
            json.dumps({"branch": branch, "base": base}), encoding="utf-8")
    if status:
        (root / "capable-dispatches").mkdir(exist_ok=True)
        (root / "capable-dispatches" / f"{ident}.json").write_text(json.dumps({"status": status}), encoding="utf-8")
    return worktree


def test_a_capable_builds_leftover_worktree_is_removed_only_once_that_build_is_over(tmp_path):
    """An owner takeover kills the in-engine runner before it can remove its own worktree."""
    state, root, clone, base = lane(tmp_path)
    running = _capable(state, root, clone, base, "aaa", "DISPATCHED")
    interrupted = _capable(state, root, clone, base, "bbb", "INTERRUPTED")
    failed = _capable(state, root, clone, base, "ccc", "FAIL", dirty=False)
    no_row = _capable(state, root, clone, base, "ddd", None)
    no_job = _capable(state, root, clone, base, "eee", "FAIL", job=False)

    report = cleanup.auto_clean(state, now=1.0)

    assert report["results"] == {"capable-bbb": "REMOVED", "capable-ccc": "REMOVED"}
    assert report["kept"] == {"capable-aaa": "ACTIVE", "capable-ddd": "UNKNOWN", "capable-eee": "UNKNOWN"}
    assert running.exists() and no_row.exists() and no_job.exists() and not interrupted.exists() and not failed.exists()
    archived = json.loads((root / "reports" / "worktree-archive" / "capable-bbb.json").read_text(encoding="utf-8"))
    assert archived["untracked"]["half.py"].strip() == "unfinished = True"   # the unfinished work is kept as evidence


def test_a_worktree_that_cannot_be_removed_never_blocks_the_ones_behind_it(tmp_path, monkeypatch):
    """Codex P2 on #703: the same unremovable worktrees at the front of the list would be retried forever."""
    state, root, clone, base = lane(tmp_path)
    big = [turn(state, root, clone, base, f"P-A{n}", dirty=True) for n in range(2)]      # sorted first, too large to archive
    for tree in big:
        (tree / "huge.txt").write_text("x" * 200_000, encoding="utf-8")
    small = [turn(state, root, clone, base, f"P-B{n}") for n in range(3)]
    # Far above a clean worktree's evidence (a few hundred bytes plus its paths, which are long under the release
    # preflight's temp root: a 600-byte cap failed there on 2026-11-14) and far below the 200 kB file.
    monkeypatch.setattr(cleanup, "MAX_ARCHIVE_BYTES", 50_000)

    first = cleanup.auto_clean(state, now=1.0, interval=0, limit=1)
    assert first["not_removed"] == ["P-A0", "P-A1"] and first["removed"] == 0     # both attempts went to the stuck ones

    second = cleanup.auto_clean(state, now=2.0, interval=0, limit=1)
    assert second["results"] == {"P-B0": "REMOVED"} and second["not_removed"] == ["P-A0", "P-A1"]
    for tick in (3.0, 4.0):
        cleanup.auto_clean(state, now=tick, interval=0, limit=1)
    assert not any(tree.exists() for tree in small) and all(tree.exists() for tree in big)

    last = cleanup.auto_clean(state, now=5.0, interval=0, limit=1)                # nothing else is left: retried, still kept
    assert set(last["results"].values()) == {"KEPT_EVIDENCE_TOO_LARGE_TO_ARCHIVE"} and last["left_for_next_run"] == 2


def test_a_capable_worktree_is_kept_while_its_runner_exists_whatever_its_row_says(tmp_path, monkeypatch):
    """Review of #703: the row is a record; a live or unknowable runner means the worktree may still be in use."""
    from project_orchestrator import iron_god_capable_builder as capable

    state, root, clone, base = lane(tmp_path)
    tree = _capable(state, root, clone, base, "abc", "INTERRUPTED")
    row_path = root / "capable-dispatches" / "abc.json"
    row_path.write_text(json.dumps({"status": "INTERRUPTED", "dispatch_id": "abc", "pid": 777}), encoding="utf-8")

    monkeypatch.setattr(capable, "process_command_line", lambda pid: f"python {capable.RUNNER_SCRIPT} --job abc.job.json")
    assert cleanup.auto_clean(state, now=1.0, interval=0)["kept"] == {"capable-abc": "ACTIVE"} and tree.exists()

    def unanswerable(_pid):
        raise OSError("process lookup failed")
    monkeypatch.setattr(capable, "process_command_line", unanswerable)
    assert cleanup.auto_clean(state, now=2.0, interval=0)["kept"] == {"capable-abc": "ACTIVE"} and tree.exists()

    monkeypatch.setattr(capable, "process_command_line", lambda pid: None)       # the runner is gone
    assert cleanup.auto_clean(state, now=3.0, interval=0)["results"] == {"capable-abc": "REMOVED"} and not tree.exists()


def _shell(root, clone, name, *, handback=None, publication=None, evidence=False, deep=False):
    """A folder git no longer tracks: what is left of a checkout whose removal could not finish."""
    shell = clone.parent / "worktrees" / name
    (shell / "src" / "pkg").mkdir(parents=True)
    (shell / "src" / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    if deep:
        (shell / "src" / ("d" * 120) / ("e" * 120)).mkdir(parents=True)
        (shell / "src" / ("d" * 120) / ("e" * 120) / "deep.txt").write_text("deep", encoding="utf-8")
    if evidence:
        (shell / "preflight-evidence.json").write_text(json.dumps({"verdict": "GREEN"}), encoding="utf-8")
    if handback:
        (root / "handbacks" / f"{name}.json").write_text(json.dumps({"status": handback}), encoding="utf-8")
    if publication:
        path = root / "publications.json"
        items = json.loads(path.read_text(encoding="utf-8"))["items"] if path.exists() else {}
        items[name] = {"state": publication}
        path.write_text(json.dumps({"items": items}), encoding="utf-8")
    return shell


def _write_lossless_shell_archive(root, shell):
    """Simulate a completed standard remove_one archive for orphan retry tests."""
    archive = root / "reports" / "worktree-archive" / f"{shell.name}.json"
    archive.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "packet_id": shell.name, "path": str(shell), "head_sha": "a" * 40,
        "status": "", "diff_against_head": "", "commits": "",
        "untracked": {}, "unreadable": [],
    }
    archive.write_text(json.dumps(payload), encoding="utf-8")
    return archive


def test_a_leftover_folder_git_no_longer_tracks_is_removable_only_when_the_lane_says_its_turn_is_over(
        tmp_path, monkeypatch):
    state, root, clone, base = lane(tmp_path)
    for name, kwargs in {"P-DONE": {"handback": "FAIL"}, "P-REVIEW": {"handback": "REVIEW_REQUIRED"},
                         "P-OPEN": {"handback": "FAIL", "publication": "AWAITING_CI"}, "P-NORECORD": {},
                         "P-ACTIVE": {"handback": "FAIL"}}.items():
        _shell(root, clone, name, **kwargs)
    (root / "active.json").write_text(json.dumps({"packet_id": "P-ACTIVE"}), encoding="utf-8")
    # No ".git" entry: git must not be asked at all (run inside some enclosing repository it would answer for that).
    monkeypatch.setattr(cleanup, "_git", lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked git")))

    classes = {row["packet_id"]: row["class"] for row in cleanup.plan(state)}

    assert classes == {"P-DONE": "ORPHAN_SHELL", "P-REVIEW": "REVIEW_REQUIRED", "P-OPEN": "PUBLICATION_OPEN",
                       "P-NORECORD": "UNKNOWN", "P-ACTIVE": "ACTIVE"}
    assert {k for k, v in classes.items() if v in cleanup.REMOVABLE} == {"P-DONE"}


def test_a_leftover_folder_is_archived_then_removed_even_with_paths_past_the_windows_limit(tmp_path, monkeypatch):
    state, root, clone, base = lane(tmp_path)
    shell = _shell(root, clone, "P-DONE", handback="FAIL", evidence=True, deep=True)
    _write_lossless_shell_archive(root, shell)
    keep = _shell(root, clone, "P-KEEP")
    monkeypatch.setattr(cleanup, "_free_ram_gib", lambda: 8.0)

    report = cleanup.auto_clean(state, now=1.0, interval=0)

    assert report["results"] == {"P-DONE": "REMOVED"} and report["kept"] == {"P-KEEP": "UNKNOWN"}
    assert not shell.exists() and keep.exists()
    archived = json.loads(next((root / "reports" / "worktree-archive").glob("P-DONE.orphan-shell-*.json")).read_text(encoding="utf-8"))
    assert archived["kind"] == "ORPHAN_SHELL" and archived["top_level_entries"] == ["preflight-evidence.json", "src"]
    assert json.loads(archived["preflight_evidence"]) == {"verdict": "GREEN"}


def test_a_leftover_folder_is_kept_while_memory_is_short_and_removed_once_it_recovers(tmp_path, monkeypatch):
    state, root, clone, base = lane(tmp_path)
    shell = _shell(root, clone, "P-DONE", handback="FAIL")
    _write_lossless_shell_archive(root, shell)
    monkeypatch.setattr(cleanup, "_free_ram_gib", lambda: 0.4)
    first = cleanup.auto_clean(state, now=1.0, interval=0)
    assert first["results"] == {"P-DONE": "KEPT_LOW_MEMORY"} and shell.exists()
    monkeypatch.setattr(cleanup, "_free_ram_gib", lambda: 3.0)
    second = cleanup.auto_clean(state, now=2.0, interval=0)
    assert second["results"] == {"P-DONE": "REMOVED"} and not shell.exists()


def test_a_capable_builds_leftover_folder_follows_its_dispatch_row_and_runner(tmp_path, monkeypatch):
    from project_orchestrator import iron_god_capable_builder as capable

    state, root, clone, base = lane(tmp_path)
    worktrees = clone.parent / "worktrees"
    (root / "capable-dispatches").mkdir()
    for ident, status in {"aaa": "DISPATCHED", "bbb": "INTERRUPTED", "ccc": None}.items():
        (worktrees / f"capable-{ident}" / "src").mkdir(parents=True)
        if status:
            (root / "capable-dispatches" / f"{ident}.json").write_text(
                json.dumps({"status": status, "dispatch_id": ident, "pid": 1}), encoding="utf-8")
    monkeypatch.setattr(capable, "process_command_line", lambda pid: None)      # no runner exists
    monkeypatch.setattr(cleanup, "_free_ram_gib", lambda: 8.0)

    classes = {row["packet_id"]: row["class"] for row in cleanup.plan(state)}
    assert classes == {"capable-aaa": "ACTIVE", "capable-bbb": "ORPHAN_SHELL", "capable-ccc": "UNKNOWN"}

    monkeypatch.setattr(capable, "process_command_line",
                        lambda pid: f"python {capable.RUNNER_SCRIPT} --job bbb.job.json")
    assert {r["packet_id"]: r["class"] for r in cleanup.plan(state)}["capable-bbb"] == "ACTIVE"


def test_orphan_cleanup_preserves_existing_lossless_archive(tmp_path, monkeypatch):
    """P1 review #762: a failed git removal must never lose its saved diff/untracked bytes."""
    state, root, clone, base = lane(tmp_path)
    shell = _shell(root, clone, "P-DONE", handback="FAIL", evidence=True)
    archives = root / "reports" / "worktree-archive"
    archives.mkdir(parents=True, exist_ok=True)
    original = archives / "P-DONE.json"
    saved = json.dumps({"packet_id": "P-DONE", "path": str(shell), "head_sha": "a" * 40,
                        "status": " M src/a.py", "commits": "", "unreadable": [],
                        "diff_against_head": "+important fix",
                        "untracked": {"secret-work.txt": "recover me"}}).encode()
    original.write_bytes(saved)
    monkeypatch.setattr(cleanup, "_free_ram_gib", lambda: 8.0)

    outcome = cleanup.auto_clean(state, now=1.0, interval=0)

    assert outcome["results"] == {"P-DONE": "REMOVED"} and not shell.exists()
    assert original.read_bytes() == saved
    sidecars = list(archives.glob("P-DONE.orphan-shell-*.json"))
    assert len(sidecars) == 1
    evidence = json.loads(sidecars[0].read_text(encoding="utf-8"))
    assert evidence["kind"] == "ORPHAN_SHELL"
    assert evidence["top_level_entries"] == ["preflight-evidence.json", "src"]
    assert json.loads(evidence["preflight_evidence"]) == {"verdict": "GREEN"}


def test_orphan_cleanup_keeps_shell_if_preexisting_sidecar_is_corrupted(tmp_path, monkeypatch):
    """Do not delete the remaining bytes when archived shell evidence fails verification."""
    state, root, clone, base = lane(tmp_path)
    shell = _shell(root, clone, "P-DONE", handback="FAIL")
    _write_lossless_shell_archive(root, shell)
    monkeypatch.setattr(cleanup, "_free_ram_gib", lambda: 8.0)
    monkeypatch.setattr(cleanup, "_delete_tree", lambda path: None)  # interrupted deletion

    row = next(r for r in cleanup.plan(state) if r["packet_id"] == "P-DONE")
    assert cleanup.remove_orphan_shell(state, row)["result"] == "KEPT_REMOVE_FAILED"
    sidecar = next((root / "reports" / "worktree-archive").glob("P-DONE.orphan-shell-*.json"))
    sidecar.write_bytes(b"corrupt")

    assert cleanup.remove_orphan_shell(state, row)["result"] == "KEPT_ARCHIVE_VERIFICATION_FAILED"
    assert shell.exists()


def test_orphan_without_lossless_archive_keeps_residual_tracked_and_untracked_work(tmp_path, monkeypatch):
    """P1 follow-up: direct runner removal never archived edits; never delete its shell."""
    state, root, clone, base = lane(tmp_path)
    shell = _shell(root, clone, "P-DONE", handback="FAIL")
    (shell / "src" / "pkg" / "mod.py").write_text("unsaved change", encoding="utf-8")
    (shell / "new-untracked.bin").write_bytes(b"important bytes")
    monkeypatch.setattr(cleanup, "_free_ram_gib", lambda: 8.0)

    result = cleanup.auto_clean(state, now=1.0, interval=0)

    assert result["results"] == {"P-DONE": "KEPT_NO_VERIFIED_LOSSLESS_ARCHIVE"}
    assert (shell / "src" / "pkg" / "mod.py").read_text() == "unsaved change"
    assert (shell / "new-untracked.bin").read_bytes() == b"important bytes"


def test_orphan_rejects_corrupt_archive_before_deleting(tmp_path, monkeypatch):
    state, root, clone, base = lane(tmp_path)
    shell = _shell(root, clone, "P-DONE", handback="FAIL")
    archive = _write_lossless_shell_archive(root, shell)
    archive.write_text("{not JSON", encoding="utf-8")
    monkeypatch.setattr(cleanup, "_free_ram_gib", lambda: 8.0)
    outcome = cleanup.auto_clean(state, now=1.0, interval=0)
    assert outcome["results"] == {"P-DONE": "KEPT_NO_VERIFIED_LOSSLESS_ARCHIVE"}
    assert shell.exists()


def test_capable_direct_runner_orphan_without_archive_is_not_deleted(tmp_path, monkeypatch):
    state, root, clone, base = lane(tmp_path)
    shell = clone.parent / "worktrees" / "capable-abc"
    shell.mkdir(parents=True)
    (shell / "work.txt").write_text("lost work if deleted", encoding="utf-8")
    (root / "capable-dispatches").mkdir(exist_ok=True)
    (root / "capable-dispatches" / "abc.json").write_text(
        json.dumps({"status": "INTERRUPTED", "dispatch_id": "abc", "pid": 123}), encoding="utf-8",
    )
    from project_orchestrator import iron_god_capable_builder as capable
    monkeypatch.setattr(capable, "process_command_line", lambda pid: None)
    monkeypatch.setattr(cleanup, "_free_ram_gib", lambda: 8.0)
    outcome = cleanup.auto_clean(state, now=1.0, interval=0)
    assert outcome["results"] == {"capable-abc": "KEPT_NO_VERIFIED_LOSSLESS_ARCHIVE"}
    assert (shell / "work.txt").read_text() == "lost work if deleted"


@pytest.mark.parametrize("command", ["ls-files", "status", "diff", "log"])
def test_failed_git_archive_observation_keeps_worktree(tmp_path, monkeypatch, command):
    state, root, clone, base = lane(tmp_path)
    worktree = turn(state, root, clone, base, "P-EVIDENCE", dirty=True)
    row = next(r for r in cleanup.plan(state) if r["packet_id"] == "P-EVIDENCE")
    original = cleanup._git

    def failing_git(cwd, *args):
        if cwd == worktree and args[0] == command:
            return subprocess.CompletedProcess(args, 128, "", "injected observation failure")
        assert args[:2] != ("worktree", "remove"), "must not remove on failed evidence"
        return original(cwd, *args)

    monkeypatch.setattr(cleanup, "_git", failing_git)
    assert cleanup.remove_one(state, row)["result"] == "KEPT_GIT_EVIDENCE_UNAVAILABLE"
    assert (worktree / "new.py").exists()


def test_head_changed_after_classification_keeps_commits(tmp_path):
    state, root, clone, base = lane(tmp_path)
    worktree = turn(state, root, clone, base, "P-STALE")
    row = next(r for r in cleanup.plan(state) if r["packet_id"] == "P-STALE")
    (worktree / "late.py").write_text("late = True\n", encoding="utf-8")
    git(worktree, "add", ".")
    git(worktree, "commit", "-qm", "late commit")
    assert cleanup.remove_one(state, row)["result"] == "KEPT_HEAD_CHANGED"
    assert (worktree / "late.py").exists()


def test_changed_untracked_bytes_after_archive_keep_worktree(tmp_path, monkeypatch):
    state, root, clone, base = lane(tmp_path)
    worktree = turn(state, root, clone, base, "P-LATE", dirty=True)
    row = next(r for r in cleanup.plan(state) if r["packet_id"] == "P-LATE")
    original = Path.read_bytes

    def change_after_archive(self):
        data = original(self)
        if self.name == "P-LATE.json" and self.parent.name == "worktree-archive":
            (worktree / "new.py").write_text("late = 42\n", encoding="utf-8")
        return data

    monkeypatch.setattr(Path, "read_bytes", change_after_archive)
    result = cleanup.remove_one(state, row)
    assert result["result"] == "KEPT_WORKTREE_EVIDENCE_CHANGED"
    assert (worktree / "new.py").read_text(encoding="utf-8") == "late = 42\n"


def test_new_worker_ownership_after_archive_keeps_worktree(tmp_path, monkeypatch):
    state, root, clone, base = lane(tmp_path)
    worktree = turn(state, root, clone, base, "P-CLAIM")
    row = next(r for r in cleanup.plan(state) if r["packet_id"] == "P-CLAIM")
    original = Path.read_bytes

    def claim_after_archive(self):
        data = original(self)
        if self.name == "P-CLAIM.json" and self.parent.name == "worktree-archive":
            (root / "active.json").write_text(
                json.dumps({"packet_id": "P-CLAIM"}), encoding="utf-8",
            )
        return data

    monkeypatch.setattr(Path, "read_bytes", claim_after_archive)
    assert cleanup.remove_one(state, row)["result"] == "KEPT_WORKTREE_STATE_CHANGED"
    assert worktree.exists()


def test_clean_removal_retains_git_dirty_protection(tmp_path, monkeypatch):
    state, root, clone, base = lane(tmp_path)
    worktree = turn(state, root, clone, base, "P-CLEAN")
    row = next(r for r in cleanup.plan(state) if r["packet_id"] == "P-CLEAN")
    original = cleanup._git

    def late_edit(cwd, *args):
        if args[:2] == ("worktree", "remove"):
            assert "--force" not in args
            (worktree / "a.py").write_text("late = 1\n", encoding="utf-8")
        return original(cwd, *args)

    monkeypatch.setattr(cleanup, "_git", late_edit)
    assert cleanup.remove_one(state, row)["result"] == "KEPT_REMOVE_FAILED"
    assert worktree.exists()
