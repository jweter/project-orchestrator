"""Automatic continuation: composes the Product Reality gate
(iron_god_product_reality_verification.py, IG this-session) with the
real local-acceptance mechanism (LocalFirstState + LocalGitRefs)
proven in tests/test_iron_god_complete_loop_proof.py, into one
auditable step a caller runs on a VERIFIED_CANDIDATE result before
the next slice can be dispatched.

This is the composition the Phase 4 loop proof found missing: a
VERIFIED_CANDIDATE result does not, by itself, create the new
acceptance event the next slice's dispatch needs (claims table
PRIMARY KEY is (source_db, acceptance_event_id) in
local_dispatch_event_claim.py, so a genuinely new acceptance event is
required for every slice after the first). Performing that acceptance
is a correctly, deliberately separate step today -- the real
candidate_outcome_reconciliation ledger entry notes
accepted_ref_authority: false, meaning this candidate pipeline does
not have authority to advance the accepted ref on its own. This module
does not change that authority boundary; it is a decision function a
caller (human-reviewed today, an eventual orchestration loop later,
once explicitly authorized) can call to perform the step correctly,
atomically, and with the Product Reality gate always checked first --
never the other way around.

Never calls iron_god_acceptance.accept_candidate -- that module was
confirmed, by reading it, to operate on a different, disconnected
ref/state system (iron_god_refs.py's repository-parametrized Git refs,
plus no LocalFirstState write at all) that the real dispatch selector
(local_acceptance_refill.select_next_after_acceptance) does not read.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, asdict

from .iron_god_product_reality_adapter import PASS as PR_PASS
from .iron_god_product_reality_adapter import ProductRealityAdapter
from .iron_god_product_reality_verification import (
    NOT_REQUIRED,
    ProductRealityGateDecision,
    evaluate_product_reality_for_candidate,
)
from .human_ownership import AUTHORIZED, owner_control_status
from .iron_god_milestone_schema import _identifier, _sha
from .local_first_state import LocalFirstState
from .local_git_refs import LocalGitRefs

ACCEPTED = "ACCEPTED"
NOT_ACCEPTED = "NOT_ACCEPTED"

# LocalFirstState.prepare_acceptance only accepts product_reality in
# ("PASSED", "NOT_REQUIRED") -- a blocking gate result never reaches
# this far, so there is deliberately no entry here for FAIL/HUMAN_DEBT.
_GATE_STATUS_TO_LOCAL_FIRST_STATE_FIELD = {
    PR_PASS: "PASSED",
    NOT_REQUIRED: "NOT_REQUIRED",
}


class CandidateAcceptanceError(RuntimeError):
    """Raised when a non-blocking Product Reality result cannot be
    mapped to a valid LocalFirstState product_reality field -- this
    should be unreachable given evaluate_product_reality_for_candidate's
    own contract, and is checked explicitly rather than assumed."""


@dataclass(frozen=True)
class CandidateAcceptanceOutcome:
    status: str
    milestone_id: str | None
    accepted_sha: str | None
    product_reality: ProductRealityGateDecision
    reason: str


def accept_verified_candidate_as_next_milestone(
    *,
    state: LocalFirstState,
    refs: LocalGitRefs,
    repository: str,
    base_sha: str,
    candidate_sha: str,
    new_milestone_id: str,
    verification_sha256: str,
    product_reality_adapter: ProductRealityAdapter | None = None,
    product_reality_required: bool,
    context_json: str = "{}",
    slice_ids: tuple[str, ...] | None = None,
) -> CandidateAcceptanceOutcome:
    """Gate, then perform, local acceptance of a VERIFIED_CANDIDATE's
    own commit as the next milestone.

    Checks Product Reality FIRST. If it blocks acceptance (FAIL or an
    unresolved HUMAN_DEBT category), returns NOT_ACCEPTED and advances
    nothing -- no Git ref, no SQLite row, no partial state. Only on a
    non-blocking result (PASS, or NOT_REQUIRED) does this protect
    the milestone ref, durably prepare the acceptance intent, then
    advance the accepted baseline via Git CAS and finalize SQLite.
    An interrupted CAS or finalization leaves the prepared intent
    available for the existing independently verified recovery path.
    A failed prepare may leave a protected anchor, but cannot advance
    the accepted baseline. Never roll back or infer acceptance.
    """
    decision = evaluate_product_reality_for_candidate(
        product_reality_adapter,
        repository,
        candidate_sha,
        required=product_reality_required,
    )
    if decision.blocks_acceptance:
        return CandidateAcceptanceOutcome(
            status=NOT_ACCEPTED,
            milestone_id=None,
            accepted_sha=None,
            product_reality=decision,
            reason=decision.reason,
        )

    product_reality_field = _GATE_STATUS_TO_LOCAL_FIRST_STATE_FIELD.get(decision.status)
    if product_reality_field is None:
        raise CandidateAcceptanceError(
            f"unexpected non-blocking Product Reality status: {decision.status!r}"
        )

    # Bind the context to the gate result, not to user-supplied receipt
    # metadata. Older callers without slice identities stay incomplete.
    try:
        context = json.loads(context_json)
        if not isinstance(context, dict):
            raise ValueError("expected context object")
        if any(key in context for key in ("milestone_evidence_v1", "product_reality_receipt_v1")):
            raise ValueError("reserved provenance keys")
        if not _sha(candidate_sha) or not _sha(verification_sha256, 64):
            raise ValueError("invalid receipt/candidate identity")
        if slice_ids is not None:
            if (not isinstance(slice_ids, tuple) or not slice_ids
                    or not all(_identifier(item) for item in slice_ids)
                    or len({item.casefold() for item in slice_ids}) != len(slice_ids)):
                raise ValueError("invalid slice identity")
            receipt = decision.receipt
            if product_reality_field == "PASSED":
                if receipt is None or not _sha(receipt.content_hash, 64):
                    raise ValueError("missing product receipt")
                product_reference = receipt.content_hash
                context["product_reality_receipt_v1"] = asdict(receipt)
            else:
                product_reference = "NOT_REQUIRED"
            context["milestone_evidence_v1"] = {
                "candidate_sha": candidate_sha,
                "slice_ids": list(slice_ids),
                "product_reality_receipt_or_exemption": product_reference,
            }
        context_json = json.dumps(context, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise CandidateAcceptanceError("MILESTONE_PROVENANCE_INVALID") from exc

    def require_owner() -> None:
        if owner_control_status(refs.owner_state_root) != AUTHORIZED:
            raise CandidateAcceptanceError("OWNER_CONTROL_VETO")

    require_owner()
    if base_sha == candidate_sha or refs.accepted() != base_sha:
        raise CandidateAcceptanceError("ACCEPTED_BASE_CHANGED")
    refs.protect("milestone", new_milestone_id, candidate_sha)
    require_owner()
    state.prepare_acceptance(
        repository=repository,
        milestone_id=new_milestone_id,
        accepted_base_sha=base_sha,
        accepted_sha=candidate_sha,
        verification_sha256=verification_sha256,
        product_reality=product_reality_field,
        context_json=context_json,
    )
    require_owner()
    if refs.get("milestone", new_milestone_id) != candidate_sha:
        raise CandidateAcceptanceError("MILESTONE_REF_CHANGED")
    refs.advance_accepted(expected_sha=base_sha, new_sha=candidate_sha)
    require_owner()
    if (refs.accepted() != candidate_sha
            or refs.get("milestone", new_milestone_id) != candidate_sha):
        raise CandidateAcceptanceError("ACCEPTANCE_REF_CHANGED")
    state.finish_prepared_acceptance(
        milestone_id=new_milestone_id,
        expected_sha=candidate_sha,
        expected_verification_sha256=verification_sha256,
    )
    return CandidateAcceptanceOutcome(
        status=ACCEPTED,
        milestone_id=new_milestone_id,
        accepted_sha=candidate_sha,
        product_reality=decision,
        reason="candidate accepted as new milestone",
    )
