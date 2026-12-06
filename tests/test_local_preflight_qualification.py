"""Qualification admission and existing preflight progress contracts."""
from pathlib import Path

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
