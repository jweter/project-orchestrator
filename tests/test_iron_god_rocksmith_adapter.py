from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from project_orchestrator.iron_god_product_reality_adapter import ProductRealityAdapter
from project_orchestrator.iron_god_rocksmith_adapter import (
    HUMAN_DEBT_CATEGORIES,
    KNOWN_CATEGORIES,
    RocksmithAdapter,
)


def test_adapter_satisfies_protocol():
    assert isinstance(RocksmithAdapter(), ProductRealityAdapter)


def test_known_categories_has_nine_unique_entries():
    assert len(KNOWN_CATEGORIES) == 9
    assert len(set(KNOWN_CATEGORIES)) == 9


def test_human_debt_categories_is_empty_and_subset():
    assert HUMAN_DEBT_CATEGORIES == frozenset()
    assert HUMAN_DEBT_CATEGORIES.issubset(set(KNOWN_CATEGORIES))



REPO = "jweter/rocksmith-cdlc-generator"
SHA = "a" * 40


def test_missing_worktree_is_explicit_failure():
    evidence = RocksmithAdapter().evaluate(REPO, SHA)
    assert evidence.overall_status == "FAIL"
    assert len(evidence.category_results) == 9


@pytest.mark.parametrize("case", ["success", "wrong_head", "dirty", "probe_error", "bad_output", "dirty_after"])
def test_native_probe_never_claims_unmeasured_packaging(tmp_path, monkeypatch, case):
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if args[0] == "git":
            if "rev-parse" in args:
                return SimpleNamespace(stdout="b"*40 if case == "wrong_head" else SHA)
            dirty = case == "dirty" or (case == "dirty_after" and len(calls) > 3)
            return SimpleNamespace(stdout="?? changed.py" if dirty else "")
        assert args[1:4] == ["-I", "-B", "-c"]
        if case == "probe_error":
            raise subprocess.CalledProcessError(1, args)
        return SimpleNamespace(stdout=json.dumps({"roles": ["Bass", "Lead", "Rhythm"],
            "fixture": "synthetic-arrangements-v1"}) if case != "bad_output" else "{}")
    monkeypatch.setattr(subprocess, "run", run)
    evidence = RocksmithAdapter(tmp_path).evaluate(REPO, SHA)
    assert evidence.overall_status == "FAIL"
    passed = {row.category for row in evidence.category_results if row.status == "PASS"}
    assert passed == ({"real_arrangement_generation", "timing_validation",
        "lead_rhythm_bass_preservation", "note_chord_metadata_validation"} if case == "success" else set())
    assert all(str(tmp_path) not in row.detail for row in evidence.category_results)


def test_wrong_repository_does_not_execute(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected execution"))
    assert RocksmithAdapter(tmp_path).evaluate("other/repo", SHA).overall_status == "FAIL"
