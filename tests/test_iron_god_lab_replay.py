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
    report.write_text('<testsuites><testsuite tests="3" failures="1" errors="0" skipped="1">'
                      '<testcase classname="a" name="one"><failure/></testcase>'
                      '<testcase classname="a" name="two"><skipped/></testcase>'
                      '<testcase classname="a" name="three"/></testsuite>'
                      '<testsuite tests="2" failures="0" errors="1" skipped="0">'
                      '<testcase classname="b" name="one"><error/></testcase>'
                      '<testcase classname="b" name="two"/></testsuite></testsuites>')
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

def _qualification_fixture(profile, sha, expected_count, scratch):
    return {"status": "FIXTURE_REPLAY_PASSED", "profile": profile,
            "revision": sha, "expected_revision": sha,
            "virtual_machine": False, "full_preflight_passed": False,
            "actual_delivery_verified": False,
            "test_selectors": list(lab.PROFILES[profile][0]),
            "counts": {"tests": expected_count, "failures": 0, "errors": 0, "skipped": 0},
            "scratch": str(scratch)}


@pytest.mark.parametrize("fault,completed", [
    (None, 3), ("regression_count", 1), ("wrong_revision", 2),
    ("missing_receipt", 2), ("skip", 2), ("nonzero", 2), ("exception", 2),
    ("wrong_selector", 2), ("claim_delivery", 2),
])
def test_combined_qualification_fails_closed(tmp_path, monkeypatch, fault, completed):
    sha = "a" * 40
    calls = []

    def fake_replay(parent, *, profile, expected_revision):
        assert parent == tmp_path and expected_revision == sha
        calls.append(profile)
        count = {"regression": 58, "mve": 10, "faults": 13}[profile]
        scratch = tmp_path / profile
        scratch.mkdir()
        receipt = _qualification_fixture(profile, sha, count, scratch)
        if profile == "regression" and fault == "regression_count":
            receipt["counts"]["tests"] -= 1
        if profile == "mve":
            if fault == "wrong_revision":
                receipt["revision"] = "b" * 40
            if fault == "missing_receipt":
                return {}, 0
            if fault == "skip":
                receipt["counts"]["skipped"] = 1
            if fault == "nonzero":
                return receipt, 1
            if fault == "exception":
                raise ValueError("admission refused")
            if fault == "wrong_selector":
                receipt["test_selectors"] = []
            if fault == "claim_delivery":
                receipt["actual_delivery_verified"] = True
        return receipt, 0

    monkeypatch.setattr(lab, "replay", fake_replay)
    result, code = lab.qualify(tmp_path, expected_revision=sha, expected_regression_count=58)
    assert len(calls) == completed
    assert calls == list(lab.QUALIFICATION_PROFILES[:completed])
    assert (code == 0) is (fault is None)
    assert (result["status"] == "FIXTURE_QUALIFICATION_PASSED") is (fault is None)
    assert result["actual_delivery_verified"] is False
    assert (tmp_path / "regression" / "qualification.json").is_file()


@pytest.mark.parametrize("sha,count", [(None, 58), ("a"*7, 58), ("a"*40, None),
                                       ("a"*40, 0), ("a"*40, -1)])
def test_combined_qualification_refuses_invalid_admission(tmp_path, sha, count):
    with pytest.raises(ValueError):
        lab.qualify(tmp_path, expected_revision=sha, expected_regression_count=count)
    assert not list(tmp_path.iterdir())

@pytest.mark.parametrize("body", [
    "",
    '<testcase classname="tests.test_a" name="test_one"/>',
    '<testcase classname="tests.test_a" name="test_one"/>' * 2,
    '<testcase classname="tests.test_a" name="test_one"><failure/></testcase>'
    '<testcase classname="tests.test_a" name="test_two"/>',
    '<testcase name="test_one"/><testcase classname="tests.test_a" name="test_two"/>',
])
def test_junit_summary_cannot_claim_missing_duplicate_or_failed_cases(tmp_path, body):
    report = tmp_path / "report.xml"
    report.write_text('<testsuite tests="2" failures="0" errors="0" skipped="0">'
                      + body + '</testsuite>')
    with pytest.raises(ValueError):
        lab.result_counts(report)


@pytest.mark.parametrize("names,expected", [
    ([("tests.test_a", "test_one[x]"), ("tests.test_b", "test_two")], True),
    ([("tests.test_a", "test_one[x]"), ("tests.test_a", "test_one[y]")], False),
    ([("tests.test_a", "test_one_extra"), ("tests.test_b", "test_two")], False),
    ([("tests.test_a", "test_one"), ("tests.test_other", "test_two")], False),
])
def test_replay_evidence_matches_all_selected_functions_and_modules(tmp_path, names, expected):
    report = tmp_path / "report.xml"
    body = "".join(f'<testcase classname="{module}" name="{name}"/>' for module, name in names)
    report.write_text('<testsuite tests="2" failures="0" errors="0" skipped="0">'
                      + body + '</testsuite>')
    assert lab.selected_cases_verified(report, ("tests/test_a.py::test_one", "tests/test_b.py")) is expected
