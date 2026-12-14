"""Native VoiceStudio pitch and melody evidence on a synthetic audio fixture.

This tests the exact candidate's DSP, not real-vocal synthesis or listening quality.
Missing evidence remains explicit failure.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from .iron_god_product_reality_adapter import FAIL, PASS, EvidenceCategoryResult, ProductRealityEvidence

REAL_AUDIO_INPUT = "real_audio_input"
DETERMINISTIC_PITCH_F0_EXTRACTION = "deterministic_pitch_f0_extraction"
VALID_MELODY_REPRESENTATION = "valid_melody_representation"
SYNTHESIS_PIPELINE_COMPLETION = "synthesis_pipeline_completion"
OUTPUT_AUDIO_ARTIFACT = "output_audio_artifact"
CORRECT_METADATA_SCHEMA = "correct_metadata_schema"
REPRESENTATIVE_GOLDEN_EXAMPLES = "representative_golden_examples"
USABLE_OUTPUT_NOT_MERE_SERIALIZATION = "usable_output_not_mere_serialization"

KNOWN_CATEGORIES = (
    REAL_AUDIO_INPUT,
    DETERMINISTIC_PITCH_F0_EXTRACTION,
    VALID_MELODY_REPRESENTATION,
    SYNTHESIS_PIPELINE_COMPLETION,
    OUTPUT_AUDIO_ARTIFACT,
    CORRECT_METADATA_SCHEMA,
    REPRESENTATIVE_GOLDEN_EXAMPLES,
    USABLE_OUTPUT_NOT_MERE_SERIALIZATION,
)

HUMAN_DEBT_CATEGORIES: frozenset[str] = frozenset()


_REPO = "jweter/VoiceStudio"
_PROVEN = frozenset((DETERMINISTIC_PITCH_F0_EXTRACTION, VALID_MELODY_REPRESENTATION,
                    CORRECT_METADATA_SCHEMA, REPRESENTATIVE_GOLDEN_EXAMPLES))
_PROBE = r"""
from pathlib import Path
import sys
import json
import numpy as np
root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root / "backend"))
from services import singing_pitch as pitch
assert Path(pitch.__file__).resolve().is_relative_to(root / "backend")
rate = 16000
audio, refs, cursor = [], [], 0.0
for hz, duration in [(261.63, .4), (None, .1), (329.63, .4), (None, .1), (392., .4)]:
    t = np.arange(int(rate * duration)) / rate
    audio.append(sum(w * np.sin(2*np.pi*hz*k*t) for k,w in ((1,.5),(2,.3),(3,.2)))
                 if hz else np.zeros(len(t)))
    refs.append(pitch.ReferenceNote(cursor, cursor+duration, hz))
    cursor += duration
samples = np.concatenate(audio)
kwargs = dict(hop_samples=160, frame_samples=1024, min_hz=80., max_hz=800., voicing_threshold=.5)
track = pitch.extract_f0(samples, rate, **kwargs)
again = pitch.extract_f0(samples.copy(), rate, **kwargs)
assert track.to_json() == again.to_json()
assert pitch.F0Track.from_dict(track.to_dict()) == track
score = pitch.evaluate_f0(track, refs, edge_guard_seconds=.05)
assert score.frames_evaluated > 80 and score.voiced_agreement == 1.
assert 0 <= score.median_abs_cents <= 15 and 0 <= score.p95_abs_cents <= 35
assert score.octave_error_rate == 0.
found = pitch.voiced_segments(track, min_frames=3)
expected = [(n.start_seconds,n.end_seconds) for n in refs if n.frequency_hz]
assert len(found) == len(expected) == 3
for (a,b),(x,y) in zip(found,expected,strict=True):
    assert -.074 <= a-x <= .01 and abs(b-y) <= .074
print(json.dumps({"fixture":"three-note-pitch-v1","segments":3}))
"""


class VoiceStudioAdapter:
    def __init__(self, worktree: Path | None = None):
        self._worktree = worktree

    def _clean_head(self, sha: str) -> bool:
        def git(*args):
            return subprocess.run(["git", "-C", str(self._worktree), *args],
                                  capture_output=True, text=True, check=True, timeout=30).stdout.strip()
        return git("rev-parse", "HEAD") == sha and not git(
            "status", "--porcelain", "--untracked-files=all")

    def evaluate(self, repository: str, candidate_sha: str) -> ProductRealityEvidence:
        passed = False
        detail = "Exact candidate and clean worktree required."
        if (self._worktree is not None and repository == _REPO
                and isinstance(candidate_sha, str) and re.fullmatch(r"[0-9a-f]{40}", candidate_sha)
                and candidate_sha != "0" * 40):
            try:
                if self._clean_head(candidate_sha):
                    with tempfile.TemporaryDirectory() as cache:
                        run = subprocess.run(
                            [sys.executable, "-I", "-B", "-X", f"pycache_prefix={cache}", "-c", _PROBE, str(self._worktree.resolve())],
                            cwd=self._worktree, capture_output=True, text=True, check=True, timeout=90)
                    passed = (json.loads(run.stdout) == {"fixture":"three-note-pitch-v1","segments":3}
                              and self._clean_head(candidate_sha))
                    detail = ("Native synthetic pitch and segmentation probe passed." if passed
                              else "Native pitch evidence was inconsistent.")
            except (OSError, ValueError, subprocess.SubprocessError):
                detail = "Native synthetic pitch probe failed or was unavailable."
        return ProductRealityEvidence(repository, candidate_sha, tuple(
            EvidenceCategoryResult(category, PASS if passed and category in _PROVEN else FAIL,
                detail if category in _PROVEN else "Not measured by the synthetic pitch probe.")
            for category in KNOWN_CATEGORIES
        ))
