from scripts import iron_god_lab_replay as lab


def test_replay_environment_never_inherits_tokens_or_live_profile(tmp_path):
    env = lab.lab_environment(tmp_path, tmp_path, {
        "PATH": "fixture", "HOME": "live", "LOCALAPPDATA": "live",
        "CLAUDE_ROUTINE_TOKEN": "secret", "GH_TOKEN": "secret",
        "GITHUB_TOKEN": "secret", "OPENAI_API_KEY": "secret",
        "EXPONENTIAL_OLLAMA_LOCK_DIR": "live", "PYTEST_ADDOPTS": "unsafe",
    })
    assert env["PATH"] == "fixture"
    assert env["HOME"] == str(tmp_path / "home")
    assert env["LOCALAPPDATA"] == str(tmp_path / "localappdata")
    assert env["EXPONENTIAL_OLLAMA_LOCK_DIR"] == str(tmp_path / "ollama-locks")
    assert env["GIT_ALLOW_PROTOCOL"] == "file"
    assert "secret" not in env.values() and "live" not in env.values()
    assert "PYTEST_ADDOPTS" not in env


def test_replay_counts_failures_and_skips(tmp_path):
    report = tmp_path / "report.xml"
    report.write_text('<testsuites><testsuite tests="3" failures="1" errors="0" skipped="1"/>'
                      '<testsuite tests="2" failures="0" errors="1" skipped="0"/></testsuites>')
    assert lab.result_counts(report) == {"tests": 5, "failures": 1, "errors": 1, "skipped": 1}


def test_all_curated_modules_exist():
    assert all((lab.ROOT / test.split("::")[0]).is_file() for test in lab.TESTS)
