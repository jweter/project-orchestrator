from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from project_orchestrator.iron_god_candidate_local_acceptance import (
    ACCEPTED,
    NOT_ACCEPTED,
    CandidateAcceptanceOutcome,
    CandidateAcceptanceError,
    accept_verified_candidate_as_next_milestone,
)
from project_orchestrator.iron_god_milestone_resolution import (
    resolve_latest_committed_milestone,
)
from project_orchestrator.iron_god_product_reality_adapter import (
    FAIL,
    HUMAN_DEBT,
    PASS,
    EvidenceCategoryResult,
    ProductRealityEvidence,
)
from project_orchestrator.local_first_state import LocalFirstState, LocalStateError
from project_orchestrator.local_git_refs import LocalGitRefs
from tests.owner_authority import grant_owner_authority, revoke_owner_authority

REPO_IDENTIFIER = "test-proof-owner/test-proof-repo"


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "proof@example.com")
    _git(path, "config", "user.name", "Proof")
    (path / "README.md").write_text("proof repo\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-q", "-m", "init")
    return path


class _FixedAdapter:
    def __init__(self, evidence: ProductRealityEvidence) -> None:
        self._evidence = evidence
        self.calls: list[tuple[str, str]] = []

    def evaluate(self, repository: str, candidate_sha: str) -> ProductRealityEvidence:
        self.calls.append((repository, candidate_sha))
        return self._evidence


@pytest.fixture()
def env(tmp_path):
    flow = tmp_path / "flow-state"
    flow.mkdir()
    grant_owner_authority(flow)

    repo = _init_repo(tmp_path / "repo")
    base_sha = _git(repo, "rev-parse", "HEAD")

    refs = LocalGitRefs(repo, owner_state_root=flow)
    refs.bootstrap_accepted(base_sha)
    refs.protect("milestone", "M-0", base_sha)

    state = LocalFirstState(tmp_path / "accepted.sqlite")
    state.prepare_acceptance(
        repository=REPO_IDENTIFIER,
        milestone_id="M-0",
        accepted_base_sha="0" * 40,
        accepted_sha=base_sha,
        verification_sha256="a" * 64,
        product_reality="NOT_REQUIRED",
        context_json="{}",
    )
    state.finish_prepared_acceptance(
        milestone_id="M-0", expected_sha=base_sha, expected_verification_sha256="a" * 64
    )

    # A real candidate commit descending from base_sha -- what a
    # VERIFIED_CANDIDATE's own candidate_sha would look like.
    (repo / "feature.txt").write_text("feature\n", encoding="utf-8")
    _git(repo, "add", "feature.txt")
    _git(repo, "commit", "-q", "-m", "candidate commit")
    candidate_sha = _git(repo, "rev-parse", "HEAD")

    return {
        "repo": repo,
        "flow": flow,
        "base_sha": base_sha,
        "candidate_sha": candidate_sha,
        "refs": refs,
        "state": state,
    }


def test_not_required_accepts_and_advances_real_refs(env):
    outcome = accept_verified_candidate_as_next_milestone(
        state=env["state"],
        refs=env["refs"],
        repository=REPO_IDENTIFIER,
        base_sha=env["base_sha"],
        candidate_sha=env["candidate_sha"],
        new_milestone_id="M-1",
        verification_sha256="b" * 64,
        product_reality_required=False,
    )
    assert outcome.status == ACCEPTED
    assert outcome.milestone_id == "M-1"
    assert outcome.accepted_sha == env["candidate_sha"]
    assert outcome.product_reality.status == "NOT_REQUIRED"

    assert env["refs"].accepted() == env["candidate_sha"]
    assert env["refs"].get("milestone", "M-1") == env["candidate_sha"]

    latest = resolve_latest_committed_milestone(
        env["state"].snapshot(), REPO_IDENTIFIER
    )
    assert latest.milestone_id == "M-1"
    assert latest.accepted_sha == env["candidate_sha"]


def test_required_pass_accepts(env):
    adapter = _FixedAdapter(
        ProductRealityEvidence(
            repository=REPO_IDENTIFIER,
            candidate_sha=env["candidate_sha"],
            category_results=(EvidenceCategoryResult("x", PASS, "ok"),),
        )
    )
    outcome = accept_verified_candidate_as_next_milestone(
        state=env["state"],
        refs=env["refs"],
        repository=REPO_IDENTIFIER,
        base_sha=env["base_sha"],
        candidate_sha=env["candidate_sha"],
        new_milestone_id="M-1",
        verification_sha256="b" * 64,
        product_reality_adapter=adapter,
        product_reality_required=True,
    )
    assert outcome.status == ACCEPTED
    assert adapter.calls == [(REPO_IDENTIFIER, env["candidate_sha"])]
    assert env["refs"].accepted() == env["candidate_sha"]


def test_required_fail_blocks_and_advances_nothing(env):
    adapter = _FixedAdapter(
        ProductRealityEvidence(
            repository=REPO_IDENTIFIER,
            candidate_sha=env["candidate_sha"],
            category_results=(EvidenceCategoryResult("gameplay", FAIL, "crashes"),),
        )
    )
    outcome = accept_verified_candidate_as_next_milestone(
        state=env["state"],
        refs=env["refs"],
        repository=REPO_IDENTIFIER,
        base_sha=env["base_sha"],
        candidate_sha=env["candidate_sha"],
        new_milestone_id="M-1",
        verification_sha256="b" * 64,
        product_reality_adapter=adapter,
        product_reality_required=True,
    )
    assert outcome.status == NOT_ACCEPTED
    assert outcome.milestone_id is None
    assert outcome.accepted_sha is None

    # Nothing advanced: accepted ref unchanged, no new milestone ref, no
    # new SQLite acceptance row.
    assert env["refs"].accepted() == env["base_sha"]
    assert env["refs"].get("milestone", "M-1") is None
    latest = resolve_latest_committed_milestone(
        env["state"].snapshot(), REPO_IDENTIFIER
    )
    assert latest.milestone_id == "M-0"


def test_required_human_debt_blocks_and_advances_nothing(env):
    adapter = _FixedAdapter(
        ProductRealityEvidence(
            repository=REPO_IDENTIFIER,
            candidate_sha=env["candidate_sha"],
            category_results=(
                EvidenceCategoryResult("visual_quality", HUMAN_DEBT, "needs review"),
            ),
        )
    )
    outcome = accept_verified_candidate_as_next_milestone(
        state=env["state"],
        refs=env["refs"],
        repository=REPO_IDENTIFIER,
        base_sha=env["base_sha"],
        candidate_sha=env["candidate_sha"],
        new_milestone_id="M-1",
        verification_sha256="b" * 64,
        product_reality_adapter=adapter,
        product_reality_required=True,
    )
    assert outcome.status == NOT_ACCEPTED
    assert env["refs"].accepted() == env["base_sha"]


def test_required_with_no_adapter_raises_and_advances_nothing(env):
    with pytest.raises(ValueError):
        accept_verified_candidate_as_next_milestone(
            state=env["state"],
            refs=env["refs"],
            repository=REPO_IDENTIFIER,
            base_sha=env["base_sha"],
            candidate_sha=env["candidate_sha"],
            new_milestone_id="M-1",
            verification_sha256="b" * 64,
            product_reality_required=True,
        )
    assert env["refs"].accepted() == env["base_sha"]


def test_outcome_is_frozen_dataclass():
    with pytest.raises(AttributeError):
        CandidateAcceptanceOutcome(
            status=NOT_ACCEPTED,
            milestone_id=None,
            accepted_sha=None,
            product_reality=None,
            reason="x",
        ).status = "mutated"

def _accept(env, **overrides):
    params = dict(state=env["state"], refs=env["refs"], repository=REPO_IDENTIFIER,
                  base_sha=env["base_sha"], candidate_sha=env["candidate_sha"],
                  new_milestone_id="M-1", verification_sha256="b"*64,
                  product_reality_required=False)
    params.update(overrides)
    return accept_verified_candidate_as_next_milestone(**params)


def test_prepare_failure_never_advances_baseline(env, monkeypatch):
    def fail(**kwargs):
        raise LocalStateError("injected prepare failure")

    monkeypatch.setattr(env["state"], "prepare_acceptance", fail)
    with pytest.raises(LocalStateError, match="injected prepare"):
        _accept(env)
    assert env["refs"].accepted() == env["base_sha"]
    assert env["refs"].get("milestone", "M-1") == env["candidate_sha"]
    assert env["state"].acceptance_intent("M-1") is None


def test_conflicting_intent_never_advances_baseline(env):
    env["state"].prepare_acceptance(
        repository=REPO_IDENTIFIER, milestone_id="M-other",
        accepted_base_sha=env["base_sha"], accepted_sha=env["candidate_sha"],
        verification_sha256="d"*64, product_reality="NOT_REQUIRED", context_json="{}",
    )
    with pytest.raises(LocalStateError, match="LANE_OCCUPIED"):
        _accept(env)
    assert env["refs"].accepted() == env["base_sha"]
    assert env["state"].acceptance_intent("M-1") is None


def test_cas_failure_has_durable_prepared_intent(env, monkeypatch):
    def fail(**kwargs):
        intent = LocalFirstState(env["state"].path).acceptance_intent("M-1")
        assert intent["state"] == "PREPARED"
        raise RuntimeError("injected CAS failure")

    monkeypatch.setattr(env["refs"], "advance_accepted", fail)
    with pytest.raises(RuntimeError, match="injected CAS"):
        _accept(env)
    assert env["refs"].accepted() == env["base_sha"]
    assert env["state"].acceptance_intent("M-1")["state"] == "PREPARED"


def test_finalize_failure_has_recoverable_cas_done_intent(env, monkeypatch):
    from project_orchestrator.local_acceptance_recovery import classify_pending_acceptances

    def fail(**kwargs):
        raise LocalStateError("injected finalize failure")

    monkeypatch.setattr(env["state"], "finish_prepared_acceptance", fail)
    with pytest.raises(LocalStateError, match="injected finalize"):
        _accept(env)
    reopened = LocalFirstState(env["state"].path)
    assert env["refs"].accepted() == env["candidate_sha"]
    assert reopened.acceptance_intent("M-1")["state"] == "PREPARED"
    assert classify_pending_acceptances(state=reopened, refs=env["refs"])[0].disposition == (
        "CAS_DONE_REVALIDATE_BEFORE_FINALIZE"
    )
    assert not any(row["milestone_id"] == "M-1" for row in reopened.snapshot()["milestones"])


def test_revocation_after_cas_prevents_finalize(env, monkeypatch):
    original = env["refs"].advance_accepted

    def advance(**kwargs):
        original(**kwargs)
        revoke_owner_authority(env["flow"])

    monkeypatch.setattr(env["refs"], "advance_accepted", advance)
    with pytest.raises(CandidateAcceptanceError, match="OWNER_CONTROL_VETO"):
        _accept(env)
    assert env["state"].acceptance_intent("M-1")["state"] == "PREPARED"
    assert not any(row["milestone_id"] == "M-1" for row in env["state"].snapshot()["milestones"])

@pytest.mark.parametrize("required", [False, True])
def test_writer_records_actual_gate_and_slice_provenance(env, required):
    from project_orchestrator.iron_god_milestone_schema import project_milestone
    from project_orchestrator.iron_god_product_reality_receipt import validate_receipt

    adapter = _FixedAdapter(ProductRealityEvidence(
        repository=REPO_IDENTIFIER, candidate_sha=env["candidate_sha"],
        category_results=(EvidenceCategoryResult("native", PASS, "fixture passed"),),
    ))
    outcome = _accept(env, slice_ids=("SL-1",), product_reality_required=required,
                      product_reality_adapter=adapter, context_json='{"source":"fixture"}')
    assert outcome.status == ACCEPTED
    reopened = LocalFirstState(env["state"].path)
    record = project_milestone(reopened, "M-1")
    assert record.metadata_complete
    assert record.candidate_sha == record.accepted_sha == env["candidate_sha"]
    assert record.parent_accepted_sha == env["base_sha"]
    assert record.slice_ids == ("SL-1",)
    context = json.loads(reopened.acceptance_intent("M-1")["context_json"])
    assert context["source"] == "fixture"
    if required:
        receipt = validate_receipt(context["product_reality_receipt_v1"])
        assert receipt.content_hash == record.product_reality_receipt_or_exemption
        assert receipt == outcome.product_reality.receipt
    else:
        assert record.product_reality_receipt_or_exemption == "NOT_REQUIRED"
        assert "product_reality_receipt_v1" not in context


@pytest.mark.parametrize("changes", [
    {"slice_ids": ()}, {"slice_ids": ("SL-1", "sl-1")}, {"slice_ids": ("../bad",)},
    {"context_json": '{"milestone_evidence_v1":{}}'},
    {"context_json": '{"product_reality_receipt_v1":{}}'},
    {"context_json": "[]"}, {"verification_sha256": "invalid"},
])
def test_invalid_or_forged_provenance_has_no_acceptance_side_effect(env, changes):
    before = env["state"].snapshot()
    refs_before = _git(env["repo"], "show-ref")
    with pytest.raises(CandidateAcceptanceError, match="MILESTONE_PROVENANCE_INVALID"):
        _accept(env, **changes)
    assert env["state"].snapshot() == before
    assert _git(env["repo"], "show-ref") == refs_before
