from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from engineering.ci_experiment_context import capture_context, digest, run_identity, summarize_context

IDENTITY = {"GITHUB_REPOSITORY": "jweter/project-orchestrator",
            "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "a" * 40}
ENVIRONMENT = {"python": "3.12.9", "implementation": "cpython", "os": "Windows",
               "os_version": "10.0", "machine": "AMD64", "logical_cpus": 2,
               "runner_image_os": "win25", "runner_image_version": "20261201.1",
               "git_version": "git version 2.50", "node_version": "v24.0.0",
               "packages": [["pytest", "9.0.2"]]}
DRIVER = Path(__file__).resolve().parents[1] / "engineering" / "run_ci_shard.py"


def receipt():
    env = deepcopy(ENVIRONMENT)
    return {"collected": ["tests/test_a.py::test_a", "tests/test_b.py::test_b"],
            "native_context": {"schema_version": 1, "identity": dict(IDENTITY),
                               "tracked_test_inputs_sha256": "b" * 64,
                               "environment": env, "environment_sha256": digest(env)}}


def test_context_summary_fingerprints_workload_and_runner_population():
    rows = [receipt(), receipt()]
    summary = summarize_context(rows, IDENTITY)
    assert summary["authority"] == "OBSERVATION_ONLY"
    assert summary["test_count"] == 2
    assert summary["environment_metadata_complete"]
    assert summary["environment_sha256"] == digest([digest(ENVIRONMENT)] * 2)
    assert summary == summarize_context(list(reversed(rows)), IDENTITY)
    changed = deepcopy(rows)
    changed[0]["native_context"]["environment"]["logical_cpus"] = 4
    changed[0]["native_context"]["environment_sha256"] = digest(changed[0]["native_context"]["environment"])
    alternative = summarize_context(changed, IDENTITY)
    assert summary["workload_sha256"] == alternative["workload_sha256"]
    assert summary["environment_sha256"] != alternative["environment_sha256"]


def test_missing_runner_metadata_is_unknown_not_a_matching_digest():
    rows = [receipt(), receipt()]
    env = rows[0]["native_context"]["environment"]
    env["runner_image_version"] = ""
    rows[0]["native_context"]["environment_sha256"] = digest(env)
    summary = summarize_context(rows, IDENTITY)
    assert not summary["environment_metadata_complete"]
    assert summary["environment_sha256"] is None


@pytest.mark.parametrize("kind", ["run", "head", "inputs", "collection", "environment", "missing"])
def test_context_rejects_inconsistent_or_tampered_receipts(kind):
    rows = [receipt(), receipt()]
    context = rows[1]["native_context"]
    if kind == "run":
        context["identity"]["GITHUB_RUN_ATTEMPT"] = "2"
    elif kind == "head":
        context["identity"]["GITHUB_SHA"] = "f" * 40
    elif kind == "inputs":
        context["tracked_test_inputs_sha256"] = "c" * 64
    elif kind == "collection":
        rows[1]["collected"] = ["tests/test_other.py::test_other"]
    elif kind == "environment":
        context["environment"]["logical_cpus"] = 20
    else:
        del rows[1]["native_context"]
    with pytest.raises(ValueError):
        summarize_context(rows, IDENTITY)


def test_capture_uses_git_tree_and_only_allowlisted_metadata(monkeypatch, tmp_path):
    import engineering.ci_experiment_context as module

    commands = []
    def command(root, *args):
        assert root == tmp_path
        commands.append(args)
        return {
            ("git", "rev-parse", "HEAD"): b"a" * 40 + b"\n",
            ("git", "status", "--porcelain", "--untracked-files=no", "--", "tests",
             "pyproject.toml", "conftest.py", "pytest.ini", "setup.cfg", "tox.ini"): b"",
            ("git", "ls-tree", "-r", "-z", "HEAD", "--", "tests", "pyproject.toml",
             "conftest.py", "pytest.ini", "setup.cfg", "tox.ini"): b"tree evidence",
            ("git", "--version"): b"git version 2.50",
            ("node", "--version"): b"v24.0.0",
        }[args]

    monkeypatch.setattr(module, "_command", command)
    env = {**IDENTITY, "ImageOS": "win25", "ImageVersion": "20261201.1", "SECRET": "never-record"}
    result = capture_context(tmp_path, env)
    assert result["identity"] == IDENTITY
    assert result["environment"]["runner_image_version"] == "20261201.1"
    assert result["environment_sha256"] == digest(result["environment"])
    assert "never-record" not in json.dumps(result)
    assert len(commands) == 5
    with pytest.raises(ValueError, match="checked out"):
        capture_context(tmp_path, {**env, "GITHUB_SHA": "f" * 40})
    with pytest.raises(ValueError, match="identity"):
        run_identity({})


def test_context_export_cli_requires_full_coverage_and_matching_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", IDENTITY["GITHUB_REPOSITORY"])
    monkeypatch.setenv("GITHUB_RUN_ID", IDENTITY["GITHUB_RUN_ID"])
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", IDENTITY["GITHUB_RUN_ATTEMPT"])
    monkeypatch.setenv("GITHUB_SHA", IDENTITY["GITHUB_SHA"])
    row = receipt()
    row.update({"count": 1, "index": 0, "selected": row["collected"], "finished": row["collected"],
                "module_ms": {"tests/test_a.py": 10, "tests/test_b.py": 20}})
    shard = tmp_path / "shard-0.json"
    shard.write_text(json.dumps(row), encoding="utf-8")
    output = tmp_path / "context.json"
    args = [sys.executable, str(DRIVER), "verify", "--count", "1", "--directory", str(tmp_path),
            "--write-context", str(output)]
    result = subprocess.run(args, cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(output.read_text(encoding="utf-8"))["test_count"] == 2
    original = output.read_bytes()
    assert subprocess.run(args, cwd=tmp_path, capture_output=True, timeout=60).returncode != 0
    assert output.read_bytes() == original
    output.unlink()
    row["finished"] = []
    shard.write_text(json.dumps(row), encoding="utf-8")
    assert subprocess.run(args, cwd=tmp_path, capture_output=True, timeout=60).returncode != 0
    assert not output.exists()
