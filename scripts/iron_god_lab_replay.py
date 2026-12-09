"""Small, repeatable Windows regression lab using existing test fixtures.

Run in a clean disposable checkout with dev dependencies already installed.
This is process-level test isolation, NOT a VM or security sandbox.
No production supervisor, real model invocation or real product delivery.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = (
    "tests/test_iron_god_example_contract.py",
    "tests/test_iron_god_recovery_reservation.py",
    "tests/test_iron_god_gdscript_scheduler.py",
    "tests/test_iron_god_product_lane.py::test_backlog_mode_builds_only_approved_items_exactly_as_written_and_links_the_pr_to_the_roadmap",
    "tests/test_iron_god_product_lane.py::test_a_backlog_item_waits_for_its_dependencies_and_stops_after_its_attempts",
    "tests/test_iron_god_product_lane.py::test_spawn_uncertainty_survives_supervisor_restart_without_duplicate_worker",
    "tests/test_iron_god_product_lane.py::test_orphaned_ledger_packet_blocks_replacement_when_active_record_missing",
    "tests/test_iron_god_product_lane.py::test_failed_ci_blocks_the_turn_and_never_merges",
)
MVE_TESTS = tuple(
    "tests/test_iron_god_product_lane.py::" + name for name in (
        "test_mve_one_exact_task_and_no_retry_or_fallback",
        "test_mve_exact_base_change_never_launches",
        "test_mve_unapproved_or_missing_target_never_falls_back",
        "test_mve_invalid_configuration_fails_closed",
        "test_mve_transport_history_prevents_retry_even_if_backlog_row_missing",
        "test_mve_harvests_previous_draft_before_new_dispatch",
        "test_mve_spent_target_still_harvests_prior_planning_jobs",
        "test_mve_harvests_godot_even_when_target_spent_and_dispatch_disabled",
    )
)
FAULT_TESTS = tuple(
    "tests/test_iron_god_product_lane.py::" + name for name in (
        "test_spawn_uncertainty_survives_supervisor_restart_without_duplicate_worker",
        "test_orphaned_ledger_packet_blocks_replacement_when_active_record_missing",
        "test_worker_without_authenticated_process_fingerprint_remains_uncertain",
        "test_failed_ci_blocks_the_turn_and_never_merges",
        "test_code_still_failing_its_generated_tests_after_one_repair_fails_fast",
        "test_failing_preflight_or_change_gates_never_publish",
        "test_a_malformed_model_reply_is_a_failed_plan_not_a_crash",
        "test_a_merge_failure_is_recorded_without_corrupting_the_backlog",
        "test_owner_revocation_and_commissioning_stop_dispatch_of_an_eligible_item_until_authority_returns",
        "test_unavailable_ci_observation_keeps_reservation_and_recovers",
        "test_unavailable_ci_observation_expires_without_extending_deadline",
    )
)
PROFILES = {"regression": (TESTS, None), "mve": (MVE_TESTS, 10),
            "faults": (FAULT_TESTS, 13)}
HOST_ENV = frozenset({"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC",
                      "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "OS",
                      "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432"})


def lab_environment(root: Path, scratch: Path, inherited: dict[str, str]) -> dict[str, str]:
    env = {k: v for k, v in inherited.items() if k.upper() in HOST_ENV}
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
        path = scratch / name.lower()
        path.mkdir()
        env[name] = str(path)
    env.update(PYTHONPATH=os.pathsep.join((str(root / "src"), str(root))),
               PYTHONUTF8="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="file",
               EXPONENTIAL_OLLAMA_LOCK_DIR=str(scratch / "ollama-locks"))
    return env


def result_counts(path: Path) -> dict[str, int]:
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    keys = ("tests", "failures", "errors", "skipped")
    if root.tag not in ("testsuite", "testsuites") or not suites:
        raise ValueError("LAB_REPLAY_INVALID_JUNIT")
    rows = []
    seen = set()
    for suite in suites:
        if any(key not in suite.attrib for key in keys):
            raise ValueError("LAB_REPLAY_INCOMPLETE_JUNIT")
        row = {key: int(suite.attrib[key]) for key in keys}
        if any(value < 0 for value in row.values()) or (
            row["failures"] + row["errors"] + row["skipped"] > row["tests"]
        ):
            raise ValueError("LAB_REPLAY_INVALID_JUNIT")
        cases = list(suite.findall("testcase"))
        observed = dict.fromkeys(keys, 0)
        observed["tests"] = len(cases)
        for case in cases:
            identity = (case.get("classname"), case.get("name"))
            if not all(identity) or identity in seen:
                raise ValueError("LAB_REPLAY_INVALID_TEST_IDENTITY")
            seen.add(identity)
            outcomes = [child.tag for child in case
                        if child.tag in ("failure", "error", "skipped")]
            if len(outcomes) > 1:
                raise ValueError("LAB_REPLAY_AMBIGUOUS_TEST_OUTCOME")
            if outcomes:
                observed[{"failure": "failures", "error": "errors",
                          "skipped": "skipped"}[outcomes[0]]] += 1
        if row != observed:
            raise ValueError("LAB_REPLAY_JUNIT_COUNT_MISMATCH")
        rows.append(row)
    return {key: sum(row[key] for row in rows) for key in keys}


def selected_cases_verified(path: Path, selectors: tuple[str, ...]) -> bool:
    """Every recorded case belongs to a selected module or function, and
    every selector contributes at least one case. Count checks remain separate.
    """
    expected = []
    for selector in selectors:
        file, _, function = selector.partition("::")
        module = file.removesuffix(".py").replace("/", ".")
        expected.append((module, function))
    seen = set()
    for case in ET.parse(path).getroot().iter("testcase"):
        module, name = case.get("classname", ""), case.get("name", "")
        matches = [i for i, (prefix, function) in enumerate(expected)
                   if (module == prefix or (not function and module.startswith(prefix + ".")))
                   and (not function or name == function or name.startswith(function + "["))]
        if len(matches) != 1:
            return False
        seen.add(matches[0])
    return seen == set(range(len(expected)))


def validate_candidate(profile: str, expected: str | None, revision: str) -> None:
    if profile not in PROFILES:
        raise ValueError("LAB_REPLAY_UNKNOWN_PROFILE")
    if PROFILES[profile][1] is not None and expected is None:
        raise ValueError("LAB_REPLAY_EXPECTED_REVISION_REQUIRED")
    if expected is not None and (not re.fullmatch(r"[0-9a-f]{40}", expected)
                                 or expected != revision):
        raise ValueError("LAB_REPLAY_REVISION_MISMATCH")


def evidence_passed(counts: dict[str, int], expected_count: int | None) -> bool:
    tests = counts.get("tests", 0)
    return (tests > 0 and (expected_count is None or tests == expected_count)
            and all(counts.get(k) == 0 for k in ("errors", "failures", "skipped")))


def replay(parent: Path, *, profile: str = "regression",
           expected_revision: str | None = None) -> tuple[dict, int]:
    if sys.platform != "win32":
        raise ValueError("LAB_REPLAY_WINDOWS_REQUIRED")
    parent = parent.resolve(strict=True)
    if not parent.is_dir() or parent.is_relative_to(ROOT):
        raise ValueError("LAB_REPLAY_SCRATCH_MUST_BE_OUTSIDE_CHECKOUT")
    if shutil.disk_usage(parent).free < 5 * 1024**3:
        raise ValueError("LAB_REPLAY_INSUFFICIENT_DISK")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(ROOT), *args],
                                       text=True, timeout=30).strip()
    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("LAB_REPLAY_CLEAN_DISPOSABLE_CHECKOUT_REQUIRED")
    revision = git("rev-parse", "HEAD")
    validate_candidate(profile, expected_revision, revision)
    tests, expected_count = PROFILES[profile]
    scratch = Path(tempfile.mkdtemp(prefix="iron-god-lab-", dir=parent))
    env = lab_environment(ROOT, scratch, dict(os.environ))
    report = scratch / "junit.xml"
    status = "FAILED_OR_UNVERIFIED"
    counts = {}
    code = 1
    try:
        run = subprocess.run([sys.executable, "-m", "pytest", "-q", *tests,
                              "--basetemp", str(scratch / "pytest"),
                              "--junitxml", str(report)],
                             cwd=ROOT, env=env, timeout=300)
        if report.is_file():
            counts = result_counts(report)
        if (run.returncode == 0 and evidence_passed(counts, expected_count)
                and selected_cases_verified(report, tests)
                and git("rev-parse", "HEAD") == revision
                and not git("status", "--porcelain", "--untracked-files=all")):
            status, code = "FIXTURE_REPLAY_PASSED", 0
    except (OSError, ValueError, ET.ParseError, subprocess.SubprocessError):
        pass
    receipt = {"status": status, "revision": revision, "counts": counts,
               "profile": profile, "expected_revision": expected_revision,
               "expected_test_count": expected_count, "test_selectors": list(tests),
               "scratch": str(scratch), "virtual_machine": False,
               "full_preflight_passed": False, "actual_delivery_verified": False}
    (scratch / "receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return receipt, code


QUALIFICATION_PROFILES = ("regression", "mve", "faults")


def qualification_evidence(receipt: dict, profile: str, revision: str,
                           expected_count: int) -> bool:
    return (receipt.get("status") == "FIXTURE_REPLAY_PASSED"
            and receipt.get("profile") == profile
            and receipt.get("revision") == revision
            and receipt.get("expected_revision") == revision
            and receipt.get("virtual_machine") is False
            and receipt.get("full_preflight_passed") is False
            and receipt.get("actual_delivery_verified") is False
            and receipt.get("test_selectors") == list(PROFILES[profile][0])
            and evidence_passed(receipt.get("counts", {}), expected_count))


def qualify(parent: Path, *, expected_revision: str | None,
            expected_regression_count: int | None) -> tuple[dict, int]:
    if expected_revision is None or not re.fullmatch(r"[0-9a-f]{40}", expected_revision):
        raise ValueError("LAB_QUALIFICATION_EXPECTED_REVISION_REQUIRED")
    if type(expected_regression_count) is not int or expected_regression_count <= 0:
        raise ValueError("LAB_QUALIFICATION_EXPECTED_REGRESSION_COUNT_REQUIRED")
    # The existing replay checks the clean checkout, actual revision and disk
    # before creating any per-profile scratch. Run serially, never in parallel.
    stages = []
    for profile in QUALIFICATION_PROFILES:
        expected_count = (expected_regression_count if profile == "regression"
                          else PROFILES[profile][1])
        try:
            receipt, code = replay(parent, profile=profile, expected_revision=expected_revision)
            passed = code == 0 and qualification_evidence(
                receipt, profile, expected_revision, expected_count)
            stages.append({"profile": profile, "passed": passed,
                           "expected_count": expected_count, "receipt": receipt})
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            stages.append({"profile": profile, "passed": False,
                           "expected_count": expected_count, "error": str(exc)})
            break
        if not passed:
            break
    complete = (len(stages) == len(QUALIFICATION_PROFILES)
                and all(stage["passed"] for stage in stages))
    result = {"status": "FIXTURE_QUALIFICATION_PASSED" if complete else "FAILED_OR_UNVERIFIED",
              "revision": expected_revision, "profile": "qualification",
              "required_profiles": list(QUALIFICATION_PROFILES), "stages": stages,
              "virtual_machine": False, "full_preflight_passed": False,
              "actual_delivery_verified": False}
    # Use the first replay's newly created scratch for the combined receipt;
    # refused admissions create no new state. Never write to production paths.
    first = stages[0].get("receipt", {})
    if first.get("scratch"):
        target = Path(first["scratch"]) / "qualification.json"
        target.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result, 0 if complete else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch-parent", type=Path, required=True)
    parser.add_argument("--profile", choices=(*PROFILES, "qualification"), default="regression")
    parser.add_argument("--expected-revision")
    parser.add_argument("--expected-regression-count", type=int)
    args = parser.parse_args()
    try:
        if args.profile == "qualification":
            receipt, code = qualify(args.scratch_parent, expected_revision=args.expected_revision,
                                    expected_regression_count=args.expected_regression_count)
        else:
            receipt, code = replay(args.scratch_parent, profile=args.profile,
                                   expected_revision=args.expected_revision)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"LAB_REPLAY_REFUSED: {exc}\n")
    print(json.dumps(receipt, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
