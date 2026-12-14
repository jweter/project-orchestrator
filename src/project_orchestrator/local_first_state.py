"""Durable, local-only milestone/publication state for Iron God.

This is a persistence primitive, not an acceptance authority. Only a future
integration controller that has checked immutable Git refs and exact-head
verification receipts may call record_accepted_milestone().
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path

from .iron_god_retry_policy import retry_eligibility

from .iron_god_publication_job import PublicationJob, PublicationJobError, validate_publication_job

SCHEMA_VERSION = 3
ACTIVE_PUBLICATIONS = frozenset({"PUSHING", "PR_OPEN", "CI_PENDING", "REVIEW_PENDING", "MERGE_READY"})
TRANSITIONS = {
    "READY": frozenset({"PUSHING", "DEFERRED"}),
    "DEFERRED": frozenset({"PUSHING"}),
    "PUSHING": frozenset({"DEFERRED", "PR_OPEN"}),
    "PR_OPEN": frozenset({"CI_PENDING", "DEFERRED"}),
    "CI_PENDING": frozenset({"CI_FAILED", "REVIEW_PENDING", "DEFERRED"}),
    "CI_FAILED": frozenset({"DEFERRED"}),
    "REVIEW_PENDING": frozenset({"MERGE_READY", "DEFERRED", "CI_PENDING", "CI_FAILED"}),
    "MERGE_READY": frozenset({"MERGED", "DEFERRED", "CI_PENDING", "CI_FAILED", "REVIEW_PENDING"}),
    "MERGED": frozenset({"RELEASE_SYNCED"}),
    "RELEASE_SYNCED": frozenset(),
}


class LocalStateError(ValueError):
    """A state invariant was violated; never silently repair it."""


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _validate(repo: str, milestone_id: str, sha: str, receipt_hash: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", repo):
        raise LocalStateError("INVALID_REPOSITORY")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", milestone_id):
        raise LocalStateError("INVALID_MILESTONE_ID")
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise LocalStateError("INVALID_COMMIT_SHA")
    if not re.fullmatch(r"[a-f0-9]{64}", receipt_hash):
        raise LocalStateError("INVALID_VERIFICATION_HASH")


class LocalFirstState:
    """Transactional queue with recovery after process death/reopen.

    Git verification, owner control, real Product Reality, and publication
    transport belong to external controllers, not this state store.
    """

    def __init__(self, db_path: Path) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            # Acquire the schema writer lease BEFORE reading the version.
            # Concurrent workers must never observe half-migrated state.
            with db:
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, 1, 2, SCHEMA_VERSION):
                    raise LocalStateError("UNSUPPORTED_SCHEMA_VERSION")
                if version == 0:
                    db.execute("""
                        CREATE TABLE milestones (
                            milestone_id TEXT PRIMARY KEY,
                            repository TEXT NOT NULL,
                            accepted_sha TEXT NOT NULL,
                            verification_sha256 TEXT NOT NULL,
                            product_reality TEXT NOT NULL
                                CHECK(product_reality IN ('PASSED', 'NOT_REQUIRED')),
                            accepted_at TEXT NOT NULL
                        )
                    """)
                    db.execute("""
                        CREATE TABLE publications (
                            milestone_id TEXT PRIMARY KEY REFERENCES milestones(milestone_id),
                            repository TEXT NOT NULL,
                            state TEXT NOT NULL,
                            last_error TEXT,
                            changed_at TEXT NOT NULL
                        )
                    """)
                    db.execute(
                        "CREATE INDEX publications_by_repo "
                        "ON publications(repository, state, changed_at)"
                    )
                    db.execute("""
                        CREATE TABLE journal (
                            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                            milestone_id TEXT NOT NULL,
                            event_type TEXT NOT NULL,
                            detail TEXT NOT NULL,
                            occurred_at TEXT NOT NULL
                        )
                    """)
                    db.execute("PRAGMA user_version = 1")
                if version in (0, 1):
                    db.execute("""
                        CREATE TABLE acceptance_intents (
                            milestone_id TEXT PRIMARY KEY,
                            repository TEXT NOT NULL,
                            accepted_base_sha TEXT NOT NULL,
                            accepted_sha TEXT NOT NULL,
                            verification_sha256 TEXT NOT NULL,
                            product_reality TEXT NOT NULL
                                CHECK(product_reality IN ('PASSED', 'NOT_REQUIRED')),
                            context_json TEXT NOT NULL,
                            state TEXT NOT NULL
                                CHECK(state IN ('PREPARED', 'COMMITTED')),
                            created_at TEXT NOT NULL,
                            changed_at TEXT NOT NULL
                        )
                    """)
                    db.execute("""
                        CREATE UNIQUE INDEX one_pending_acceptance_per_repository
                        ON acceptance_intents(repository) WHERE state='PREPARED'
                    """)
                    db.execute("PRAGMA user_version = 2")
                if version in (0, 1, 2):
                    db.execute("""
                        CREATE TABLE publication_contracts (
                            milestone_id TEXT PRIMARY KEY REFERENCES publications(milestone_id),
                            publication_id TEXT NOT NULL UNIQUE,
                            contract_json TEXT NOT NULL
                        )
                    """)
                    db.execute("PRAGMA user_version = 3")
            result = db.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                raise LocalStateError("DATABASE_INTEGRITY_FAILED")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        # Busy timeout must precede WAL setup: first-time concurrent openers
        # otherwise contend on journal-mode initialization and fail early.
        db.execute("PRAGMA busy_timeout=10000")
        # Concurrent first-open WAL negotiation can transiently return BUSY
        # on Windows even after busy_timeout is configured.
        for attempt in range(10):
            try:
                db.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 9:
                    db.close()
                    raise
                import time
                time.sleep(0.05 * (attempt + 1))
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def record_accepted_milestone(
        self, *, repository: str, milestone_id: str, accepted_sha: str,
        verification_sha256: str, product_reality: str,
    ) -> bool:
        """Persist verified external-controller acceptance and queue publication.

        Identical replays are harmless. Divergent replays fail closed.
        Returns True only for the first insertion.
        """
        _validate(repository, milestone_id, accepted_sha, verification_sha256)
        if product_reality not in ("PASSED", "NOT_REQUIRED"):
            raise LocalStateError("PRODUCT_REALITY_NOT_CLEARED")
        with closing(self._connect()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                pending = db.execute(
                    "SELECT milestone_id FROM acceptance_intents "
                    "WHERE repository=? AND state='PREPARED' LIMIT 1",
                    (repository,),
                ).fetchone()
                if pending is not None:
                    raise LocalStateError("REPOSITORY_ACCEPTANCE_LANE_OCCUPIED")
                existing = db.execute(
                    "SELECT repository,accepted_sha,verification_sha256,product_reality "
                    "FROM milestones WHERE milestone_id=?", (milestone_id,),
                ).fetchone()
                if existing is not None:
                    if tuple(existing) != (
                        repository, accepted_sha, verification_sha256, product_reality
                    ):
                        raise LocalStateError("MILESTONE_IDENTITY_CONFLICT")
                    return False
                now = _utc()
                db.execute(
                    "INSERT INTO milestones VALUES (?,?,?,?,?,?)",
                    (milestone_id, repository, accepted_sha, verification_sha256,
                     product_reality, now),
                )
                db.execute(
                    "INSERT INTO publications VALUES (?,?,?,?,?)",
                    (milestone_id, repository, "READY", None, now),
                )
                db.execute(
                    "INSERT INTO journal(milestone_id,event_type,detail,occurred_at) "
                    "VALUES (?,?,?,?)",
                    (milestone_id, "MILESTONE_ACCEPTED", accepted_sha, now),
                )
                db.execute(
                    "INSERT INTO journal(milestone_id,event_type,detail,occurred_at) "
                    "VALUES (?,?,?,?)",
                    (milestone_id, "PUBLICATION_QUEUED", "READY", now),
                )
                return True

    def prepare_acceptance(
        self, *, repository: str, milestone_id: str, accepted_base_sha: str,
        accepted_sha: str, verification_sha256: str, product_reality: str,
        context_json: str,
    ) -> bool:
        """Durably fence a single in-flight Git CAS before any ref is advanced.

        Replaying the same identity is safe; competing or divergent writes
        fail closed. Context is immutable recovery metadata, not authority.
        """
        _validate(repository, milestone_id, accepted_sha, verification_sha256)
        if not isinstance(accepted_base_sha, str) or not re.fullmatch(
            r"[a-f0-9]{40}", accepted_base_sha
        ):
            raise LocalStateError("INVALID_ACCEPTED_BASE")
        if product_reality not in ("PASSED", "NOT_REQUIRED"):
            raise LocalStateError("PRODUCT_REALITY_NOT_CLEARED")
        if not isinstance(context_json, str) or len(context_json) > 8192:
            raise LocalStateError("INVALID_ACCEPTANCE_CONTEXT")
        try:
            if not isinstance(json.loads(context_json), dict):
                raise LocalStateError("INVALID_ACCEPTANCE_CONTEXT")
        except json.JSONDecodeError as exc:
            raise LocalStateError("INVALID_ACCEPTANCE_CONTEXT") from exc
        identity = (
            repository, accepted_base_sha, accepted_sha,
            verification_sha256, product_reality, context_json,
        )
        with closing(self._connect()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                previous = db.execute(
                    "SELECT repository,accepted_base_sha,accepted_sha,"
                    "verification_sha256,product_reality,context_json "
                    "FROM acceptance_intents WHERE milestone_id=?",
                    (milestone_id,),
                ).fetchone()
                if previous is not None:
                    if tuple(previous) != identity:
                        raise LocalStateError("ACCEPTANCE_INTENT_IDENTITY_CONFLICT")
                    return False
                if db.execute(
                    "SELECT 1 FROM milestones WHERE milestone_id=?", (milestone_id,),
                ).fetchone():
                    raise LocalStateError("MILESTONE_IDENTITY_CONFLICT")
                if db.execute(
                    "SELECT 1 FROM acceptance_intents WHERE repository=? "
                    "AND state='PREPARED' LIMIT 1", (repository,),
                ).fetchone():
                    raise LocalStateError("REPOSITORY_ACCEPTANCE_LANE_OCCUPIED")
                now = _utc()
                db.execute(
                    "INSERT INTO acceptance_intents VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (milestone_id, *identity, "PREPARED", now, now),
                )
                db.execute(
                    "INSERT INTO journal(milestone_id,event_type,detail,occurred_at) "
                    "VALUES (?,?,?,?)",
                    (milestone_id, "ACCEPTANCE_PREPARED", accepted_sha, now),
                )
                return True

    def pending_acceptances(self) -> list[dict]:
        """Return unresolved intents for verified, owner-authorized recovery."""
        with closing(self._connect()) as db:
            return [
                dict(row) for row in db.execute(
                    "SELECT * FROM acceptance_intents WHERE state='PREPARED' "
                    "ORDER BY created_at,milestone_id"
                )
            ]

    def acceptance_intent(self, milestone_id: str) -> dict | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM acceptance_intents WHERE milestone_id=?",
                (milestone_id,),
            ).fetchone()
            return dict(row) if row is not None else None

    def finish_prepared_acceptance(
        self, *, milestone_id: str, expected_sha: str,
        expected_verification_sha256: str,
    ) -> bool:
        """Atomically finalize accepted milestone, queue and journal in SQLite.

        Caller must have rechecked the exact Git accepted ref, immutable
        milestone ref, native receipt, and owner-control authority.
        """
        with closing(self._connect()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT * FROM acceptance_intents WHERE milestone_id=?",
                    (milestone_id,),
                ).fetchone()
                if row is None:
                    raise LocalStateError("ACCEPTANCE_INTENT_MISSING")
                if (
                    row["accepted_sha"] != expected_sha
                    or row["verification_sha256"] != expected_verification_sha256
                ):
                    raise LocalStateError("ACCEPTANCE_INTENT_IDENTITY_CONFLICT")
                if row["state"] == "COMMITTED":
                    milestone = db.execute(
                        "SELECT accepted_sha,verification_sha256 FROM milestones "
                        "WHERE milestone_id=?", (milestone_id,),
                    ).fetchone()
                    if milestone is None or tuple(milestone) != (
                        expected_sha, expected_verification_sha256
                    ):
                        raise LocalStateError("ACCEPTANCE_COMMITTED_STATE_CORRUPT")
                    return False
                now = _utc()
                db.execute(
                    "INSERT INTO milestones VALUES (?,?,?,?,?,?)",
                    (
                        milestone_id, row["repository"], expected_sha,
                        expected_verification_sha256, row["product_reality"], now,
                    ),
                )
                db.execute(
                    "INSERT INTO publications VALUES (?,?,?,?,?)",
                    (milestone_id, row["repository"], "READY", None, now),
                )
                db.execute(
                    "INSERT INTO journal(milestone_id,event_type,detail,occurred_at) "
                    "VALUES (?,?,?,?)",
                    (milestone_id, "MILESTONE_ACCEPTED", expected_sha, now),
                )
                db.execute(
                    "INSERT INTO journal(milestone_id,event_type,detail,occurred_at) "
                    "VALUES (?,?,?,?)",
                    (milestone_id, "PUBLICATION_QUEUED", "READY", now),
                )
                db.execute(
                    "UPDATE acceptance_intents SET state='COMMITTED',changed_at=? "
                    "WHERE milestone_id=? AND state='PREPARED'", (now, milestone_id),
                )
                return True

    @staticmethod
    def _contract_payload(job: PublicationJob) -> str:
        try:
            payload = asdict(job)
            validated = validate_publication_job(payload)
            if (validated != job or job.current_state != "READY_TO_PUBLISH"
                    or job.retry_history or job.last_error is not None
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", job.publication_id)
                    or job.publication_branch != "iron-god/publication/" + job.publication_id
                    or any(value == "0" * 40 for value in (
                        job.accepted_sha, job.parent_accepted_sha, job.github_base_sha))
                    or job.accepted_sha == job.github_base_sha):
                raise LocalStateError("INVALID_PUBLICATION_CONTRACT")
            return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError, PublicationJobError) as exc:
            raise LocalStateError("INVALID_PUBLICATION_CONTRACT") from exc

    @staticmethod
    def _check_contract_identity(db: sqlite3.Connection, job: PublicationJob) -> str:
        row = db.execute(
            "SELECT m.repository,m.accepted_sha,m.verification_sha256,m.product_reality,"
            "p.repository AS publication_repo,p.state FROM milestones m JOIN publications p "
            "USING(milestone_id) WHERE m.milestone_id=?", (job.milestone_id,),
        ).fetchone()
        if (row is None or row["repository"] != job.repository
                or row["publication_repo"] != job.repository
                or row["accepted_sha"] != job.accepted_sha
                or row["verification_sha256"] != job.verification_receipt_ref
                or (row["product_reality"] == "NOT_REQUIRED") !=
                   (job.product_reality_receipt_ref is None)):
            raise LocalStateError("PUBLICATION_CONTRACT_IDENTITY_CONFLICT")
        intent = db.execute("SELECT accepted_base_sha,state FROM acceptance_intents "
                            "WHERE milestone_id=?", (job.milestone_id,)).fetchone()
        if intent is not None:
            if intent["state"] != "COMMITTED" or intent["accepted_base_sha"] != job.parent_accepted_sha:
                raise LocalStateError("PUBLICATION_CONTRACT_PARENT_CONFLICT")
        elif job.parent_accepted_sha is not None:
            raise LocalStateError("PUBLICATION_CONTRACT_PARENT_UNVERIFIED")
        return row["state"]

    def bind_publication_contract(self, job: PublicationJob) -> bool:
        """Persist immutable caller-verified metadata on an existing queued milestone.

        The legacy acceptance record provides no remote base or policy proof.
        Do not synthesize those values on migration. This method does not verify
        Git, receipt contents, or authority and grants no permission to publish.
        """
        payload = self._contract_payload(job)
        with closing(self._connect()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                state = self._check_contract_identity(db, job)
                existing = db.execute("SELECT contract_json FROM publication_contracts "
                                      "WHERE milestone_id=?", (job.milestone_id,)).fetchone()
                if existing is not None:
                    if existing["contract_json"] != payload:
                        raise LocalStateError("PUBLICATION_CONTRACT_IDENTITY_CONFLICT")
                    return False
                if state != "READY":
                    raise LocalStateError("PUBLICATION_CONTRACT_NOT_READY")
                if db.execute("SELECT 1 FROM publication_contracts WHERE publication_id=?",
                              (job.publication_id,)).fetchone():
                    raise LocalStateError("DUPLICATE_PUBLICATION_ID")
                db.execute("INSERT INTO publication_contracts VALUES (?,?,?)",
                           (job.milestone_id, job.publication_id, payload))
                db.execute("INSERT INTO journal(milestone_id,event_type,detail,occurred_at) "
                           "VALUES (?,?,?,?)", (job.milestone_id, "PUBLICATION_CONTRACT_BOUND",
                                               job.publication_id, _utc()))
                return True

    def publication_job(self, milestone_id: str) -> PublicationJob:
        """Project the bound contract and durable state in one read transaction.

        Retry history includes recorded transport failures only. No metadata is
        inferred for legacy unbound jobs; callers must reconcile them explicitly.
        """
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM publication_contracts WHERE milestone_id=?",
                             (milestone_id,)).fetchone()
            if row is None:
                raise LocalStateError("PUBLICATION_CONTRACT_UNBOUND")
            try:
                payload = json.loads(row["contract_json"])
                bound = validate_publication_job(payload)
                if (self._contract_payload(bound) != row["contract_json"]
                        or bound.milestone_id != milestone_id
                        or bound.publication_id != row["publication_id"]):
                    raise LocalStateError("PUBLICATION_CONTRACT_CORRUPT")
                state = self._check_contract_identity(db, bound)
                payload["current_state"] = {"READY": "READY_TO_PUBLISH",
                                            "DEFERRED": "PUBLICATION_DEFERRED"}.get(state, state)
                payload["last_error"] = db.execute(
                    "SELECT last_error FROM publications WHERE milestone_id=?", (milestone_id,)
                ).fetchone()[0]
                payload["retry_history"] = []
                for number, failure in enumerate(db.execute(
                    "SELECT detail,occurred_at FROM journal WHERE milestone_id=? "
                    "AND event_type='PUBLICATION_TRANSPORT_FAILED' ORDER BY event_id",
                    (milestone_id,),
                ), 1):
                    stamp = datetime.fromisoformat(failure["occurred_at"])
                    if stamp.tzinfo is None:
                        raise LocalStateError("PUBLICATION_RETRY_EVIDENCE_INVALID")
                    payload["retry_history"].append(dict(attempt_number=number,
                        occurred_at=stamp.timestamp(), error=failure["detail"]))
                return validate_publication_job(payload)
            except (ValueError, TypeError, KeyError, OverflowError, OSError, PublicationJobError) as exc:
                raise LocalStateError("PUBLICATION_CONTRACT_UNVERIFIED") from exc

    def record_release_observation(
        self, job: PublicationJob, released_sha: str, *, expected_repository_event_id: int,
    ) -> str:
        """Persist caller-verified release evidence without rewriting accepted lineage.

        This is a persistence primitive. The caller must authenticate the remote
        merge, exact squash parent, tree and default tip. Outstanding jobs require
        reconciliation; do not silently rebase or dispatch them.
        """
        if (job.current_state != "MERGED" or not isinstance(released_sha, str)
                or not re.fullmatch(r"[0-9a-f]{40}", released_sha)
                or released_sha in {"0"*40, job.github_base_sha}
                or type(expected_repository_event_id) is not int
                or expected_repository_event_id <= 0):
            raise LocalStateError("INVALID_RELEASE_OBSERVATION")
        payload = self._contract_payload(replace(
            job, current_state="READY_TO_PUBLISH", last_error=None, retry_history=(),
        ))
        with closing(self._connect()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                state = self._check_contract_identity(db, job)
                bound = db.execute("SELECT contract_json FROM publication_contracts "
                                   "WHERE milestone_id=?", (job.milestone_id,)).fetchone()
                revision = db.execute(
                    "SELECT MAX(j.event_id) FROM journal j JOIN milestones m USING(milestone_id) "
                    "WHERE m.repository=? COLLATE NOCASE", (job.repository,),
                ).fetchone()[0]
                if (state != "MERGED" or bound is None or bound["contract_json"] != payload
                        or revision != expected_repository_event_id):
                    raise LocalStateError("PUBLICATION_STATE_CHANGED")
                successors = db.execute(
                    "SELECT milestone_id FROM publications WHERE repository=? COLLATE NOCASE "
                    "AND milestone_id<>? AND state NOT IN ('MERGED','RELEASE_SYNCED') "
                    "ORDER BY milestone_id", (job.repository, job.milestone_id),
                ).fetchall()
                held = bool(successors)
                detail = json.dumps({
                    "released_sha": released_sha, "accepted_sha": job.accepted_sha,
                    "publication_id": job.publication_id,
                    "reconciliation_required_milestones": [row[0] for row in successors],
                }, sort_keys=True, separators=(",", ":"))
                kind = "PUBLICATION_RELEASE_OBSERVED" if held else "PUBLICATION_RELEASE_SYNCED"
                previous = db.execute(
                    "SELECT event_type,detail FROM journal WHERE milestone_id=? "
                    "AND event_type IN ('PUBLICATION_RELEASE_OBSERVED','PUBLICATION_RELEASE_SYNCED') "
                    "ORDER BY event_id DESC LIMIT 1", (job.milestone_id,),
                ).fetchone()
                if previous is not None:
                    try:
                        if json.loads(previous["detail"])["released_sha"] != released_sha:
                            raise LocalStateError("RELEASE_IDENTITY_CONFLICT")
                    except (ValueError, TypeError, KeyError) as exc:
                        raise LocalStateError("RELEASE_EVIDENCE_INVALID") from exc
                    if held and previous["event_type"] == kind and previous["detail"] == detail:
                        return "RECONCILIATION_REQUIRED"
                now = _utc()
                if not held:
                    db.execute("UPDATE publications SET state='RELEASE_SYNCED',last_error=NULL,"
                               "changed_at=? WHERE milestone_id=?", (now, job.milestone_id))
                db.execute("INSERT INTO journal(milestone_id,event_type,detail,occurred_at) "
                           "VALUES (?,?,?,?)", (job.milestone_id, kind, detail, now))
                return "RECONCILIATION_REQUIRED" if held else "RELEASE_SYNCED"

    def defer_transport_failure(self, *, milestone_id: str, detail: str) -> None:
        """Record a confirmed pre-PR transport failure and defer atomically.

        The external controller must establish that no PR was created.
        An ambiguous remote write outcome requires remote reconciliation,
        not release of the publication lane. This method grants no authority.
        """
        self.transition_publication(
            milestone_id=milestone_id, expected_state="PUSHING",
            next_state="DEFERRED", detail=detail, transport_failure=True,
        )

    @staticmethod
    def _require_retry_due(db: sqlite3.Connection, milestone_id: str,
                           changed_at: str, now: str) -> None:
        last = db.execute(
            "SELECT event_type,occurred_at FROM journal WHERE milestone_id=? "
            "ORDER BY event_id DESC LIMIT 1", (milestone_id,),
        ).fetchone()
        if last is None:
            raise LocalStateError("PUBLICATION_RETRY_EVIDENCE_MISSING")
        if last["event_type"] != "PUBLICATION_TRANSPORT_FAILED":
            return  # Nontransport deferrals retain their existing policy.
        failures = db.execute(
            "SELECT COUNT(*) FROM journal WHERE milestone_id=? "
            "AND event_type='PUBLICATION_TRANSPORT_FAILED'", (milestone_id,),
        ).fetchone()[0]
        if last["occurred_at"] != changed_at or failures < 1:
            raise LocalStateError("PUBLICATION_RETRY_EVIDENCE_INVALID")
        try:
            failed_at = datetime.fromisoformat(last["occurred_at"])
            current = datetime.fromisoformat(now)
            if failed_at.tzinfo is None or current.tzinfo is None:
                raise ValueError("missing timezone")
            decision = retry_eligibility(
                failures - 1, failed_at=failed_at.timestamp(), now=current.timestamp(),
            )
        except (ValueError, TypeError, OverflowError, OSError) as exc:
            raise LocalStateError("PUBLICATION_RETRY_EVIDENCE_INVALID") from exc
        if not decision.decision.should_retry:
            raise LocalStateError("PUBLICATION_RETRY_BUDGET_EXHAUSTED")
        if not decision.eligible:
            raise LocalStateError("PUBLICATION_RETRY_NOT_DUE")

    def transition_publication(
        self, *, milestone_id: str, expected_state: str, next_state: str,
        detail: str = "", transport_failure: bool = False,
        expected_changed_at: str | None = None,
        expected_repository: str | None = None,
        expected_accepted_sha: str | None = None,
        expected_event_id: int | None = None,
        ci_observation: bool = False,
        review_observation: bool = False,
    ) -> None:
        """Optimistic, atomic publication transition; never changes acceptance.

        Observers supply the exact revision and immutable milestone identity
        captured before external I/O, preventing a stale observation from
        advancing a newer publication generation.
        """
        if not isinstance(detail, str) or len(detail) > 2000:
            raise LocalStateError("INVALID_DETAIL")
        if type(transport_failure) is not bool or (transport_failure and (
            expected_state != "PUSHING" or next_state != "DEFERRED" or not detail.strip()
        )):
            raise LocalStateError("INVALID_TRANSPORT_DEFERRAL")
        if type(review_observation) is not bool or (review_observation and ci_observation):
            raise LocalStateError("INVALID_REVIEW_OBSERVATION")
        if review_observation and (
            expected_state not in {"REVIEW_PENDING", "MERGE_READY"}
            or type(expected_event_id) is not int or expected_event_id <= 0
            or not expected_changed_at or not expected_repository or not expected_accepted_sha
            or detail not in {"REVIEW_OBSERVATION:approved", "REVIEW_OBSERVATION:pending",
                              "REVIEW_OBSERVATION:changes_requested", "REVIEW_OBSERVATION:dismissed",
                              "REVIEW_OBSERVATION:error"}
            or transport_failure
            or next_state != ("MERGE_READY" if detail == "REVIEW_OBSERVATION:approved"
                              else "REVIEW_PENDING")
        ):
            raise LocalStateError("INVALID_REVIEW_OBSERVATION")
        if type(ci_observation) is not bool:
            raise LocalStateError("INVALID_CI_OBSERVATION")
        if ci_observation and (
            expected_state not in {"CI_PENDING", "REVIEW_PENDING", "MERGE_READY"}
            or type(expected_event_id) is not int or expected_event_id <= 0
            or not expected_changed_at or not expected_repository or not expected_accepted_sha
            or detail not in {"CI_OBSERVATION:pending", "CI_OBSERVATION:success",
                              "CI_OBSERVATION:failure", "CI_OBSERVATION:error",
                              "CI_OBSERVATION:cancelled"}
            or transport_failure
        ):
            raise LocalStateError("INVALID_CI_OBSERVATION")
        if ci_observation:
            observed = detail.split(":", 1)[1]
            target = (
                ("REVIEW_PENDING" if expected_state == "CI_PENDING" else expected_state)
                if observed == "success" else "CI_FAILED"
                if observed in {"failure", "cancelled"} else "CI_PENDING"
            )
            if target != next_state:
                raise LocalStateError("INVALID_CI_OBSERVATION")
        if next_state not in TRANSITIONS.get(expected_state, frozenset()) and not (
            (ci_observation or review_observation) and expected_state == next_state
        ):
            raise LocalStateError("INVALID_PUBLICATION_TRANSITION")
        with closing(self._connect()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT p.repository,p.state,p.changed_at,m.accepted_sha,m.repository AS milestone_repo "
                    "FROM publications p JOIN milestones m ON p.milestone_id=m.milestone_id "
                    "WHERE p.milestone_id=?",
                    (milestone_id,),
                ).fetchone()
                if (row is None or row["state"] != expected_state
                        or (expected_changed_at is not None and row["changed_at"] != expected_changed_at)
                        or (expected_repository is not None and (
                            row["repository"] != expected_repository or row["milestone_repo"] != expected_repository))
                        or (expected_accepted_sha is not None and row["accepted_sha"] != expected_accepted_sha)):
                    raise LocalStateError("PUBLICATION_STATE_CHANGED")
                if expected_event_id is not None:
                    revision = db.execute(
                        "SELECT MAX(event_id) FROM journal WHERE milestone_id=?",
                        (milestone_id,),
                    ).fetchone()[0]
                    if revision != expected_event_id:
                        raise LocalStateError("PUBLICATION_STATE_CHANGED")
                # Bound publication jobs must use the release-observation
                # transaction, not the legacy unfenced terminal transition.
                if next_state == "RELEASE_SYNCED" and db.execute(
                    "SELECT 1 FROM publication_contracts WHERE milestone_id=?",
                    (milestone_id,),
                ).fetchone():
                    raise LocalStateError("VERIFIED_RELEASE_OBSERVATION_REQUIRED")
                # Repository aliases share the same GitHub lane. Check even
                # when advancing an active job: legacy duplicate claims must
                # not proceed to publication while ambiguity remains.
                if next_state in ACTIVE_PUBLICATIONS or next_state == "MERGED":
                    concurrent = db.execute(
                        "SELECT 1 FROM publications WHERE repository=? COLLATE NOCASE "
                        "AND milestone_id<>? AND state IN ("
                        "'PUSHING','PR_OPEN','CI_PENDING','REVIEW_PENDING','MERGE_READY') LIMIT 1",
                        (row["repository"], milestone_id),
                    ).fetchone()
                    if concurrent:
                        raise LocalStateError("REPOSITORY_PUBLICATION_LANE_OCCUPIED")
                now = _utc()
                if expected_state == "DEFERRED" and next_state == "PUSHING":
                    self._require_retry_due(db, milestone_id, row["changed_at"], now)
                db.execute(
                    "UPDATE publications SET state=?,last_error=?,changed_at=? "
                    "WHERE milestone_id=?",
                    (next_state, detail or None, now, milestone_id),
                )
                db.execute(
                    "INSERT INTO journal(milestone_id,event_type,detail,occurred_at) "
                    "VALUES (?,?,?,?)",
                    (milestone_id, "PUBLICATION_CI_OBSERVED" if ci_observation and next_state == expected_state
                     else "PUBLICATION_REVIEW_OBSERVED" if review_observation and next_state == expected_state
                     else "PUBLICATION_" + next_state, detail, now),
                )
                if transport_failure:
                    db.execute(
                        "INSERT INTO journal(milestone_id,event_type,detail,occurred_at) "
                        "VALUES (?,?,?,?)",
                        (milestone_id, "PUBLICATION_TRANSPORT_FAILED", detail, now),
                    )

    def snapshot(self) -> dict:
        """Return a read-only summary suitable for diagnostics, not proof of Git state."""
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            milestones = [
                dict(row) for row in db.execute(
                    "SELECT * FROM milestones ORDER BY accepted_at,milestone_id"
                )
            ]
            publications = [
                dict(row) for row in db.execute(
                    "SELECT * FROM publications ORDER BY changed_at,milestone_id"
                )
            ]
            journal = [
                dict(row) for row in db.execute(
                    "SELECT * FROM journal ORDER BY event_id"
                )
            ]
            acceptance_intents = [
                dict(row) for row in db.execute(
                    "SELECT * FROM acceptance_intents ORDER BY created_at,milestone_id"
                )
            ]
        return {
            "schema_version": SCHEMA_VERSION,
            "milestones": milestones,
            "publications": publications,
            "journal": journal,
            "acceptance_intents": acceptance_intents,
        }
