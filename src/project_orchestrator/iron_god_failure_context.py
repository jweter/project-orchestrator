"""Read-only, digest-bound failure observations for the existing evidence plane.

SQLite attempt rows remain immutable. Historical packets can lack release,
model or dependency identity; never substitute today's environment. The
fingerprint groups an observed symptom, not a proven cause or retry grant.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping

from .iron_god_backlog import engineering_failure_category, lineage_base

_PACKET = re.compile(r"PRODUCT-[A-Z0-9-]+-\d{8}T\d{6}Z")
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_GATE = re.compile(r"[a-zA-Z0-9_-]{1,80}")
_DUPLICATES = re.compile(r"BACKLOG_SLICE_INVALID: PLAN_EXAMPLES_INSUFFICIENT: ([0-9]+) usable")
MAX_RECORD = 2_000_000


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _read(path: Path) -> tuple[dict, str]:
    if path.resolve() != path or not path.is_file():
        raise ValueError("FAILURE_RECORD_PATH_UNVERIFIED")
    with path.open("rb") as handle:
        raw = handle.read(MAX_RECORD + 1)
    if len(raw) > MAX_RECORD:
        raise ValueError("FAILURE_RECORD_TOO_LARGE")
    row = json.loads(raw)
    if not isinstance(row, dict):
        raise ValueError("FAILURE_RECORD_NOT_OBJECT")
    return row, _digest(raw)


def _sha(value: object) -> str | None:
    return value if isinstance(value, str) and _SHA.fullmatch(value) else None


def _dependency_digest(value: object) -> str | None:
    return value if isinstance(value, str) and _DIGEST.fullmatch(value) else None


def _symptom(category: str, handback: dict) -> tuple[str, dict | None]:
    if category == "INVALID_ADMITTED_PLAN":
        summary = handback["summary"]
        match = _DUPLICATES.fullmatch(summary)
        if match:
            return "PLAN_VALIDATION", {"code": "PLAN_EXAMPLES_INSUFFICIENT", "usable_count": int(match[1])}
        return "PLAN_VALIDATION", None
    checks = handback.get("verification")
    if not isinstance(checks, list) or not checks:
        return "NATIVE_PREFLIGHT", None
    last = checks[-1]
    if not isinstance(last, dict) or last.get("ok") is not False or last.get("command") != "python engineering/preflight.py":
        return "NATIVE_PREFLIGHT", None
    baseline = last.get("baseline")
    rows = baseline.get("checks") if isinstance(baseline, dict) else None
    if not isinstance(rows, list) or not rows:
        return "NATIVE_PREFLIGHT", None
    fail = rows[-1]
    if not isinstance(fail, dict) or fail.get("ok") is not False or fail.get("baseline") != "NEW_FAILURES":
        return "NATIVE_PREFLIGHT", None
    gate, post, base, ids = (fail.get(k) for k in ("id", "post_failures", "base_failures", "new_failures"))
    # Existing baseline report caps IDs at 25. Never fingerprint a truncated
    # subset as if it were the entire observed failure set.
    if (not isinstance(gate, str) or not _GATE.fullmatch(gate)
            or type(post) is not int or type(base) is not int or not 0 <= base < post
            or not isinstance(ids, list) or len(ids) != post-base or not 1 <= len(ids) <= 25
            or any(not isinstance(i, str) or not i or len(i) > 800 for i in ids)
            or len(set(ids)) != len(ids)):
        return "NATIVE_PREFLIGHT", None
    return "NATIVE_PREFLIGHT", {"gate": gate, "new_failure_count": len(ids),
                                "test_set_sha256": _digest(_canonical(sorted(ids))),
                                "known_structure_service_count_test": ids == [
                                    "tests/test_structure_doc.py::test_service_count_matches_the_tree"]}


def observe(lane_root: Path, row: Mapping[str, Any]) -> dict:
    """Join one observed attempt with its exact packet and terminal handback.

    Return hashes/controlled codes only, not raw diagnostic text, source,
    prompts or test names. No writes, model invocation or schema migration.
    """
    category = engineering_failure_category(row.get("outcome"))
    legacy_web = (
        row.get("repository") == "jweter/knowledge-engine-web"
        and row.get("outcome") == "FAIL: SLICE_TESTS_FAILED"
    )
    if legacy_web:
        category = "LEGACY_WEB_TEST_FAILURE"
    if not category:
        return {"status": "NOT_APPLICABLE", "retry_authorized": False}
    pid = row.get("packet_id")
    try:
        if not isinstance(pid, str) or not _PACKET.fullmatch(pid):
            raise ValueError("FAILURE_PACKET_ID_INVALID")
        root = lane_root.resolve()
        packet, packet_digest = _read(root / "packets" / f"{pid}.json")
        handback, handback_digest = _read(root / "handbacks" / f"{pid}.json")
        sl = packet.get("slice")
        repo = row.get("repository")
        base = _sha(row.get("base_sha"))
        head = _sha(handback.get("head_sha"))
        if (not isinstance(sl, dict) or not base or not head or not isinstance(repo, str)
                or not isinstance(row.get("item_id"), str)
                or packet.get("packet_id") != pid or handback.get("packet_id") != pid
                or packet.get("repository") != repo or handback.get("repository") != repo
                or packet.get("base_sha") != base or sl.get("id") != row["item_id"]
                or handback.get("status") != "FAIL"
                or not isinstance(handback.get("summary"), str)
                or f"FAIL: {handback['summary']}" != row["outcome"]):
            raise ValueError("FAILURE_ATTEMPT_BINDING_MISMATCH")
        if legacy_web:
            checks = handback.get("verification")
            check = checks[0] if isinstance(checks, list) and len(checks) == 1 else None
            output = check.get("output_tail") if isinstance(check, dict) else None
            command = check.get("command") if isinstance(check, dict) else None
            if not (
                head == base and isinstance(check, dict) and check.get("ok") is False
                and type(check.get("returncode")) is int and check["returncode"] == 4
                and isinstance(command, str) and command.startswith("python -m pytest ")
                and isinstance(output, str) and "ImportError while loading conftest" in output
                and "ModuleNotFoundError: No module named 'playwright'" in output
            ):
                return {"status": "NOT_APPLICABLE", "retry_authorized": False}
            category = "LEGACY_TEST_ENVIRONMENT_UNUSABLE"
            stage = "PYTEST_INITIALIZATION"
            symptom = {"code": "CONFTEST_MISSING_PLAYWRIGHT", "exit_code": 4}
        else:
            stage, symptom = _symptom(category, handback)
        if category == "INVALID_ADMITTED_PLAN" and (head != base or handback.get("changed_paths") != []):
            raise ValueError("FAILURE_PREBUILD_IDENTITY_MISMATCH")
        symptom_digest = (_digest(_canonical([repo, stage, category, symptom]))
                          if symptom is not None else None)
        # Digests bind records, not signatures. Missing context remains null.
        release = _sha(packet.get("release_sha"))
        dependency = _dependency_digest(packet.get("dependency_context_sha256"))
        return {
            "status": "OBSERVED_FAILURE_CONTEXT", "failure_category": category,
            "stage": stage, "lineage": lineage_base(row["item_id"]),
            "base_sha": base, "head_sha": head, "packet_sha256": packet_digest,
            "handback_sha256": handback_digest,
            "symptom": symptom, "symptom_fingerprint": symptom_digest,
            "release_sha": release, "dependency_context_sha256": dependency,
            "context_complete": False,
            "fingerprint_scope": "OBSERVED_SYMPTOM_NOT_ROOT_CAUSE",
            "retry_authorized": False,
        }
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return {"status": "UNVERIFIED_FAILURE_CONTEXT", "failure_category": category,
                "retry_authorized": False}
