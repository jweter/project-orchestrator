from __future__ import annotations

import pytest

from project_orchestrator.iron_god_product_reality_adapter import (
    FAIL,
    HUMAN_DEBT,
    PASS,
    EvidenceCategoryResult,
    ProductRealityEvidence,
)
from project_orchestrator.iron_god_product_reality_receipt import (
    EvidenceReceiptValidationError,
    build_receipt,
    compute_content_hash,
    validate_receipt,
)


def _evidence(statuses: tuple[str, ...]) -> ProductRealityEvidence:
    results = tuple(
        EvidenceCategoryResult(category=f"cat-{i}", status=status, detail=f"d{i}")
        for i, status in enumerate(statuses)
    )
    return ProductRealityEvidence(
        repository="repo-a", candidate_sha="a" * 40, category_results=results
    )


def _payload(receipt) -> dict:
    return {
        "repository": receipt.repository,
        "candidate_sha": receipt.candidate_sha,
        "category_results": [
            {"category": r.category, "status": r.status, "detail": r.detail}
            for r in receipt.category_results
        ],
        "content_hash": receipt.content_hash,
    }


def test_build_then_validate_round_trips():
    receipt = build_receipt(_evidence((PASS, PASS)))
    restored = validate_receipt(_payload(receipt))
    assert restored == receipt


def test_missing_field_raises():
    receipt = build_receipt(_evidence((PASS,)))
    payload = _payload(receipt)
    del payload["candidate_sha"]
    with pytest.raises(EvidenceReceiptValidationError):
        validate_receipt(payload)


def test_empty_category_results_raises():
    receipt = build_receipt(_evidence((PASS,)))
    payload = _payload(receipt)
    payload["category_results"] = []
    with pytest.raises(EvidenceReceiptValidationError):
        validate_receipt(payload)


def test_duplicate_category_raises():
    receipt = build_receipt(_evidence((PASS,)))
    payload = _payload(receipt)
    payload["category_results"].append(dict(payload["category_results"][0]))
    with pytest.raises(EvidenceReceiptValidationError):
        validate_receipt(payload)


def test_tampered_status_causes_hash_mismatch():
    receipt = build_receipt(_evidence((PASS,)))
    payload = _payload(receipt)
    payload["category_results"][0]["status"] = FAIL
    with pytest.raises(EvidenceReceiptValidationError, match="content_hash mismatch"):
        validate_receipt(payload)


def test_evidence_property_reuses_ig080_overall_status_pass():
    receipt = build_receipt(_evidence((PASS, PASS)))
    assert receipt.evidence.overall_status == PASS


def test_evidence_property_reuses_ig080_overall_status_fail_precedence():
    receipt = build_receipt(_evidence((PASS, FAIL, HUMAN_DEBT)))
    assert receipt.evidence.overall_status == FAIL


def test_evidence_property_reuses_ig080_overall_status_human_debt():
    receipt = build_receipt(_evidence((PASS, HUMAN_DEBT)))
    assert receipt.evidence.overall_status == HUMAN_DEBT

def test_receipt_is_canonical_across_category_order():
    evidence = _evidence((PASS, FAIL, HUMAN_DEBT))
    reversed_evidence = ProductRealityEvidence(evidence.repository, evidence.candidate_sha,
                                                tuple(reversed(evidence.category_results)))
    assert build_receipt(evidence) == build_receipt(reversed_evidence)
    payload = _payload(build_receipt(evidence))
    payload["category_results"].reverse()
    assert validate_receipt(payload) == build_receipt(evidence)


@pytest.mark.parametrize("field,value", [
    ("repository", ""), ("repository", []), ("candidate_sha", "0"*40),
    ("candidate_sha", "short"), ("candidate_sha", None),
])
def test_invalid_evidence_cannot_be_rehashed_into_valid_receipt(field, value):
    payload = _payload(build_receipt(_evidence((PASS,))))
    payload[field] = value
    rows = tuple(EvidenceCategoryResult(**row) for row in payload["category_results"])
    payload["content_hash"] = compute_content_hash(payload["repository"],payload["candidate_sha"],rows)
    with pytest.raises(EvidenceReceiptValidationError):
        validate_receipt(payload)


@pytest.mark.parametrize("field,value", [
    ("category", []), ("category", ""), ("status", "UNKNOWN"),
    ("status", None), ("detail", None), ("detail", {}),
])
def test_malformed_category_fails_with_domain_error(field, value):
    payload = _payload(build_receipt(_evidence((PASS,))))
    payload["category_results"][0][field] = value
    with pytest.raises(EvidenceReceiptValidationError):
        validate_receipt(payload)


def test_self_consistent_receipt_is_not_proof_of_another_candidate():
    payload = _payload(build_receipt(_evidence((PASS,))))
    with pytest.raises(EvidenceReceiptValidationError, match="candidate mismatch"):
        validate_receipt(payload, expected_candidate_sha="b"*40)
    with pytest.raises(EvidenceReceiptValidationError, match="repository mismatch"):
        validate_receipt(payload, expected_repository="repo-b")
    assert validate_receipt(payload, expected_repository="repo-a",expected_candidate_sha="a"*40)


@pytest.mark.parametrize("extra", ["top","category"])
def test_unknown_fields_cannot_escape_content_hash(extra):
    payload = _payload(build_receipt(_evidence((PASS,))))
    target = payload if extra == "top" else payload["category_results"][0]
    target["approved"] = True
    with pytest.raises(EvidenceReceiptValidationError, match="unknown fields"):
        validate_receipt(payload)


def test_invalid_build_fails_with_domain_error():
    with pytest.raises(EvidenceReceiptValidationError):
        build_receipt(_evidence(()))
    with pytest.raises(EvidenceReceiptValidationError):
        validate_receipt(None)
