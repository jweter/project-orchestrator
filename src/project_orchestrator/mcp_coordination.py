"""Advisory-only SQLite inbox for cross-assistant handoffs.

No execution, owner-control, lease, product-acceptance or GitHub merge authority
is conveyed by this module. Not wired into the resident engine by default.
"""
from __future__ import annotations

import json
from contextvars import ContextVar
from contextlib import contextmanager
import re
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

RECIPIENTS = frozenset({"chatgpt", "claude-code", "iron-god", "operator", "all"})
SENDERS = frozenset({"chatgpt", "claude-code", "iron-god", "operator"})
KINDS = frozenset({"status", "handoff", "question", "evidence", "notification", "decision_request"})
MAX_MESSAGE_CHARS = 3000
MAX_REFERENCE_CHARS = 200
MAX_PAGE = 100
MAX_DIAGNOSTIC_FAILURES = 3
# The resident advisory pass has a short deadline for connection busy waits.
# After expiry, uncontended operations can still proceed without waiting.
# Interactive clients retain the ordinary timeout. No process-global mutation.
_resident_deadline: ContextVar[float | None] = ContextVar("mailbox_deadline", default=None)


@contextmanager
def resident_wait_budget(seconds: float = 0.5):
    token = _resident_deadline.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        _resident_deadline.reset(token)


def _busy_seconds() -> float:
    deadline = _resident_deadline.get()
    if deadline is None:
        return 10.0
    # Expiry removes permission to wait, not permission to use an unlocked DB.
    return max(0.0, min(10.0, deadline - time.monotonic()))

_KEY = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_REFERENCE = re.compile(r"^[A-Za-z0-9._:/#@+-]{0,200}$")
_SENSITIVE = re.compile(r"(?i)(?:bearer\s+\S+|-----BEGIN\s+[^-]+PRIVATE KEY-----|\b(?:sk-|ghp_|gho_|github_pat_)[a-zA-Z0-9_\-]{8,})")


_LEGACY_UUID = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}")


def _valid_existing_message_id(value: object) -> bool:
    """Exact stored key, never normalize or alias an existing immutable record."""
    return isinstance(value, str) and bool(
        re.fullmatch(r"[a-f0-9]{32}", value) or _LEGACY_UUID.fullmatch(value)
    )


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _path(path: Path) -> Path:
    db_path = Path(path)
    if not db_path.is_absolute() or db_path.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}:
        raise ValueError("ABSOLUTE_SQLITE_DB_PATH_REQUIRED")
    if not db_path.parent.is_dir():
        raise ValueError("COORDINATION_DB_PARENT_MISSING")
    return db_path


def _check_principal(principal: str, *, recipient: bool = False) -> str:
    expected = RECIPIENTS if recipient else SENDERS
    if principal not in expected:
        raise ValueError("UNRECOGNIZED_ADVISORY_LABEL")
    return principal


def _connect(path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    db_path = _path(path)
    if read_only:
        # Read-only opens never create or modify a database or journal.
        # as_uri() percent-encodes the path (a "#" or "?" in it would otherwise end the filename and drop mode=ro)
        uri = f"{db_path.as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=_busy_seconds(), isolation_level=None)
    else:
        # Two MCP clients can first-create one database at the same instant.
        # SQLite's busy_timeout does not serialize simultaneous changes to
        # journal_mode on a not-yet-initialized file. Retry that narrow race
        # with fresh connections, and fail closed after a bounded interval.
        for attempt in range(20):
            connection = sqlite3.connect(str(db_path), timeout=_busy_seconds(), isolation_level=None)
            try:
                if str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
                    connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("PRAGMA synchronous=FULL")
                break
            except sqlite3.OperationalError as exc:
                connection.close()
                if "locked" not in str(exc).lower() or attempt == 19 or _resident_deadline.get() is not None:
                    raise
                time.sleep(0.03 * (attempt + 1))
    connection.execute("PRAGMA foreign_keys=ON")
    connection.row_factory = sqlite3.Row
    return connection


def initialize(path: Path) -> None:
    """Initialize only the advisory DB; never touch the existing lease DB."""
    with closing(_connect(path)) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            raise ValueError("UNSUPPORTED_COORDINATION_SCHEMA")
        # A single IMMEDIATE transaction prevents concurrent clients from
        # observing a half-created schema after interrupted initialization.
        db.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS messages (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id TEXT NOT NULL UNIQUE,
            sender_label TEXT NOT NULL,
            recipient TEXT NOT NULL,
            kind TEXT NOT NULL,
            body TEXT NOT NULL,
            reference TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            created_at_utc TEXT NOT NULL,
            UNIQUE(sender_label, idempotency_key)
        );
        CREATE TABLE IF NOT EXISTS receipts (
            message_id TEXT NOT NULL REFERENCES messages(message_id),
            recipient_label TEXT NOT NULL,
            acknowledged_at_utc TEXT NOT NULL,
            PRIMARY KEY (message_id, recipient_label)
        );
        CREATE TRIGGER IF NOT EXISTS messages_immutable_update
          BEFORE UPDATE ON messages BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_MESSAGE'); END;
        CREATE TRIGGER IF NOT EXISTS messages_immutable_delete
          BEFORE DELETE ON messages BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_MESSAGE'); END;
        CREATE TRIGGER IF NOT EXISTS receipts_immutable_update
          BEFORE UPDATE ON receipts BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_RECEIPT'); END;
        CREATE TRIGGER IF NOT EXISTS receipts_immutable_delete
          BEFORE DELETE ON receipts BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_RECEIPT'); END;
        PRAGMA user_version=1;
        COMMIT;
        """)


def _message(row: sqlite3.Row) -> dict:
    return {key: row[key] for key in ("seq", "message_id", "sender_label", "recipient", "kind",
                                      "body", "reference", "idempotency_key", "created_at_utc")}


def post_message(path: Path, *, sender_label: str, recipient: str, kind: str,
                 body: str, idempotency_key: str, reference: str = "") -> dict:
    """Durably append advisory text; idempotent even across process restarts."""
    _check_principal(sender_label)
    _check_principal(recipient, recipient=True)
    if kind not in KINDS:
        raise ValueError("UNRECOGNIZED_MESSAGE_KIND")
    if not isinstance(body, str) or not body.strip() or len(body) > MAX_MESSAGE_CHARS:
        raise ValueError("INVALID_MESSAGE_BODY")
    if _SENSITIVE.search(body):
        raise ValueError("LIKELY_SECRET_IN_MESSAGE")
    if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
        raise ValueError("INVALID_IDEMPOTENCY_KEY")
    if not isinstance(reference, str) or not _REFERENCE.fullmatch(reference):
        raise ValueError("INVALID_MESSAGE_REFERENCE")
    initialize(path)
    with closing(_connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            existing = db.execute(
                "SELECT * FROM messages WHERE sender_label=? AND idempotency_key=?",
                (sender_label, idempotency_key),
            ).fetchone()
            if existing is not None:
                if (existing["recipient"], existing["kind"], existing["body"], existing["reference"]) != (
                    recipient, kind, body, reference
                ):
                    raise ValueError("IDEMPOTENCY_CONFLICT")
                result = {**_message(existing), "replayed": True}
            else:
                message_id = uuid.uuid4().hex
                db.execute(
                    "INSERT INTO messages (message_id, sender_label, recipient, kind, body, reference, "
                    "idempotency_key, created_at_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (message_id, sender_label, recipient, kind, body, reference, idempotency_key, _utc()),
                )
                result = {**_message(db.execute(
                    "SELECT * FROM messages WHERE message_id=?", (message_id,)
                ).fetchone()), "replayed": False}
            db.execute("COMMIT")
            return result
        except BaseException:
            db.execute("ROLLBACK")
            raise


def list_messages(path: Path, *, recipient_label: str, after_seq: int = 0,
                  limit: int = 30) -> dict:
    _check_principal(recipient_label)
    if not isinstance(after_seq, int) or after_seq < 0:
        raise ValueError("INVALID_CURSOR")
    if not isinstance(limit, int) or not 1 <= limit <= MAX_PAGE:
        raise ValueError("INVALID_PAGE_SIZE")
    db_path = _path(path)
    if not db_path.exists():
        return {"status": "UNINITIALIZED", "messages": [], "next_seq": after_seq}
    with closing(_connect(db_path, read_only=True)) as db:
        rows = db.execute(
            "SELECT m.*, (r.message_id IS NOT NULL) AS acknowledged "
            "FROM messages AS m LEFT JOIN receipts AS r ON r.message_id=m.message_id "
            "AND r.recipient_label=? WHERE m.seq>? AND (m.recipient=? OR m.recipient='all') "
            "ORDER BY m.seq ASC LIMIT ?",
            (recipient_label, after_seq, recipient_label, limit),
        ).fetchall()
    messages = [{**_message(row), "acknowledged": bool(row["acknowledged"])} for row in rows]
    return {"status": "OK", "messages": messages,
            "next_seq": messages[-1]["seq"] if messages else after_seq}


def list_pending_messages(path: Path, *, recipient_label: str,
                          after_seq: int = 0, limit: int = 30,
                          status_queries_only: bool = False) -> dict:
    """Read only unacknowledged advisories, independent of historical acks.

    A bounded cursor advances across pending rows and wraps when it reaches
    the end. It cannot be permanently stranded behind old acknowledged rows.
    pending_total describes the full inbox, not only this page.
    """
    _check_principal(recipient_label)
    if not isinstance(after_seq, int) or isinstance(after_seq, bool) or after_seq < 0:
        raise ValueError("INVALID_CURSOR")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_PAGE:
        raise ValueError("INVALID_PAGE_SIZE")
    if type(status_queries_only) is not bool:
        raise ValueError("INVALID_PENDING_FILTER")
    if status_queries_only and recipient_label != "iron-god":
        raise ValueError("STATUS_QUERY_FILTER_REQUIRES_ENGINE")
    db_path = _path(path)
    if not db_path.exists():
        return {"status": "UNINITIALIZED", "pending_total": 0, "messages": [],
                "next_seq": after_seq, "wrapped": False}
    condition = ("(m.recipient=? OR m.recipient='all') "
                 "AND NOT EXISTS (SELECT 1 FROM receipts AS r "
                 "WHERE r.message_id=m.message_id AND r.recipient_label=?)")
    args = (recipient_label, recipient_label)
    if status_queries_only:
        # Only exact supported read-only questions bypass ordinary advisory
        # backlog. The consumer still independently checks each envelope.
        condition += (
            " AND m.recipient='iron-god' AND m.sender_label IN ('chatgpt','claude-code')"
            " AND m.kind='question' AND ((m.body='engine_status_v1'"
            " AND m.reference='protocol:engine-status-v1') OR (m.body='engine_status_v2'"
            " AND m.reference='protocol:engine-status-v2'))"
        )
    with closing(_connect(db_path, read_only=True)) as db:
        db.execute("BEGIN")
        if status_queries_only and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='diagnostic_conflicts'"
        ).fetchone():
            condition += " AND NOT EXISTS (SELECT 1 FROM diagnostic_conflicts d WHERE d.message_id=m.message_id)"
        if status_queries_only and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='processing_dispositions'"
        ).fetchone():
            condition += (
                " AND NOT EXISTS (SELECT 1 FROM processing_dispositions p"
                " WHERE p.message_id=m.message_id AND p.recipient_label='iron-god'"
                " AND p.state='ESCALATED' AND p.event_key='diagnostic-retry-exhausted')"
            )
        total = db.execute(
            "SELECT COUNT(*) FROM messages AS m WHERE " + condition, args
        ).fetchone()[0]
        rows = db.execute(
            "SELECT m.* FROM messages AS m WHERE " + condition +
            " AND m.seq>? ORDER BY m.seq ASC LIMIT ?",
            (*args, after_seq, limit),
        ).fetchall()
        wrapped = bool(total and not rows and after_seq > 0)
        if wrapped:
            rows = db.execute(
                "SELECT m.* FROM messages AS m WHERE " + condition +
                " ORDER BY m.seq ASC LIMIT ?",
                (*args, limit),
            ).fetchall()
    messages = [_message(row) for row in rows]
    return {"status": "OK", "pending_total": total, "messages": messages,
            "next_seq": messages[-1]["seq"] if messages else after_seq,
            "wrapped": wrapped}


def record_diagnostic_conflict(path: Path, *, message_id: str, reason: str) -> None:
    """Persist a deterministic replay conflict, not a consumption receipt.

    Additive v1 extension: older clients still see the unresolved message.
    Only the resident diagnostic consumer uses this quarantine.
    """
    if not isinstance(message_id, str) or not re.fullmatch(r"[a-f0-9]{32}", message_id):
        raise ValueError("INVALID_MESSAGE_ID")
    if reason not in {"STATUS_REPLY_REPLAY_MISMATCH", "STATUS_REPLY_REPLAY_INVALID"}:
        raise ValueError("INVALID_DIAGNOSTIC_CONFLICT")
    with closing(_connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("UNSUPPORTED_COORDINATION_SCHEMA")
            row = db.execute("SELECT * FROM messages WHERE message_id=?", (message_id,)).fetchone()
            if (row is None or row["recipient"] != "iron-god"
                    or row["sender_label"] not in {"chatgpt", "claude-code"}
                    or row["kind"] != "question"
                    or (row["body"], row["reference"]) not in {
                        ("engine_status_v1", "protocol:engine-status-v1"),
                        ("engine_status_v2", "protocol:engine-status-v2"),
                    }):
                raise ValueError("NOT_ENGINE_DIAGNOSTIC")
            db.execute("""CREATE TABLE IF NOT EXISTS diagnostic_conflicts (
                message_id TEXT PRIMARY KEY REFERENCES messages(message_id),
                reason TEXT NOT NULL, recorded_at_utc TEXT NOT NULL)""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS diagnostic_conflicts_no_update
                BEFORE UPDATE ON diagnostic_conflicts
                BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_DIAGNOSTIC_CONFLICT'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS diagnostic_conflicts_no_delete
                BEFORE DELETE ON diagnostic_conflicts
                BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_DIAGNOSTIC_CONFLICT'); END""")
            db.execute("INSERT OR IGNORE INTO diagnostic_conflicts VALUES (?,?,?)",
                       (message_id, reason, _utc()))
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise


def lookup_posted_message(path: Path, *, sender_label: str,
                          idempotency_key: str) -> dict | None:
    """Read an existing idempotent outbound message without creating a DB.

    Used to recover a posted-but-not-yet-acknowledged advisory response after
    a crash. The caller must verify the envelope before treating it as handled.
    """
    _check_principal(sender_label)
    if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
        raise ValueError("INVALID_IDEMPOTENCY_KEY")
    db_path = _path(path)
    if not db_path.exists():
        return None
    with closing(_connect(db_path, read_only=True)) as db:
        row = db.execute(
            "SELECT * FROM messages WHERE sender_label=? AND idempotency_key=?",
            (sender_label, idempotency_key),
        ).fetchone()
    return _message(row) if row is not None else None


def ack_message(path: Path, *, recipient_label: str, message_id: str) -> dict:
    """Append a consumption receipt; never releases any ownership claim."""
    _check_principal(recipient_label)
    if not _valid_existing_message_id(message_id):
        raise ValueError("INVALID_MESSAGE_ID")
    db_path = _path(path)
    if not db_path.exists():
        raise ValueError("MESSAGE_NOT_FOUND")
    with closing(_connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            message = db.execute("SELECT recipient FROM messages WHERE message_id=?", (message_id,)).fetchone()
            if message is None:
                raise ValueError("MESSAGE_NOT_FOUND")
            if message["recipient"] not in {recipient_label, "all"}:
                raise ValueError("RECIPIENT_MISMATCH")
            old = db.execute("SELECT acknowledged_at_utc FROM receipts "
                             "WHERE message_id=? AND recipient_label=?",
                             (message_id, recipient_label)).fetchone()
            if old is None:
                at = _utc()
                db.execute("INSERT INTO receipts (message_id,recipient_label,acknowledged_at_utc) "
                           "VALUES(?,?,?)", (message_id, recipient_label, at))
            else:
                at = old["acknowledged_at_utc"]
            db.execute("COMMIT")
            return {"message_id": message_id, "recipient_label": recipient_label,
                    "acknowledged_at_utc": at, "replayed": old is not None}
        except BaseException:
            db.execute("ROLLBACK")
            raise



def record_processing_disposition(
    path: Path, *, recipient_label: str, message_id: str,
    event_key: str, state: str, evidence_reference: str = "",
) -> dict:
    """Append a recipient's advisory disposition, never an execution grant.

    HANDLED requires an evidence reference and atomically creates a receipt.
    Other dispositions deliberately leave the original message pending.
    """
    _check_principal(recipient_label)
    if not isinstance(message_id, str) or not re.fullmatch(r"[a-f0-9]{32}", message_id):
        raise ValueError("INVALID_MESSAGE_ID")
    if not isinstance(event_key, str) or not _KEY.fullmatch(event_key):
        raise ValueError("INVALID_EVENT_KEY")
    if state not in {"OBSERVED", "DEFERRED", "RETRYABLE_FAILURE", "ESCALATED", "HANDLED"}:
        raise ValueError("INVALID_PROCESSING_STATE")
    if not isinstance(evidence_reference, str) or not _REFERENCE.fullmatch(evidence_reference):
        raise ValueError("INVALID_MESSAGE_REFERENCE")
    if state == "HANDLED" and not evidence_reference:
        raise ValueError("HANDLING_REQUIRES_EVIDENCE")
    db_path = _path(path)
    if not db_path.is_file():
        raise ValueError("MESSAGE_NOT_FOUND")
    with closing(_connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("UNSUPPORTED_COORDINATION_SCHEMA")
            message = db.execute("SELECT recipient FROM messages WHERE message_id=?", (message_id,)).fetchone()
            if message is None:
                raise ValueError("MESSAGE_NOT_FOUND")
            if message["recipient"] not in {recipient_label, "all"}:
                raise ValueError("RECIPIENT_MISMATCH")
            db.execute("""CREATE TABLE IF NOT EXISTS processing_dispositions (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT NOT NULL REFERENCES messages(message_id),
                recipient_label TEXT NOT NULL, event_key TEXT NOT NULL,
                state TEXT NOT NULL, evidence_reference TEXT NOT NULL,
                recorded_at_utc TEXT NOT NULL,
                UNIQUE(message_id, recipient_label, event_key))""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS processing_dispositions_no_update
                BEFORE UPDATE ON processing_dispositions
                BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_PROCESSING_DISPOSITION'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS processing_dispositions_no_delete
                BEFORE DELETE ON processing_dispositions
                BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_PROCESSING_DISPOSITION'); END""")
            key = (message_id, recipient_label)
            old = db.execute(
                "SELECT * FROM processing_dispositions WHERE message_id=? AND recipient_label=? AND event_key=?",
                (*key, event_key),
            ).fetchone()
            if old is not None:
                if (old["state"], old["evidence_reference"]) != (state, evidence_reference):
                    raise ValueError("PROCESSING_REPLAY_CONFLICT")
                result = dict(old)
            else:
                receipt = db.execute(
                    "SELECT 1 FROM receipts WHERE message_id=? AND recipient_label=?", key,
                ).fetchone()
                if receipt is not None:
                    raise ValueError("MESSAGE_ALREADY_ACKNOWLEDGED")
                at = _utc()
                db.execute(
                    "INSERT INTO processing_dispositions "
                    "(message_id,recipient_label,event_key,state,evidence_reference,recorded_at_utc) "
                    "VALUES (?,?,?,?,?,?)", (*key, event_key, state, evidence_reference, at),
                )
                if (state == "RETRYABLE_FAILURE" and recipient_label == "iron-god"
                        and event_key.startswith("diagnostic-failure:")):
                    count = db.execute(
                        "SELECT COUNT(*) FROM processing_dispositions WHERE message_id=?"
                        " AND recipient_label=? AND state='RETRYABLE_FAILURE'"
                        " AND event_key LIKE 'diagnostic-failure:%'", key,
                    ).fetchone()[0]
                    if count >= MAX_DIAGNOSTIC_FAILURES:
                        db.execute(
                            "INSERT OR IGNORE INTO processing_dispositions "
                            "(message_id,recipient_label,event_key,state,evidence_reference,recorded_at_utc) "
                            "VALUES (?,?,?,?,?,?)",
                            (*key, "diagnostic-retry-exhausted", "ESCALATED", "policy:diagnostic-retries", at),
                        )
                if state == "HANDLED":
                    db.execute(
                        "INSERT INTO receipts (message_id,recipient_label,acknowledged_at_utc) VALUES (?,?,?)",
                        (*key, at),
                    )
                result = dict(db.execute(
                    "SELECT * FROM processing_dispositions WHERE message_id=? AND recipient_label=? AND event_key=?",
                    (*key, event_key),
                ).fetchone())
            db.execute("COMMIT")
            return {**result, "replayed": old is not None, "authority": "ADVISORY_ONLY"}
        except BaseException:
            db.execute("ROLLBACK")
            raise


def processing_retry_snapshot(path: Path, *, recipient_label: str, message_id: str) -> dict:
    """Read durable retry counts; never infer handling from an attempt.

    A receipt takes precedence over historical failures. Escalation is advisory.
    """
    _check_principal(recipient_label)
    if not isinstance(message_id, str) or not re.fullmatch(r"[a-f0-9]{32}", message_id):
        raise ValueError("INVALID_MESSAGE_ID")
    db_path = _path(path)
    if not db_path.is_file():
        raise ValueError("MESSAGE_NOT_FOUND")
    with closing(_connect(db_path, read_only=True)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("UNSUPPORTED_COORDINATION_SCHEMA")
        row = db.execute("SELECT recipient FROM messages WHERE message_id=?", (message_id,)).fetchone()
        if row is None:
            raise ValueError("MESSAGE_NOT_FOUND")
        if row["recipient"] not in {recipient_label, "all"}:
            raise ValueError("RECIPIENT_MISMATCH")
        key = (message_id, recipient_label)
        receipt = db.execute(
            "SELECT 1 FROM receipts WHERE message_id=? AND recipient_label=?", key,
        ).fetchone()
        failures = 0
        latest = None
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='processing_dispositions'"
        ).fetchone():
            failures = db.execute(
                "SELECT COUNT(*) FROM processing_dispositions "
                "WHERE message_id=? AND recipient_label=? AND state='RETRYABLE_FAILURE'", key,
            ).fetchone()[0]
            latest = db.execute(
                "SELECT state FROM processing_dispositions "
                "WHERE message_id=? AND recipient_label=? ORDER BY seq DESC LIMIT 1", key,
            ).fetchone()
        return {
            "retryable_failures": failures,
            "acknowledged": receipt is not None,
            "latest_disposition": latest["state"] if latest is not None else None,
            "authority": "ADVISORY_ONLY",
        }


def backlog_reconciliation(path: Path, *, recipient_label: str) -> dict:
    """Classify the entire addressed pending backlog without mutating receipts.

    Classification describes routing, never completion, authority or validity
    of a handoff's contents. A single read transaction fixes the snapshot.
    """
    _check_principal(recipient_label)
    db_path = _path(path)
    if not db_path.is_file():
        return {"status": "UNINITIALIZED", "pending_total": 0, "classes": {},
                "authority": "ADVISORY_ONLY"}
    with closing(_connect(db_path, read_only=True)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("UNSUPPORTED_COORDINATION_SCHEMA")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        clauses = []
        if "diagnostic_conflicts" in tables:
            clauses.append(
                "WHEN m.recipient='iron-god' AND ?='iron-god' AND EXISTS "
                "(SELECT 1 FROM diagnostic_conflicts d WHERE d.message_id=m.message_id) "
                "THEN 'DIAGNOSTIC_CONFLICT'"
            )
        if "processing_dispositions" in tables:
            clauses.append(
                "WHEN ?='iron-god' AND m.recipient='iron-god' AND EXISTS "
                "(SELECT 1 FROM processing_dispositions p WHERE p.message_id=m.message_id "
                "AND p.recipient_label='iron-god' AND p.state='ESCALATED' "
                "AND p.event_key='diagnostic-retry-exhausted') THEN 'ESCALATED'"
            )
            clauses.append(
                "WHEN (SELECT p.state FROM processing_dispositions p WHERE p.message_id=m.message_id "
                "AND p.recipient_label=? ORDER BY p.seq DESC LIMIT 1)='ESCALATED' THEN 'ESCALATED'"
            )
            clauses.append(
                "WHEN (SELECT p.state FROM processing_dispositions p WHERE p.message_id=m.message_id "
                "AND p.recipient_label=? ORDER BY p.seq DESC LIMIT 1)='DEFERRED' THEN 'DEFERRED'"
            )
        clauses.extend([
            "WHEN ?='iron-god' AND m.recipient='iron-god' AND m.sender_label IN ('chatgpt','claude-code') "
            "AND m.kind='question' AND ((m.body='engine_status_v1' AND m.reference='protocol:engine-status-v1') "
            "OR (m.body='engine_status_v2' AND m.reference='protocol:engine-status-v2')) THEN 'SUPPORTED_DIAGNOSTIC'",
            "WHEN m.kind='handoff' THEN 'HANDOFF_REVIEW'",
            "WHEN m.kind IN ('status','evidence','notification') THEN 'INFORMATIONAL_REVIEW'",
            "WHEN m.kind='decision_request' THEN 'DECISION_REVIEW'",
            "WHEN m.kind='question' THEN 'QUESTION_REVIEW'",
        ])
        sql = (
            "SELECT CASE " + " ".join(clauses) + " ELSE 'UNKNOWN_REVIEW' END AS category, COUNT(*) AS n "
            "FROM messages m WHERE (m.recipient=? OR m.recipient='all') AND NOT EXISTS "
            "(SELECT 1 FROM receipts r WHERE r.message_id=m.message_id AND r.recipient_label=?) "
            "GROUP BY category"
        )
        classes = {row["category"]: row["n"] for row in db.execute(sql, (recipient_label,) * sql.count("?"))}
        return {"status": "OBSERVED", "pending_total": sum(classes.values()), "classes": classes,
                "authority": "ADVISORY_ONLY"}


def delivery_snapshot(path: Path) -> dict:
    """Read-only per-recipient delivery and acknowledgment metrics.

    Acknowledgment is a mailbox receipt, not proof of completed engineering or
    owner authorization. Never return message bodies, references, IDs or secrets.
    Broadcast messages count independently for every recipient.
    """
    db_path = _path(path)
    if not db_path.exists():
        return {"status": "UNINITIALIZED", "participants": {}}
    participants = {}
    diagnostic_conflicts = {"status": "NOT_CONFIGURED", "unresolved": None}
    with closing(_connect(db_path, read_only=True)) as db:
        db.execute("BEGIN")
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='diagnostic_conflicts'"
        ).fetchone():
            count = db.execute(
                "SELECT COUNT(*) FROM diagnostic_conflicts d "
                "JOIN messages m ON m.message_id=d.message_id "
                "WHERE m.recipient='iron-god' AND NOT EXISTS "
                "(SELECT 1 FROM receipts r WHERE r.message_id=d.message_id "
                "AND r.recipient_label='iron-god')"
            ).fetchone()[0]
            diagnostic_conflicts = {"status": "OBSERVED", "unresolved": count}
        for label in ("chatgpt", "claude-code", "iron-god", "operator"):
            row = db.execute(
                "SELECT COUNT(*) AS addressed, "
                "COALESCE(SUM(CASE WHEN r.message_id IS NULL THEN 1 ELSE 0 END), 0) AS unacknowledged, "
                "COALESCE(MAX(m.seq), 0) AS latest_seq, "
                "MIN(CASE WHEN r.message_id IS NULL THEN m.created_at_utc END) AS oldest_pending_at_utc, "
                "MAX(r.acknowledged_at_utc) AS latest_acknowledged_at_utc "
                "FROM messages AS m LEFT JOIN receipts AS r "
                "ON r.message_id=m.message_id AND r.recipient_label=? "
                "WHERE m.recipient=? OR m.recipient='all'",
                (label, label),
            ).fetchone()
            total = int(row["addressed"])
            pending = int(row["unacknowledged"])
            participants[label] = {
                "addressed": total,
                "acknowledged": total - pending,
                "unacknowledged": pending,
                "latest_seq": int(row["latest_seq"]),
                "oldest_pending_at_utc": row["oldest_pending_at_utc"],
                "latest_acknowledged_at_utc": row["latest_acknowledged_at_utc"],
            }
    return {
        "status": "OK",
        "participants": participants,
        "diagnostic_conflicts": diagnostic_conflicts,
        "note": "Advisory receipt metrics only; acknowledgment is not completion or execution authority",
    }

def targets_snapshot(repo_root: Path) -> dict:
    """Versioned targets, not a claim of fresh product acceptance."""
    path = Path(repo_root) / "engineering" / "product-usability-gates.json"
    if not path.is_file() or path.stat().st_size > 32_000:
        return {"status": "UNAVAILABLE", "products": {}}
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        products = record["products"]
        if not isinstance(products, dict):
            raise ValueError("invalid products")
        return {"status": "POLICY_SNAPSHOT_NOT_LIVE_PROOF",
                "objective": str(record.get("objective", "")),
                "products": {
                    name: {key: details.get(key) for key in ("current_state", "next_gate", "gate")}
                    for name, details in products.items() if isinstance(name, str)
                    and isinstance(details, dict) and len(name) <= 60
                }}
    except (ValueError, KeyError, TypeError, OSError):
        return {"status": "UNAVAILABLE", "products": {}}


def engine_snapshot(state_root: Path) -> dict:
    """Allowlisted non-sensitive reports, not process-liveness or owner-authority proof."""
    root = Path(state_root)
    sources = {
        "product": root / "iron-god-products" / "lane-status.json",
        "canon": root / "iron-god-canon" / "lane-status.json",
        "supervisor": root / "supervisor-generation-heartbeat.json",
        "communication": root / "iron-god-mailbox-observation.json",
    }
    permitted = ("status", "observed_at_utc", "heartbeat_at_utc", "repository",
                 "packet_id", "backlog_item", "actor_revision", "worker_status",
                 "pending_unacknowledged", "last_message_seq")
    values = {}
    for label, path in sources.items():
        if not path.is_file():
            values[label] = {"status": "UNAVAILABLE"}
            continue
        try:
            if path.stat().st_size > 128_000:
                raise ValueError("oversized status")
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("invalid status")
            values[label] = {key: payload[key] for key in permitted
                             if key in payload and isinstance(payload[key], (str, int, float, bool))}
            values[label]["evidence"] = "REPORTED_NOT_INDEPENDENTLY_VERIFIED"
        except (ValueError, OSError):
            values[label] = {"status": "UNAVAILABLE"}
    return {"sources": values, "note": "reported metadata only; no authenticated owner/control grant assertions"}
