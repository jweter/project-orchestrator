"""IG-034 evidence-gated local acceptance controller.

This controller binds immutable Git refs, exact-head FULL preflight evidence,
the durable SQLite prepare/finalize transaction, and owner-control authority.
It deliberately has no Product Reality bypass: repositories whose policy
requires Product Reality remain blocked until the repository adapter exists.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from project_orchestrator.human_ownership import AUTHORIZED, owner_control_status
from project_orchestrator.local_acceptance_recovery import classify_pending_acceptances
from project_orchestrator.local_first_state import LocalFirstState, LocalStateError
from project_orchestrator.local_git_refs import LocalGitRefError, LocalGitRefs
from project_orchestrator.local_verification import (
    VerificationError,
    VerificationPolicy,
    VerifiedPreflight,
    verify_preflight,
)


class AcceptanceError(ValueError):
    """Acceptance invariant failed. Stop rather than infer authority."""


def _common_git_dir(repo: Path) -> Path:
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "rev-parse",
                "--path-format=absolute",
                "--git-common-dir",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AcceptanceError("REPOSITORY_PATH_UNAVAILABLE") from exc
    if result.returncode != 0 or not result.stdout.strip():
        raise AcceptanceError("REPOSITORY_PATH_UNAVAILABLE")
    try:
        return Path(result.stdout.strip()).resolve()
    except OSError as exc:
        raise AcceptanceError("REPOSITORY_PATH_UNAVAILABLE") from exc


def _same_repo(repo: Path, refs: LocalGitRefs) -> None:
    """Require the verification worktree and ref store to share Git authority."""
    if _common_git_dir(Path(repo)) != _common_git_dir(refs.repo):
        raise AcceptanceError("REPOSITORY_REF_STORE_MISMATCH")


def _owner(refs: LocalGitRefs) -> None:
    if owner_control_status(refs.owner_state_root) != AUTHORIZED:
        raise AcceptanceError("OWNER_CONTROL_VETO")


def _verify(
    *,
    repo: Path,
    target_sha: str,
    evidence_path: Path,
    policy: VerificationPolicy,
    refs: LocalGitRefs,
    ghost_boundary: tuple[str, Path] | None = None,
) -> VerifiedPreflight:
    _owner(refs)
    try:
        verifier = verify_preflight
        extra = {}
        if ghost_boundary is not None:
            from project_orchestrator.local_verification import verify_ghost_receipt
            verifier = verify_ghost_receipt
            extra = dict(candidate_refs=refs, candidate_id=ghost_boundary[0],
                         verifier_root=ghost_boundary[1])
        receipt = verifier(
            **extra,
            repo=repo,
            expected_sha=target_sha,
            evidence_path=evidence_path,
            policy=policy,
            owner_state_root=refs.owner_state_root,
        )
    except VerificationError as exc:
        raise AcceptanceError(f"VERIFICATION_FAILED:{exc}") from exc
    _owner(refs)
    return receipt


def prepare_verified_acceptance(
    *,
    repo: Path,
    state: LocalFirstState,
    refs: LocalGitRefs,
    milestone_id: str,
    accepted_base_sha: str,
    target_sha: str,
    evidence_path: Path,
    policy: VerificationPolicy,
    ghost_boundary: tuple[str, Path] | None = None,
) -> VerifiedPreflight:
    """Verify target, protect its milestone ref, then durably prepare SQLite.

    This stage never advances refs/iron-god/accepted.
    """
    _same_repo(repo, refs)
    receipt = _verify(
        repo=repo,
        target_sha=target_sha,
        evidence_path=evidence_path,
        policy=policy,
        refs=refs,
        ghost_boundary=ghost_boundary,
    )
    if receipt.repository != policy.repository or receipt.head_sha != target_sha:
        raise AcceptanceError("VERIFIED_RECEIPT_IDENTITY_MISMATCH")
    if refs.accepted() != accepted_base_sha:
        raise AcceptanceError("ACCEPTED_BASE_CHANGED")
    _owner(refs)
    try:
        refs.protect("milestone", milestone_id, target_sha)
    except LocalGitRefError as exc:
        raise AcceptanceError(f"MILESTONE_REF_FAILED:{exc}") from exc
    context = json.dumps(
        {
            "evidence_path": str(Path(evidence_path)),
            "result_count": receipt.result_count,
            "controller": "IG-034",
            "ghost_boundary": [ghost_boundary[0], str(ghost_boundary[1].resolve())] if ghost_boundary else None,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    try:
        state.prepare_acceptance(
            repository=receipt.repository,
            milestone_id=milestone_id,
            accepted_base_sha=accepted_base_sha,
            accepted_sha=target_sha,
            verification_sha256=receipt.evidence_sha256,
            product_reality=receipt.product_reality,
            context_json=context,
        )
    except LocalStateError as exc:
        raise AcceptanceError(f"STATE_PREPARE_FAILED:{exc}") from exc
    _owner(refs)
    return receipt


def commit_or_recover_prepared_acceptance(
    *,
    repo: Path,
    state: LocalFirstState,
    refs: LocalGitRefs,
    milestone_id: str,
    evidence_path: Path,
    policy: VerificationPolicy,
    ghost_boundary: tuple[str, Path] | None = None,
) -> VerifiedPreflight:
    """Revalidate a prepared intent, perform/recover Git CAS, then finalize.

    A crash after Git CAS but before SQLite commit is recoverable by replaying
    this function. Any divergence, missing protected ref, or evidence drift
    fails closed.
    """
    _same_repo(repo, refs)
    _owner(refs)
    intent = state.acceptance_intent(milestone_id)
    if intent is None:
        raise AcceptanceError("ACCEPTANCE_INTENT_MISSING")
    if intent["state"] == "COMMITTED":
        raise AcceptanceError("ACCEPTANCE_ALREADY_COMMITTED")
    context = json.loads(intent["context_json"])
    boundary = [ghost_boundary[0], str(ghost_boundary[1].resolve())] if ghost_boundary else None
    if context.get("ghost_boundary") != boundary:
        raise AcceptanceError("GHOST_BOUNDARY_CHANGED")
    if intent["repository"] != policy.repository:
        raise AcceptanceError("ACCEPTANCE_REPOSITORY_MISMATCH")

    recovery = {
        item.milestone_id: item
        for item in classify_pending_acceptances(state=state, refs=refs)
    }.get(milestone_id)
    if recovery is None:
        raise AcceptanceError("PREPARED_ACCEPTANCE_NOT_PENDING")
    allowed = {
        "CAS_NOT_DONE_REVALIDATE_BEFORE_ADVANCE",
        "CAS_DONE_REVALIDATE_BEFORE_FINALIZE",
    }
    if recovery.disposition not in allowed:
        raise AcceptanceError(f"RECOVERY_STOP:{recovery.disposition}")

    receipt = _verify(
        repo=repo,
        target_sha=intent["accepted_sha"],
        evidence_path=evidence_path,
        policy=policy,
        refs=refs,
        ghost_boundary=ghost_boundary,
    )
    if receipt.evidence_sha256 != intent["verification_sha256"]:
        raise AcceptanceError("VERIFICATION_RECEIPT_CHANGED")
    if receipt.product_reality != intent["product_reality"]:
        raise AcceptanceError("PRODUCT_REALITY_CHANGED")
    if refs.get("milestone", milestone_id) != intent["accepted_sha"]:
        raise AcceptanceError("MILESTONE_REF_CHANGED")

    if recovery.disposition == "CAS_NOT_DONE_REVALIDATE_BEFORE_ADVANCE":
        try:
            refs.advance_accepted(
                expected_sha=intent["accepted_base_sha"],
                new_sha=intent["accepted_sha"],
            )
        except LocalGitRefError as exc:
            raise AcceptanceError(f"ACCEPTED_CAS_FAILED:{exc}") from exc

    _owner(refs)
    if refs.accepted() != intent["accepted_sha"]:
        raise AcceptanceError("ACCEPTED_REF_NOT_TARGET")
    if refs.get("milestone", milestone_id) != intent["accepted_sha"]:
        raise AcceptanceError("MILESTONE_REF_CHANGED")

    # Re-read the exact native receipt after the CAS boundary. This is what
    # makes crash replay safe without treating the SQLite intent as authority.
    receipt_after = _verify(
        repo=repo,
        target_sha=intent["accepted_sha"],
        evidence_path=evidence_path,
        policy=policy,
        refs=refs,
        ghost_boundary=ghost_boundary,
    )
    if (
        receipt_after.evidence_sha256 != intent["verification_sha256"]
        or receipt_after.product_reality != intent["product_reality"]
    ):
        raise AcceptanceError("POST_CAS_VERIFICATION_CHANGED")
    try:
        state.finish_prepared_acceptance(
            milestone_id=milestone_id,
            expected_sha=intent["accepted_sha"],
            expected_verification_sha256=intent["verification_sha256"],
        )
    except LocalStateError as exc:
        raise AcceptanceError(f"STATE_FINALIZE_FAILED:{exc}") from exc
    _owner(refs)
    return receipt_after

def accept_ghost_candidate(*, repo: Path, state: LocalFirstState, refs: LocalGitRefs,
                           milestone_id: str, accepted_base_sha: str, target_sha: str,
                           evidence_path: Path, policy: VerificationPolicy,
                           candidate_id: str, verifier_root: Path) -> VerifiedPreflight:
    """Controller-only composition; production dispatch remains disabled."""
    if accepted_base_sha == target_sha:
        raise AcceptanceError("NO_OP")
    boundary = (candidate_id, verifier_root)
    if state.acceptance_intent(milestone_id) is None:
        prepare_verified_acceptance(repo=repo,state=state,refs=refs,
            milestone_id=milestone_id,accepted_base_sha=accepted_base_sha,
            target_sha=target_sha,evidence_path=evidence_path,policy=policy,
            ghost_boundary=boundary)
    intent = state.acceptance_intent(milestone_id)
    if intent["accepted_sha"] != target_sha or intent["accepted_base_sha"] != accepted_base_sha:
        raise AcceptanceError("GHOST_INTENT_IDENTITY_MISMATCH")
    return commit_or_recover_prepared_acceptance(repo=repo,state=state,refs=refs,
        milestone_id=milestone_id,evidence_path=evidence_path,policy=policy,
        ghost_boundary=boundary)
