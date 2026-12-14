"""State reconstruction engine (roadmap section 16).

Reconstructs a slice's status purely from Git ground truth --
candidate and milestone refs (iron_god_candidate_refs.py,
iron_god_milestone_refs.py) -- without relying on any orchestration
database. Losing the database must not mean losing developed
software: this module re-derives the same answer the database would
have held, directly from refs/iron-god/*.

Ambiguous evidence (a milestone at a different SHA than the
candidate) is reported as AMBIGUOUS and never silently resolved one
way or the other, per the roadmap: "Ambiguous work is quarantined. It
is never silently deleted." This module performs no ref or Git
mutation -- it is read-only reconstruction.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .iron_god_candidate_refs import candidate_ref_name, CandidateRefError
from .iron_god_milestone_refs import milestone_ref_name, MilestoneRefError

NO_CANDIDATE = "NO_CANDIDATE"
CANDIDATE_UNACCEPTED = "CANDIDATE_UNACCEPTED"
ACCEPTED = "ACCEPTED"
AMBIGUOUS = "AMBIGUOUS"


@dataclass(frozen=True)
class ReconstructedSliceState:
    slice_id: str
    status: str
    candidate_sha: str | None
    milestone_sha: str | None
    reason: str


class ReconstructionEvidenceError(RuntimeError):
    """Git evidence could not establish the state of the requested refs."""


def _git_read(repo: Path, *args: str) -> str:
    env = dict(os.environ)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES"):
        env.pop(key, None)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True,
        check=False, timeout=30, env=env,
    )
    if result.returncode or result.stderr.strip():
        raise ReconstructionEvidenceError("GIT_REF_OBSERVATION_FAILED")
    return result.stdout.strip()


def _observe_refs(repo: Path, names: tuple[str, str]) -> tuple[str | None, str | None]:
    top = _git_read(repo, "rev-parse", "--show-toplevel")
    if not top or Path(top).resolve() != repo.resolve():
        raise ReconstructionEvidenceError("REPOSITORY_IDENTITY_UNVERIFIED")
    for name in names:
        _git_read(repo, "check-ref-format", name)
    raw = _git_read(repo, "for-each-ref", "--format=%(refname)%09%(objectname)%09%(symref)", *names)
    found: dict[str, str] = {}
    for line in raw.splitlines():
        fields = line.split("\t")
        if len(fields) not in (2, 3):
            raise ReconstructionEvidenceError("REF_OBSERVATION_INVALID")
        name, sha = fields[:2]
        if name not in names:
            continue
        if (name in found or (len(fields) == 3 and fields[2])
                or not re.fullmatch(r"[0-9a-f]{40}", sha)
                or sha == "0" * 40 or _git_read(repo, "cat-file", "-t", sha) != "commit"):
            raise ReconstructionEvidenceError("REF_OBJECT_UNVERIFIED")
        found[name] = sha
    return found.get(names[0]), found.get(names[1])


def reconstruct_slice_state(
    repo_root: Path,
    slice_id: str,
    milestone_id: str,
) -> ReconstructedSliceState:
    """Reconstruct `slice_id`'s status purely from Git refs.

    NO_CANDIDATE: neither ref exists.
    CANDIDATE_UNACCEPTED: a candidate exists but no milestone yet.
    ACCEPTED: the milestone exists with no remaining candidate
    (cleared after acceptance), or the candidate and milestone agree
    on the same SHA.
    AMBIGUOUS: a milestone exists at a SHA different from the
    candidate's -- never silently resolved.
    """
    try:
        names = (candidate_ref_name(slice_id), milestone_ref_name(milestone_id))
        first = _observe_refs(Path(repo_root), names)
        if _observe_refs(Path(repo_root), names) != first:
            raise ReconstructionEvidenceError("REF_EVIDENCE_CHANGED")
        candidate_sha, milestone_sha = first
    except (ReconstructionEvidenceError, CandidateRefError, MilestoneRefError,
            OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return ReconstructedSliceState(
            slice_id, AMBIGUOUS, None, None,
            "ref evidence unavailable, invalid or changed; quarantine and review",
        )

    if candidate_sha is None and milestone_sha is None:
        return ReconstructedSliceState(
            slice_id=slice_id,
            status=NO_CANDIDATE,
            candidate_sha=None,
            milestone_sha=None,
            reason="no candidate or milestone ref exists",
        )

    if candidate_sha is None:
        return ReconstructedSliceState(
            slice_id=slice_id,
            status=ACCEPTED,
            candidate_sha=None,
            milestone_sha=milestone_sha,
            reason="milestone exists with no remaining candidate ref",
        )

    if milestone_sha is None:
        return ReconstructedSliceState(
            slice_id=slice_id,
            status=CANDIDATE_UNACCEPTED,
            candidate_sha=candidate_sha,
            milestone_sha=None,
            reason="candidate exists but no milestone has been recorded for it yet",
        )

    if candidate_sha == milestone_sha:
        return ReconstructedSliceState(
            slice_id=slice_id,
            status=ACCEPTED,
            candidate_sha=candidate_sha,
            milestone_sha=milestone_sha,
            reason="candidate and milestone agree on the same SHA",
        )

    return ReconstructedSliceState(
        slice_id=slice_id,
        status=AMBIGUOUS,
        candidate_sha=candidate_sha,
        milestone_sha=milestone_sha,
        reason=(
            f"candidate SHA {candidate_sha!r} does not match milestone SHA "
            f"{milestone_sha!r}; ambiguous, requires quarantine/review, "
            "never silently resolved"
        ),
    )
