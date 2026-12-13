"""Classify a narrowly scoped failing pytest run, never an environment outage."""
from __future__ import annotations

import re


def targeted_failure(result: object, test: str) -> bool:
    if not isinstance(result, dict) or not isinstance(test, str) or not re.fullmatch(
            r"(?:[A-Za-z_][A-Za-z0-9_]*/)*test_[A-Za-z0-9_]+[.]py", test):
        return False
    command = result.get("command")
    tail = result.get("output_tail")
    return (isinstance(command, str) and command in {f"python -m pytest -q {test}", f"python -m pytest {test}"}
            and result.get("ok") is False and type(result.get("returncode")) is int
            and result["returncode"] == 1 and not result.get("environment_unusable")
            and not result.get("authority_revoked") and isinstance(tail, str)
            and re.search(r"(?m)^FAILED[ \t]+" + re.escape(test) + r"::", tail) is not None
            and (re.search(r"(?m)^E[ \t]+assert\b", tail) is not None or "AssertionError" in tail))


def test_path(packet: dict) -> str | None:
    spec = packet.get("slice") or {}
    direct = spec.get("direct")
    if isinstance(direct, dict) and direct.get("evidence_retry") is True and not spec.get("build"):
        test = direct.get("test_path")
        return test if packet.get("early_test_checkpoints") is True and packet.get("development_slot") and isinstance(test, str) else None
    tests = spec.get("tests")
    if (packet.get("early_test_checkpoints") is True and packet.get("development_slot")
            and spec.get("build") and not spec.get("direct") and isinstance(tests, list) and len(tests) == 1
            and isinstance(tests[0], str)):
        return tests[0]
    return None


def early_failure(packet: dict, handback: dict, head: str) -> bool:
    test = test_path(packet)
    evidence = handback.get("verification")
    return bool(test and handback.get("status") == "FAIL" and handback.get("summary") in {
        "SLICE_TESTS_FAILED", "CHECKPOINT_CONTINUATION_TESTS_FAILED"}
        and isinstance(evidence, list) and evidence and targeted_failure(evidence[-1], test)
        and evidence[-1].get("head_sha") == head and evidence[-1].get("checkpoint_stage") == "SLICE_TESTS")


def directed_scope_problem(worktree, original: str, packet: dict) -> str | None:
    """Independent scope proof for a directed checkpoint against its original base."""
    from . import iron_god_directed_edit as de
    from . import iron_god_product_lane as pl
    spec = (packet.get("slice") or {}).get("direct")
    if not spec:
        return None
    try:
        module, test = spec["module_path"], spec["test_path"]
        before = pl._git(worktree, "show", f"{original}:{module}")
        if before.returncode or not isinstance(spec.get("test_source"), str):
            return "DIRECTED_CHECKPOINT_BASE_UNVERIFIED"
        if (worktree / test).read_text(encoding="utf-8") != spec["test_source"]:
            return "DIRECTED_CHECKPOINT_ORACLE_CHANGED"
        if not de.verify_candidate(before.stdout, (worktree / module).read_text(encoding="utf-8"),
                                   spec["targets"], add=spec.get("add", [])):
            return "DIRECTED_CHECKPOINT_UNIT_SCOPE_CHANGED"
        return None
    except (OSError, ValueError, TypeError, KeyError):
        return "DIRECTED_CHECKPOINT_SCOPE_UNVERIFIED"
