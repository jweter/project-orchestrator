"""Qualification admission and existing preflight progress contracts."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from engineering import preflight
from engineering import local_preflight_qualification as qualification


@pytest.mark.parametrize("cpu,ram,expected", [
    (20, 16, 20), (20, 11.5, 19), (20, 8, 12),
    (8, 16, 8), (20, 2, 0), (20, None, 0), (None, 16, 0),
])
def test_initial_worker_limit_preserves_reserves(cpu, ram, expected):
    assert qualification.worker_limit(cpu, ram) == expected


def test_qualification_scope_matches_existing_main_suite():
    argv = dict(preflight.checks)["tests"]
    assert tuple(arg.removeprefix("--ignore=") for arg in argv
                 if arg.startswith("--ignore=")) == qualification.IGNORES
    for proof in qualification.IGNORES:
        assert proof in dict(preflight.checks)["controller_proofs"] or proof in dict(
            preflight.checks)["resident_dispatch_proof"]


def test_independent_checkout_and_scratch_locations():
    a, b = Path("a").resolve(), Path("b").resolve()
    assert qualification._disjoint([a, b])
    assert not qualification._disjoint([a, a])
    assert not qualification._disjoint([a, a / "scratch"])


def test_preflight_reports_progress_without_altering_native_result(monkeypatch, capsys):
    expected = {"returncode": 0, "duration_seconds": 2.5, "stdout": "private output"}
    monkeypatch.setattr(preflight, "run_check", lambda name, argv: expected)
    assert preflight.run_check_with_progress("tests", ["original"], 26, 28) is expected
    text = capsys.readouterr().out
    assert "[26/28] tests: RUNNING" in text
    assert "[26/28] tests: PASS (2.500s)" in text
    assert "private output" not in text


def test_failed_check_never_displays_pass(monkeypatch, capsys):
    expected = {"returncode": 1, "duration_seconds": 1.0}
    monkeypatch.setattr(preflight, "run_check", lambda name, argv: expected)
    assert preflight.run_check_with_progress("tests", ["original"], 26, 28) is expected
    assert "tests: NOT PASSED" in capsys.readouterr().out


@pytest.mark.skipif(os.name != "nt", reason="native Windows process ownership qualification")
def test_real_two_worker_qualification_preserves_full_reference(tmp_path, monkeypatch):
    # Tiny disposable repository exercises real child processes and job fences.
    ref = tmp_path / "ref"
    ref.mkdir()
    (ref / "engineering" / "fixtures").mkdir(parents=True)
    for name in ("run_ci_shard.py", "ci_experiment_context.py"):
        shutil.copyfile(qualification.ROOT / "engineering" / name, ref / "engineering" / name)
    (ref / qualification.PROFILE).write_text(
        '{"schema":1,"modules":{"test_a.py":{"cases":1,"milliseconds":10}}}', encoding="utf-8")
    for name in "abcd":
        (ref / f"test_{name}.py").write_text(
            "from engineering.run_ci_shard import group_key\n\ndef test_ok():\n"
            "    assert group_key(\"a::b\", frozenset()) == \"a\"\n", encoding="utf-8")
    (ref / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n", encoding="utf-8")

    def git(root, *args):
        return subprocess.check_output(["git", *args], cwd=root, text=True, timeout=30).strip()

    git(ref, "init")
    git(ref, "add", ".")
    git(ref, "-c", "user.name=Qualification Test", "-c", "user.email=test@example.invalid",
        "commit", "-m", "fixture")
    head = git(ref, "rev-parse", "HEAD")
    workers = [tmp_path / "w0", tmp_path / "w1"]
    for worker in workers:
        git(tmp_path, "clone", "--no-hardlinks", str(ref), str(worker))
    # Hardware admission has separate boundary tests; fixture workload is tiny.
    monkeypatch.setattr(qualification, "ROOT", ref)
    monkeypatch.setattr(qualification, "_resources", lambda paths: (8.0, 20.0))
    monkeypatch.setattr(qualification, "worker_limit", lambda cpu, ram: 2)
    result = qualification.qualify(ref, workers, tmp_path / "scratch", head, 120,
                                    progress=lambda _: None)
    assert result["test_count"] == 4
    assert result["workers"] == 2
    assert result["authority"] == "BENCHMARK_ONLY_NOT_RELEASE_EVIDENCE"
    assert result["separate_native_proofs_run"] is False
    assert not (ref / "preflight-evidence.json").exists()
    assert (tmp_path / "scratch" / "qualification.json").is_file()
    assert len(list((tmp_path / "scratch" / "receipts").glob("shard-*.json"))) == 2
    from engineering.local_preflight_benchmark import run_trial
    trial = run_trial(head, 2, tmp_path / "trial", 120, progress=lambda _: None)
    assert trial["test_count"] == 4
    assert trial["outcomes_sha256"] == result["outcomes_sha256"]
    assert trial["end_to_end_seconds"] >= trial["elapsed_seconds"]
    assert not (tmp_path / "trial" / "c").exists()



@pytest.mark.skipif(os.name != "nt", reason="Windows desktop preflight import path")
def test_direct_preflight_without_parent_pythonpath(tmp_path):
    script = """
import runpy
import sys
from pathlib import Path
root = Path(sys.argv[1])
ns = runpy.run_path(str(root / "engineering/preflight.py"))
original = dict(ns["checks"])["tests"]
before = sys.path[:]
# Force the unqualified path even after a future activation change.
sys.path.insert(0, str(root))
from engineering import local_preflight_config
local_preflight_config.QUALIFIED_CONFIG = None
sys.path[:] = before
assert ns["qualified_test_argv"]("tests", original, "a" * 40) == original
assert "engineering.local_preflight_benchmark" not in sys.modules
assert sys.path == before
# The opt-in path must also import the checkout's src-layout dependencies.
local_preflight_config.QUALIFIED_CONFIG = {}
assert ns["qualified_test_argv"]("tests", original, "a" * 40) == original
assert Path(sys.modules["project_orchestrator"].__file__).resolve().is_relative_to(root / "src")
assert sys.path == before
"""
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, str(qualification.ROOT)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
