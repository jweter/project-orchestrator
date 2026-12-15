"""Roadmap-driven development backlog for the product rotation.

Measured on 2026-10-27: asked to invent its own slices, the local 7B model
proposed the same disconnected text helpers until ~64% of turns were rejected
as repeats, and the one merge was a helper nothing calls. Work now comes from
``engineering/state/iron-god-backlog.json``: slices written by a stronger planner
from each repository's own roadmap, reviewed through this repository's
preflight and owner-held install, and built by the local worker exactly as
written.

An item is dispatched only when it is ``approved``, its level is within the
measured ``development_level`` of the rotation policy, every item it depends on
is done, and it has not exhausted its attempts. Levels follow the owner's
progression: 1 small new function, 2 existing-module change, 3 feature
integration, 4 multi-file feature, 5 complex development. Level 1 is built
from an exact build spec; level 2 only as a directed edit (named units in one
existing module, one behavioural requirement, approved tests that fail on main),
the form measured at 9/12 first try in the 2026-10-28 calibration. Higher levels
stay in the backlog for a stronger implementer or a later calibration.

Ownership (2026-10-29): Iron God shares these repositories with other agents,
and on 2026-10-28 another agent built KEC-6 while it was approved here. Every
approved item names its ``assignee``; the engine dispatches only items assigned
to ``iron-god``, and an approved item assigned to anyone else reserves the
files it edits, so no Iron God item touching those files is dispatched until it
is done or retired. Open pull requests still reserve their files separately.
From the installed release, ``python -m project_orchestrator.iron_god_backlog``
with ``src`` on PYTHONPATH prints the ownership table
(assignee, files, units, status, dependencies, active reservations and
evidence) for any agent to read before changing shared code.

External completion (2026-10-29): KEC-6 merged elsewhere while KEC-7 waited on
it. A directed item may record ``approved_base``, the main commit where its approved
tests were verified to fail. When the worker finds those tests passing on a later
main that changed the module since then, it records ``COMPLETED_EXTERNALLY`` with the
commits as evidence, and dependents proceed; an id in a PR title is never enough. A
file under an open PR blocks the turn (``BLOCKED_CONFLICT``) without using an attempt.

The backlog grants no execution: dispatch still requires the owner controller.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .grant_lifecycle import acquire_lifecycle_lock, release_lifecycle_lock
from .iron_god_conflict_detector import mutation_scopes_conflict
from .state_io import atomic_json

BACKLOG_PATH = Path("engineering") / "state" / "iron-god-backlog.json"
STATUSES = {"proposed", "approved", "done", "retired"}
REQUIRED_TEXT = ("id", "repository", "title", "roadmap_ref", "addresses", "why", "consumer", "objective",
                 "verification", "definition_of_done", "complexity")
REQUIRED_LISTS = ("interfaces", "depends_on", "acceptance_criteria", "tests")
BUILD_FIELDS = ("module_path", "function_name", "signature", "objective", "examples")
DIRECT_FIELDS = ("module_path", "targets", "direction", "test_path", "test_source")
MAX_ITEM_ATTEMPTS = 3
MAX_ENVIRONMENT_RETRIES = 10  # existing bound for non-attempting environment failures
LOCAL_OLLAMA_REFUSAL = "ENVIRONMENT_FAILURE: LOCAL_OLLAMA_REFUSED_BEFORE_FIRST_MODEL_REPLY"
LOCAL_OLLAMA_RETRY_COOLDOWN_SECONDS = 300  # avoid rapid redispatch while the local service is offline
CORE_DEPENDENCY_BLOCK = "ENVIRONMENT_FAILURE: CORE_FIXTURE_DEPENDENCY_BLOCKED_BEFORE_BUILD:"
CORE_DEPENDENCY_RETRY_COOLDOWN_SECONDS = 300  # let dependency provisioning/recovery finish before another attempt
# The repository's own test environment could not even collect the slice's tests (e.g. a conftest importing a dev
# dependency that is not installed). The model's code was never judged, so the packet is refunded like other environment
# faults (same bound). Emitted by scripts/iron_god_product_worker.py.
TEST_ENVIRONMENT_UNUSABLE = "SLICE_TEST_ENVIRONMENT_UNUSABLE:"
TEST_ENVIRONMENT_BLOCK = "ENVIRONMENT_FAILURE: " + TEST_ENVIRONMENT_UNUSABLE
TEST_ENVIRONMENT_RETRY_COOLDOWN_SECONDS = 300
MAX_TEXT = 1100  # Canon bounds handoff text at 1200 characters; the packet adds an id prefix
BUILDABLE_LEVELS = {1, 2}  # the levels the local product worker can build (measured)
DIRECT_ATTEMPTS = 1  # measured: a repeated directed edit re-emits the same answer; a failure goes back to planning
AGENT_ID = "iron-god"  # the assignee this engine builds; every other assignee owns its own items
EXTERNAL_MERGE_REVALIDATION_REQUIRED = "EXTERNAL_MERGE_REVALIDATION_REQUIRED"
ENGINEERING_RECOVERY_RESERVED = "ENGINEERING_RECOVERY_RESERVED"
CHECKPOINT_INCOMPLETE = "CHECKPOINT_INCOMPLETE"
IN_FLIGHT = {CHECKPOINT_INCOMPLETE, "DISPATCHED", "ACCEPTED_LOCAL", "PR_BLOCKED", EXTERNAL_MERGE_REVALIDATION_REQUIRED,
             ENGINEERING_RECOVERY_RESERVED}
EXTERNAL = "COMPLETED_EXTERNALLY"  # verified on main by the worker: approved tests pass and the module changed


def _now() -> str:
    return datetime.now(UTC).isoformat()


def item_problems(item: Any) -> list[str]:
    """Why an item may not be dispatched (empty when it is well-formed)."""
    if not isinstance(item, dict):
        return ["ITEM_NOT_AN_OBJECT"]
    problems = [f"MISSING_{name.upper()}" for name in REQUIRED_TEXT
                if not isinstance(item.get(name), str) or not item[name].strip()]
    problems += [f"MISSING_{name.upper()}" for name in REQUIRED_LISTS if not isinstance(item.get(name), list)]
    for name in REQUIRED_LISTS:
        values = item.get(name)
        if isinstance(values, list) and any(not isinstance(value, str) or not value.strip() for value in values):
            problems.append(f"{name.upper()}_ENTRY_INVALID")
    status = item.get("status")
    if not isinstance(status, str) or status not in STATUSES:
        problems.append("STATUS_INVALID")
    level = item.get("level")
    if type(level) is not int or not 1 <= level <= 5:
        problems.append("LEVEL_INVALID")
    if isinstance(item.get("consumer"), str) and len(item["consumer"].strip()) < 12:
        problems.append("CONSUMER_UNIDENTIFIED")  # no disconnected helpers: name who calls it
    criteria = item.get("acceptance_criteria")
    texts = [item.get("objective"), *(criteria if isinstance(criteria, list) else [])]
    if any(isinstance(text, str) and len(text) > MAX_TEXT for text in texts):
        problems.append("TEXT_OVER_CANON_BOUND")
    if item.get("status") == "approved" and level == 1:
        build = item.get("build")
        if not isinstance(build, dict) or any(not build.get(name) for name in BUILD_FIELDS):
            problems.append("APPROVED_ITEM_WITHOUT_BUILD_SPEC")
    if item.get("status") == "approved" and level == 2:
        direct = item.get("direct")
        if not isinstance(direct, dict) or any(not direct.get(name) for name in DIRECT_FIELDS):
            problems.append("APPROVED_ITEM_WITHOUT_DIRECTION")
    if item.get("status") == "approved" and (not isinstance(item.get("assignee"), str) or not item["assignee"].strip()):
        problems.append("APPROVED_ITEM_WITHOUT_ASSIGNEE")
    return problems


def edit_files(item: dict[str, Any]) -> set[str]:
    """Every file an item may change: its interfaces plus its build or direct module and test."""
    files = {str(path) for path in item.get("interfaces") or []}
    for spec in (item.get("build"), item.get("direct")):
        if isinstance(spec, dict):
            files |= {str(spec[key]) for key in ("module_path", "test_path") if spec.get(key)}
    if item.get("level") == 1 and isinstance(item.get("tests"), list):
        files |= {path for path in item["tests"] if isinstance(path, str)}
    return {path.replace("\\", "/") for path in files}


def conflicts(item: dict[str, Any], items: list[dict[str, Any]]) -> list[str]:
    """Approved same-repo work held by another developer that cannot be proven disjoint.

    Compare envelopes using the existing conservative scope predicate. A known
    empty inventory is not an unknown envelope: only compare actual peers.
    This does not grant execution or replace the later ownership checks.
    """
    scope = {"allowed_paths": sorted(edit_files(item))}
    return [other["id"] for other in items
            if other["id"] != item["id"] and other["repository"] == item["repository"]
            and other["status"] == "approved" and other.get("assignee") != AGENT_ID
            and mutation_scopes_conflict(scope, {"allowed_paths": sorted(edit_files(other))})]


ROADMAP_REF = re.compile(r"^(docs/OWNER_APPROVED_ROADMAP_[A-Za-z0-9._-]+\.md)(?![A-Za-z0-9._-])")


def promote_by_roadmap(items: list[dict[str, Any]], verified_roadmaps: dict[str, set[str]]) -> list[dict[str, Any]]:
    """A ``proposed`` item that cites its repository's verified owner-approved roadmap is approved by that roadmap.

    Owner decision (repeated 2026-11-07/08): the roadmap the owner wrote is the approval; nothing is approved twice.
    ``verified_roadmaps`` maps a repository to the roadmap paths that really are owner-approved at its head (checked from the
    document itself, see ``verified_owner_roadmaps`` in the product lane), so a made-up reference approves nothing. Items that do
    not cite such a roadmap (for example engine-originated audit findings) keep their status, as do retired and done items and
    any item that would be malformed once approved (an approved level 1 or 2 item must carry its build spec or direction).
    """
    promoted: list[dict[str, Any]] = []
    for item in items:
        match = ROADMAP_REF.match(str(item.get("roadmap_ref") or ""))
        if (item.get("status") != "proposed" or match is None
                or match.group(1) not in verified_roadmaps.get(str(item.get("repository")), set())):
            promoted.append(item)
            continue
        candidate = {**item, "status": "approved", "assignee": item.get("assignee") or AGENT_ID,
                     "approved_by": f"OWNER_ROADMAP:{match.group(1)}"}
        promoted.append(candidate if not item_problems(candidate) else item)
    return promoted


def load_backlog(release_repo: Path) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Well-formed items, and the problems of every rejected one (a malformed item is never dispatched)."""
    try:
        raw = json.loads((Path(release_repo) / BACKLOG_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], {"<backlog>": ["BACKLOG_UNREADABLE"]}
    if not isinstance(raw, dict):
        return [], {"<backlog>": ["BACKLOG_ROOT_NOT_AN_OBJECT"]}
    if "items" not in raw:
        return [], {"<backlog>": ["BACKLOG_ITEMS_MISSING"]}
    raw_items = raw["items"]
    if not isinstance(raw_items, list):
        return [], {"<backlog>": ["BACKLOG_ITEMS_NOT_A_LIST"]}
    ids = Counter(str(item.get("id")) if isinstance(item, dict) else "<item>" for item in raw_items)
    items, rejected = [], {}
    for item in raw_items:
        problems = item_problems(item)
        key = str(item.get("id")) if isinstance(item, dict) else "<item>"
        if ids[key] > 1:
            problems.append("DUPLICATE_ID")  # reject the first copy too: its identity is ambiguous
        if problems:
            rejected[key] = problems
        else:
            items.append(item)
    return items, rejected


def state_path(lane_root: Path) -> Path:
    return Path(lane_root) / "backlog-state.json"


def load_state(lane_root: Path) -> dict[str, Any]:
    """Only a genuinely absent ledger starts empty; corruption must block dispatch.

    Treating an existing unreadable ledger as a new queue can lose in-flight
    ownership and redispatch work that was already claimed.
    """
    try:
        contents = state_path(lane_root).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"schema_version": 1, "items": {}}
    except OSError as exc:
        raise ValueError("BACKLOG_STATE_INVALID: unreadable ledger") from exc
    try:
        state = json.loads(contents)
    except ValueError as exc:
        raise ValueError("BACKLOG_STATE_INVALID: malformed JSON") from exc
    if not isinstance(state, dict) or not isinstance(state.get("items"), dict):
        raise ValueError("BACKLOG_STATE_INVALID: expected an items mapping")
    if type(state.get("schema_version")) is not int or state["schema_version"] != 1:
        raise ValueError("BACKLOG_STATE_INVALID: unsupported schema version")
    return state


INVALIDATED_PACKETS = "invalidated_packets"


def invalidated_packets(row: Any) -> set[str]:
    """Packets released from counting by the owner-authorized fixed-defect registry (see iron_god_fixed_defects).

    Append-only: the packet stays in ``packets``. Only a well-formed record naming its defect and evidence counts;
    anything else is ignored, so a damaged record keeps the failure counted (fail closed).
    """
    records = row.get(INVALIDATED_PACKETS) if isinstance(row, dict) else None
    packets = row.get("packets") if isinstance(row, dict) else None
    if not isinstance(records, dict) or not isinstance(packets, list):
        return set()
    return {packet for packet, record in records.items()
            if packet in packets and isinstance(record, dict)
            and isinstance(record.get("defect_id"), str) and record["defect_id"].strip()
            and isinstance(record.get("evidence_sha256"), str) and record["evidence_sha256"].strip()}


def effective_attempts(row: dict[str, Any]) -> int:
    """Attempts spent: every packet, less bounded environmental refunds and packets a fixed defect invalidated."""
    environmental = row.get("environment_packets", [])
    refunded = min(len(environmental), MAX_ENVIRONMENT_RETRIES)
    released = invalidated_packets(row) - set(environmental)  # an environmental packet is already refunded
    return max(0, len(row.get("packets", [])) - refunded - len(released))


def _memory_wait(outcome: str) -> bool:
    from .iron_god_local_model import is_memory_wait

    return is_memory_wait(outcome)


def _record_item_unlocked(lane_root: Path, item_id: str, *, packet_id: str, outcome: str,
                          failed_source_fingerprint: str | None = None) -> dict[str, Any]:
    """One attempt's outcome; MERGED marks the item done for dependency and dispatch purposes."""
    state = load_state(lane_root)
    row = state.setdefault("items", {}).setdefault(item_id, {"attempts": 0, "packets": []})
    if row.get("outcome") == CHECKPOINT_INCOMPLETE:
        return row  # explicit continuation transition required; never overwrite with a late handback
    recovery = row.get("engineering_recovery_reservation")
    if isinstance(recovery, dict):
        if packet_id != recovery.get("packet_id"):
            return row  # historical outcomes cannot rewrite the reserved recovery turn
        if outcome == "DISPATCHED" and row.get("outcome") not in {ENGINEERING_RECOVERY_RESERVED, "DISPATCHED"}:
            return row  # a late launch report cannot replace a terminal handback
    # Accepted outcomes are terminal: late worker reports or scheduling blocks
    # cannot undo a completed item, consume a fresh attempt, or contaminate
    # failed-source evidence. A conflicting late report is flagged once.
    if row.get("outcome") == "MERGED" or str(row.get("outcome", "")).startswith(EXTERNAL):
        if outcome != row.get("outcome") and not row.get("terminal_outcome_conflict"):
            row["terminal_outcome_conflict"] = True
            atomic_json(state_path(lane_root), state)
        return row
    # A known historical packet cannot change the current outcome or refund
    # a newer packet's attempt. Reconciliation of historical evidence needs
    # its own verified transaction, not a delayed worker status.
    if packet_id in row["packets"]:
        if row["packets"][-1] != packet_id and (
            outcome == "DISPATCHED" or outcome.startswith("ENVIRONMENT_FAILURE")
        ):
            return row
        if outcome == "DISPATCHED" and row.get("outcome") not in {
            "DISPATCHED", ENGINEERING_RECOVERY_RESERVED
        }:
            return row
    # A replayed pre-build outage cannot extend its cooldown, change its
    # diagnostic, or overwrite a newer packet's outcome.
    if (outcome == LOCAL_OLLAMA_REFUSAL or outcome.startswith(CORE_DEPENDENCY_BLOCK)) and packet_id in row["packets"]:
        if row["packets"][-1] != packet_id:
            return row
        previous = str(row.get("outcome", ""))
        same_outage = (previous == outcome if outcome == LOCAL_OLLAMA_REFUSAL
                       else previous.startswith(CORE_DEPENDENCY_BLOCK))
        if same_outage and packet_id in row.get("environment_packets", []):
            return row
        # Dependency readiness is checked before any build; a delayed
        # handback cannot replace another result for the same packet.
        if outcome.startswith(CORE_DEPENDENCY_BLOCK) and previous != "DISPATCHED":
            return row
    # A repeated handback for the same test-environment outage is not a new
    # observation and must not slide the retry deadline indefinitely.
    if (outcome.startswith(TEST_ENVIRONMENT_BLOCK) and packet_id in row["packets"]
            and str(row.get("outcome", "")).startswith(TEST_ENVIRONMENT_BLOCK)
            and packet_id in row.get("environment_packets", [])):
        return row
    # Capture only the latest legacy outcome before changing the packet list.
    # Once migrated, explicit evidence is authoritative even when empty.
    if "engineering_failure_packets" not in row:
        previous_category = engineering_failure_category(row.get("outcome"))
        previous_packet = (row.get("packets") or [None])[-1]
        row["engineering_failure_packets"] = (
            {previous_packet: previous_category}
            if previous_category and isinstance(previous_packet, str) and previous_packet else {})
    category = engineering_failure_category(outcome)
    if category and packet_id in row["packets"] and row["packets"][-1] != packet_id:
        row["engineering_failure_packets"].setdefault(packet_id, category)
        atomic_json(state_path(lane_root), state)
        return row
    if packet_id not in row["packets"]:
        row["packets"].append(packet_id)
    # An owner takeover revoking authority is not the slice's or the model's failure, so it does not spend the retry
    # budget - bounded, so a persistent fault cannot loop forever. Other environment failures (a timeout, a vanished
    # worker) keep spending attempts, as before.
    environmental = [p for p in row.get("environment_packets", []) if p != packet_id]
    # Owner 2026-11-08: the laptop's memory is not the slice's fault either. A build that never got memory, or that the
    # memory brake cancelled, is refunded the same way (same bound).
    if outcome.startswith("ENVIRONMENT_FAILURE") and (
        "AUTHORITY_REVOKED" in outcome or outcome == "ENVIRONMENT_FAILURE: CODING_PRESPAWN_INTERRUPTED"
        or _memory_wait(outcome) or outcome == LOCAL_OLLAMA_REFUSAL
        or outcome.startswith(CORE_DEPENDENCY_BLOCK) or TEST_ENVIRONMENT_UNUSABLE in outcome
    ):
        environmental.append(packet_id)
    row["environment_packets"] = environmental
    row["attempts"] = effective_attempts(row)
    if failed_source_fingerprint and outcome.startswith("FAIL"):
        # Packet identity matters: replaying the same failed packet is not a
        # second failure. This is passive evidence, never a retry-budget reset.
        by_packet = row.setdefault("failed_source_by_packet", {})
        previous_for_packet = by_packet.get(packet_id)
        if (
            previous_for_packet is not None
            and previous_for_packet != failed_source_fingerprint
        ):
            row["failed_source_conflict"] = True
        else:
            by_packet[packet_id] = failed_source_fingerprint
        unique = row.setdefault("failed_source_fingerprints", [])
        if (
            previous_for_packet in {None, failed_source_fingerprint}
            and failed_source_fingerprint not in unique
        ):
            unique.append(failed_source_fingerprint)
        row["repeated_failed_source"] = repeated_failed_source(row)
    category = engineering_failure_category(outcome)
    if category:
        evidence = row.setdefault("engineering_failure_packets", {})
        # A replay cannot create a second failure or replace its first class.
        evidence.setdefault(packet_id, category)
    if outcome.startswith(LINEAGE_FAILURE_OUTCOME):
        failed = row.setdefault("test_failed_packets", [])
        if packet_id not in failed:  # replaying one packet is not a second failure
            failed.append(packet_id)
    row.update(outcome=outcome, updated_at_utc=_now())
    if isinstance(recovery, dict):
        recovery["stage"] = "DISPATCH_RECORDED" if outcome == "DISPATCHED" else "OUTCOME_RECORDED"
        recovery["latest_outcome"] = outcome
    if outcome == "MERGED":
        row["merged_at_utc"] = _now()
    atomic_json(state_path(lane_root), state)
    return row


def record_item(lane_root: Path, item_id: str, *, packet_id: str, outcome: str,
                failed_source_fingerprint: str | None = None) -> dict[str, Any]:
    """Serialize each backlog outcome read/modify/write across processes."""
    lock = acquire_lifecycle_lock(state_path(lane_root))
    try:
        return _record_item_unlocked(lane_root, item_id, packet_id=packet_id, outcome=outcome,
                                     failed_source_fingerprint=failed_source_fingerprint)
    finally:
        release_lifecycle_lock(lock)


def claim_incomplete_checkpoint(lane_root: Path, item_id: str, *, packet_id: str, head_sha: str,
                                failure_outcome: str = "FAIL: canonical preflight failed") -> bool:
    """Bind the existing failed packet to its draft; no new attempt or delivery credit."""
    if (failure_outcome not in {"FAIL: canonical preflight failed", "FAIL: SLICE_TESTS_FAILED",
                                   "ENVIRONMENT_FAILURE: WORKER_EXITED_WITHOUT_HANDBACK"}
            or not isinstance(head_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", head_sha) or head_sha == "0" * 40):
        return False
    lock = acquire_lifecycle_lock(state_path(lane_root))
    try:
        state = load_state(lane_root)
        row = state["items"].get(item_id, {})
        if (row.get("packets") or [None])[-1] != packet_id:
            return False
        identity = {"packet_id": packet_id, "head_sha": head_sha}
        if row.get("outcome") == CHECKPOINT_INCOMPLETE:
            return row.get("incomplete_checkpoint") == identity
        if row.get("outcome") != failure_outcome or row.get("engineering_recovery_reservation"):
            return False
        row.update(outcome=CHECKPOINT_INCOMPLETE, incomplete_checkpoint=identity, updated_at_utc=_now())
        atomic_json(state_path(lane_root), state)
        return True
    finally:
        release_lifecycle_lock(lock)


def accept_completed_checkpoint(lane_root: Path, item_id: str, *, packet_id: str, initial_head: str,
                                completion_packet: str, completion_head: str, resume_packets: list[str]) -> bool:
    """CAS the existing checkpoint claim to local acceptance after exact verification.

    The resident owns the Git and native-verification proof; this function grants no execution.
    Keep the original backlog packet as the delivery identity and preserve all continuation attempts.
    """
    if (not all(isinstance(s, str) and re.fullmatch(r"[0-9a-f]{40}", s) and s != "0" * 40
                for s in (initial_head, completion_head)) or initial_head == completion_head
            or not resume_packets or resume_packets[-1] != completion_packet):
        return False
    lock = acquire_lifecycle_lock(state_path(lane_root))
    try:
        state = load_state(lane_root)
        row = state["items"].get(item_id, {})
        receipt = {"packet_id": completion_packet, "head_sha": completion_head,
                   "resume_packets": list(resume_packets)}
        if (row.get("packets") or [None])[-1] != packet_id or row.get("incomplete_checkpoint") != {
                "packet_id": packet_id, "head_sha": initial_head}:
            return False
        if row.get("outcome") == "ACCEPTED_LOCAL":
            return row.get("checkpoint_completion") == receipt
        if row.get("outcome") != CHECKPOINT_INCOMPLETE:
            return False
        row.update(outcome="ACCEPTED_LOCAL", checkpoint_completion=receipt, updated_at_utc=_now())
        atomic_json(state_path(lane_root), state)
        return True
    finally:
        release_lifecycle_lock(lock)


def record_external_merge_observation(lane_root: Path, item_id: str, *, packet_id: str) -> None:
    """Retain the exact packet's reservation and retry history; never infer acceptance."""
    lock = acquire_lifecycle_lock(state_path(lane_root))
    try:
        state = load_state(lane_root)
        row = state.get("items", {}).get(item_id, {})
        if (row.get("outcome") not in {"PR_BLOCKED", "ACCEPTED_LOCAL"}
                or (row.get("packets") or [None])[-1] != packet_id):
            return
        row.update(outcome=EXTERNAL_MERGE_REVALIDATION_REQUIRED, updated_at_utc=_now())
        atomic_json(state_path(lane_root), state)
    finally:
        release_lifecycle_lock(lock)


def record_revalidated_external_merge(lane_root: Path, item_id: str, *, packet_id: str,
                                      head_sha: str, merge_sha: str, merged_at_utc: str) -> bool:
    """Commit an independently revalidated publication to its exact reservation.

    Caller must establish independent local and GitHub evidence first. This
    compare-and-set never claims a different packet or spends an attempt.
    """
    if not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha)
               and sha != "0" * 40 for sha in (head_sha, merge_sha)):
        return False
    try:
        merged_at = datetime.fromisoformat(merged_at_utc.replace("Z", "+00:00"))
        if merged_at.tzinfo is None or merged_at > datetime.now(UTC):
            return False
    except (TypeError, ValueError, AttributeError):
        return False
    merged_at_utc = merged_at.astimezone(UTC).isoformat()
    lock = acquire_lifecycle_lock(state_path(lane_root))
    try:
        state = load_state(lane_root)
        row = state.get("items", {}).get(item_id, {})
        if (row.get("packets") or [None])[-1] != packet_id:
            return False
        receipt = {"packet_id": packet_id, "head_sha": head_sha, "merge_sha": merge_sha,
                   "merged_at_utc": merged_at_utc}
        if row.get("outcome") == "MERGED":
            return row.get("external_merge_revalidated") == receipt
        if row.get("outcome") != EXTERNAL_MERGE_REVALIDATION_REQUIRED:
            return False
        row.update(outcome="MERGED", external_merge_revalidated=receipt,
                   merged_at_utc=merged_at_utc, external_revalidated_at_utc=_now(), updated_at_utc=_now())
        atomic_json(state_path(lane_root), state)
        return True
    finally:
        release_lifecycle_lock(lock)


def _record_block_unlocked(lane_root: Path, item_id: str, *, outcome: str) -> dict[str, Any]:
    """A turn that did not start (e.g. its files are under another developer's open PR): no attempt is used."""
    state = load_state(lane_root)
    row = state.setdefault("items", {}).setdefault(item_id, {"attempts": 0, "packets": []})
    if row.get("outcome") == CHECKPOINT_INCOMPLETE:
        return row  # a scheduling note cannot erase an incomplete draft claim
    if "engineering_recovery_reservation" in row:
        return row  # a scheduling note cannot erase an exact recovery reservation
    # Accepted outcomes are terminal: late worker reports or scheduling blocks
    # cannot undo a completed item or consume a fresh attempt.
    if row.get("outcome") == "MERGED" or str(row.get("outcome", "")).startswith(EXTERNAL):
        return row
    row.update(outcome=outcome, updated_at_utc=_now())
    atomic_json(state_path(lane_root), state)
    return row


def record_block(lane_root: Path, item_id: str, *, outcome: str) -> dict[str, Any]:
    """Serialize non-attempting block outcomes with worker outcomes."""
    lock = acquire_lifecycle_lock(state_path(lane_root))
    try:
        return _record_block_unlocked(lane_root, item_id, outcome=outcome)
    finally:
        release_lifecycle_lock(lock)



def failed_worker_evidence(row: dict[str, Any]) -> str | None:
    """Last failed worker packet not yet followed by an alternative dispatch.

    The existing backlog ledger is authoritative: no new queue or counter is
    invented. The same failure packet may trigger at most one diversion, and
    accepted/merged or environmental outcomes never count as code failures.
    """
    if not isinstance(row, dict):
        return None
    outcome = str(row.get("outcome") or "")
    if not (outcome.startswith("FAIL") or outcome == "SUPERVISOR_RECHECK_FAILED"):
        return None
    packets = row.get("packets")
    if not isinstance(packets, list) or not packets or not isinstance(packets[-1], str):
        return None
    last = packets[-1]
    if not last or row.get("recovery_diverted_for_packet") == last:
        return None
    return last


def record_recovery_diversion(
    lane_root: Path, item_id: str, *, failed_packet_id: str,
    alternative_packet_id: str, alternative_item_id: str,
) -> bool:
    """Mark a *launched* alternative once for the exact failed packet.

    Serialized with worker outcomes using the existing backlog-state lock.
    A stale decision, replay or unfinished launch cannot reset attempt budgets
    or modify an already completed item. The caller must verify a DISPATCHED
    worker before invoking this.
    """
    if not all(isinstance(value, str) and value for value in
               (item_id, failed_packet_id, alternative_packet_id, alternative_item_id)):
        return False
    if alternative_item_id == item_id:
        return False
    lock = acquire_lifecycle_lock(state_path(lane_root))
    try:
        state = load_state(lane_root)
        row = state.get("items", {}).get(item_id)
        if failed_worker_evidence(row) != failed_packet_id:
            return False
        row["recovery_diverted_for_packet"] = failed_packet_id
        row["recovery_alternative_packet"] = alternative_packet_id
        row["recovery_alternative_item"] = alternative_item_id
        row["recovery_at_utc"] = _now()
        atomic_json(state_path(lane_root), state)
        return True
    finally:
        release_lifecycle_lock(lock)


def is_done(item: dict[str, Any], state: dict[str, Any]) -> bool:
    outcome = str(state.get("items", {}).get(item["id"], {}).get("outcome", ""))
    return item.get("status") == "done" or outcome == "MERGED" or outcome.startswith(EXTERNAL)


def slice_state(item: dict[str, Any], row: dict[str, Any], *, done: set[str], conflicting: list[str]) -> str:
    """The item's semantic state, derived from the backlog and the lane record (never stored twice)."""
    outcome = str(row.get("outcome", ""))
    if outcome.startswith(EXTERNAL) or (item.get("completion") or {}).get("kind") == EXTERNAL:
        return EXTERNAL
    if item["status"] == "done" or outcome == "MERGED":
        return "COMPLETED"
    if item["status"] == "retired":
        return "SUPERSEDED" if item.get("superseded_by") else "RETIRED"
    if item["status"] == "proposed":
        return "PROPOSED"
    if item.get("assignee") != AGENT_ID:
        return "ASSIGNED_ELSEWHERE"
    if conflicting or outcome.startswith("BLOCKED_CONFLICT"):
        return "BLOCKED_CONFLICT"
    if outcome in IN_FLIGHT:
        return "IN_FLIGHT"
    if "NEEDS_REVALIDATION" in outcome:
        return "NEEDS_REVALIDATION"
    if outcome.startswith("ENVIRONMENT_FAILURE"):
        if row.get("attempts", 0) >= MAX_ITEM_ATTEMPTS:
            return "ENVIRONMENT_ATTEMPTS_EXHAUSTED"
        return "ENVIRONMENT_INTERRUPTED"
    if outcome.startswith(("FAIL", "REVIEW_REQUIRED", "SUPERVISOR_RECHECK_FAILED")):
        return "FAILED_IMPLEMENTATION"
    if not all(dep in done for dep in item["depends_on"]):
        return "BLOCKED_DEPENDENCY"
    return "READY"


LINEAGE_FAILURE_CAP = 4  # slice-test failures across a plan step and all its -rN repairs (one repair after a failed first item)
LINEAGE_FAILURE_OUTCOME = "FAIL: SLICE_TESTS_FAILED"
_REPAIR_SUFFIX = re.compile(r"(-r\d+)+$")


def lineage_base(item_id: str) -> str:
    """The plan step an item belongs to: ``...-t1-r2`` and ``...-t1`` are the same step."""
    return _REPAIR_SUFFIX.sub("", item_id)


def lineage_test_failures(state: dict[str, Any], item_id: str) -> int:
    """Slice-test failures recorded across one plan step and every repair of it (issue #673 root cause).

    The attempt cap is per item and each repair is a new item, so a step the local model cannot do got
    ``MAX_ITEMS_PER_SLICE x MAX_ITEM_ATTEMPTS`` attempts, with different bytes every time.
    """
    base = lineage_base(item_id)
    total = 0
    for key, row in state.get("items", {}).items():
        if lineage_base(key) != base:
            continue
        packets = row.get("test_failed_packets")
        if isinstance(packets, list):
            total += len(set(packets))  # per-packet evidence: other outcomes neither add to nor erase test failures
        elif str(row.get("outcome", "")).startswith(LINEAGE_FAILURE_OUTCOME):
            total += int(row.get("attempts", 0))  # rows recorded before this evidence existed
    return total


def lineage_capped(state: dict[str, Any], item_id: str) -> bool:
    return lineage_test_failures(state, item_id) >= LINEAGE_FAILURE_CAP


ENGINEERING_FAILURE_CAP = 2


def engineering_failure_category(outcome: object) -> str | None:
    if not isinstance(outcome, str):
        return None
    if outcome.startswith("FAIL: BACKLOG_SLICE_INVALID:"):
        return "INVALID_ADMITTED_PLAN"
    if outcome == "FAIL: canonical preflight failed":
        return "NATIVE_PREFLIGHT_FAILED"
    return None


ENGINEERING_CATEGORIES = ("INVALID_ADMITTED_PLAN", "NATIVE_PREFLIGHT_FAILED")


def counted_engineering_packets(row: dict[str, Any]) -> dict[str, str]:
    """``packet -> category`` for every packet that currently holds this row; invalidated packets do not count.

    Legacy rows prove only their latest recorded outcome, so only that packet is returned for them.
    """
    packets = row.get("packets") if isinstance(row, dict) else None
    if not isinstance(packets, list):
        return {}
    known = {p for p in packets if isinstance(p, str) and p}
    released = invalidated_packets(row)
    counted: dict[str, str] = {}
    records = row.get("engineering_failure_packets", {})
    if isinstance(records, dict):
        for packet, category in records.items():
            if packet in known and packet not in released and category in ENGINEERING_CATEGORIES:
                counted[packet] = category
    if "engineering_failure_packets" not in row:
        category = engineering_failure_category(row.get("outcome"))
        if category and packets and isinstance(packets[-1], str) and packets[-1] and packets[-1] not in released:
            counted[packets[-1]] = category
    return counted


def engineering_failure_evidence(state: dict[str, Any], item_id: str) -> dict[str, tuple[str, ...]]:
    """Bound repeated engineering failures across reauthorings, not just one item.

    Count unique packet identities. Legacy rows prove only their latest recorded
    outcome, not the outcomes of all earlier attempts. Do not infer that different
    preflight failures have identical causes; two failures require diagnosis.
    A packet the fixed-defect registry has invalidated no longer counts (owner 2026-12-14).
    Never reset history, escalate to paid builders, or authorize recovery here.
    """
    categories: dict[str, set[str]] = {}
    base = lineage_base(item_id)
    for key, row in state.get("items", {}).items():
        if not isinstance(key, str) or lineage_base(key) != base or not isinstance(row, dict):
            continue
        for packet, category in counted_engineering_packets(row).items():
            categories.setdefault(category, set()).add(packet)
    return {category: tuple(sorted(packets)) for category, packets in sorted(categories.items())}


def engineering_recovery_required(state: dict[str, Any], item_id: str) -> tuple[str, int] | None:
    """The single scheduler verdict, derived from the same packet evidence as diagnostics."""
    for category, packets in engineering_failure_evidence(state, item_id).items():
        if len(packets) >= ENGINEERING_FAILURE_CAP:
            return category, len(packets)
    return None


def repeated_failed_source(row: dict[str, Any]) -> bool:
    """Two distinct packets failed on byte-identical source. Derived from the packet evidence, never the cached flag."""
    packet_fingerprints = row.get("failed_source_by_packet", {})
    released = invalidated_packets(row)
    # Empty/corrupt evidence is not proof of byte-identical failed source.
    # Two different, nonempty packet identities are required.
    fingerprints = ([fingerprint for packet, fingerprint in packet_fingerprints.items()
                     if isinstance(packet, str) and packet and packet not in released
                     and isinstance(fingerprint, str) and fingerprint.strip()]
                    if isinstance(packet_fingerprints, dict) else [])
    return len(fingerprints) != len(set(fingerprints))


MAIN_PRESENCE = "IMPLEMENTATION_ALREADY_ON_MAIN"
FAILED_REASONS = frozenset({"ATTEMPTS_EXHAUSTED", "ENVIRONMENT_ATTEMPTS_EXHAUSTED", "NEEDS_DIFFERENT_CAPABILITY",
                            "REPEATED_FAILED_SOURCE", "DIRECTED_ATTEMPT_SPENT"})


def _failed_reason(item: dict[str, Any], reason: str, detail: str) -> tuple[str, str]:
    """A spent/failed verdict, relabelled when the lane observed the slice's files already on main.

    ``main_presence`` is a per-pass annotation (never stored): it explains an exclusion that already holds,
    it does not mark the item complete, grant an attempt, or unblock dependents.
    """
    presence = item.get("main_presence")
    if reason in FAILED_REASONS and isinstance(presence, dict) and isinstance(presence.get("detail"), str):
        return MAIN_PRESENCE, f"{presence['detail']} (was {reason}: {detail})"[:500]
    return reason, detail


def exclusion(item: dict[str, Any], state: dict[str, Any], *, items: list[dict[str, Any]], done: set[str],
              max_level: int, _plan_recovery: bool = False) -> tuple[str, str] | None:
    """Why ``item`` may not be dispatched now, as (reason code, detail), or None when it may.

    This is the single statement of dispatch eligibility: ``next_item`` dispatches exactly the items for which this
    returns None, and the lane's idle report quotes these reasons, so the two can never disagree.
    """
    row = state.get("items", {}).get(item["id"], {})
    outcome = str(row.get("outcome", ""))
    attempts = row.get("attempts", 0)
    if item["id"] in done:
        return "ALREADY_COMPLETE", outcome or str(item.get("status"))
    if item["status"] != "approved":
        return "NOT_APPROVED", str(item["status"])
    if item.get("assignee") != AGENT_ID:
        return "ASSIGNED_ELSEWHERE", str(item.get("assignee"))
    other = conflicts(item, items)
    if other:
        return "FILES_RESERVED_BY_OTHER_DEVELOPER", ",".join(other)
    if item["level"] > max_level:
        return "LEVEL_ABOVE_MEASURED_CAPABILITY", f"level {item['level']} > {max_level}"
    if item["level"] not in BUILDABLE_LEVELS:
        return "LEVEL_NOT_BUILDABLE_LOCALLY", f"level {item['level']}"
    if not _plan_recovery and outcome not in IN_FLIGHT:
        engineering = engineering_recovery_required(state, item["id"])
        if engineering:
            category, count = engineering
            return "ENGINEERING_RECOVERY_REQUIRED", f"{category}: {count} distinct failed packets across {lineage_base(item['id'])}"
    if not _plan_recovery and attempts >= MAX_ITEM_ATTEMPTS:
        # Keep the same hard cap. Environmental exhaustion is not evidence
        # that a stronger model would succeed, and must not feed offload.
        if outcome.startswith("ENVIRONMENT_FAILURE"):
            return _failed_reason(item, "ENVIRONMENT_ATTEMPTS_EXHAUSTED", f"{attempts} of {MAX_ITEM_ATTEMPTS}: {outcome}")
        return _failed_reason(item, "ATTEMPTS_EXHAUSTED", f"{attempts} of {MAX_ITEM_ATTEMPTS}: {outcome}")
    if outcome == LOCAL_OLLAMA_REFUSAL or outcome.startswith(CORE_DEPENDENCY_BLOCK):
        # Do not repeatedly launch a builder into a confirmed pre-build outage.
        # The next pass must still satisfy owner, lease, capability and RAM gates.
        dependency = outcome.startswith(CORE_DEPENDENCY_BLOCK)
        try:
            observed = datetime.fromisoformat(str(row["updated_at_utc"]).replace("Z", "+00:00"))
            if observed.tzinfo is None:
                raise ValueError("timestamp has no UTC offset")
        except (KeyError, TypeError, ValueError):
            reason = "CORE_DEPENDENCY_OUTAGE_TIME_UNVERIFIED" if dependency else "LOCAL_OLLAMA_OUTAGE_TIME_UNVERIFIED"
            return reason, "Cannot establish safe retry time"
        seconds = CORE_DEPENDENCY_RETRY_COOLDOWN_SECONDS if dependency else LOCAL_OLLAMA_RETRY_COOLDOWN_SECONDS
        retry_at = observed + timedelta(seconds=seconds)
        if datetime.now(UTC) < retry_at:
            reason = "WAITING_FOR_CORE_DEPENDENCY" if dependency else "WAITING_FOR_LOCAL_OLLAMA"
            detail = "Core fixture dependency blocked" if dependency else "Local Ollama refused the connection"
            return reason, f"{detail}; retry after {retry_at.isoformat()}"
    if outcome.startswith(TEST_ENVIRONMENT_BLOCK):
        try:
            observed = datetime.fromisoformat(str(row["updated_at_utc"]).replace("Z", "+00:00"))
            if observed.tzinfo is None:
                raise ValueError("timestamp has no UTC offset")
        except (KeyError, TypeError, ValueError):
            return "TEST_ENVIRONMENT_OUTAGE_TIME_UNVERIFIED", "Cannot establish safe retry time"
        retry_at = observed + timedelta(seconds=TEST_ENVIRONMENT_RETRY_COOLDOWN_SECONDS)
        if datetime.now(UTC) < retry_at:
            return "WAITING_FOR_TEST_ENVIRONMENT", f"Test environment unavailable; retry after {retry_at.isoformat()}"
    if row.get("outcome") not in IN_FLIGHT and lineage_capped(state, item["id"]):
        return _failed_reason(item, "NEEDS_DIFFERENT_CAPABILITY",
                              f"{lineage_test_failures(state, item['id'])} slice-test failures across {lineage_base(item['id'])}")
    if repeated_failed_source(row):
        return _failed_reason(item, "REPEATED_FAILED_SOURCE", outcome)  # byte-identical failed source: a new revision must change the source
    # a directed slice that the model failed is not retried: it needs decomposition (an interrupted or
    # environment-failed attempt is not a model failure)
    if item.get("direct") and attempts >= DIRECT_ATTEMPTS and not outcome.startswith("ENVIRONMENT_FAILURE"):
        return _failed_reason(item, "DIRECTED_ATTEMPT_SPENT", outcome)
    # An existing dispatched packet retains ownership until it is harvested.
    # Never dispatch it again after an active-worker record is lost or restarted.
    if row.get("outcome") in IN_FLIGHT:
        return "IN_FLIGHT", outcome
    waiting = [dep for dep in item["depends_on"] if dep not in done]
    if waiting:
        return "WAITING_ON_DEPENDENCY", ",".join(waiting)
    return None


def plan_recovery_exclusion(item: dict[str, Any], state: dict[str, Any], *,
                            items: list[dict[str, Any]], max_level: int) -> tuple[str, str] | None:
    """Potential one-shot plan recovery, never normal eligibility or a grant.

    Only the invalid-plan and ordinary attempt caps may be bypassed by the
    separate, verified reservation transaction. All other gates still apply.
    """
    ident = item["id"]
    lineage = lineage_base(ident)
    rows = {key: row for key, row in state.get("items", {}).items() if lineage_base(key) == lineage}
    row = rows.get(ident, {})
    engineering = engineering_recovery_required(state, ident)
    if (item.get("level") != 1 or item.get("origin") != "roadmap-derived"
            or item.get("direct") or not isinstance(item.get("build"), dict)
            or not engineering or engineering[0] != "INVALID_ADMITTED_PLAN"
            or engineering_failure_category(row.get("outcome")) != "INVALID_ADMITTED_PLAN"
            or any("engineering_recovery_reservation" in other for other in rows.values())
            or any(engineering_failure_category(other.get("outcome")) != "INVALID_ADMITTED_PLAN"
                   for other in rows.values())):
        return "ENGINEERING_PLAN_RECOVERY_UNAVAILABLE", "Requires an unspent, entirely pre-build invalid-plan lineage"
    done = {candidate["id"] for candidate in items if is_done(candidate, state)}
    return exclusion(item, state, items=items, done=done, max_level=max_level, _plan_recovery=True)


def next_item(items: list[dict[str, Any]], state: dict[str, Any], repo: str, *,
              max_level: int) -> dict[str, Any] | None:
    """The first dispatchable item for ``repo`` in backlog order, or None."""
    done = {item["id"] for item in items if is_done(item, state)}
    for item in items:
        if item["repository"] == repo and exclusion(item, state, items=items, done=done, max_level=max_level) is None:
            return item
    return None


def explain_candidates(items: list[dict[str, Any]], state: dict[str, Any], *, max_level: int) -> list[dict[str, Any]]:
    """One row per backlog item: eligible, or exactly why not (read-only; the same rules ``next_item`` applies)."""
    done = {item["id"] for item in items if is_done(item, state)}
    rows = []
    for item in items:
        why = exclusion(item, state, items=items, done=done, max_level=max_level)
        row = state.get("items", {}).get(item["id"], {})
        rows.append({"id": item["id"], "repository": item["repository"], "eligible": why is None,
                     "reason": "ELIGIBLE" if why is None else why[0], "detail": "" if why is None else why[1],
                     "attempts": row.get("attempts", 0)})
    return rows


def summarize_exclusions(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Per repository: how many items are eligible and a count of each exclusion reason (retired/complete omitted)."""
    summary: dict[str, Any] = {}
    for row in rows:
        entry = summary.setdefault(row["repository"], {"eligible": [], "excluded": {}})
        if row["eligible"]:
            entry["eligible"].append(row["id"])
        elif row["reason"] not in {"ALREADY_COMPLETE"} and not (row["reason"] == "NOT_APPROVED" and row["detail"] == "retired"):
            entry["excluded"][row["reason"]] = entry["excluded"].get(row["reason"], 0) + 1
    return summary


def ownership(items: list[dict[str, Any]], state: dict[str, Any], *, repository: str | None = None,
              path: str | None = None) -> list[dict[str, Any]]:
    """Who owns what: one row per item, for any agent to read before changing shared code (read-only)."""
    rows = []
    done = {item["id"] for item in items if is_done(item, state)}
    for item in items:
        files = edit_files(item)
        if (repository and item["repository"] != repository) or (path and path.replace("\\", "/") not in files):
            continue
        row = state.get("items", {}).get(item["id"], {})
        reservation = None
        if item.get("assignee") == AGENT_ID and row.get("outcome") in IN_FLIGHT:
            reservation = {"by": AGENT_ID, "outcome": row["outcome"], "packet_id": (row.get("packets") or [""])[-1],
                           "since_utc": row.get("updated_at_utc")}
        elif item["status"] == "approved" and item.get("assignee") != AGENT_ID:
            reservation = {"by": item.get("assignee"), "outcome": "ASSIGNED"}
        direct = item.get("direct") if isinstance(item.get("direct"), dict) else {}
        build = item.get("build") if isinstance(item.get("build"), dict) else {}
        units = [*direct.get("targets", []), *(a.get("name") for a in direct.get("add", []) if isinstance(a, dict))]
        conflicting = conflicts(item, items)
        rows.append({
            "id": item["id"], "assignee": item.get("assignee"), "repository": item["repository"],
            "status": item["status"], "state": slice_state(item, row, done=done, conflicting=conflicting),
            "files": sorted(files),
            "units": units or ([build["function_name"]] if build.get("function_name") else []),
            "depends_on": item["depends_on"], "reservation": reservation, "conflicts": conflicting,
            "evidence": {key: value for key, value in {
                "completion": item.get("completion"), "retirement": item.get("retirement"),
                "superseded_by": item.get("superseded_by"), "attempts": row.get("attempts"),
                "outcome": row.get("outcome"), "merged_at_utc": row.get("merged_at_utc")}.items() if value},
        })
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print the Iron God backlog ownership table (read-only).")
    parser.add_argument("--repository", help="only this repository, e.g. jweter/knowledge-engine-core")
    parser.add_argument("--path", help="only items that may change this repository-relative file")
    parser.add_argument("--release-repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--lane-root", type=Path, default=Path(os.environ.get("LOCALAPPDATA", "."))
                        / "ExponentialEngine" / "flow-state" / "iron-god-products")
    args = parser.parse_args(argv)
    items, rejected = load_backlog(args.release_repo)
    table = ownership(items, load_state(args.lane_root), repository=args.repository, path=args.path)
    json.dump({"agent": AGENT_ID, "items": table, "rejected": rejected}, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if not rejected else 1


if __name__ == "__main__":
    raise SystemExit(main())
