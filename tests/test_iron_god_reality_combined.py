"""Candidate proof of fail-closed product gates and evidence round trips."""
from dataclasses import asdict
import json
import subprocess

import pytest

from project_orchestrator.iron_god_candidate_local_acceptance import (
    NOT_ACCEPTED, accept_verified_candidate_as_next_milestone,
)
from project_orchestrator.iron_god_everward_adapter import (
    EverwardAdapter, HUMAN_DEBT_CATEGORIES as EVERWARD_DEBT,
)
from project_orchestrator.iron_god_human_debt_representation import extract_human_debt
from project_orchestrator.iron_god_product_reality_receipt import (
    EvidenceReceiptValidationError, validate_receipt,
)
from project_orchestrator.iron_god_rocksmith_adapter import RocksmithAdapter
from project_orchestrator.iron_god_voicestudio_adapter import VoiceStudioAdapter
from project_orchestrator.local_first_state import LocalFirstState
from project_orchestrator.local_git_refs import LocalGitRefs
from tests.owner_authority import grant_owner_authority


@pytest.mark.parametrize("repository,adapter,taxonomy", [
    ("jweter/Project-Everward", EverwardAdapter, EVERWARD_DEBT),
    ("jweter/rocksmith-cdlc-generator", RocksmithAdapter, frozenset()),
    ("jweter/VoiceStudio", VoiceStudioAdapter, frozenset()),
])
def test_unmeasured_product_cannot_advance_durable_acceptance(tmp_path, repository, adapter, taxonomy):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("commit", "--allow-empty", "-qm", "base")
    base = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-qm", "candidate")
    candidate = git("rev-parse", "HEAD")
    owner = tmp_path / "flow-state"
    owner.mkdir()
    grant_owner_authority(owner)
    refs = LocalGitRefs(repo, owner_state_root=owner)
    refs.bootstrap_accepted(base)
    refs.protect("milestone", "M0", base)
    store = LocalFirstState(tmp_path / "accepted.sqlite")
    store.prepare_acceptance(repository=repository, milestone_id="M0",
        accepted_base_sha="0"*40, accepted_sha=base, verification_sha256="a"*64,
        product_reality="NOT_REQUIRED", context_json="{}")
    store.finish_prepared_acceptance(milestone_id="M0", expected_sha=base,
                                      expected_verification_sha256="a"*64)
    before = store.snapshot()
    refs_before = git("show-ref")

    result = accept_verified_candidate_as_next_milestone(
        state=store, refs=refs, repository=repository, base_sha=base,
        candidate_sha=candidate, new_milestone_id="M1", verification_sha256="b"*64,
        product_reality_required=True, product_reality_adapter=adapter(),
    )
    assert result.status == NOT_ACCEPTED
    assert result.product_reality.status == "FAIL"
    receipt = result.product_reality.receipt
    assert receipt is not None
    payload = json.loads(json.dumps(asdict(receipt)))
    restored = validate_receipt(payload, expected_repository=repository, expected_candidate_sha=candidate)
    assert restored == receipt
    assert {item.category for item in extract_human_debt(restored.evidence, taxonomy)} == taxonomy
    with pytest.raises(EvidenceReceiptValidationError):
        validate_receipt(payload, expected_candidate_sha=base)
    payload["category_results"][0]["detail"] = "altered evidence"
    with pytest.raises(EvidenceReceiptValidationError):
        validate_receipt(payload)
    assert LocalFirstState(store.path).snapshot() == before
    assert git("show-ref") == refs_before
    assert refs.accepted() == base
    assert refs.get("milestone", "M1") is None
