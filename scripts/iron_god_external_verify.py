"""Native verifier for one changed-head reservation, launched by the product lane.

No product edits, push, merge, new authority, or reservation release.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT / "src"), str(ROOT)):
    if entry in sys.path:
        sys.path.remove(entry)
    sys.path.insert(0, entry)

from project_orchestrator import iron_god_external_acceptance as acceptance  # noqa: E402
from project_orchestrator import iron_god_product_lane as product  # noqa: E402
from project_orchestrator import iron_god_owner_control as owner  # noqa: E402
from project_orchestrator import iron_god_backlog as backlog  # noqa: E402
from project_orchestrator.iron_god_canon_lane import load_policy  # noqa: E402
from project_orchestrator.execution_authority import evaluate_execution_authority  # noqa: E402
from project_orchestrator.execution_runtime import NativeWindowsRuntime, RuntimeRequest  # noqa: E402
from project_orchestrator.runtime_leases import RuntimeLeasePool, DEFAULT_RUNTIME_CAPACITIES  # noqa: E402
from project_orchestrator.state_io import atomic_json  # noqa: E402
from scripts import iron_god_product_worker as worker  # noqa: E402


def run(state_root: Path, packet_id: str, lease_state: Path, lease_id: str, release: str, *,
        root: Path = ROOT) -> dict:
    lane = product.ProductLane(state_root)
    path = acceptance.receipt_path(lane, packet_id)
    pin = lane._json(state_root / "supervisor-pinned-release.json", {})
    if (pin.get("enabled") is not True or pin.get("accepted_sha") != release
            or Path(str(pin.get("accepted_repo") or "")).resolve() != root.resolve()
            or product._git(root, "rev-parse", "HEAD").stdout.strip() != release):
        raise RuntimeError("VERIFIER_RELEASE_NOT_PINNED")
    pool = RuntimeLeasePool(DEFAULT_RUNTIME_CAPACITIES, lease_state)
    item = lane.publications()["items"].get(packet_id, {})
    job = item.get("external_native_job") or {}
    if (job.get("lease_id") != lease_id or job.get("release_sha") != release
            or job.get("state") not in {"LAUNCH_UNCONFIRMED", "RUNNING"}):
        raise RuntimeError("VERIFIER_JOB_FENCE_MISMATCH")
    initial = evaluate_execution_authority(owner.control_root(state_root), release_sha=release)
    def check():
        fresh = evaluate_execution_authority(owner.control_root(state_root), release_sha=release)
        if (initial.permitted is not True or fresh.permitted is not True
                or type(initial.generation) is not int or fresh.generation != initial.generation
                or not initial.supervisor_instance_id
                or initial.generation != job.get("owner_generation")
                or initial.supervisor_instance_id != job.get("supervisor_instance_id")
                or fresh.supervisor_instance_id != initial.supervisor_instance_id):
            raise RuntimeError("EXECUTION_AUTHORITY_REVOKED")
        pool.assert_fence(product.WORKER_LEASE_ID, lease_id)

    check()
    packet = lane._json(lane.packets / f"{packet_id}.json", {})
    handback = lane._json(lane.handbacks / f"{packet_id}.json", {})
    repo = item.get("repository")
    observed = item.get("external_merge_observed") or {}
    config = product.rotation_config(load_policy(root))
    if (not config or repo not in product.product_repositories(root, config)
            or item.get("state") != "BLOCKED" or item.get("reason") != backlog.EXTERNAL_MERGE_REVALIDATION_REQUIRED
            or observed.get("head_sha") == item.get("head_sha")
            or not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha)
                       and sha != "0"*40 for sha in (observed.get("head_sha"), observed.get("merge_sha"),
                                                     packet.get("base_sha")))):
        raise RuntimeError("VERIFIER_TARGET_NOT_AUTHORIZED")
    if acceptance.binding(packet, handback, item) != job.get("input_sha256"):
        raise RuntimeError("VERIFIER_INPUT_CHANGED")
    current = product.remote_main_head(repo)
    if current != job.get("current_main_sha") or not re.fullmatch(r"[0-9a-f]{40}", current):
        raise RuntimeError("VERIFIER_MAIN_MOVED")
    # The clone and dependencies are not placed in the excluded test-temp root.
    parent = lane.workspaces / "external-acceptance"
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="native-", dir=parent) as folder:
        scratch = Path(folder)
        checkout = scratch / "repo"
        def git(*argv: str):
            check()
            result = NativeWindowsRuntime().execute_supervised(
                RuntimeRequest(("git", *argv), scratch, os.environ.copy(), 1800), check, interval=2.0)
            if result.returncode != 0:
                raise RuntimeError("VERIFIER_GIT_FAILED: " + str(result.stderr or "")[-300:])
            check()
        git("clone", "--no-checkout", "--filter=blob:none", f"https://github.com/{repo}.git", str(checkout))
        git("-C", str(checkout), "fetch", "--no-tags", "origin",
            observed["head_sha"], observed["merge_sha"], packet["base_sha"], current)
        git("-C", str(checkout), "checkout", "--detach", current)
        result = acceptance.verify_native(
            checkout, scratch, packet, handback, item, main_head=product.remote_main_head,
            check=check, targeted=worker.repository_test, preflight=worker.production_preflight)
        check()
        latest = lane.publications()["items"].get(packet_id, {})
        if (acceptance.binding(packet, handback, latest) != job["input_sha256"]
                or (latest.get("external_native_job") or {}).get("lease_id") != lease_id):
            raise RuntimeError("VERIFIER_JOB_CHANGED")
        receipt = acceptance.make_receipt(
            result, packet, handback, item, release_sha=release, generation=initial.generation,
            supervisor_id=initial.supervisor_instance_id, now=datetime.now(UTC).isoformat())
        receipt["job_lease_id"] = lease_id
        atomic_json(path, receipt)
        return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-root", type=Path, required=True)
    parser.add_argument("--packet-id", required=True)
    parser.add_argument("--lease-state", type=Path, required=True)
    parser.add_argument("--lease-id", required=True)
    args = parser.parse_args()
    try:
        result = run(args.state_root, args.packet_id, args.lease_state, args.lease_id,
                     os.environ.get("IRON_GOD_ACCEPTED_SHA", ""))
        print(json.dumps(result, sort_keys=True))
        return 0
    except acceptance.NativeCheckRefused as exc:
        # Failure-only observation in the existing job log. No success receipt,
        # reservation release, retry permission, or change to owner authority.
        print(json.dumps({"status": "EXTERNAL_NATIVE_VERIFICATION_FAILED",
                          "diagnostic": exc.diagnostic}, sort_keys=True))
        return 1
    except Exception as exc:
        print(f"EXTERNAL_NATIVE_VERIFICATION_FAILED: {type(exc).__name__}: {str(exc)[:500]}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
