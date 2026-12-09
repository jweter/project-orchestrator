import pytest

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

def test_mve_candidate_must_match_exact_revision():
    sha = "a" * 40
    lab.validate_candidate("mve", sha, sha)
    lab.validate_candidate("regression", None, sha)
    with pytest.raises(ValueError, match="EXPECTED_REVISION_REQUIRED"):
        lab.validate_candidate("mve", None, sha)
    for invalid in ("a" * 7, "b" * 40, "HEAD"):
        with pytest.raises(ValueError, match="REVISION_MISMATCH"):
            lab.validate_candidate("mve", invalid, sha)
    with pytest.raises(ValueError, match="UNKNOWN_PROFILE"):
        lab.validate_candidate("unknown", sha, sha)


@pytest.mark.parametrize("counts,passed", [
    ({"tests": 10, "failures": 0, "errors": 0, "skipped": 0}, True),
    ({"tests": 9, "failures": 0, "errors": 0, "skipped": 0}, False),
    ({"tests": 11, "failures": 0, "errors": 0, "skipped": 0}, False),
    ({"tests": 10, "failures": 1, "errors": 0, "skipped": 0}, False),
    ({"tests": 10, "failures": 0, "errors": 1, "skipped": 0}, False),
    ({"tests": 10, "failures": 0, "errors": 0, "skipped": 1}, False),
    ({"tests": 10}, False),
])
def test_mve_requires_complete_evidence(counts, passed):
    assert lab.evidence_passed(counts, 10) is passed


def test_mve_profile_selects_exact_existing_scenarios():
    selectors, count = lab.PROFILES["mve"]
    assert len(selectors) == len(set(selectors)) == 8
    assert count == 10
    for selector in selectors:
        file, name = selector.split("::")
        assert "def " + name + "(" in (lab.ROOT / file).read_text(encoding="utf-8")

@pytest.mark.parametrize("xml", [
    '<testsuites/>',
    '<testsuite tests="10" failures="0" errors="0"/>',
    '<testsuite tests="10" failures="-1" errors="0" skipped="0"/>',
    '<testsuite tests="10" failures="11" errors="0" skipped="0"/>',
])
def test_incomplete_or_invalid_junit_cannot_pass(tmp_path, xml):
    report = tmp_path / "report.xml"
    report.write_text(xml)
    with pytest.raises(ValueError):
        lab.result_counts(report)

def test_fault_profile_requires_exact_revision_and_complete_evidence():
    sha = "a" * 40
    lab.validate_candidate("faults", sha, sha)
    with pytest.raises(ValueError, match="EXPECTED_REVISION_REQUIRED"):
        lab.validate_candidate("faults", None, sha)
    with pytest.raises(ValueError, match="REVISION_MISMATCH"):
        lab.validate_candidate("faults", "b" * 40, sha)
    selectors, count = lab.PROFILES["faults"]
    assert len(selectors) == len(set(selectors)) == 11
    assert count == 13
    for selector in selectors:
        file, name = selector.split("::")
        assert "def " + name + "(" in (lab.ROOT / file).read_text(encoding="utf-8")
    counts = {"tests": count, "failures": 0, "errors": 0, "skipped": 0}
    assert lab.evidence_passed(counts, count)
    assert not lab.evidence_passed({**counts, "tests": count - 1}, count)
    assert not lab.evidence_passed({**counts, "skipped": 1}, count)
