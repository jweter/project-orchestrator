"""Re-admit rows held by failures that a since-fixed defect caused (owner decision, 2026-12-14).

The attempt caps are deliberate, so history is never reset. But a failure the engine recorded under a defect that has
since been fixed upstream is not evidence about the slice or the model, and leaving it counted holds the row forever
(measured 2026-12-13: VoiceStudio's hand-kept service-count test failed 46 preflights whenever a module was added, and
VoiceStudio #55 removed it the next day; nothing re-tested the rows).

A packet is released from counting only when ALL of these hold:

* a registry entry in ``engineering/state/fixed-defects.json`` (reviewed like any other change) names the repository,
  the failure category, every failing test it explains, the upstream fix commit and the time before which an attempt
  predates the fix;
* the fix commit is an ancestor of the repository's remote main;
* the packet's immutable attempt record (development memory) is in that category, predates the fix, and every new
  failure it lists is one the entry explains. A packet that also lists any other failure is not released;
* the row is not finished, in flight or reserved.

A release is an append-only ``invalidated_packets`` record on the row (defect, evidence digest, time). The packet stays
in ``packets``; counters stop counting it. A missing or damaged record counts for nothing, so every doubt leaves the row
held. This module grants nothing: owner control, level, memory and every other gate still apply.

Dry run is the default; ``--apply`` writes under the backlog's lifecycle lock.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import iron_god_backlog as backlog
from . import iron_god_development_memory as memory
from .grant_lifecycle import acquire_lifecycle_lock, release_lifecycle_lock
from .state_io import atomic_json

REGISTRY_PATH = Path("engineering") / "state" / "fixed-defects.json"
CATEGORIES = frozenset({"NATIVE_PREFLIGHT_FAILED"})
_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_NODE_ID = re.compile(r"^[\w./-]+\.py::\S+$")
_DEFECT_KEYS = {"id", "repository", "failure_category", "allowed_new_failures", "fixed_by", "recorded_before_utc",
                "owner_authorization"}
_FIX_KEYS = {"repository", "pull", "commit"}


@dataclass(frozen=True)
class Defect:
    id: str
    repository: str
    category: str
    allowed_new_failures: frozenset[str]
    fixed_repository: str
    fixed_pull: int
    fixed_commit: str
    recorded_before: datetime
    authorization: str


def _invalid(reason: str) -> ValueError:
    return ValueError(f"FIXED_DEFECT_REGISTRY_INVALID: {reason}")


def _aware(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None  # a time with no offset cannot be trusted


def _parse_defect(raw: object) -> Defect:
    if not isinstance(raw, dict) or set(raw) != _DEFECT_KEYS:
        raise _invalid("an entry must have exactly " + ", ".join(sorted(_DEFECT_KEYS)))
    ident, repository = raw["id"], raw["repository"]
    if not isinstance(ident, str) or not ident.strip():
        raise _invalid("id must be a non-empty string")
    if not isinstance(repository, str) or not _REPOSITORY.fullmatch(repository):
        raise _invalid(f"{ident}: repository must be owner/name")
    if raw["failure_category"] not in CATEGORIES:
        raise _invalid(f"{ident}: failure_category must be one of {sorted(CATEGORIES)}")
    allowed = raw["allowed_new_failures"]
    if (not isinstance(allowed, list) or not allowed
            or any(not isinstance(node, str) or not _NODE_ID.fullmatch(node) for node in allowed)):
        raise _invalid(f"{ident}: allowed_new_failures must be a non-empty list of pytest node ids")
    fix = raw["fixed_by"]
    if not isinstance(fix, dict) or set(fix) != _FIX_KEYS:
        raise _invalid(f"{ident}: fixed_by must have exactly repository, pull, commit")
    if fix["repository"] != repository:
        raise _invalid(f"{ident}: the fix must be in the repository the failure was recorded against")
    if type(fix["pull"]) is not int or fix["pull"] < 1:
        raise _invalid(f"{ident}: fixed_by.pull must be a positive integer")
    if not isinstance(fix["commit"], str) or not _COMMIT.fullmatch(fix["commit"]):
        raise _invalid(f"{ident}: fixed_by.commit must be a full 40-character lowercase SHA")
    before = _aware(raw["recorded_before_utc"])
    if before is None:
        raise _invalid(f"{ident}: recorded_before_utc must be a timestamp with a UTC offset")
    if not isinstance(raw["owner_authorization"], str) or not raw["owner_authorization"].strip():
        raise _invalid(f"{ident}: owner_authorization must say who authorized it, and when")
    return Defect(ident, repository, raw["failure_category"], frozenset(allowed), fix["repository"], fix["pull"],
                  fix["commit"], before.astimezone(UTC), raw["owner_authorization"].strip())


def parse_registry(text: str) -> tuple[Defect, ...]:
    try:
        document = json.loads(text)
    except ValueError as exc:
        raise _invalid("not valid JSON") from exc
    if (not isinstance(document, dict) or set(document) != {"schema_version", "defects"}
            or document["schema_version"] != 1 or not isinstance(document["defects"], list)):
        raise _invalid("expected {schema_version: 1, defects: [...]}")
    defects = tuple(_parse_defect(raw) for raw in document["defects"])
    if len({defect.id for defect in defects}) != len(defects):
        raise _invalid("duplicate defect id")
    return defects


def load_registry(path: Path) -> tuple[Defect, ...]:
    try:
        return parse_registry(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise _invalid(f"unreadable: {type(exc).__name__}") from exc


def new_failures(tests: object) -> tuple[str, ...] | None:
    """The failing tests the recorded preflight baseline comparison listed as new, or None when unreadable."""
    if not isinstance(tests, str):
        return None
    try:
        entries = json.loads(tests)
    except ValueError:
        return None
    if not isinstance(entries, list):
        return None
    found: list[str] = []
    seen_check = False
    for entry in entries:
        baseline = entry.get("baseline") if isinstance(entry, dict) else None
        checks = baseline.get("checks") if isinstance(baseline, dict) else None
        if not isinstance(checks, list):
            # A failed or unknown command without baseline evidence could be an
            # unrelated failure. Do not let a known failure hide it.
            if not isinstance(entry, dict) or entry.get("ok") is not True:
                return None
            continue
        for check in checks:
            if not isinstance(check, dict):
                return None
            verdict = check.get("baseline")
            listed = check.get("new_failures")
            if verdict in ("PASSED", "PASSED_ON_RERUN", "MATCHES_BASE"):
                # Only explicitly successful checks can contribute no new
                # failures. Contradictory success evidence is not trustworthy.
                if check.get("ok") is not True or (
                    "new_failures" in check and listed != []
                ):
                    return None
                continue
            if verdict != "NEW_FAILURES" or check.get("ok") is True:
                return None
            if not isinstance(listed, list) or not listed or any(
                not isinstance(node, str) or not _NODE_ID.fullmatch(node)
                for node in listed
            ):
                return None
            # The native baseline producer caps this list at 25. If a count
            # is supplied, prove that the entire new-failure set was recorded.
            if "post_failures" in check or "base_failures" in check:
                post, base = check.get("post_failures"), check.get("base_failures")
                if (type(post) is not int or type(base) is not int
                        or base < 0 or post - base != len(listed)):
                    return None
            if len(set(listed)) != len(listed):
                return None
            seen_check = True
            found.extend(listed)
    return tuple(found) if seen_check else None


def covers(defect: Defect, record: Mapping[str, Any]) -> bool:
    """True only when the attempt's recorded failure is wholly explained by ``defect``."""
    if record.get("repository") != defect.repository:
        return False
    if backlog.engineering_failure_category(record.get("outcome")) != defect.category:
        return False
    recorded = _aware(record.get("recorded_at_utc"))
    if recorded is None or recorded >= defect.recorded_before:
        return False
    failures = new_failures(record.get("tests"))
    return bool(failures) and set(failures) <= defect.allowed_new_failures


def _evidence_digest(packet_id: str, record: Mapping[str, Any]) -> str:
    material = {"packet": packet_id, "item_id": record.get("item_id"), "repository": record.get("repository"),
                "outcome": record.get("outcome"), "tests": record.get("tests"),
                "recorded_at_utc": record.get("recorded_at_utc")}
    return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _protected(row: dict[str, Any]) -> bool:
    outcome = str(row.get("outcome", ""))
    return (outcome == "MERGED" or outcome.startswith(backlog.EXTERNAL) or outcome in backlog.IN_FLIGHT
            or "engineering_recovery_reservation" in row)


def plan(state: dict[str, Any], attempts: Mapping[str, Mapping[str, Any]], defects: tuple[Defect, ...], *,
         fix_on_main: Callable[[Defect], bool]) -> list[dict[str, str]]:
    """The counted packets a registered, landed fix wholly explains. Reads only; changes nothing."""
    landed = [defect for defect in defects if fix_on_main(defect)]
    planned: list[dict[str, str]] = []
    for item_id, row in sorted(state.get("items", {}).items()):
        if not isinstance(row, dict) or _protected(row):
            continue
        for packet, category in sorted(backlog.counted_engineering_packets(row).items()):
            record = attempts.get(packet)
            if record is None or record.get("item_id") != item_id:
                continue  # immutable memory must identify this exact backlog row, not just its packet
            for defect in landed:
                if defect.category == category and covers(defect, record):
                    planned.append({"item_id": item_id, "packet_id": packet, "defect_id": defect.id,
                                    "category": category, "evidence_sha256": _evidence_digest(packet, record)})
                    break
    return planned


def apply(lane_root: Path, planned: list[dict[str, str]], *, now: datetime,
          authorized: Callable[[], bool] | None = None) -> int:
    """Record the releases, re-checking every row under the lock. Returns how many packets were released."""
    lock = acquire_lifecycle_lock(backlog.state_path(lane_root))
    try:
        if authorized is not None and authorized() is not True:
            return 0
        state = backlog.load_state(lane_root)
        applied = 0
        for entry in planned:
            row = state.get("items", {}).get(entry["item_id"])
            if not isinstance(row, dict) or _protected(row):
                continue
            existing = row.get(backlog.INVALIDATED_PACKETS)
            if existing is not None and not isinstance(existing, dict):
                continue  # an unknown shape is never overwritten
            if backlog.counted_engineering_packets(row).get(entry["packet_id"]) != entry["category"]:
                continue  # already released, no longer counted, or recategorized
            before = backlog.effective_attempts(row)
            row.setdefault(backlog.INVALIDATED_PACKETS, {})[entry["packet_id"]] = {
                "defect_id": entry["defect_id"], "category": entry["category"],
                "evidence_sha256": entry["evidence_sha256"], "invalidated_at_utc": now.astimezone(UTC).isoformat()}
            after = backlog.effective_attempts(row)
            row[backlog.INVALIDATED_PACKETS][entry["packet_id"]]["attempts_released"] = before - after
            row["attempts"] = after
            if "repeated_failed_source" in row:
                row["repeated_failed_source"] = backlog.repeated_failed_source(row)
            applied += 1
        if applied:
            if authorized is not None and authorized() is not True:
                return 0
            atomic_json(backlog.state_path(lane_root), state)
        return applied
    finally:
        release_lifecycle_lock(lock)


def read_attempts(path: Path) -> dict[str, dict[str, Any]]:
    """Every recorded attempt, read-only. An unreadable store stops the run: nothing is guessed."""
    try:
        with closing(sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)) as connection:
            rows = connection.execute(
                "SELECT packet_id, item_id, repository, outcome, tests, recorded_at_utc FROM attempts").fetchall()
    except (sqlite3.Error, OSError) as exc:
        raise ValueError(f"FIXED_DEFECT_ATTEMPTS_UNREADABLE: {type(exc).__name__}") from exc
    return {packet: {"item_id": item, "repository": repository, "outcome": outcome, "tests": tests,
                     "recorded_at_utc": recorded}
            for packet, item, repository, outcome, tests, recorded in rows}


def gh_fix_is_on_main(defect: Defect) -> bool:
    """Whether the fix commit is an ancestor of (or is) the repository's remote main. Any doubt is False."""
    try:
        result = subprocess.run(
            ["gh", "api", f"repos/{defect.fixed_repository}/compare/{defect.fixed_commit}...main", "--jq", ".status"],
            capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and result.stdout.strip() in {"ahead", "identical"}


def reconcile_registered_defects(lane_root: Path, release_root: Path, *, authorized: Callable[[], bool],
                                 fix_on_main: Callable[[Defect], bool], max_packets: int, now: datetime) -> int:
    """Bounded recovery for a future active-lane caller; never grants execution.

    The caller supplies the existing live owner-authority check and a landed-fix
    verifier. No authority means no reads or writes; a second check under the
    lifecycle lock and a final check before persistence fence the batch.
    """
    if type(max_packets) is not int or max_packets < 1:
        raise ValueError("max_packets must be a positive integer")
    if authorized() is not True:
        return 0
    defects = load_registry(Path(release_root) / REGISTRY_PATH)
    attempts = read_attempts(memory.db_path(lane_root))
    planned = plan(backlog.load_state(lane_root), attempts, defects, fix_on_main=fix_on_main)
    return apply(lane_root, planned[:max_packets], now=now, authorized=authorized)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--lane-root", type=Path, required=True, help="the product lane's state folder")
    parser.add_argument("--registry", type=Path, default=Path(__file__).resolve().parents[2] / REGISTRY_PATH)
    parser.add_argument("--memory", type=Path, help="development-memory.sqlite3 (default: in the lane folder)")
    parser.add_argument("--apply", action="store_true", help="write the releases (default: report only)")
    args = parser.parse_args(argv)
    defects = load_registry(args.registry)
    attempts = read_attempts(args.memory or memory.db_path(args.lane_root))
    planned = plan(backlog.load_state(args.lane_root), attempts, defects, fix_on_main=gh_fix_is_on_main)
    applied = apply(args.lane_root, planned, now=datetime.now(UTC)) if args.apply else 0
    print(json.dumps({"mode": "APPLY" if args.apply else "DRY_RUN", "planned": len(planned), "applied": applied,
                      "by_defect": dict(Counter(entry["defect_id"] for entry in planned)),
                      "by_item": dict(Counter(entry["item_id"] for entry in planned))}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
