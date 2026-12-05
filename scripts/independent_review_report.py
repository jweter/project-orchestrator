"""Validate structured independent-review reports as advisory evidence only.

A report is not authentication. Only the existing GitHub review gate can
establish trusted reviewer identity and merge eligibility.
"""
from __future__ import annotations

import hashlib
from typing import Any

from scripts.independent_review_packet import SHA

SEVERITIES = frozenset({"P0", "P1", "P2", "P3"})
TEST_RESULTS = frozenset({"passed", "failed", "not_run"})
IDENTITY = ("repository", "pr", "base_sha", "head_sha", "patch_sha256")


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_report(packet: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """Bind findings and coverage to a packet; never turn a claim into authority."""
    if not isinstance(packet, dict) or not isinstance(report, dict):
        raise ValueError("REVIEW_REPORT_INVALID")
    if any(key not in packet or key not in report or
           type(packet[key]) is not type(report[key]) or packet[key] != report[key]
           for key in IDENTITY):
        raise ValueError("REVIEW_REPORT_IDENTITY_MISMATCH")
    patch = packet.get("patch")
    if (not isinstance(patch, str) or
            hashlib.sha256(patch.encode("utf-8")).hexdigest() != packet["patch_sha256"] or
            any(not isinstance(packet[k], str) or not SHA.fullmatch(packet[k])
                for k in ("base_sha", "head_sha"))):
        raise ValueError("REVIEW_PACKET_INTEGRITY_INVALID")
    author, reviewer = packet.get("author_login"), report.get("reviewer_login")
    if not _nonempty(author) or not _nonempty(reviewer):
        raise ValueError("REVIEWER_IDENTITY_MISSING")
    if author.strip().casefold() == reviewer.strip().casefold():
        raise ValueError("REVIEWER_SELF_REVIEW")
    paths, reviewed = packet.get("changed_paths"), report.get("reviewed_paths")
    if (not isinstance(paths, list) or not paths or
            not all(_nonempty(p) for p in paths) or
            len(set(paths)) != len(paths) or
            not isinstance(reviewed, list) or
            not all(_nonempty(p) for p in reviewed) or
            len(set(reviewed)) != len(reviewed) or
            not set(reviewed).issubset(paths)):
        raise ValueError("REVIEW_PATH_COVERAGE_INVALID")
    findings, tests = report.get("findings"), report.get("tests")
    if not isinstance(findings, list) or not isinstance(tests, list):
        raise ValueError("REVIEW_REPORT_INVALID")
    for finding in findings:
        if (not isinstance(finding, dict) or finding.get("severity") not in tuple(SEVERITIES)
                or finding.get("path") not in paths
                or not _nonempty(finding.get("description"))
                or not _nonempty(finding.get("evidence"))):
            raise ValueError("REVIEW_FINDING_INVALID")
    for test in tests:
        if (not isinstance(test, dict) or test.get("result") not in tuple(TEST_RESULTS)
                or not _nonempty(test.get("command")) or not _nonempty(test.get("evidence"))):
            raise ValueError("REVIEW_TEST_INVALID")
    missing = sorted(set(paths) - set(reviewed))
    status = "REVIEW_CANDIDATE_CLEAN_UNVERIFIED"
    if findings:
        status = "REVIEW_FINDINGS_RECORDED"
    elif missing or not tests or any(t["result"] != "passed" for t in tests):
        status = "REVIEW_INCOMPLETE"
    return {**{key: packet[key] for key in IDENTITY},
            "status": status, "missing_paths": missing, "finding_count": len(findings),
            "reviewer_login_claim": reviewer.strip(), "reviewer_authenticated": False,
            "advisory_only": True, "merge_authorized": False}
