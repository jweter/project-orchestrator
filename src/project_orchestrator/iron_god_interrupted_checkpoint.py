"""Recover scoped progress after a confirmed worker dies without a handback.

No worker result is fabricated: the resident records an interrupted candidate,
not a failed test or accepted implementation. Never modify the original index,
branch or files. Reuse the existing checkpoint pin and publication ledgers.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from . import iron_god_product_slots as slots
from .iron_god_failed_source import read_candidate_sources, source_fingerprint

OUTCOME = "ENVIRONMENT_FAILURE: WORKER_EXITED_WITHOUT_HANDBACK"
SUMMARY = "WORKER_EXITED_WITHOUT_HANDBACK"


def identity(lane, packet: dict, active: dict) -> dict | None:
    from . import iron_god_product_lane as pl
    spec = packet.get("slice") or {}
    direct, build = spec.get("direct"), spec.get("build")
    tests = [direct.get("test_path")] if isinstance(direct, dict) else spec.get("tests")
    contract = direct or build
    module = contract.get("module_path") if isinstance(contract, dict) else None
    if (packet.get("interrupted_checkpoints") is not True or packet.get("repair")
            or bool(direct) == bool(build) or (direct and direct.get("evidence_retry") is not True)
            or not isinstance(module, str) or not isinstance(tests, list) or len(tests) != 1
            or not all(isinstance(p, str) and re.fullmatch(r"(?:[A-Za-z_][A-Za-z0-9_]*/)*[A-Za-z_][A-Za-z0-9_]*[.]py", p)
                       for p in (module, tests[0]))
            or module == tests[0] or not Path(tests[0]).name.startswith("test_")
            or active.get("development_slot") is not True or active.get("launch_state") != "SPAWN_CONFIRMED"
            or not pl.confirmed_worker_identity(active.get("worker")) or slots.worker_reservation(lane.root, packet) != active
            or spec.get("id") != active.get("task_id") or not spec.get("id")):
        return None
    pid = slots.packet_key(packet["packet_id"])
    paths = sorted((module, tests[0]))
    if (set(paths) != set(active["reserved_paths"]) or Path(packet["worktree"]).resolve() != (lane.worktrees / pid).resolve()
            or not all(pl.under(p, packet["paths"]) and not pl.under(p, [*packet["planning"]["forbidden_paths"],
                                                                    *packet.get("avoid_paths", [])]) for p in paths)):
        return None
    criteria = packet["planning"]["acceptance_criteria"]
    if not isinstance(criteria, list) or not criteria or not all(isinstance(c, str) and c for c in criteria):
        return None
    context = packet.get("continuation")
    if context is not None:
        if not isinstance(context, dict) or context.get("head_sha") != packet["base_sha"]:
            return None
        original = context.get("original_base_sha")
        checkpoint_id = slots.packet_key(context["checkpoint_packet_id"])
        pub = lane.publications()["items"].get(checkpoint_id, {})
        if (not isinstance(original, str) or not re.fullmatch(r"[0-9a-f]{40}", original)
                or pub.get("resume_packet") != pid or pub.get("head_sha") != context["head_sha"]
                or pub.get("pr") != context["pr"] or pub.get("slice_id") != spec["id"]
                or pub.get("repository") != packet["repository"]
                or pub.get("state") not in {"CHECKPOINT_RESUMING", "CHECKPOINT_UPDATE_PENDING"}):
            return None
        original_packet = json.loads((lane.packets / (checkpoint_id + ".json")).read_text(encoding="utf-8"))
        if original_packet.get("base_sha") != original or original_packet.get("slice") != spec:
            return None
    return {**({"continuation": context} if context else {}),
            "schema_version": 1, "kind": "INCOMPLETE_IMPLEMENTATION", "packet_id": pid,
            "repository": packet["repository"], "slice_id": spec["id"], "roadmap_ref": spec["roadmap_ref"],
            "base_sha": packet["base_sha"], "branch": packet["branch"], "lease_id": active["lease_id"],
            "worker": active["worker"], "reserved_paths": active["reserved_paths"], "remaining_criteria": criteria,
            "failure_stage": "INTERRUPTED", "failure_returncode": None, "preflight_returncode": None,
            "preflight_passed": False, "completion_verified": False, "published": False,
            "ref": f"refs/iron-god/checkpoints/{pid.lower()}",
            "handback": f"local://iron-god-products/{pid}/interrupted-checkpoint"}


def _git_index(tree: Path, index: Path, *args: str, date: str) -> str:
    env = {**os.environ, "GIT_INDEX_FILE": str(index), "GIT_AUTHOR_NAME": "Iron God Interrupted Recovery",
           "GIT_AUTHOR_EMAIL": "iron-god-product@localhost", "GIT_COMMITTER_NAME": "Iron God Interrupted Recovery",
           "GIT_COMMITTER_EMAIL": "iron-god-product@localhost", "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    result = subprocess.run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8",
                            errors="replace", env=env, check=False, timeout=120)
    if result.returncode:
        raise ValueError("INTERRUPTED_SNAPSHOT_GIT_FAILED: " + result.stderr[-220:])
    return result.stdout.strip()


def preserve(lane, packet: dict, active: dict, *, gates: Callable, authorized: Callable, dead: Callable) -> dict | None:
    from . import iron_god_product_lane as pl
    from scripts.iron_god_product_worker import PlanRejected, render_tests, validate_plan

    row = identity(lane, packet, active)
    if row is None:
        return None
    def fence() -> bool:
        return (dead(active["worker"]) == "DEAD" and slots.same_authority(authorized(), active["slot_proof"])
                and slots.worker_reservation(lane.root, packet) == active)
    if not fence():
        return None
    pid, base = row["packet_id"], row["base_sha"]
    clone, tree = lane.clone(row["repository"]), Path(packet["worktree"])
    paths = set(row["reserved_paths"])
    context = row.get("continuation")
    original_base = context["original_base_sha"] if context else base
    spec = packet["slice"]
    direct = spec.get("direct")
    module, test = ((direct["module_path"], direct["test_path"]) if direct else
                    (spec["build"]["module_path"], spec["tests"][0]))
    from .iron_god_checkpoint_evidence import directed_scope_problem
    if direct and directed_scope_problem(tree, original_base, packet):
        return None
    delta = {module} if context else paths
    if context and (pl._git(clone, "merge-base", "--is-ancestor", original_base, base).returncode
                    or set(pl.changed_between(clone, original_base, base)) != paths):
        return None
    def observed() -> tuple[str, dict[str, bytes]] | None:
        common = pl._git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")
        expected = pl._git(clone, "rev-parse", "--path-format=absolute", "--git-common-dir")
        branch = pl._git(tree, "symbolic-ref", "HEAD")
        current = pl._git(tree, "rev-parse", "HEAD")
        if (common.returncode or expected.returncode or Path(common.stdout.strip()).resolve() != Path(expected.stdout.strip()).resolve()
                or branch.returncode or branch.stdout.strip() != "refs/heads/" + row["branch"] or current.returncode):
            return None
        head = current.stdout.strip()
        if pl._git(clone, "merge-base", "--is-ancestor", base, head).returncode:
            return None
        if active.get("verification_head") not in {None, head}:
            return None
        changed = set()
        for args in (("diff", "--no-renames", "--name-only", "-z", base, head),
                     ("diff", "--no-renames", "--name-only", "-z", "--cached", head),
                     ("diff", "--no-renames", "--name-only", "-z"),
                     ("ls-files", "--others", "--exclude-standard", "-z")):
            result = pl._git(tree, *args)
            if result.returncode:
                return None
            changed.update(p for p in result.stdout.split("\0") if p)
        if changed != delta:
            return None
        # Do not snapshot symlink/junction targets or files outside the exact worker tree.
        for path in paths:
            node = tree / path
            if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)() for p in [node, *node.parents]
                   if p != tree.parent and p.is_relative_to(tree)):
                return None
            if not node.is_file() or node.stat().st_size > 256_000:
                return None
        sources = read_candidate_sources(tree, sorted(paths))
        return head, sources

    initial = observed()
    if initial is None:
        return None
    parent, sources = initial
    try:
        if direct:
            plan = {"module_path": module, "test_path": test}
            oracle = direct["test_source"]
        elif context:
            inherited = pl._git(clone, "show", f"{base}:{test}")
            if inherited.returncode:
                return None
            oracle = inherited.stdout
            plan = {"module_path": module, "test_path": test}
        else:
            plan = validate_plan(packet["slice"]["build"], tree, base, packet)
            oracle = render_tests(plan)
        if (set(paths) != {plan["module_path"], plan["test_path"]}
                or sources[plan["test_path"]].decode("utf-8").replace("\r\n", "\n") != oracle
                or not sources[plan["module_path"]].strip()):
            return None
    except (OSError, ValueError, TypeError, KeyError, PlanRejected):
        return None
    if not fence():
        return None
    # An isolated index captures the dirty bytes without changing the worker's index or branch.
    lane.reports.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="interrupted-index-", dir=lane.reports) as tmp:
        index = Path(tmp) / "index"
        date = active["dispatched_at_utc"]
        _git_index(tree, index, "read-tree", parent, date=date)
        _git_index(tree, index, "add", "--", *sorted(delta), date=date)
        staged_tree = _git_index(tree, index, "write-tree", date=date)
        parent_tree = pl._git(clone, "rev-parse", parent + "^{tree}")
        if parent_tree.returncode or not fence() or observed() != initial:
            return None
        head = parent if parent_tree.stdout.strip() == staged_tree else _git_index(
            tree, index, "commit-tree", staged_tree, "-p", parent, "-m", f"iron-god: interrupted checkpoint ({pid})", date=date)
    if head == base or not re.fullmatch(r"[0-9a-f]{40}", head):
        return None
    def verify(ws: Path, original: str, changed: list[str]) -> str | None:
        if (set(changed) != paths or (ws / plan["test_path"]).read_text(encoding="utf-8") != oracle
                or (ws / plan["module_path"]).read_text(encoding="utf-8") !=
                sources[plan["module_path"]].decode("utf-8").replace("\r\n", "\n")):
            return "INTERRUPTED_CHECKPOINT_SCOPE_OR_ORACLE_CHANGED"
        return directed_scope_problem(ws, original, packet) or gates(ws, original, changed)
    if context and (set(pl.changed_between(clone, base, head)) != delta
                    or pl._git(clone, "merge-base", "--is-ancestor", base, head).returncode):
        return None
    passed, checks = pl.supervisor_recheck(lane, {**packet, "base_sha": original_base}, head, verify)
    if not passed or not fence() or observed() != initial:
        return None
    row.update(head_sha=head, interrupted_parent_sha=parent, source_fingerprint=source_fingerprint(sources),
               failed_source_fingerprint=None, liveness="DEAD", scope_checks=checks)
    path = pl._checkpoint_path(lane, pid)
    if path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(previous, dict) or any(previous.get(k) != v for k, v in row.items() if k != "scope_checks")
                or not pl._checkpoint_checks_valid(previous.get("scope_checks"))):
            raise ValueError("INTERRUPTED_CHECKPOINT_HISTORY_CONFLICT")
        row = previous
    if not fence():
        return None
    pinned = pl._git(clone, "update-ref", row["ref"], head, "0" * 40)
    if pinned.returncode:
        prior = pl._git(clone, "rev-parse", "--verify", row["ref"])
        if prior.returncode or prior.stdout.strip() != head:
            raise ValueError("INTERRUPTED_CHECKPOINT_REF_CONFLICT")
    if not path.exists():
        pl.atomic_json(path, row)
    return row


def recover_release(lane, active: dict, record: dict) -> bool:
    """Replay accounting only for the exact saved supervisor snapshot, after proven death."""
    from . import iron_god_product_lane as pl
    from . import iron_god_backlog as backlog
    pid = slots.packet_key(active["packet_id"])
    path = pl._checkpoint_path(lane, pid)
    if record.get("state") != "PARKED" or record.get("worker_status") != "ENVIRONMENT_FAILURE" or not path.is_file():
        return False
    row = json.loads(path.read_text(encoding="utf-8"))
    packet = json.loads((lane.packets / (pid + ".json")).read_text(encoding="utf-8"))
    expected = identity(lane, packet, active)
    if (expected is None or any(row.get(k) != v for k, v in expected.items()) or row.get("liveness") != "DEAD"
            or row.get("head_sha") != record.get("exact_head_sha") or record.get("evidence_ref") != row["handback"]
            or not pl._checkpoint_checks_valid(row.get("scope_checks"))):
        return False
    pinned = pl._git(lane.clone(row["repository"]), "rev-parse", "--verify", row["ref"])
    if pinned.returncode or pinned.stdout.strip() != row["head_sha"]:
        return False
    state = backlog.load_state(lane.root)["items"].get(row["slice_id"], {})
    if (state.get("packets") or [None])[-1] != pid:
        return False
    if state.get("outcome") == "DISPATCHED":
        backlog.record_item(lane.root, row["slice_id"], packet_id=pid, outcome=OUTCOME)
    elif state.get("outcome") != OUTCOME:
        return False
    return True
