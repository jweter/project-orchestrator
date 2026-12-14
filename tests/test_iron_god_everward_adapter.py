from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from project_orchestrator.iron_god_everward_adapter import (
    HUMAN_DEBT_CATEGORIES,
    KNOWN_CATEGORIES,
    SUBJECTIVE_VISUAL_GAMEPLAY_EVALUATION,
    EverwardAdapter,
)
from project_orchestrator.iron_god_product_reality_adapter import ProductRealityAdapter


def test_adapter_satisfies_protocol():
    assert isinstance(EverwardAdapter(), ProductRealityAdapter)


def test_known_categories_has_ten_unique_entries():
    assert len(KNOWN_CATEGORIES) == 10
    assert len(set(KNOWN_CATEGORIES)) == 10


def test_human_debt_categories_is_exactly_the_subjective_category():
    assert HUMAN_DEBT_CATEGORIES == frozenset({SUBJECTIVE_VISUAL_GAMEPLAY_EVALUATION})
    assert HUMAN_DEBT_CATEGORIES.issubset(set(KNOWN_CATEGORIES))


def test_deterministic_categories_are_not_human_debt():
    deterministic = set(KNOWN_CATEGORIES) - HUMAN_DEBT_CATEGORIES
    assert len(deterministic) == 9
    assert SUBJECTIVE_VISUAL_GAMEPLAY_EVALUATION not in deterministic



REPO = "jweter/Project-Everward"
SHA = "a" * 40


def test_unconfigured_adapter_fails_without_inventing_evidence():
    evidence = EverwardAdapter().evaluate(REPO, SHA)
    assert evidence.overall_status == "FAIL"
    assert {r.category for r in evidence.category_results if r.status == "HUMAN_DEBT"} == HUMAN_DEBT_CATEGORIES


@pytest.mark.parametrize("case", ["success", "wrong_head", "dirty", "bad_marker", "error", "dirty_after", "failed"])
def test_native_launcher_only_proves_opening_smoke(tmp_path, monkeypatch, case):
    launcher = tmp_path / "installed" / "launch.ps1"
    launcher.parent.mkdir()
    launcher.write_text("fixture")
    repo = tmp_path / "repo"
    repo.mkdir()
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[0] == "git":
            if "rev-parse" in args:
                return SimpleNamespace(stdout="b"*40 if case == "wrong_head" else SHA)
            dirty = case == "dirty" or (case == "dirty_after" and len(calls) > 3)
            return SimpleNamespace(stdout="?? file" if dirty else "")
        assert args[-3:] == ["-CandidateRepo", str(repo), "-Smoke"]
        if case == "failed":
            raise subprocess.CalledProcessError(2, args)
        stdout = (
            f"GENESIS LAUNCH TARGET: {SHA} res://earned_eye/awakening.tscn\n"
            "CANDIDATE INSPECTION ONLY: no promotion or graphical launch.\n"
            "OPENING_STARTUP_PASS scene=res://earned_eye/awakening.tscn\n"
        )
        return SimpleNamespace(stdout=stdout if case != "bad_marker" else "PASS",
                               stderr="SCRIPT ERROR: fixture" if case == "error" else "")
    monkeypatch.setattr(subprocess, "run", run)
    evidence = EverwardAdapter(repo, launcher).evaluate(REPO, SHA)
    assert evidence.overall_status == "FAIL"
    proven = {r.category for r in evidence.category_results if r.status == "PASS"}
    assert proven == ({"game_startup", "expected_map_load_state", "headless_checks_where_possible"}
                      if case == "success" else set())


def test_candidate_launcher_is_not_trusted(tmp_path, monkeypatch):
    launcher = tmp_path / "launch.ps1"
    launcher.write_text("fixture")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected execution"))
    assert EverwardAdapter(tmp_path, launcher).evaluate(REPO, SHA).overall_status == "FAIL"
