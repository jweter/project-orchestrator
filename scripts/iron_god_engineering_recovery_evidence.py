"""Read-only proof that a previously rejected literal plan now validates.

Produces diagnostic evidence, not a new grant, dispatch, or reset of attempts.
Does not execute the product code or contact a model or GitHub.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _path in (str(ROOT / "src"), str(ROOT)):
    if _path in sys.path:
        sys.path.remove(_path)
    sys.path.insert(0, _path)

from scripts import iron_god_product_worker as worker  # noqa: E402

SHA = re.compile(r"[0-9a-f]{40}")
PACKET = re.compile(r"PRODUCT-[A-Z0-9-]+-\d{8}T\d{6}Z")
FAILURE = re.compile(r"BACKLOG_SLICE_INVALID: PLAN_EXAMPLES_INSUFFICIENT: ([0-9]+) usable")


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _read(path: Path) -> tuple[dict, str]:
    if path.stat().st_size > 2_000_000:
        raise ValueError("RECOVERY_RECORD_TOO_LARGE")
    raw = path.read_bytes()
    row = json.loads(raw)
    if not isinstance(row, dict):
        raise ValueError("RECOVERY_RECORD_INVALID")
    return row, _digest(raw)


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "--no-replace-objects", "-C", str(root), *args],
                                   text=True, timeout=30).strip()


def _identity(call: str, expected: str) -> tuple[str, str]:
    return (ast.dump(ast.parse(call.strip(), mode="eval").body, include_attributes=False),
            ast.dump(ast.parse(expected, mode="eval").body, include_attributes=False))


def audit(packet_path: Path, handback_path: Path, tree: Path) -> dict:
    packet, packet_sha = _read(packet_path)
    handback, handback_sha = _read(handback_path)
    pid, repo, base = (packet.get(k) for k in ("packet_id", "repository", "base_sha"))
    failure = FAILURE.fullmatch(str(handback.get("summary") or ""))
    if (not isinstance(pid, str) or not PACKET.fullmatch(pid)
            or packet_path.name != pid+".json" or handback_path.name != pid+".json"
            or handback.get("packet_id") != pid or handback.get("repository") != repo
            or not isinstance(repo, str) or not re.fullmatch(r"jweter/[A-Za-z0-9_.-]+", repo)
            or not isinstance(base, str) or not SHA.fullmatch(base)
            or handback.get("head_sha") != base or handback.get("status") != "FAIL"
            or handback.get("changed_paths") != [] or failure is None or int(failure[1]) <= 8):
        raise ValueError("RECOVERY_NOT_EXACT_PREBUILD_DUPLICATE_CASE")
    if (_git(tree, "rev-parse", "HEAD") != base
            or _git(tree, "remote", "get-url", "origin").casefold().removesuffix(".git")
            != f"https://github.com/{repo}".casefold()
            or _git(tree, "status", "--porcelain", "--untracked-files=all")):
        raise ValueError("RECOVERY_PRODUCT_TREE_MISMATCH")
    sl = packet.get("slice")
    if (not isinstance(sl, dict) or sl.get("status") != "approved"
            or sl.get("assignee") != "iron-god" or type(sl.get("level")) is not int or sl["level"] != 1
            or sl.get("origin") != "roadmap-derived" or not isinstance(sl.get("id"), str)
            or not isinstance(sl.get("authorization"), dict)
            or sl["authorization"].get("exact_head") != base):
        raise ValueError("RECOVERY_ORIGINAL_SLICE_MISMATCH")
    plan = sl.get("build")
    if not isinstance(plan, dict) or not isinstance(plan.get("examples"), list):
        raise ValueError("RECOVERY_ORIGINAL_PLAN_MISSING")
    originals = plan["examples"]
    if len(originals) != int(failure[1]):
        raise ValueError("RECOVERY_ORIGINAL_EXAMPLE_COUNT_MISMATCH")
    # Do not credit a validator that merely drops malformed or contradictory
    # owner examples to fit the bound. Every original literal pair survives.
    pairs = set()
    for example in originals:
        if not isinstance(example, dict) or not isinstance(example.get("call"), str) or "expected" not in example:
            raise ValueError("RECOVERY_EXAMPLE_INVALID")
        pairs.add(_identity(example["call"], repr(example["expected"])))
    if not 3 <= len(pairs) <= 8 or len({p[0] for p in pairs}) != len(pairs):
        raise ValueError("RECOVERY_NOT_EQUIVALENT_DUPLICATES")
    validated = worker.validate_plan(plan, tree, base, packet)
    actual = {_identity(e["call"], e["expected"]) for e in validated["examples"]}
    if actual != pairs or len(validated["examples"]) != len(pairs):
        raise ValueError("RECOVERY_VALIDATION_DROPPED_OR_CHANGED_CASE")
    if validated["module_path"] != plan["module_path"]:
        raise ValueError("RECOVERY_VALIDATION_CHANGED_TARGET")
    validator_path = Path(worker.__file__).resolve()
    release = validator_path.parents[1]
    if _git(release, "status", "--porcelain", "--untracked-files=no"):
        raise ValueError("RECOVERY_VALIDATOR_TREE_DIRTY")
    revision = _git(release, "rev-parse", "HEAD")
    if not SHA.fullmatch(revision):
        raise ValueError("RECOVERY_VALIDATOR_REVISION_INVALID")
    if (_digest(packet_path.read_bytes()) != packet_sha or _digest(handback_path.read_bytes()) != handback_sha
            or _git(tree, "rev-parse", "HEAD") != base
            or _git(tree, "status", "--porcelain", "--untracked-files=all")):
        raise ValueError("RECOVERY_EVIDENCE_CHANGED")
    return {"schema_version": 1, "status": "ORIGINAL_PLAN_REVALIDATED_NOT_ADMITTED",
            "repository": repo, "packet_id": pid, "item_id": sl["id"], "base_sha": base,
            "packet_sha256": packet_sha, "handback_sha256": handback_sha,
            "validator_revision": revision, "validator_sha256": _digest(validator_path.read_bytes()),
            "original_examples": len(originals), "distinct_examples": len(pairs),
            "validated_plan_sha256": _digest(json.dumps(validated, sort_keys=True, separators=(",", ":")).encode()),
            "dispatch_authorized": False, "attempt_budget_reset": False,
            "current_remote_head_verified": False, "full_native_preflight_passed": False}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet", type=Path)
    parser.add_argument("handback", type=Path)
    parser.add_argument("tree", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.packet, args.handback, args.tree), indent=2))


if __name__ == "__main__":
    main()
