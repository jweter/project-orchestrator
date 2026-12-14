"""Exact-candidate Rocksmith arrangement smoke probe.

This runs the real XML generators on a synthetic score, not a private song.
It does not establish PSARC packaging, song-specific regression or playability.
Unmeasured roadmap categories remain FAIL until separately proven.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from .iron_god_product_reality_adapter import FAIL, PASS, EvidenceCategoryResult, ProductRealityEvidence

REAL_CDLC_GENERATION = "real_cdlc_generation"
VALID_PACKAGE_STRUCTURE = "valid_package_structure"
REAL_ARRANGEMENT_GENERATION = "real_arrangement_generation"
TIMING_VALIDATION = "timing_validation"
LEAD_RHYTHM_BASS_PRESERVATION = "lead_rhythm_bass_preservation"
NOTE_CHORD_METADATA_VALIDATION = "note_chord_metadata_validation"
SONG_SPECIFIC_REGRESSION_CHECKS = "song_specific_regression_checks"
SUCCESSFUL_PARSER_IMPORT_VERIFICATION = "successful_parser_import_verification"
PLAYABLE_OR_TOOL_VERIFIABLE_OUTPUT = "playable_or_tool_verifiable_output"

KNOWN_CATEGORIES = (
    REAL_CDLC_GENERATION,
    VALID_PACKAGE_STRUCTURE,
    REAL_ARRANGEMENT_GENERATION,
    TIMING_VALIDATION,
    LEAD_RHYTHM_BASS_PRESERVATION,
    NOTE_CHORD_METADATA_VALIDATION,
    SONG_SPECIFIC_REGRESSION_CHECKS,
    SUCCESSFUL_PARSER_IMPORT_VERIFICATION,
    PLAYABLE_OR_TOOL_VERIFIABLE_OUTPUT,
)

HUMAN_DEBT_CATEGORIES: frozenset[str] = frozenset()


# A separate interpreter prevents the orchestrator's imported modules from
# accidentally substituting for the candidate's native generator.
_PROBE = r"""
import sys
from pathlib import Path
from xml.etree import ElementTree as ET
import json
root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root / "src"))
from rocksmith_cdlc_generator.beats import BeatEvent, TempoMap
from rocksmith_cdlc_generator.fret_mapping import BassMapping, MappedNote
from rocksmith_cdlc_generator.fretboard import E_STANDARD
from rocksmith_cdlc_generator.guitar_authoring import (
    GuitarAuthoringChart, GuitarAuthoringNote, GuitarChordEvent,
)
from rocksmith_cdlc_generator.models import AudioMetadata, ProjectManifest
from rocksmith_cdlc_generator.rocksmith_xml import (
    build_rocksmith_bass_xml, build_rocksmith_guitar_xml,
)
from rocksmith_cdlc_generator.source_import import SourceTrustClass
from rocksmith_cdlc_generator.rocksmith_xml_structural_validation import structural_findings

for name, module in tuple(sys.modules.items()):
    if name == "rocksmith_cdlc_generator" or name.startswith("rocksmith_cdlc_generator."):
        assert Path(module.__file__).resolve().is_relative_to(root / "src")

manifest = ProjectManifest(
    project_name="synthetic-reality", artist="Synthetic", title="Synthetic",
    source_original_path="source.wav", source_project_path="source/source.wav",
    source_sha256="0" * 64,
    source_metadata=AudioMetadata(duration_seconds=8.0, sample_rate_hz=44100,
        channels=2, codec_name="pcm_s16le", format_name="wav"),
)
tempo = TempoMap(engine="synthetic", time_signature_numerator=4,
    time_signature_denominator=4, beats=[
        BeatEvent(time=0.5 + i * 0.5, beat=i % 4 + 1, measure=i // 4 + 1,
            bpm=120.0, confidence=0.9, is_downbeat=i % 4 == 0) for i in range(5)
    ])
bass = BassMapping(tuning=E_STANDARD, max_fret=24, notes=[
    MappedNote(start=1.0, duration=0.4, midi=40, string=0, fret=12,
        source_confidence=0.9, mapping_confidence=0.9),
    MappedNote(start=2.0, duration=0.5, midi=43, string=3, fret=0,
        source_confidence=0.9, mapping_confidence=0.9),
])
def note(start, duration, midi, string, fret, techniques=None):
    return GuitarAuthoringNote(start_seconds=start, duration_seconds=duration,
        midi=midi, string_index=string, fret=fret, techniques=techniques or [],
        trust_class=SourceTrustClass.symbolic_verified, review_required=False)
chart = GuitarAuthoringChart(arrangement="lead", source_sha256="a" * 64,
    alignment_confidence=0.95, tuning_midi=(40,45,50,55,59,64),
    single_notes=[note(1.0,0.25,64,5,0,["vibrato"])],
    chords=[GuitarChordEvent(start_seconds=2.0, sustain_seconds=0.5,
        chord_id=0, shape=(12,14,14,-1,-1,-1), notes=[
            note(2.0,0.5,52,0,12,["palm_mute"]),
            note(2.0,0.5,59,1,14), note(2.0,0.5,64,2,14),
        ])])
arrangements = {"Bass": build_rocksmith_bass_xml(manifest, tempo, bass),
    "Lead": build_rocksmith_guitar_xml(manifest, tempo, chart),
    "Rhythm": build_rocksmith_guitar_xml(manifest, tempo,
        chart.model_copy(update={"arrangement":"rhythm"}))}
for role, tree in arrangements.items():
    parsed = ET.fromstring(ET.tostring(tree))
    assert parsed.tag == "song" and not structural_findings(parsed)
    assert parsed.findtext("arrangement") == role
    props = parsed.find("arrangementProperties")
    assert all(props.get("path"+r) == ("1" if role == r else "0")
               for r in arrangements)
    notes = parsed.findall("levels/level/notes/note")
    expected = [("1.000","0","12","0.400"),("2.000","3","0","0.500")] if role == "Bass" else [
        ("1.000","5","0","0.250")]
    assert [tuple(n.get(k) for k in ("time","string","fret","sustain"))
            for n in notes] == expected
    if role != "Bass":
        assert notes[0].get("vibrato") == "80"
        chord = parsed.find("levels/level/chords/chord")
        assert chord.get("chordId") == "0" and chord.get("time") == "2.000"
        template = parsed.find("chordTemplates/chordTemplate")
        assert [template.get("fret"+str(i)) for i in range(6)] == ["12","14","14","-1","-1","-1"]
        assert [n.get("string") for n in chord.findall("chordNote")] == ["0","1","2"]
        assert chord.find("chordNote").get("palmMute") == "1"
print(json.dumps({"roles": sorted(arrangements), "fixture": "synthetic-arrangements-v1"}))
"""

_REPO = "jweter/rocksmith-cdlc-generator"
_PROVEN = frozenset((REAL_ARRANGEMENT_GENERATION, TIMING_VALIDATION,
                    LEAD_RHYTHM_BASS_PRESERVATION, NOTE_CHORD_METADATA_VALIDATION))


class RocksmithAdapter:
    def __init__(self, worktree: Path | None = None):
        self._worktree = worktree

    def _clean_head(self, sha: str) -> bool:
        def git(*args):
            return subprocess.run(["git", "-C", str(self._worktree), *args],
                                  capture_output=True, text=True, check=True, timeout=30).stdout.strip()
        return git("rev-parse", "HEAD") == sha and not git(
            "status", "--porcelain", "--untracked-files=all"
        )

    def evaluate(self, repository: str, candidate_sha: str) -> ProductRealityEvidence:
        detail = "Exact candidate and clean worktree are required."
        passed = False
        if self._worktree is not None and repository == _REPO and re.fullmatch(
            r"[0-9a-f]{40}", candidate_sha
        ) and candidate_sha != "0" * 40:
            try:
                if self._clean_head(candidate_sha):
                    run = subprocess.run(
                        [sys.executable, "-I", "-B", "-c", _PROBE, str(self._worktree.resolve())],
                        cwd=self._worktree, capture_output=True, text=True, check=True, timeout=90,
                    )
                    passed = (json.loads(run.stdout) == {
                        "roles": ["Bass", "Lead", "Rhythm"], "fixture": "synthetic-arrangements-v1"
                    } and self._clean_head(candidate_sha))
                    detail = ("Native synthetic arrangement probe passed." if passed
                              else "Native probe output or candidate identity was inconsistent.")
            except (OSError, ValueError, subprocess.SubprocessError):
                # Do not leak local paths or song data from child output.
                detail = "Native synthetic arrangement probe failed or was unavailable."
        return ProductRealityEvidence(repository, candidate_sha, tuple(
            EvidenceCategoryResult(category, PASS if passed and category in _PROVEN else FAIL,
                detail if category in _PROVEN else "Not measured by the synthetic XML probe.")
            for category in KNOWN_CATEGORIES
        ))
