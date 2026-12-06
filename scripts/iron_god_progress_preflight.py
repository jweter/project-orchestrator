"""Run a repository's native preflight for a roadmap-progress commit, in its own process (issue #594).

The lane must never run a heavy preflight inside the supervisor turn (the heartbeat would stall), so the progress
writer spawns this runner exactly like a product worker: same persistent per-repository environment, same
supervised runtime, same release-bound execution authority check. It writes one JSON result bound to the exact
commit it verified; the writer publishes only if that result is ``ok`` for the commit it prepared.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

PREFLIGHT_TIMEOUT_S = 7200
EVIDENCE_LIMIT = 1500
FAILURE_MARKER = re.compile(r"Traceback|: error:|(?<![A-Za-z])(?:FAILED|FAIL|ERROR)(?![A-Za-z])")


def evidence_of(text: str, limit: int = EVIDENCE_LIMIT) -> str:
    """Keep the FIRST failure in a long preflight output, not just its tail.

    The tail of a long run is usually the summary line, which hides the check that actually failed. When the output
    fits, it is kept whole. Otherwise the text from the first failure marker is kept (about two thirds of the budget),
    then a short omitted-marker, then the very end (the summary). Nothing is invented: both parts are verbatim slices.
    """
    text = str(text or "")
    if len(text) <= limit:
        return text
    tail_budget = limit // 3
    head_budget = limit - tail_budget
    found = FAILURE_MARKER.search(text[: max(0, len(text) - tail_budget)])
    if found is None:
        return text[-limit:]
    start = max(0, found.start() - 80)
    head = text[start : start + head_budget]
    omitted = len(text) - len(head) - start - tail_budget
    if omitted <= 0:
        return text[-limit:]
    return f"{head}\n[... {omitted} characters omitted ...]\n{text[-tail_budget:]}"


ROOT =Path(__file__).resolve().parents[1]


def head_of(worktree: Path) -> str:
    out = subprocess.run(["git", "-C", str(worktree), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    return out.stdout.strip()


def run(worktree: Path, result_path: Path, *, preflight: Callable[[Path, Callable[[], None], int], dict[str, Any]],
        authority: Callable[[], bool], head: Callable[[Path], str] = head_of,
        launch_id: str | None = None, expected_head: str | None = None) -> dict[str, Any]:
    """Verify ``worktree`` and write the result; a revoked authority or any error is a failed result, never a pass."""

    def check() -> None:
        if not authority():
            raise RuntimeError("EXECUTION_AUTHORITY_REVOKED")

    commit = head(worktree)
    try:
        check()
        if expected_head is not None and commit != expected_head:
            raise RuntimeError("PREFLIGHT_LAUNCH_HEAD_MISMATCH")
        outcome = preflight(worktree, check, PREFLIGHT_TIMEOUT_S)
        check()
        # A baseline-equivalent failure is not a green native preflight for
        # a graph progress commit. Do not coerce truthy values or accept a
        # nonzero/missing return code.
        rc = outcome.get("returncode")
        strict = (outcome.get("ok") is True and type(rc) is int and rc == 0
                  and not outcome.get("baseline_match"))
        result = {"ok": strict, "returncode": rc,
                  "output_tail": evidence_of(outcome.get("failure_diagnostic") or outcome.get("output_tail", ""))}
        if not strict and outcome.get("ok") is True:
            result["output_tail"] = evidence_of("NATIVE_PREFLIGHT_NOT_STRICTLY_GREEN: " + result["output_tail"])
        if not strict and outcome.get("environment") == "DEPENDENCY_BLOCKED":
            result["environment"] = "DEPENDENCY_BLOCKED"
    except Exception as exc:  # a failed run must be recorded, not raised into a silent hang
        result = {"ok": False, "returncode": None, "output_tail": f"{type(exc).__name__}: {str(exc)[:600]}"}
    if head(worktree) != commit:
        result.update(ok=False, output_tail="HEAD MOVED DURING VERIFICATION")
        result.pop("environment", None)
    if not re.fullmatch(r"[0-9a-f]{40}", commit) or commit == "0"*40:
        result.update(ok=False, output_tail="PREFLIGHT_HEAD_UNVERIFIED")
        result.pop("environment", None)
    result.update(schema_version=2, head=commit, finished_at=datetime.now(UTC).isoformat())
    if launch_id is not None:
        # Last operation after the native preflight and its cleanup. This
        # receipt is the handoff, not a heartbeat or a claim of process death.
        result.update(launch_id=launch_id, terminal=True)
    result_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = result_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, indent=2), encoding="utf-8")
    os.replace(tmp, result_path)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Native preflight for a roadmap-progress commit.")
    parser.add_argument("--worktree", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    args = parser.parse_args(argv)
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str(ROOT))
    from project_orchestrator.execution_authority import evaluate_execution_authority

    spec = importlib.util.spec_from_file_location("iron_god_product_worker", ROOT / "scripts" / "iron_god_product_worker.py")
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    release = os.environ.get("IRON_GOD_ACCEPTED_SHA")

    def authority() -> bool:
        try:
            return evaluate_execution_authority(release_sha=release).permitted is True
        except Exception:
            return False

    intent = json.loads(args.result.with_suffix(".launch.json").read_text(encoding="utf-8"))
    if (not isinstance(intent, dict) or not isinstance(intent.get("launch_id"), str)
            or not re.fullmatch(r"[0-9a-f]{32}", intent["launch_id"])
            or not isinstance(intent.get("head"), str) or not re.fullmatch(r"[0-9a-f]{40}", intent["head"])
            or intent.get("worktree") != str(args.worktree.resolve())):
        raise RuntimeError("PREFLIGHT_LAUNCH_INTENT_INVALID")
    run(args.worktree, args.result, preflight=worker.production_preflight, authority=authority,
        launch_id=intent["launch_id"], expected_head=intent["head"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
