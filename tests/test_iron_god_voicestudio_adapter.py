from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from project_orchestrator.iron_god_product_reality_adapter import ProductRealityAdapter
from project_orchestrator.iron_god_voicestudio_adapter import (
    HUMAN_DEBT_CATEGORIES,
    KNOWN_CATEGORIES,
    VoiceStudioAdapter,
)


def test_adapter_satisfies_protocol():
    assert isinstance(VoiceStudioAdapter(), ProductRealityAdapter)


def test_known_categories_has_eight_unique_entries():
    assert len(KNOWN_CATEGORIES) == 8
    assert len(set(KNOWN_CATEGORIES)) == 8


def test_human_debt_categories_is_empty_and_subset():
    assert HUMAN_DEBT_CATEGORIES == frozenset()
    assert HUMAN_DEBT_CATEGORIES.issubset(set(KNOWN_CATEGORIES))



REPO = "jweter/VoiceStudio"
SHA = "a"*40


def test_missing_candidate_is_failure():
    assert VoiceStudioAdapter().evaluate(REPO,SHA).overall_status == "FAIL"


@pytest.mark.parametrize("case", ["success", "wrong_head", "dirty", "dirty_after", "failed", "bad_output"])
def test_native_pitch_probe_does_not_claim_synthesis(tmp_path, monkeypatch, case):
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if args[0] == "git":
            if "rev-parse" in args:
                return SimpleNamespace(stdout="b"*40 if case == "wrong_head" else SHA)
            return SimpleNamespace(stdout="?? file" if case == "dirty" or
                (case == "dirty_after" and len(calls) > 3) else "")
        assert args[1:4] == ["-I","-B","-c"]
        if case == "failed":
            raise subprocess.CalledProcessError(1,args)
        return SimpleNamespace(stdout='{"fixture":"three-note-pitch-v1","segments":3}'
                               if case != "bad_output" else "{}")
    monkeypatch.setattr(subprocess,"run",run)
    evidence = VoiceStudioAdapter(tmp_path).evaluate(REPO,SHA)
    assert evidence.overall_status == "FAIL"
    proven = {r.category for r in evidence.category_results if r.status == "PASS"}
    assert proven == ({"deterministic_pitch_f0_extraction", "valid_melody_representation",
        "correct_metadata_schema", "representative_golden_examples"} if case == "success" else set())
