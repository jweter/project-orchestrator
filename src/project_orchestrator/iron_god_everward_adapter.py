"""Everward Product Reality: exact-candidate Godot opening startup smoke.

The original Unreal category remains for receipt compatibility; the current
Godot probe does not establish an Unreal build or a fresh native build.
The installed, trusted candidate-only launcher validates the native extension
manifest and performs the headless startup test without promoting a build.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .iron_god_product_reality_adapter import FAIL, HUMAN_DEBT, PASS, EvidenceCategoryResult, ProductRealityEvidence

SUCCESSFUL_UNREAL_BUILD = "successful_unreal_build"
GAME_STARTUP = "game_startup"
EXPECTED_MAP_LOAD_STATE = "expected_map_load_state"
CHARACTER_MOVEMENT = "character_movement"
BASIC_INPUT = "basic_input"
REQUIRED_ASSETS = "required_assets"
DETERMINISTIC_STARTUP_PERFORMANCE_EVIDENCE = (
    "deterministic_startup_performance_evidence"
)
HEADLESS_CHECKS_WHERE_POSSIBLE = "headless_checks_where_possible"
IMAGE_VIDEO_EVIDENCE_WHERE_APPROPRIATE = "image_video_evidence_where_appropriate"
SUBJECTIVE_VISUAL_GAMEPLAY_EVALUATION = "subjective_visual_gameplay_evaluation"

KNOWN_CATEGORIES = (
    SUCCESSFUL_UNREAL_BUILD,
    GAME_STARTUP,
    EXPECTED_MAP_LOAD_STATE,
    CHARACTER_MOVEMENT,
    BASIC_INPUT,
    REQUIRED_ASSETS,
    DETERMINISTIC_STARTUP_PERFORMANCE_EVIDENCE,
    HEADLESS_CHECKS_WHERE_POSSIBLE,
    IMAGE_VIDEO_EVIDENCE_WHERE_APPROPRIATE,
    SUBJECTIVE_VISUAL_GAMEPLAY_EVALUATION,
)

HUMAN_DEBT_CATEGORIES: frozenset[str] = frozenset(
    {SUBJECTIVE_VISUAL_GAMEPLAY_EVALUATION}
)


_REPOSITORY = "jweter/Project-Everward"
_SCENE = "res://earned_eye/awakening.tscn"
_STARTUP_PROVEN = frozenset((GAME_STARTUP, EXPECTED_MAP_LOAD_STATE, HEADLESS_CHECKS_WHERE_POSSIBLE))


class EverwardAdapter:
    def __init__(self, worktree: Path | None = None, launcher: Path | None = None):
        self._worktree = worktree
        self._launcher = launcher

    def _clean_head(self, sha: str) -> bool:
        def git(*args):
            return subprocess.run(
                ["git", "-C", str(self._worktree), *args], capture_output=True,
                text=True, check=True, timeout=30,
            ).stdout.strip()
        return git("rev-parse", "HEAD") == sha and not git(
            "status", "--porcelain", "--untracked-files=all"
        )

    def evaluate(self, repository: str, candidate_sha: str) -> ProductRealityEvidence:
        detail = "A verified candidate worktree and trusted installed Godot launcher are required."
        passed = False
        if (self._worktree is not None and self._launcher is not None
                and repository == _REPOSITORY and isinstance(candidate_sha, str)
                and re.fullmatch(r"[0-9a-f]{40}", candidate_sha) and candidate_sha != "0" * 40):
            try:
                worktree = self._worktree.resolve()
                launcher = self._launcher.resolve()
                # Never use the active-build pointer or execute the candidate's
                # launcher. Caller supplies the installed trusted launcher.
                if launcher.is_file() and not launcher.is_relative_to(worktree) and self._clean_head(candidate_sha):
                    run = subprocess.run(
                        ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(launcher),
                         "-Root", str(launcher.parent), "-CandidateRepo", str(worktree), "-Smoke"],
                        capture_output=True, text=True, check=True, timeout=90,
                    )
                    lines = run.stdout.splitlines()
                    passed = (
                        f"GENESIS LAUNCH TARGET: {candidate_sha} {_SCENE}" in lines
                        and "CANDIDATE INSPECTION ONLY: no promotion or graphical launch." in lines
                        and lines.count(f"OPENING_STARTUP_PASS scene={_SCENE}") == 1
                        and not re.search(r"SCRIPT ERROR|ERROR:", run.stdout + run.stderr)
                        and self._clean_head(candidate_sha)
                    )
                    detail = ("Native Godot opening startup passed." if passed
                              else "Candidate startup evidence was incomplete or inconsistent.")
            except (OSError, ValueError, subprocess.SubprocessError):
                detail = "Native Godot opening startup failed or was unavailable."
        rows = []
        for category in KNOWN_CATEGORIES:
            if category in HUMAN_DEBT_CATEGORIES:
                rows.append(EvidenceCategoryResult(category, HUMAN_DEBT, "Subjective playtest not performed."))
            elif category in _STARTUP_PROVEN:
                rows.append(EvidenceCategoryResult(category, PASS if passed else FAIL, detail))
            elif category == SUCCESSFUL_UNREAL_BUILD:
                rows.append(EvidenceCategoryResult(category, FAIL, "Legacy Unreal category: current runtime is Godot; fresh build not measured."))
            else:
                rows.append(EvidenceCategoryResult(category, FAIL, "Not measured by opening startup smoke."))
        return ProductRealityEvidence(repository, candidate_sha, tuple(rows))
