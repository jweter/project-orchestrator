"""Small, repeatable Windows regression lab using existing test fixtures.

Run in a clean disposable checkout with dev dependencies already installed.
This is process-level test isolation, NOT a VM or security sandbox.
No production supervisor, real model invocation or real product delivery.
"""
from __future__ import annotations

import argparse
import json
import os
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
    return {key: sum(int(s.attrib.get(key, "0")) for s in suites)
            for key in ("tests", "failures", "errors", "skipped")}


def replay(parent: Path) -> tuple[dict, int]:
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
    scratch = Path(tempfile.mkdtemp(prefix="iron-god-lab-", dir=parent))
    env = lab_environment(ROOT, scratch, dict(os.environ))
    report = scratch / "junit.xml"
    status = "FAILED_OR_UNVERIFIED"
    counts = {}
    code = 1
    try:
        run = subprocess.run([sys.executable, "-m", "pytest", "-q", *TESTS,
                              "--basetemp", str(scratch / "pytest"),
                              "--junitxml", str(report)],
                             cwd=ROOT, env=env, timeout=300)
        if report.is_file():
            counts = result_counts(report)
        if (run.returncode == 0 and counts.get("tests", 0) > 0
                and all(counts.get(k) == 0 for k in ("errors", "failures", "skipped"))
                and git("rev-parse", "HEAD") == revision
                and not git("status", "--porcelain", "--untracked-files=all")):
            status, code = "FIXTURE_REPLAY_PASSED", 0
    except (OSError, ValueError, ET.ParseError, subprocess.SubprocessError):
        pass
    receipt = {"status": status, "revision": revision, "counts": counts,
               "scratch": str(scratch), "virtual_machine": False,
               "full_preflight_passed": False, "actual_delivery_verified": False}
    (scratch / "receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return receipt, code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch-parent", type=Path, required=True)
    args = parser.parse_args()
    try:
        receipt, code = replay(args.scratch_parent)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"LAB_REPLAY_REFUSED: {exc}\n")
    print(json.dumps(receipt, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
