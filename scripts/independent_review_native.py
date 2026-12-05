"""Read-only qualification of an advisory report against native GitHub review evidence.

This is not a merge gate. No review requests, submissions or mutations.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from scripts import green_pr_merger
from scripts.independent_review_packet import _identity
from scripts.independent_review_report import validate_report


def _stamp(value: Any) -> datetime:
    stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("REVIEW_TIMESTAMP_INVALID")
    return stamp


def observe_native_review(packet: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """Bind the report's claim to a distinct trusted native reviewer, never grant authority."""
    result = validate_report(packet, report)
    repo, number = packet["repository"], packet["pr"]
    expected = (packet["base_sha"], packet["head_sha"], packet["author_login"])
    reviewer = result["reviewer_login_claim"].casefold()
    if _identity(repo, number) != expected:
        raise ValueError("REVIEW_IDENTITY_CHANGED")
    rows = green_pr_merger.gh_paginated(f"repos/{repo}/pulls/{number}/reviews?per_page=100")
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise ValueError("NATIVE_REVIEW_EVIDENCE_INVALID")
    active: dict[str, tuple[datetime, int, str, str, str]] = {}
    for row in rows:
        user = row.get("user")
        if not isinstance(user, dict):
            raise ValueError("NATIVE_REVIEW_EVIDENCE_INVALID")
        login = user.get("login")
        if not isinstance(login, str) or not login:
            raise ValueError("NATIVE_REVIEW_EVIDENCE_INVALID")
        state = row.get("state")
        if state in ("COMMENTED", "PENDING"):
            continue
        if state not in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            raise ValueError("NATIVE_REVIEW_EVIDENCE_INVALID")
        if login.casefold() == expected[2].casefold():
            continue
        if row.get("author_association") not in ("OWNER", "MEMBER", "COLLABORATOR"):
            continue
        rid = row.get("id")
        if type(rid) is not int or rid < 1:
            raise ValueError("NATIVE_REVIEW_EVIDENCE_INVALID")
        item = (_stamp(row.get("submitted_at")), rid, state,
                str(row.get("commit_id") or ""), str(row.get("body") or ""))
        key = login.casefold()
        if key not in active or item[:2] > active[key][:2]:
            active[key] = item
    threads = green_pr_merger.review_threads(repo, number)
    if not isinstance(threads, list) or any(
        not isinstance(t, dict) or type(t.get("resolved")) is not bool for t in threads
    ):
        raise ValueError("NATIVE_REVIEW_THREADS_INVALID")
    if _identity(repo, number) != expected:
        raise ValueError("REVIEW_IDENTITY_CHANGED")
    native = active.get(reviewer)
    # Bind the specific advisory report, not merely an unrelated approval of this head.
    from hashlib import sha256
    import json
    digest = sha256(json.dumps(report, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=False).encode("utf-8")).hexdigest()
    marker = "Iron God review report SHA256: " + digest
    matches = bool(native and native[2] == "APPROVED" and native[3] == expected[1]
                   and marker in native[4].splitlines())
    blocked = any(v[2] == "CHANGES_REQUESTED" for v in active.values()) or any(
        not t["resolved"] for t in threads)
    status = "NATIVE_REVIEW_NOT_QUALIFIED"
    if matches and not blocked and result["status"] == "REVIEW_CANDIDATE_CLEAN_UNVERIFIED":
        status = "NATIVE_REVIEW_EVIDENCE_MATCHED"
    return {**result, "status": status, "report_sha256": digest,
            "native_review_id": native[1] if matches and native else None,
            "reviewer_authenticated": matches, "merge_authorized": False}
