"""Prove a held Level-1 duplicate-plan lineage is ready for recovery consideration.

Read all original attempts, current exact-head graph and admitted plan. Restore
any missing exact graph oracle in the proposed plan, never discard a distinct
original case. No execution grant, ledger change, budget reset, or model call.
"""
from __future__ import annotations

import argparse
import ast
import copy
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _path in (str(ROOT / "src"), str(ROOT)):
    if _path in sys.path:
        sys.path.remove(_path)
    sys.path.insert(0, _path)

from project_orchestrator import iron_god_backlog as backlog  # noqa: E402
from project_orchestrator import iron_god_local_drafter as drafter  # noqa: E402
from project_orchestrator import iron_god_roadmap_refill as refill  # noqa: E402
from project_orchestrator.iron_god_offload_eligibility import _attempt  # noqa: E402
from scripts import iron_god_engineering_recovery_evidence as original  # noqa: E402
from scripts import iron_god_product_worker as worker  # noqa: E402

MAX_LINEAGE_PACKETS = 64


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def _pair(call: str, expected: str) -> tuple[str, str]:
    # R1 supplies shared syntax identity once its independent PR lands.
    return (ast.dump(ast.parse(call.strip(), mode="eval").body, include_attributes=False),
            ast.dump(ast.parse(expected, mode="eval").body, include_attributes=False))


def _pairs(rows: list[dict]) -> set[tuple[str, str]]:
    return {_pair(row["call"], repr(row["expected"])) for row in rows}


def _remote_main(tree: Path) -> str:
    rows = original._git(tree, "ls-remote", "--exit-code", "origin", "refs/heads/main").splitlines()
    if len(rows) != 1:
        raise ValueError("RECOVERY_REMOTE_MAIN_UNVERIFIED")
    sha, sep, ref = rows[0].partition("\t")
    if not sep or ref != "refs/heads/main" or not original.SHA.fullmatch(sha):
        raise ValueError("RECOVERY_REMOTE_MAIN_UNVERIFIED")
    return sha


def _graph(tree: Path, base: str, repo: str, item: dict, items: list[dict], state: dict) -> tuple[dict, dict]:
    auth = item["authorization"]
    path = auth["authority"]
    control = json.loads(original._git(tree, "show", f"{base}:engineering/control-plane.json"))
    if (not isinstance(path, str) or not re.fullmatch(r"engineering/[A-Za-z0-9_.-]+\.json", path)
            or control.get("capability_graph") != path or path not in control.get("authoritative_documents", [])):
        raise ValueError("RECOVERY_GRAPH_NOT_AUTHORITATIVE")
    graph = json.loads(original._git(tree, "show", f"{base}:{path}"))
    if graph.get("repository") != repo:
        raise ValueError("RECOVERY_GRAPH_REPOSITORY_MISMATCH")
    derived = refill.derive(repo, base, graph, path, items=items, state=state)
    held = [row for row in derived["direction_required"] if row.get("id") == item["id"]
            and row.get("reason") == "ENGINEERING_RECOVERY_REQUIRED"]
    if len(held) != 1:
        raise ValueError("RECOVERY_NOT_CURRENT_GRAPH_FRONTIER")
    rows = [s for cap in graph["capabilities"] if cap["id"] == auth["capability"]
            for s in cap["slices"] if s["id"] == auth["slice"]]
    if (len(rows) != 1 or rows[0].get("state") != "PLANNED"
            or type(rows[0].get("capability_level")) is not int or rows[0]["capability_level"] != 1
            or item["roadmap_ref"] != f"{path}#{auth['capability']}/{auth['slice']}"):
        raise ValueError("RECOVERY_GRAPH_SLICE_MISMATCH")
    return graph, rows[0]


def _lineage(state: dict, ident: str) -> dict:
    base = backlog.lineage_base(ident)
    return {key: row for key, row in state["items"].items() if backlog.lineage_base(key) == base}


def verify(lane_root: Path, tree: Path, ident: str) -> dict:
    lane_root = lane_root.resolve()
    state = backlog.load_state(lane_root)
    items = refill.admitted_items(lane_root)
    chain = refill.revisions(backlog.lineage_base(ident), items)
    if not chain or chain[-1]["id"] != ident:
        raise ValueError("RECOVERY_NOT_LATEST_ADMITTED_ITEM")
    item = chain[-1]
    repo = item["repository"]
    auth = item.get("authorization") or {}
    base = auth.get("exact_head")
    if (not isinstance(base, str) or not original.SHA.fullmatch(base)
            or item.get("status") != "approved" or item.get("assignee") != backlog.AGENT_ID
            or item.get("level") != 1 or auth.get("route") != "LOCAL"
            or auth.get("declared_capability_level") != 1
            or original._git(tree, "rev-parse", "HEAD") != base or _remote_main(tree) != base):
        raise ValueError("RECOVERY_CURRENT_EXACT_BASE_UNVERIFIED")
    history = _lineage(state, ident)
    if set(history) != {i["id"] for i in chain}:
        raise ValueError("RECOVERY_LINEAGE_HISTORY_INCOMPLETE")
    if (backlog.engineering_recovery_required(state, ident) or (None, 0))[0] != "INVALID_ADMITTED_PLAN":
        raise ValueError("RECOVERY_LINEAGE_NOT_INVALID_PLAN_HELD")
    if any(i.get("status") != "approved" or i.get("repository") != repo
           or i.get("assignee") != backlog.AGENT_ID or i.get("level") != 1
           or i.get("authorization") != auth for i in chain):
        raise ValueError("RECOVERY_LINEAGE_AUTHORITY_CHANGED")
    graph, declared = _graph(tree, base, repo, item, items, state)
    # Every attempt, not only the latest legacy evidence in each revision.
    proofs = []
    latest_packet = None
    seen = set()
    for revision in chain:
        row = history[revision["id"]]
        packets = row.get("packets")
        if (not isinstance(packets, list) or not packets or type(row.get("attempts")) is not int
                or row["attempts"] != len(packets)
                or backlog.engineering_failure_category(row.get("outcome")) != "INVALID_ADMITTED_PLAN"
                or any(not isinstance(pid, str) or not original.PACKET.fullmatch(pid) for pid in packets)):
            raise ValueError("RECOVERY_LINEAGE_NONPLAN_OR_UNVERIFIED_ATTEMPT")
        for pid in packets:
            if pid in seen or len(seen) >= MAX_LINEAGE_PACKETS:
                raise ValueError("RECOVERY_DUPLICATE_OR_UNBOUNDED_HISTORY")
            seen.add(pid)
            p = lane_root / "packets" / (pid+".json")
            h = lane_root / "handbacks" / (pid+".json")
            if p.resolve() != p or h.resolve() != h:
                raise ValueError("RECOVERY_RECORD_PATH_UNVERIFIED")
            packet, packet_sha = original._read(p)
            handback, handback_sha = original._read(h)
            sl = packet.get("slice") or {}
            db = _attempt(lane_root, pid)
            if (not db or db["item_id"] != revision["id"] or db["repository"] != repo
                    or db["base_sha"] != base or db["outcome"] != f"FAIL: {handback.get('summary')}"
                    or packet.get("repository") != repo or packet.get("base_sha") != base
                    or any(sl.get(key) != revision.get(key) for key in
                           ("id", "title", "roadmap_ref", "addresses", "why", "consumer", "level",
                            "build", "direct", "origin", "authorization", "status", "assignee"))):
                raise ValueError("RECOVERY_ATTEMPT_OR_ADMISSION_MISMATCH")
            proof = original.audit(p, h, tree)
            if proof["packet_sha256"] != packet_sha or proof["handback_sha256"] != handback_sha:
                raise ValueError("RECOVERY_RECORD_CHANGED")
            proofs.append(proof)
            latest_packet = packet
    if len(proofs) < backlog.ENGINEERING_FAILURE_CAP or latest_packet is None:
        raise ValueError("RECOVERY_INSUFFICIENT_HISTORY")
    plan = copy.deepcopy(item["build"])
    name = plan["function_name"]
    calls = dict(_pairs(plan["examples"]))
    if len(calls) != len(_pairs(plan["examples"])):
        raise ValueError("RECOVERY_ORIGINAL_CONTRADICTION")
    # Every verified historical revision contributes its distinct literal
    # cases. Different APIs or targets are not a compatible retry contract.
    for revision in chain:
        earlier = revision["build"]
        if (earlier["function_name"] != name or earlier["module_path"] != plan["module_path"]
                or set(revision["interfaces"]) != set(item["interfaces"])
                or set(revision["tests"]) != set(item["tests"])):
            raise ValueError("RECOVERY_HISTORICAL_TARGET_CHANGED")
        for example in earlier["examples"]:
            key, value = _pair(example["call"], repr(example["expected"]))
            if key in calls and calls[key] != value:
                raise ValueError("RECOVERY_HISTORICAL_ORACLE_CONTRADICTION")
            if key not in calls:
                calls[key] = value
                plan["examples"].append(copy.deepcopy(example))
    prior = set(calls.items())
    owner = drafter.roadmap_examples({"acceptance_examples": declared.get("acceptance_examples")})
    owner_name = drafter.owner_function_name({"acceptance_examples": declared.get("acceptance_examples")})
    if (len(owner) < 3 or owner_name not in (None, name)
            or len(owner) != len(declared["acceptance_examples"])):
        raise ValueError("RECOVERY_GRAPH_ORACLE_UNVERIFIED")
    added = 0
    for row in owner:
        restored = {**row, "call": row["call"].replace("{fn}", name, 1)}
        key, value = _pair(restored["call"], repr(restored["expected"]))
        if key in calls and calls[key] != value:
            raise ValueError("RECOVERY_GRAPH_ORACLE_CONTRADICTION")
        if key not in calls:
            calls[key] = value
            plan["examples"].append(restored)
            added += 1
    validated = worker.validate_plan(plan, tree, base, latest_packet)
    actual = {_pair(e["call"], e["expected"]) for e in validated["examples"]}
    if actual != set(calls.items()) or len(validated["examples"]) != len(actual):
        raise ValueError("RECOVERY_VALIDATOR_CHANGED_ORACLE")
    files = {validated["module_path"], validated["test_path"]}
    if (validated["module_path"] != item["build"]["module_path"]
            or files != set(item["interfaces"]) | set(item["tests"])
            or any(not refill._matches(path, declared["allowed_paths"])
                   or refill._matches(path, declared["forbidden_paths"]) for path in files)):
        raise ValueError("RECOVERY_SCOPE_CHANGED")
    # No reservation is made here. Recheck evidence and remote head before
    # returning the proposed contract to a future fenced consumer.
    if (_lineage(backlog.load_state(lane_root), ident) != history
            or refill.revisions(backlog.lineage_base(ident), refill.admitted_items(lane_root)) != chain
            or original._git(tree, "rev-parse", "HEAD") != base
            or original._git(tree, "status", "--porcelain", "--untracked-files=all")
            or _remote_main(tree) != base):
        raise ValueError("RECOVERY_CONTEXT_CHANGED")
    for proof in proofs:
        pid = proof["packet_id"]
        if (original._digest((lane_root/"packets"/(pid+".json")).read_bytes()) != proof["packet_sha256"]
                or original._digest((lane_root/"handbacks"/(pid+".json")).read_bytes()) != proof["handback_sha256"]):
            raise ValueError("RECOVERY_RECORD_CHANGED")
    return {"schema_version": 1, "status": "LINEAGE_PLAN_RECOVERY_CANDIDATE_ONLY",
            "repository": repo, "item_id": ident, "lineage": backlog.lineage_base(ident),
            "base_sha": base, "history_sha256": _digest(history),
            "graph_sha256": _digest(graph), "admitted_item_sha256": _digest(item),
            "attempt_count": len(proofs), "packet_proofs": proofs,
            "original_distinct_examples": len(prior), "restored_graph_examples": added,
            "candidate_distinct_examples": len(actual), "candidate_plan_sha256": _digest(validated),
            "candidate_plan": validated, "candidate_build": plan,
            "current_remote_head_verified": True,
            "dispatch_authorized": False, "attempt_budget_reset": False,
            "full_native_preflight_passed": False,
            "next_action": "FRESH_OWNER_LEASE_SCOPE_AND_ONE_SHOT_RESERVATION_REQUIRED"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lane_root", type=Path)
    parser.add_argument("tree", type=Path)
    parser.add_argument("item_id")
    args = parser.parse_args()
    try:
        report = verify(args.lane_root, args.tree, args.item_id)
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "RECOVERY_REFUSED", "reason": str(exc)[:300],
                          "dispatch_authorized": False}))
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
