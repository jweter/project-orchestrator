"""Report validation is not independent reviewer authentication."""
import hashlib

import pytest

from scripts.independent_review_report import validate_report


@pytest.fixture
def review():
    patch = "example patch"
    packet = {"repository": "jweter/project-orchestrator", "pr": 842,
              "base_sha": "a" * 40, "head_sha": "b" * 40,
              "patch_sha256": hashlib.sha256(patch.encode()).hexdigest(),
              "patch": patch, "author_login": "author",
              "changed_paths": ["a.py", "b.py"]}
    report = {k: packet[k] for k in
              ("repository", "pr", "base_sha", "head_sha", "patch_sha256")}
    report.update(reviewer_login="reviewer", reviewed_paths=["a.py", "b.py"],
                  findings=[], tests=[{"command": "pytest", "result": "passed",
                                       "evidence": "fixture result"}])
    return packet, report


def test_complete_report_is_never_merge_authority(review):
    result = validate_report(*review)
    assert result["status"] == "REVIEW_CANDIDATE_CLEAN_UNVERIFIED"
    assert not result["reviewer_authenticated"]
    assert not result["merge_authorized"]
    assert result["advisory_only"]


@pytest.mark.parametrize("field,value", [
    ("head_sha", "c" * 40), ("base_sha", "c" * 40), ("pr", 843),
    ("repository", "other/repo"), ("patch_sha256", "0" * 64),
])
def test_stale_or_unrelated_reports_rejected(review, field, value):
    packet, report = review
    report[field] = value
    with pytest.raises(ValueError, match="IDENTITY_MISMATCH"):
        validate_report(packet, report)


def test_self_review_rejected_even_with_case_and_space_variation(review):
    packet, report = review
    report["reviewer_login"] = " AUTHOR "
    with pytest.raises(ValueError, match="SELF_REVIEW"):
        validate_report(packet, report)


def test_tampered_packet_rejected(review):
    packet, report = review
    packet["patch"] += " changed"
    with pytest.raises(ValueError, match="INTEGRITY_INVALID"):
        validate_report(packet, report)


def test_missing_file_is_incomplete(review):
    packet, report = review
    report["reviewed_paths"] = ["a.py"]
    result = validate_report(packet, report)
    assert result["status"] == "REVIEW_INCOMPLETE"
    assert result["missing_paths"] == ["b.py"]


@pytest.mark.parametrize("result", ["failed", "not_run"])
def test_nonpassing_test_is_incomplete(review, result):
    packet, report = review
    report["tests"][0]["result"] = result
    assert validate_report(packet, report)["status"] == "REVIEW_INCOMPLETE"


def test_findings_take_precedence_over_clean_claim(review):
    packet, report = review
    report["findings"] = [{"severity": "P2", "path": "a.py",
                           "description": "race", "evidence": "reproducer"}]
    report["merge_authorized"] = True
    result = validate_report(packet, report)
    assert result["status"] == "REVIEW_FINDINGS_RECORDED"
    assert result["finding_count"] == 1
    assert not result["merge_authorized"]


def test_malformed_finding_rejected(review):
    packet, report = review
    report["findings"] = [{"severity": "P2", "path": "a.py", "description": "race"}]
    with pytest.raises(ValueError, match="FINDING_INVALID"):
        validate_report(packet, report)
