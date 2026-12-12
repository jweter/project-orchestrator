from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .repair import SAFE_CLASSES, fingerprint_failure

_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=\-]{8,}"),
    re.compile(r"(?i)\b(?:ghp|gho|ghu|ghs|ghr|github_pat|sk-proj|sk)[-_][A-Za-z0-9_\-]{8,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{12,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}(?:\.[A-Za-z0-9_\-]*)?"),
    re.compile(r"(?i)\b(?:token|password|secret|api[_-]?key)\s*[=:]\s*[^\s]+"),
    # Long opaque strings that are not plain git object ids (all-hex 40/64).
    re.compile(r"\b(?![0-9a-f]{40}\b|[0-9a-f]{64}\b)[A-Za-z0-9+/_\-]{40,}={0,2}(?![A-Za-z0-9])"),
)
_USER_PATHS = (
    re.compile(r"(?i)\b[A-Z]:\\Users\\[^\\\s]+"),
    re.compile(r"/home/[^/\s]+"),
    re.compile(r"/Users/[^/\s]+"),
)


def sanitize_diagnostic(value: str, limit: int = 1200) -> str:
    text = " ".join(str(value).replace("\r", "\n").split())
    for pattern in _USER_PATHS:
        text = pattern.sub("<USER_HOME>", text)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("<REDACTED>", text)
    return text[:limit] or "UNKNOWN: no meaningful failure line found"


def first_meaningful_diagnostic(log_text: str | None) -> str:
    fingerprint = fingerprint_failure(log_text)
    if fingerprint.evidence:
        return sanitize_diagnostic(fingerprint.evidence[0])
    lines = (
        [line for line in log_text.splitlines() if line.strip()]
        if isinstance(log_text, str)
        else []
    )
    return sanitize_diagnostic(lines[-1] if lines else "")


def retryability_for(failure_class: str) -> str:
    if failure_class in SAFE_CLASSES or failure_class in {
        "ENVIRONMENT",
        "WORKER_TIMEOUT",
        "RUNNER_CAPACITY_DEFERRED",
    }:
        return "RETRYABLE"
    if failure_class in {
        "SECURITY",
        "GOVERNANCE",
        "PROVENANCE",
        "PRODUCT_REALITY",
    }:
        return "BLOCKED_BY_AUTHORITY_OR_EXTERNAL_EVIDENCE"
    if failure_class == "UNKNOWN":
        return "UNKNOWN"
    return "ENGINEERING_REPAIR_REQUIRED"


def build_failure_envelope(
    *,
    repository: str,
    exact_head_sha: str,
    stage: str,
    log_text: str | None,
    failure_class: str | None = None,
    environment_identity: str | None = None,
) -> dict[str, Any]:
    fingerprint = fingerprint_failure(log_text)
    classification = failure_class or fingerprint.failure_class
    diagnostic = first_meaningful_diagnostic(log_text)
    stable = re.sub(r"\d+", "<n>", diagnostic.lower())
    digest = hashlib.sha256(
        f"{repository}|{stage}|{classification}|{stable}".encode("utf-8")
    ).hexdigest()[:20]
    return {
        "schema_version": 1,
        "stage": stage,
        "failure_class": classification,
        "failure_fingerprint": digest,
        "first_meaningful_diagnostic": diagnostic,
        "exact_head_sha": str(exact_head_sha),
        "environment_identity": environment_identity,
        "retryability": retryability_for(classification),
    }


_CODE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}")


def worker_failure_reason(summary: object, limit: int = 200) -> tuple[str, str]:
    """Split a worker handback summary into a stable code and a redacted detail.

    The code is the leading UPPER_SNAKE token (``SLICE_TESTS_FAILED`` or
    ``STDLIB_GATE`` from ``STDLIB_GATE: NON_STDLIB_IMPORT: numpy``); anything
    else is ``UNCLASSIFIED``. The detail is path- and secret-redacted and
    bounded, so it is safe to put in an inbox or a diagnostics report.
    """
    text = summary if isinstance(summary, str) else ""
    if not text.strip():
        return "", ""
    match = _CODE.match(text.strip())
    code = match.group(0) if match else "UNCLASSIFIED"
    return code, sanitize_diagnostic(text, limit)


_PACKET_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$")


def packet_failure_evidence(lane_dir: Path, packet_id: object, limit: int = 200) -> str:
    """One redacted line naming what failed first, from the packet's diagnostics.

    Reads ``reports/<packet>-handback-diagnostics.json`` written by the lane and
    returns the most specific line of ``first_test_failure`` (an ``E ...`` pytest
    line when present). Best effort: any problem yields an empty string.
    """
    if not isinstance(packet_id, str) or not _PACKET_ID.fullmatch(packet_id):
        return ""
    path = Path(lane_dir) / "reports" / f"{packet_id}-handback-diagnostics.json"
    try:
        if not path.is_file() or path.stat().st_size > 2_000_000:
            return ""
        raw = json.loads(path.read_text(encoding="utf-8")).get("first_test_failure")
    except (OSError, ValueError, AttributeError):
        return ""
    if not isinstance(raw, str):
        return ""
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    chosen = next((ln for ln in reversed(lines) if ln.startswith("E ")), lines[-1] if lines else "")
    return sanitize_diagnostic(chosen, limit) if chosen else ""
