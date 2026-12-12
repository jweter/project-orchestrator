"""Best-effort, advisory-only mailbox integration for the resident Iron God loop.

Reads messages as UNTRUSTED ADVISORY data and emits bounded, factual lane-state
notifications. Never translates messages into grants, tasks, worker commands,
owner-control state, git operations or Product Reality evidence.

The adapter is fail-open for development: a missing/locked/corrupt mailbox
cannot block a supervisor iteration or create a competing runtime owner.
"""
from __future__ import annotations

import hashlib
import json
import uuid
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping

from . import mcp_coordination
from . import iron_god_structured_handoff as structured_handoff
from . import mcp_coordination_accountability as accountability
from .state_io import atomic_json

_LANE_STATUSES = frozenset({
    "DISPATCHED", "BLOCKED", "REPAIR_PENDING", "REPAIRING",
    "PUBLISH_PENDING", "AWAITING_CI", "ACCEPTED_LOCAL", "MERGED", "FAILED",
    "IDLE_NO_APPROVED_BACKLOG_ITEM", "IDLE_NO_READY_SLICE",
    "ORPHANED_PRODUCT_WORKER_OWNERSHIP", "ACTIVE_WORKER_STATE_UNVERIFIED",
    "WORKER_LAUNCH_UNCONFIRMED", "WAITING_FOR_MEMORY", "WAITING_FOR_CALIBRATION",
    "WAITING_FOR_RESOURCES", "WAITING_FOR_RUNTIME_LEASE", "PARKED",
})
# The lane adapter reads only a few fields from canonical state files. It
# NEVER forwards their arbitrary free-text error/details into assistant inboxes.
_TOKEN = re.compile(r"^[A-Za-z0-9._:/#@+-]{1,120}$")
_REPO = re.compile(r"^[A-Za-z0-9_.-]{1,60}/[A-Za-z0-9_.-]{1,60}$")
_RECIPIENTS = ("claude-code", "chatgpt")
_PUBLICATION_STATES = frozenset({
    "PUBLISH_PENDING", "AWAITING_CI", "REPAIR_PENDING", "REPAIRING",
    "BLOCKED", "MERGED", "AWAITING_OWNER_REVIEW",
})
_SHA = re.compile(r"^[a-f0-9]{40,64}$")
_PACKET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$")
_MAX_INBOX = 30
_MAX_REPORT_MESSAGES = 30
_MAX_PUBLICATIONS = 30
_STATUS_QUERY_BODY = "engine_status_v1"
_STATUS_QUERY_REFERENCE = "protocol:engine-status-v1"
_STATUS_QUERY_V2_BODY = "engine_status_v2"
_STATUS_QUERY_V2_REFERENCE = "protocol:engine-status-v2"
_MAX_STATUS_REPLIES_PER_PASS = 5


def _safe(value: Any, pattern: re.Pattern[str]) -> str:
    return value if isinstance(value, str) and pattern.fullmatch(value) else ""


def _mailbox_path(state_root: Path, local_appdata: str | None) -> Path | None:
    """Require the active installed state root, not a test or detached checkout."""
    if not local_appdata:
        return None
    base = Path(local_appdata)
    if not base.is_absolute():
        return None
    expected_state = base / "ExponentialEngine" / "flow-state"
    try:
        if Path(state_root).resolve() != expected_state.resolve():
            return None
    except OSError:
        return None
    return base / "ExponentialEngine" / "mailbox" / "coordination.sqlite"



_FAILURE_CODES = frozenset({
    "SLICE_TESTS_FAILED", "SLICE_TEST_ENVIRONMENT_UNUSABLE",
    "WORKER_EXITED_WITHOUT_HANDBACK", "EXECUTION_AUTHORITY_DENIED_BEFORE_START",
    "EXECUTION_AUTHORITY_REVOKED_DURING_SLICE_CHECKS",
    "PLAN_REJECTED", "BACKLOG_SLICE_INVALID", "PLAN_ALREADY_ATTEMPTED",
    "CHANGES_OUTSIDE_ALLOWED_PATHS", "SUPERVISOR_RECHECK_FAILED",
})
_BLOCKED_STATES = frozenset({
    "BLOCKED", "FAILED", "REPAIR_PENDING", "PARKED",
})


def _failure_projection(source_data: Mapping[str, Any], lane_path: Path, *, source: str) -> dict[str, str]:
    """Bounded diagnostic codes only; never publish raw worker text or paths."""
    summary = source_data.get("worker_summary")
    code = "UNCLASSIFIED"
    if isinstance(summary, str):
        prefix = summary.split(":", 1)[0]
        if prefix in _FAILURE_CODES:
            code = prefix
        elif summary == "worker verification failed":
            code = "CANON_WORKER_VERIFICATION_FAILED"
        elif summary == "canonical preflight failed":
            code = "CANONICAL_PREFLIGHT_FAILED"
    if source_data.get("verification_passed") is False:
        return {"failure_code": "SUPERVISOR_RECHECK_FAILED", "failure_evidence": "LANE_STATUS_ONLY"}
    result = {"failure_code": code, "failure_evidence": "LANE_STATUS_ONLY"}
    packet = _safe(source_data.get("packet_id"), re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$"))
    repo = _safe(source_data.get("repository"), _REPO)
    head = _safe(source_data.get("head_sha"), _SHA)
    if not packet or not repo or not head:
        return result
    # Only this exact packet's handback; no worker-supplied path or stale check.
    # A strict packet regex excludes separators and traversal.
    handback_path = lane_path.parent / "handbacks" / (packet + ".json")
    try:
        if not handback_path.is_file() or handback_path.stat().st_size > 128_000:
            return result
        handback = json.loads(handback_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return result
    identity_field = "probe_id" if source == "canon" else "packet_id"
    if (not isinstance(handback, dict) or handback.get(identity_field) != packet
            or handback.get("repository") != repo or handback.get("head_sha") != head
            or handback.get("status") != source_data.get("worker_status")):
        return result
    result["failure_evidence"] = "MATCHED_HANDBACK"
    checks = handback.get("verification")
    if not isinstance(checks, list) or not checks:
        return result
    # Canon runs the whole verification sequence even after a failure.
    # Product's final targeted check can supersede an earlier repaired failure.
    check = (next((row for row in checks if isinstance(row, dict) and row.get("ok") is False), None)
             if source == "canon" else checks[-1])
    if not isinstance(check, dict) or check.get("ok") is not False:
        return result
    command = check.get("command")
    output = check.get("output_tail")
    if not isinstance(command, str) or not isinstance(output, str):
        return result
    if command.startswith("python -m pytest "):
        result["failed_stage"] = "PYTEST"
        if "ImportError while loading conftest" in output:
            result["failure_code"] = "PYTEST_CONFTEST_IMPORT_FAILURE"
            if repo == "jweter/knowledge-engine-web" and "ModuleNotFoundError: No module named 'playwright'" in output:
                result["missing_dependency"] = "playwright"
    elif command.startswith("python -m mypy "):
        result["failed_stage"] = "MYPY"
    elif command.startswith("python -m ruff "):
        result["failed_stage"] = "RUFF"
    returncode = check.get("returncode")
    if type(returncode) is int and -255 <= returncode <= 255:
        result["exit_code"] = str(returncode)
    elif returncode is None and output == "TIMEOUT":
        result["failure_code"] = "CHECK_TIMEOUT"
    return result


def _lane_event(source: str, path: Path) -> dict[str, str] | None:
    try:
        if not path.is_file() or path.stat().st_size > 128_000:
            return None
        source_data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(source_data, dict):
        return None
    status = _safe(source_data.get("status"), _TOKEN)
    if status not in _LANE_STATUSES:
        return None
    repo = _safe(source_data.get("repository"), _REPO)
    packet = _safe(source_data.get("packet_id"), _TOKEN)
    worker = _safe(source_data.get("worker_status"), _TOKEN)
    # Do not expose arbitrary report data, grant tokens, paths or secrets.
    event = {"source": source, "status": status, "repository": repo,
             "packet_id": packet, "worker_status": worker}
    if status in _BLOCKED_STATES:
        event.update(_failure_projection(source_data, path, source=source))
    return event


def _publication_events(path: Path, *, after_packet: str = "") -> tuple[list[dict[str, str]], str]:
    """Read canonical publication ledger, not a nested execution-lane summary.

    An item transition is independently keyed by packet/repo/PR/state/head.
    We report the recorded outcome, never assert that CI or merge was just
    independently verified by the communication layer.
    """
    try:
        if not path.is_file() or path.stat().st_size > 2_000_000:
            return [], after_packet
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return [], after_packet
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), dict):
        return [], after_packet
    items = payload["items"]
    keys = sorted(k for k in items if isinstance(k, str) and _PACKET.fullmatch(k))
    # Bound the work per supervisor iteration, but preserve the exact cursor
    # so a long-lived publications ledger cannot hide newer PR outcomes.
    ahead = [k for k in keys if k > after_packet]
    selected = (ahead if ahead else keys)[:_MAX_PUBLICATIONS]
    events: list[dict[str, str]] = []
    for raw_packet in selected:
        item = items[raw_packet]
        if not isinstance(item, dict):
            continue
        status = _safe(item.get("state"), _TOKEN)
        packet = _safe(raw_packet, _PACKET)
        repository = _safe(item.get("repository"), _REPO)
        if status not in _PUBLICATION_STATES or not packet or not repository:
            continue
        pr = item.get("pr")
        number = pr.get("number") if isinstance(pr, dict) else None
        pr_number = str(number) if type(number) is int and 0 < number <= 999999999 else ""
        events.append({
            "source": "publication",
            "status": status,
            "packet_id": packet,
            "repository": repository,
            "pr_number": pr_number,
            "head_sha": _safe(item.get("head_sha"), _SHA),
            "merged_sha": _safe(item.get("merged_sha"), _SHA),
        })
    return events, (selected[-1] if selected else after_packet)


def _event_key(event: Mapping[str, str], recipient: str) -> str:
    """Same reported snapshot = same advisory message across cycles/restarts."""
    encoded = json.dumps({"event": event, "recipient": recipient}, sort_keys=True)
    return "engine-" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _publish_lane_events(db: Path, state_root: Path, *,
                         publication_after: str = "") -> tuple[list[dict[str, Any]], str]:
    observed: list[dict[str, Any]] = []
    events: list[dict[str, str]] = []
    for source, path in (
        ("product", state_root / "iron-god-products" / "lane-status.json"),
        ("canon", state_root / "iron-god-canon" / "lane-status.json"),
    ):
        event = _lane_event(source, path)
        if event is not None:
            events.append(event)
    # Publication transitions are persisted in their own authoritative ledger.
    # Top-level lane status often still reads IMPLEMENTING or DISPATCHED
    # after an independent PR reaches AWAITING_CI or MERGED.
    publication_events, publication_cursor = _publication_events(
        state_root / "iron-god-products" / "publications.json",
        after_packet=publication_after,
    )
    events.extend(publication_events)
    for event in events:
        trust = ("UNVERIFIED_REPORTED_PUBLICATION_STATE" if event["source"] == "publication"
                 else "UNVERIFIED_REPORTED_LANE_STATUS")
        content = json.dumps({
            **event, "trust": trust,
            "next": "Check canonical state and exact GitHub evidence",
        }, sort_keys=True)
        reference = ("PR#" + event["pr_number"] if event.get("pr_number")
                     else event.get("packet_id", ""))[:120]
        for recipient in _RECIPIENTS:
            result = mcp_coordination.post_message(
                db, sender_label="iron-god", recipient=recipient,
                kind="status", body=content,
                reference=reference,
                idempotency_key=_event_key(event, recipient),
            )
            observed.append({
                "source": event["source"], "recipient": recipient,
                "message_id": result["message_id"],
                "replayed": bool(result["replayed"]),
            })
    return observed, publication_cursor


def _read_inbox(db: Path, *, after_seq: int = 0) -> dict[str, Any]:
    """Page pending-only messages, never converting their bodies to work."""
    page = mcp_coordination.list_pending_messages(
        db, recipient_label="iron-god", after_seq=after_seq, limit=_MAX_INBOX,
    )
    messages = page["messages"]
    # Deliberately omit untrusted message bodies from supervisor state.
    envelopes = [{
        "message_id": message["message_id"], "seq": message["seq"],
        "sender_label": message["sender_label"],
        "kind": message["kind"], "reference": message["reference"],
        "trust": "UNTRUSTED_ADVISORY_NOT_AUTHORIZATION",
    } for message in messages[:_MAX_REPORT_MESSAGES]]
    return {
        "status": page["status"],
        "observed": len(messages),
        "unacknowledged": page["pending_total"],
        "messages": envelopes,
        "has_more": page["pending_total"] > len(messages),
        "next_seq": page["next_seq"],
        "wrapped": page["wrapped"],
    }


def _reported_status_snapshot(state_root: Path, *, response_to: str) -> str:
    """Bounded advisory reply; *reported* statuses are never owner or CI authority."""
    sources = mcp_coordination.engine_snapshot(state_root).get("sources", {})
    rows: dict[str, dict[str, str]] = {}
    allowed = {"status": _TOKEN, "repository": _REPO, "packet_id": _PACKET,
               "actor_revision": _SHA}
    for label in ("product", "canon", "supervisor"):
        source = sources.get(label, {}) if isinstance(sources, dict) else {}
        row = source if isinstance(source, dict) else {}
        values = {field: _safe(row.get(field), pattern)
                  for field, pattern in allowed.items()}
        rows[label] = {key: value for key, value in values.items() if value}
        rows[label].setdefault("status", "UNAVAILABLE")
    return json.dumps({
        "schema_version": 1,
        "response_to": response_to,
        "status": "REPORTED_NOT_INDEPENDENTLY_VERIFIED",
        "sources": rows,
        "authority": "ADVISORY_ONLY_NO_OWNER_GRANTS",
    }, sort_keys=True)


def _reported_status_v2(state_root: Path, *, response_to: str) -> str:
    """Read current Canon/Product and SQLite history without forwarding secrets."""
    from . import iron_god_observability

    report = iron_god_observability.diagnostics(state_root, history_limit=3)
    lanes = report["lanes"]
    return json.dumps({
        "schema_version": 2,
        "response_to": response_to,
        "status": "REPORTED_NOT_INDEPENDENTLY_VERIFIED",
        "observed_at_utc": report["observed_at_utc"],
        "engine_status": report["status"],
        "reason": report["reason"],
        "release_sha": report["supervisor"]["release_sha"],
        "canon": {"status": lanes["canon"].get("status")},
        "product": {key: lanes["product"].get(key) for key in ("status", "repository", "packet_id")},
        "resources": report["resources"],
        "frontier": {"eligibility_fresh": report["frontier"]["eligibility_fresh"],
                     "eligible": report["frontier"]["eligibility"].get("eligible"),
                     "exclusions": dict(list(report["frontier"]["eligibility"].get("reasons", {}).items())[:8]),
                     "approved_roadmap_items": report["frontier"]["refill"].get("approved_roadmap_items")},
        "recent_events": report["recent_events"],
        "recovery_advice": report["recovery_advice"],
        "authority": "ADVISORY_ONLY_NO_OWNER_GRANTS",
    }, sort_keys=True)


def _verified_replay_body(previous: Mapping[str, Any],
                          request: Mapping[str, Any], *,
                          protocol_ref: str = _STATUS_QUERY_REFERENCE) -> str:
    """Never mark a query handled based on an unrelated or forged prior post."""
    if (previous.get("recipient") != request["sender_label"]
            or previous.get("kind") != "status"
            or previous.get("reference") != protocol_ref):
        raise ValueError("STATUS_REPLY_REPLAY_MISMATCH")
    try:
        payload = json.loads(previous["body"])
    except (TypeError, ValueError) as exc:
        raise ValueError("STATUS_REPLY_REPLAY_INVALID") from exc
    if (not isinstance(payload, dict)
            or payload.get("response_to") != request["message_id"]
            or payload.get("status") != "REPORTED_NOT_INDEPENDENTLY_VERIFIED"
            or payload.get("authority") != "ADVISORY_ONLY_NO_OWNER_GRANTS"):
        raise ValueError("STATUS_REPLY_REPLAY_INVALID")
    return previous["body"]


def _answer_status_queries(db: Path, state_root: Path, *, after_seq: int,
                           failures: list[dict[str, str]] | None = None) -> list[dict[str, str]]:
    """Only exact read-only protocol queries receive a response and consumption ack.

    Handoffs, owner-like instructions, mismatched references and broadcasts stay
    unacknowledged for explicit review. The response is durable *before* ack.
    If an ack fails, the same idempotency key replays the reply on the next pass.
    """
    page = mcp_coordination.list_pending_messages(
        db, recipient_label="iron-god", after_seq=after_seq, limit=_MAX_INBOX,
        status_queries_only=True,
    )
    results: list[dict[str, str]] = []
    for message in page["messages"]:
        if len(results) >= _MAX_STATUS_REPLIES_PER_PASS:
            break
        if (message["recipient"] != "iron-god"
                or message["sender_label"] not in _RECIPIENTS
                or message["kind"] != "question"):
            continue
        v1 = (message["body"] == _STATUS_QUERY_BODY
              and message["reference"] == _STATUS_QUERY_REFERENCE)
        v2 = (message["body"] == _STATUS_QUERY_V2_BODY
              and message["reference"] == _STATUS_QUERY_V2_REFERENCE)
        if not (v1 or v2):
            continue
        protocol_ref = _STATUS_QUERY_REFERENCE if v1 else _STATUS_QUERY_V2_REFERENCE
        reply_key = ("engine-status-response:" if v1 else "engine-status-v2-response:") + message["message_id"]
        previous = mcp_coordination.lookup_posted_message(
            db, sender_label="iron-god", idempotency_key=reply_key,
        )
        try:
            text = (_verified_replay_body(previous, message, protocol_ref=protocol_ref) if previous
                    else (_reported_status_snapshot(state_root, response_to=message["message_id"])
                          if v1 else _reported_status_v2(state_root, response_to=message["message_id"])))
        except ValueError as exc:
            if str(exc) not in {"STATUS_REPLY_REPLAY_MISMATCH", "STATUS_REPLY_REPLAY_INVALID"}:
                raise
            if failures is None:
                raise
            mcp_coordination.record_diagnostic_conflict(
                db, message_id=message["message_id"], reason=str(exc),
            )
            failures.append({"request_id": message["message_id"], "reason": str(exc)})
            continue
        try:
            response = mcp_coordination.post_message(
                db, sender_label="iron-god", recipient=message["sender_label"],
                kind="status", body=text, idempotency_key=reply_key,
                reference=protocol_ref,
            )
        except ValueError as exc:
            if str(exc) in {"INVALID_MESSAGE_BODY", "LIKELY_SECRET_IN_MESSAGE"} and failures is not None:
                mcp_coordination.record_processing_disposition(
                    db, recipient_label="iron-god", message_id=message["message_id"],
                    event_key="diagnostic-failure:" + uuid.uuid4().hex, state="RETRYABLE_FAILURE",
                    evidence_reference="error:" + str(exc),
                )
                failures.append({"request_id": message["message_id"], "reason": str(exc)})
                continue
            if str(exc) != "IDEMPOTENCY_CONFLICT":
                raise
            # A second actor may have posted the same response concurrently.
            # Re-read its immutable contents rather than sending a duplicate.
            prior = mcp_coordination.lookup_posted_message(
                db, sender_label="iron-god", idempotency_key=reply_key,
            )
            if prior is None:
                raise
            _verified_replay_body(prior, message, protocol_ref=protocol_ref)
            response = prior
        receipt = mcp_coordination.record_processing_disposition(
            db, recipient_label="iron-god", message_id=message["message_id"],
            event_key="diagnostic-handled", state="HANDLED",
            evidence_reference="message:" + response["message_id"],
        )
        results.append({
            "request_id": message["message_id"],
            "response_id": response["message_id"],
            "recipient": message["sender_label"],
            "acknowledged_at_utc": receipt["recorded_at_utc"],
        })
    return results


def _acknowledge_structured_reviews(
    db: Path, page: Mapping[str, Any], *, failures: list[dict[str, str]],
) -> list[dict[str, str]]:
    """Confirm only validated tracked handoffs, never arbitrary mailbox prose.

    ACCEPTED means received for *advisory review*, not accepted engineering
    work. The existing disposition writer posts a correlated response before
    its acknowledgment. An interrupted response can be replayed safely.
    """
    received: list[dict[str, str]] = []
    for item in page.get("items", []):
        if item.get("status") != "STRUCTURED_REVIEW":
            continue  # Expired, legacy, malformed and ambiguous mail stays pending.
        request_id = item["request_id"]
        try:
            handoff = structured_handoff.read_engineering_handoff(
                db, participant="iron-god", request_id=request_id,
            )
            if handoff["recipient"] != "iron-god" or handoff["sender"] not in _RECIPIENTS:
                continue
            reply = accountability.record_disposition(
                db, actor_label="iron-god", request_id=request_id,
                state="ACCEPTED", event_key="structured-received-v1",
                evidence_reference="protocol:engineering-handoff-v1",
            )
            received.append({
                "request_id": request_id,
                "response_id": reply["response_message_id"],
                "status": "RECEIVED_FOR_REVIEW_ONLY",
            })
        except ValueError as exc:
            # Never forward untrusted body, private path or arbitrary exception.
            failures.append({
                "request_id": request_id, "reason": (
                    str(exc) if str(exc) in {
                        "PREVIOUS_DISPOSITION_REPLY_PENDING",
                        "INVALID_DISPOSITION_TRANSITION",
                        "HANDOFF_ENVELOPE_MISMATCH",
                        "HANDOFF_REFERENCE_MISMATCH",
                        "DISPOSITION_REPLAY_CONFLICT",
                        "IDEMPOTENCY_CONFLICT",
                    } else "HANDOFF_RECEIPT_UNVERIFIED"
                ),
            })
    return received


def _inbox_cursor(state_root: Path) -> int:
    """Recover the last completed scan, not an unpersisted process cursor."""
    path = state_root / "iron-god-mailbox-observation.json"
    try:
        if not path.is_file() or path.stat().st_size > 128_000:
            return 0
        previous = json.loads(path.read_text(encoding="utf-8"))
        if previous.get("status") != "OBSERVED":
            return 0
        cursor = previous.get("last_message_seq")
        return cursor if type(cursor) is int and cursor >= 0 else 0
    except (OSError, ValueError, TypeError, AttributeError):
        return 0


def _handoff_cursor(state_root: Path) -> int:
    path = state_root / "iron-god-mailbox-observation.json"
    try:
        if not path.is_file() or path.stat().st_size > 128_000:
            return 0
        report = json.loads(path.read_text(encoding="utf-8"))
        value = report.get("structured_handoffs", {}).get("next_seq", 0)
        return value if type(value) is int and value >= 0 else 0
    except (OSError, ValueError, TypeError, AttributeError):
        return 0


def _recovery_cursor(state_root: Path) -> int:
    path = state_root / "iron-god-mailbox-observation.json"
    try:
        if not path.is_file() or path.stat().st_size > 128_000:
            return 0
        report = json.loads(path.read_text(encoding="utf-8"))
        value = report.get("reply_recovery_next_seq", 0)
        return value if type(value) is int and value >= 0 else 0
    except (OSError, ValueError, TypeError, AttributeError):
        return 0


def _publication_cursor(state_root: Path) -> str:
    """Resume bounded publication-ledger scanning after restart."""
    path = state_root / "iron-god-mailbox-observation.json"
    try:
        if not path.is_file() or path.stat().st_size > 128_000:
            return ""
        previous = json.loads(path.read_text(encoding="utf-8"))
        if previous.get("status") != "OBSERVED":
            return ""
        return _safe(previous.get("last_publication_packet"), _PACKET)
    except (OSError, ValueError, TypeError, AttributeError):
        return ""


def advisory_supervisor_pass(
    state_root: Path,
    *,
    local_appdata: str | None = None,
    publish: bool = True,
) -> dict[str, Any]:
    """One bounded observation pass from an already-authorized supervisor loop.

    The function has no effect on control state, worker claims or owner gates.
    Publishing is optional for read-only diagnostics and tests. All failures
    return a status; communication must NEVER prevent product development.
    """
    state_root = Path(state_root)
    base = os.environ.get("LOCALAPPDATA") if local_appdata is None else local_appdata
    db = _mailbox_path(state_root, base)
    if db is None:
        return {"status": "SKIPPED_NOT_PINNED_STATE_ROOT"}
    if not db.is_file():
        return {"status": "MAILBOX_NOT_INITIALIZED"}
    try:
        with mcp_coordination.resident_wait_budget():
            cursor = _inbox_cursor(state_root)
            failures: list[dict[str, str]] = []
            handled = _answer_status_queries(db, state_root, after_seq=cursor, failures=failures) if publish else []
            # Replay only already-recorded dispositions before checking freshness.
            # A crash can leave a durable ACCEPTED event without its reply or
            # receipt; expiry must never strand that existing event.
            recovered_replies: list[dict[str, str]] = []
            recovery_error_type: str | None = None
            recovery_failures: list[dict[str, str]] = []
            recovery_next_seq = _recovery_cursor(state_root)
            if publish:
                try:
                    recovery = accountability.recover_pending_replies(
                        db, actor_label="iron-god", limit=5, after_seq=recovery_next_seq,
                    )
                    recovered_replies = recovery["recovered"]
                    recovery_failures = recovery["failures"]
                    recovery_next_seq = recovery["next_seq"]
                except (OSError, ValueError) as exc:
                    # One poisoned historical receipt must not block valid new
                    # requests or the rest of the supervisor iteration.
                    recovery_error_type = type(exc).__name__
            handoff_page = structured_handoff.pending_handoff_page(
                db, participant="iron-god", after_seq=_handoff_cursor(state_root),
            )
            handoff_failures: list[dict[str, str]] = []
            handoff_receipts = (
                _acknowledge_structured_reviews(db, handoff_page, failures=handoff_failures)
                if publish else []
            )
            inbox = _read_inbox(db, after_seq=cursor)
            publication_cursor = _publication_cursor(state_root)
            if publish:
                posted, publication_cursor = _publish_lane_events(
                    db, state_root, publication_after=publication_cursor,
                )
            else:
                posted = []
            result: dict[str, Any] = {
                "schema_version": 1,
                "status": "OBSERVED",
                "observed_at_utc": datetime.now(UTC).isoformat(),
                "pending_unacknowledged": inbox["unacknowledged"],
                "last_message_seq": inbox["next_seq"],
                "last_publication_packet": publication_cursor,
                "inbox": inbox, "published": posted,
                "handled_status_requests": handled,
                "backlog": mcp_coordination.backlog_reconciliation(db, recipient_label="iron-god"),
                "structured_handoffs": handoff_page,
                "structured_handoff_receipts": handoff_receipts,
                "recovered_previously_recorded_replies": recovered_replies,
                "reply_recovery_error_type": recovery_error_type,
                "reply_recovery_failures": recovery_failures,
                "reply_recovery_next_seq": recovery_next_seq,
                "structured_handoff_receipt_conflicts": handoff_failures,
                "status_request_conflicts": failures,
                "authority": "ADVISORY_ONLY_NO_EXECUTION_GRANTS",
            }
            # Recording observations is not an acknowledgement. The engine should
            # explicitly process a message before calling ack_message with its ID.
            atomic_json(state_root / "iron-god-mailbox-observation.json", result)
            if failures and not handled:
                return {**result, "status": "MAILBOX_UNAVAILABLE", "error_type": "ValueError"}
            return result
    except Exception as exc:
        # Do not write the exception text: external paths or secrets may appear.
        return {"status": "MAILBOX_UNAVAILABLE", "error_type": type(exc).__name__}
