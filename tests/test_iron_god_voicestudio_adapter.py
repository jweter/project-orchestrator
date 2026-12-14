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
        assert args[1:4] == ["-I","-B","-X"]
        assert args[4].startswith("pycache_prefix=")
        assert args[5] == "-c"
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


def test_isolated_cache_prefix_ignores_timestamp_matched_stale_bytecode(tmp_path):
    import os
    import py_compile
    import sys

    source = tmp_path / 'candidate.py'
    source.write_text('VALUE = 1\n', encoding='utf-8')
    original = source.stat()
    py_compile.compile(str(source), doraise=True,
                       invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
    source.write_text('VALUE = 2\n', encoding='utf-8')
    os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))
    probe = 'import sys; sys.path.insert(0, sys.argv[1]); import candidate; print(candidate.VALUE)'
    base = [sys.executable, '-I', '-B']
    stale = subprocess.run(base + ['-c', probe, str(tmp_path)],
                           capture_output=True, text=True, check=True)
    assert stale.stdout.strip() == '1'
    fresh = subprocess.run(base + ['-X', f'pycache_prefix={tmp_path / "empty-cache"}',
                                   '-c', probe, str(tmp_path)],
                           capture_output=True, text=True, check=True)
    assert fresh.stdout.strip() == '2'
