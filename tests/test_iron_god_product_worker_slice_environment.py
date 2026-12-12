"""The slice's own tests run in the repository's environment; an unusable test environment is not the model's failure.

Measured 2026-12-11 (packet PRODUCT-KNOWLEDGE-ENGINE-WEB-20261211T005231Z): the worker ran ``pytest`` under the
orchestrator's own interpreter, which lacks the repository's dev dependencies. knowledge-engine-web's ``tests/conftest.py``
imports playwright, so collection failed with ``ImportError while loading conftest`` for EVERY slice. The worker read that as
a test failure, asked the model for a "repair" of an error it cannot influence, and ended ``FAIL: SLICE_TESTS_FAILED``,
spending a build attempt.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from project_orchestrator import iron_god_product_lane as pl
from tests.test_iron_god_product_lane import GOOD_MODULE, WORKER, Runner, env, remote_templates, step  # noqa: F401

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows engine")

CONFTEST_ERROR = (
    "ImportError while loading conftest 'C:\\w\\tests\\conftest.py'.\n"
    "tests\\conftest.py:22: in <module>\n    from playwright.sync_api import Browser, Page, sync_playwright\n"
    "E   ModuleNotFoundError: No module named 'playwright'\n")


def test_quick_test_runs_the_interpreter_and_environment_it_is_given(tmp_path, monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(argv=argv, env=kwargs["env"], cwd=kwargs["cwd"])
        return SimpleNamespace(returncode=0, stdout="1 passed", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("PYTHONPATH", "ORCHESTRATOR_RELEASE_SRC")  # must not leak into the repository's test run
    worktree = tmp_path / "wt"
    worktree.mkdir()
    result = WORKER.quick_test(worktree, "tests/test_x.py", python="C:\\envs\\repo\\Scripts\\python.exe",
                               overrides={"VIRTUAL_ENV": "C:\\envs\\repo"})
    assert result["ok"] is True and "environment_unusable" not in result
    assert seen["argv"][0] == "C:\\envs\\repo\\Scripts\\python.exe"
    assert seen["env"]["VIRTUAL_ENV"] == "C:\\envs\\repo"
    assert seen["env"]["PYTHONPATH"] == os.pathsep.join([str(worktree / "src"), str(worktree)])


def test_quick_test_without_an_environment_keeps_the_orchestrators_interpreter(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: seen.update(argv=argv) or SimpleNamespace(
        returncode=0, stdout="", stderr=""))
    (tmp_path / "wt").mkdir()
    WORKER.quick_test(tmp_path / "wt", "tests/test_x.py")
    assert seen["argv"][0] == sys.executable


def test_a_conftest_that_cannot_be_imported_is_marked_environment_unusable_not_a_plain_failure(tmp_path):
    worktree = tmp_path / "wt"
    (worktree / "tests").mkdir(parents=True)
    (worktree / "tests" / "conftest.py").write_text("import definitely_not_installed_dependency_xyz\n", encoding="utf-8")
    (worktree / "tests" / "test_x.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    result = WORKER.quick_test(worktree, "tests/test_x.py")
    assert result["ok"] is False and result["environment_unusable"] is True
    assert "ImportError while loading conftest" in result["output_tail"]


def test_an_ordinary_failing_assertion_is_not_marked_environment_unusable(tmp_path):
    worktree = tmp_path / "wt"
    (worktree / "tests").mkdir(parents=True)
    (worktree / "tests" / "test_x.py").write_text("def test_x():\n    assert 1 == 2\n", encoding="utf-8")
    result = WORKER.quick_test(worktree, "tests/test_x.py")
    assert result["ok"] is False and "environment_unusable" not in result


def test_slice_checks_use_the_repository_environment_for_the_tests(tmp_path, monkeypatch):
    calls = {}
    monkeypatch.setattr(WORKER, "repository_environment", lambda worktree, check: {
        "python": "C:\\envs\\repo\\Scripts\\python.exe", "overrides": {"VIRTUAL_ENV": "C:\\envs\\repo"}})
    monkeypatch.setattr(WORKER, "quick_test", lambda worktree, test, **kw: calls.update(kw) or {"ok": True})
    monkeypatch.setattr(WORKER, "type_check", lambda *_a: None)
    monkeypatch.setattr(WORKER, "lint_check", lambda *_a: None)
    assert WORKER.slice_checks(tmp_path, "pkg/extra.py", "tests/test_extra.py", lambda: None) == {"ok": True}
    assert calls == {"python": "C:\\envs\\repo\\Scripts\\python.exe", "overrides": {"VIRTUAL_ENV": "C:\\envs\\repo"}}


def test_an_unusable_test_environment_ends_as_environment_failure_without_a_model_repair(env, monkeypatch):
    builds = []

    def counting_agent(worktree, message, files, check):
        builds.append(message)
        (worktree / "pkg" / "extra.py").write_text(GOOD_MODULE, encoding="utf-8")

    monkeypatch.setattr(WORKER, "quick_test", lambda *_a, **_k: {
        "command": "python -m pytest -q tests/test_extra.py", "returncode": 4, "ok": False,
        "output_tail": CONFTEST_ERROR, "environment_unusable": True})
    monkeypatch.setattr(WORKER, "type_check", lambda *_a: None)
    monkeypatch.setattr(WORKER, "lint_check", lambda *_a: None)
    step(env, Runner(agent=counting_agent))
    handback = json.loads(next(pl.ProductLane(env.state).handbacks.glob("*.json")).read_text(encoding="utf-8"))
    assert handback["status"] == "ENVIRONMENT_FAILURE"
    assert handback["summary"].startswith("SLICE_TEST_ENVIRONMENT_UNUSABLE: ")
    assert "playwright" in handback["summary"]
    assert len(builds) == 1, "the model was asked to repair an ImportError it cannot influence"
    assert handback["verification"][0]["environment_unusable"] is True
    assert "first_test_failure" not in handback and "repaired" not in handback


@pytest.mark.parametrize("message,expected", [
    ("ENVIRONMENT_INSTALL_FAILED: fixture install error", "SLICE_TEST_ENVIRONMENT_UNUSABLE: "),
    ("EXECUTION_AUTHORITY_REVOKED", "EXECUTION_AUTHORITY_REVOKED_DURING_SLICE_CHECKS"),
])
def test_slice_provisioning_exception_is_preserved_in_handback(env, monkeypatch, message, expected):
    builds = []

    def counting_agent(worktree, prompt, files, check):
        builds.append(prompt)
        (worktree / "pkg" / "extra.py").write_text(GOOD_MODULE, encoding="utf-8")

    def fail_environment(*_args, **_kwargs):
        raise RuntimeError(message)

    monkeypatch.setattr(WORKER, "repository_environment", fail_environment)
    step(env, Runner(agent=counting_agent))
    handback = json.loads(next(pl.ProductLane(env.state).handbacks.glob("*.json")).read_text(encoding="utf-8"))
    assert handback["status"] == "ENVIRONMENT_FAILURE"
    assert handback["summary"].startswith(expected)
    assert message in handback["verification"][0]["output_tail"]
    assert len(builds) == 1
    assert "first_test_failure" not in handback


def test_environment_failure_after_model_repair_is_not_a_slice_failure(env, monkeypatch):
    builds = []
    attempts = []

    def counting_agent(worktree, prompt, files, check):
        builds.append(prompt)
        (worktree / "pkg" / "extra.py").write_text(GOOD_MODULE, encoding="utf-8")

    def checks(*_args, **_kwargs):
        attempts.append(True)
        if len(attempts) == 1:
            return {"ok": False, "command": "python -m pytest", "output_tail": "AssertionError"}
        raise OSError("fixture environment disappeared")

    monkeypatch.setattr(WORKER, "slice_checks", checks)
    step(env, Runner(agent=counting_agent))
    handback = json.loads(next(pl.ProductLane(env.state).handbacks.glob("*.json")).read_text(encoding="utf-8"))
    assert handback["status"] == "ENVIRONMENT_FAILURE"
    assert handback["summary"].startswith("SLICE_TEST_ENVIRONMENT_UNUSABLE: ")
    assert "fixture environment disappeared" in handback["verification"][0]["output_tail"]
    assert len(builds) == 2 and len(attempts) == 2


@pytest.mark.parametrize("lock_name", ["poetry.lock", "uv.lock"])
@pytest.mark.parametrize("revoked", [False, True])
def test_locked_environment_failure_precedes_any_model_work(tmp_path, monkeypatch, lock_name, revoked):
    from tests.test_iron_god_product_lane import git

    worktree = tmp_path / "wt"
    worktree.mkdir()
    git(worktree, "init", "-q", "-b", "main")
    git(worktree, "config", "user.name", "Fixture")
    git(worktree, "config", "user.email", "fixture@example.com")
    (worktree / lock_name).write_text("# fixture lock\n", encoding="utf-8")
    git(worktree, "add", ".")
    git(worktree, "commit", "-qm", "base")
    base = git(worktree, "rev-parse", "HEAD")
    packet = {"packet_id": "PRODUCT-LOCK-TEST", "project": "fixture",
              "repository": "jweter/knowledge-engine-web", "branch": "main",
              "base_sha": base, "worktree": str(worktree)}
    allowed = True

    def fail_environment(path, check):
        nonlocal allowed
        assert path == worktree
        check()
        if revoked:
            allowed = False
            check()
        raise RuntimeError("ENVIRONMENT_INSTALL_FAILED: missing locked dependency")

    def never_model(*_args, **_kwargs):
        pytest.fail("model work started despite unusable environment")

    monkeypatch.setattr(WORKER, "repository_environment", fail_environment)
    result = WORKER.execute_product_packet(
        packet, authority=lambda: allowed, plan=never_model, run_agent=never_model,
        generate=never_model,
    )
    assert result["status"] == "ENVIRONMENT_FAILURE"
    if revoked:
        assert result["summary"] == "EXECUTION_AUTHORITY_REVOKED_BEFORE_BUILD"
        assert result["verification"][0]["authority_revoked"] is True
    else:
        assert result["summary"].startswith("SLICE_TEST_ENVIRONMENT_UNUSABLE:")
        assert result["verification"][0]["environment_unusable"] is True
        assert "missing locked dependency" in result["verification"][0]["output_tail"]
    assert result["plan"] is None and result["head_sha"] == base
    assert git(worktree, "status", "--porcelain") == ""
