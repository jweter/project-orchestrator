"""Actual abrupt subprocess exit at candidate acceptance boundaries.

All state, owner controls and Git refs belong to disposable fixtures.
A synthetic preflight receipt exercises recovery, not native product quality.
"""
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from project_orchestrator.local_acceptance import (
    AcceptanceError,
    commit_or_recover_prepared_acceptance,
    prepare_verified_acceptance,
)
from project_orchestrator.local_acceptance_recovery import classify_pending_acceptances
from project_orchestrator.local_first_state import LocalFirstState
from project_orchestrator.local_git_refs import LocalGitRefs
from project_orchestrator.local_dispatch_event_claim import DispatchFenceError
from test_local_acceptance_refill import demo, plan, git
from test_local_dispatch_event_claim import reserve
from tests.owner_authority import revoke_owner_authority, grant_owner_authority


_CHILD = """
import hashlib
import os
import sys
from pathlib import Path
from project_orchestrator.iron_god_candidate_local_acceptance import accept_verified_candidate_as_next_milestone
from project_orchestrator.local_first_state import LocalFirstState
from project_orchestrator.local_git_refs import LocalGitRefs

repo, owner, db, base, sha, evidence, boundary = sys.argv[1:]
state = LocalFirstState(Path(db))
refs = LocalGitRefs(Path(repo), owner_state_root=Path(owner))
if boundary == "protected":
    original = refs.protect
    def crash(kind, identifier, commit):
        original(kind, identifier, commit)
        if kind == "milestone" and identifier == "feature-A":
            os._exit(73)
    refs.protect = crash
elif boundary == "prepared":
    original = state.prepare_acceptance
    def crash(**kwargs):
        original(**kwargs)
        os._exit(73)
    state.prepare_acceptance = crash
elif boundary == "cas":
    original = refs.advance_accepted
    def crash(**kwargs):
        original(**kwargs)
        os._exit(73)
    refs.advance_accepted = crash
elif boundary == "committed":
    original = state.finish_prepared_acceptance
    def crash(**kwargs):
        original(**kwargs)
        os._exit(73)
    state.finish_prepared_acceptance = crash
accept_verified_candidate_as_next_milestone(
    state=state, refs=refs, repository="jweter/Test", base_sha=base,
    candidate_sha=sha, new_milestone_id="feature-A",
    verification_sha256=hashlib.sha256(Path(evidence).read_bytes()).hexdigest(),
    product_reality_required=False,
)
raise AssertionError("crash injection did not execute")
"""


@pytest.mark.parametrize("boundary", ["protected", "prepared", "cas", "committed"])
def test_phase9_process_loss_and_recovery(demo, boundary):
    repo, owner, _, state, base, sha, evidence, policy, _, _ = demo
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (
        str(Path(__file__).resolve().parents[1] / "src"), env.get("PYTHONPATH", ""),
    )))
    result = subprocess.run(
        [sys.executable, "-c", _CHILD, str(repo), str(owner), str(state.path),
         base, sha, str(evidence), boundary],
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 73, result.stdout + result.stderr

    reopened = LocalFirstState(state.path)
    refs = LocalGitRefs(repo, owner_state_root=owner)
    assert refs.get("milestone", "feature-A") == sha
    assert git(repo, "cat-file", "-t", sha) == "commit"
    if boundary == "protected":
        # The immutable ref exists, but no SQLite acceptance intent was
        # committed. Ref presence alone cannot authorize acceptance/refill.
        assert reopened.acceptance_intent("feature-A") is None
        assert reopened.snapshot()["milestones"] == []
        assert refs.accepted() == base
        recover_args = dict(repo=repo, state=reopened, refs=refs, milestone_id="feature-A",
                            evidence_path=evidence, policy=policy)
        with pytest.raises(AcceptanceError, match="ACCEPTANCE_INTENT_MISSING"):
            commit_or_recover_prepared_acceptance(**recover_args)
        assert plan(demo, state=reopened, refs=refs).status != "READY_FOR_LEASED_DISPATCH"
        before = reopened.snapshot()
        revoke_owner_authority(owner)
        with pytest.raises(AcceptanceError, match="OWNER_CONTROL_VETO"):
            prepare_verified_acceptance(**recover_args, accepted_base_sha=base, target_sha=sha)
        assert reopened.snapshot() == before
        assert refs.get("milestone", "feature-A") == sha
        assert refs.accepted() == base
        grant_owner_authority(owner)
        original_evidence = evidence.read_bytes()
        evidence.unlink()
        with pytest.raises(AcceptanceError, match="VERIFICATION_FAILED:EVIDENCE_FILE_UNSAFE"):
            prepare_verified_acceptance(**recover_args, accepted_base_sha=base, target_sha=sha)
        assert reopened.snapshot() == before
        assert refs.get("milestone", "feature-A") == sha
        assert refs.accepted() == base
        evidence.write_bytes(original_evidence)
        # Explicit evidence revalidation may prepare the same protected
        # commit; never infer an intent from the surviving ref.
        prepare_verified_acceptance(**recover_args, accepted_base_sha=base, target_sha=sha)
    intent = reopened.acceptance_intent("feature-A")
    assert intent["verification_sha256"] == hashlib.sha256(evidence.read_bytes()).hexdigest()
    assert refs.accepted() == (base if boundary in ("protected", "prepared") else sha)
    recover_args = dict(repo=repo, state=reopened, refs=refs, milestone_id="feature-A",
                        evidence_path=evidence, policy=policy)
    if boundary != "committed":
        assert intent["state"] == "PREPARED"
        assert plan(demo, state=reopened, refs=refs).status == "HELD"
        expected = ("CAS_NOT_DONE_REVALIDATE_BEFORE_ADVANCE" if boundary in ("protected", "prepared")
                    else "CAS_DONE_REVALIDATE_BEFORE_FINALIZE")
        assert classify_pending_acceptances(state=reopened, refs=refs)[0].disposition == expected
        before = reopened.snapshot()
        revoke_owner_authority(owner)
        with pytest.raises(AcceptanceError, match="OWNER_CONTROL_VETO"):
            commit_or_recover_prepared_acceptance(**recover_args)
        assert reopened.snapshot() == before
        grant_owner_authority(owner)
        # Even valid JSON with changed bytes cannot finalize the pinned
        # intent. Keep the protected commit and the exact pre-crash state.
        original_evidence = evidence.read_bytes()
        # Simulated post-crash receipt loss and torn JSON are distinct from
        # valid-but-changed bytes. Neither may advance the pending intent.
        evidence.unlink()
        with pytest.raises(AcceptanceError, match="VERIFICATION_FAILED:EVIDENCE_FILE_UNSAFE"):
            commit_or_recover_prepared_acceptance(**recover_args)
        assert reopened.snapshot() == before
        expected_ref = base if boundary in ("protected", "prepared") else sha
        assert refs.accepted() == expected_ref
        assert refs.get("milestone", "feature-A") == sha
        evidence.write_bytes(b'{"schema_version":')
        with pytest.raises(AcceptanceError, match="VERIFICATION_FAILED:EVIDENCE_UNREADABLE"):
            commit_or_recover_prepared_acceptance(**recover_args)
        assert reopened.snapshot() == before
        assert refs.accepted() == expected_ref
        assert refs.get("milestone", "feature-A") == sha
        evidence.write_bytes(original_evidence + b"\n")
        with pytest.raises(AcceptanceError, match="VERIFICATION_RECEIPT_CHANGED"):
            commit_or_recover_prepared_acceptance(**recover_args)
        assert reopened.snapshot() == before
        assert refs.accepted() == (base if boundary in ("protected", "prepared") else sha)
        assert refs.get("milestone", "feature-A") == sha
        evidence.write_bytes(original_evidence)
        commit_or_recover_prepared_acceptance(**recover_args)
    else:
        assert intent["state"] == "COMMITTED"
        assert not reopened.pending_acceptances()

    with pytest.raises(AcceptanceError, match="ACCEPTANCE_ALREADY_COMMITTED"):
        commit_or_recover_prepared_acceptance(**recover_args)
    assert refs.accepted() == sha
    assert reopened.acceptance_intent("feature-A")["state"] == "COMMITTED"
    assert len(reopened.snapshot()["milestones"]) == 1
    assert plan(demo, state=reopened, refs=refs).status == "READY_FOR_LEASED_DISPATCH"
    claim = reserve(demo, state=reopened, refs=refs)
    assert claim.slice_id == "IG-B"
    with pytest.raises(DispatchFenceError, match="ALREADY_CLAIMED"):
        reserve(demo, state=LocalFirstState(state.path), refs=refs)
