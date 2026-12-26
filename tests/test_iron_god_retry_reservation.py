"""Independent SQLite writers compete for the same verified failure."""

import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import pytest

from project_orchestrator.iron_god_retry_policy import snapshot_digest
from project_orchestrator.iron_god_retry_reservation import reserve_retry


def test_competing_writers(tmp_path: Path) -> None:
    path = tmp_path / "history.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE retry_history(scope TEXT PRIMARY KEY, attempts INTEGER, "
            "failed_at REAL, reserved INTEGER, failed_digest BLOB)"
        )
        db.execute(
            "INSERT INTO retry_history VALUES ('job', 1, 10, 0, ?)",
            (snapshot_digest({"a": b"before"}),),
        )
    gate = Barrier(8)

    def attempt(index: int) -> bool:
        with closing(sqlite3.connect(path)) as db, db:
            gate.wait(timeout=10)
            return reserve_retry(
                db,
                "job",
                expected_attempts=1,
                failed_at=10,
                now=10000,
                failed={"a": b"before"},
                current={"a": str(index).encode()},
            )

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(attempt, range(8))) == 1
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(
            "SELECT attempts, reserved FROM retry_history"
        ).fetchall() == [(2, 1)]
        assert not reserve_retry(
            db,
            "job",
            expected_attempts=2,
            failed_at=10,
            now=10000,
            failed={"a": b"before"},
            current={"a": b"another"},
        )


def test_stale_evidence_and_rollback() -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "CREATE TABLE retry_history(scope TEXT PRIMARY KEY, attempts INTEGER, "
            "failed_at REAL, reserved INTEGER, failed_digest BLOB)"
        )
        db.execute(
            "INSERT INTO retry_history VALUES ('job', 1, 10, 0, ?)",
            (snapshot_digest({"a": b"original"}),),
        )
        db.commit()

        def claim(content: bytes) -> bool:
            return reserve_retry(
                db,
                "job",
                expected_attempts=1,
                failed_at=10,
                now=10000,
                failed={"a": content},
                current={"a": b"new"},
            )

        if sys.version_info >= (3, 12):
            db.autocommit = True
            assert not claim(b"original")
            assert not db.in_transaction
            db.execute("BEGIN")
            assert claim(b"original")
            # Connection.rollback() is a no-op in native autocommit mode.
            db.execute("ROLLBACK")
            db.autocommit = False
            assert claim(b"original")
            db.rollback()
            assert db.execute(
                "SELECT attempts, reserved FROM retry_history"
            ).fetchone() == (
                1,
                0,
            )
            db.autocommit = True
            db.autocommit = sqlite3.LEGACY_TRANSACTION_CONTROL

        db.isolation_level = None
        assert not claim(b"original")
        assert not db.in_transaction
        db.execute("BEGIN")
        assert not claim(b"stale")
        assert claim(b"original")
        db.rollback()
        db.isolation_level = ""
        assert claim(b"original")
        assert not claim(b"original")
        db.rollback()
        db.execute("PRAGMA count_changes = ON")
        assert claim(b"original")
        assert not claim(b"original")
        db.commit()
        assert db.execute(
            "SELECT attempts, reserved FROM retry_history"
        ).fetchone() == (2, 1)


def test_duplicate_scope_leaves_history_untouched() -> None:
    with closing(sqlite3.connect(":memory:")) as db, db:
        db.execute(
            "CREATE TABLE retry_history(scope TEXT, attempts INTEGER, "
            "failed_at REAL, reserved INTEGER, failed_digest BLOB)"
        )
        failed = {"a": b"before"}
        db.executemany(
            "INSERT INTO retry_history VALUES ('job', ?, 10, 0, ?)",
            [(n, snapshot_digest(failed)) for n in (1, 2)],
        )
        assert not reserve_retry(
            db,
            "job",
            expected_attempts=1,
            failed_at=10,
            now=10000,
            failed=failed,
            current={"a": b"after"},
        )
        assert db.execute(
            "SELECT attempts, reserved FROM retry_history ORDER BY attempts"
        ).fetchall() == [(1, 0), (2, 0)]


def test_case_alias_leaves_history_untouched() -> None:
    with closing(sqlite3.connect(":memory:")) as db, db:
        db.execute(
            "CREATE TABLE retry_history(scope TEXT COLLATE NOCASE, attempts INTEGER, "
            "failed_at REAL, reserved INTEGER, failed_digest BLOB)"
        )
        failed = {"a": b"before"}
        db.executemany(
            "INSERT INTO retry_history VALUES ('job', ?, 10, 0, ?)",
            [(n, snapshot_digest(failed)) for n in (1,)],
        )
        assert not reserve_retry(
            db,
            "JOB",
            expected_attempts=1,
            failed_at=10,
            now=10000,
            failed=failed,
            current={"a": b"after"},
        )
        assert db.execute(
            "SELECT attempts, reserved FROM retry_history ORDER BY attempts"
        ).fetchall() == [(1, 0)]


def test_distinct_case_scopes_can_reserve_independently() -> None:
    with closing(sqlite3.connect(":memory:")) as db, db:
        db.execute(
            "CREATE TABLE retry_history(scope TEXT COLLATE NOCASE, attempts INTEGER, "
            "failed_at REAL, reserved INTEGER, failed_digest BLOB)"
        )
        failed = {"a": b"before"}
        db.executemany(
            "INSERT INTO retry_history VALUES (?, 1, 10, 0, ?)",
            [(name, snapshot_digest(failed)) for name in ("job", "JOB")],
        )
        for name in ("job", "JOB"):
            assert reserve_retry(
                db,
                name,
                expected_attempts=1,
                failed_at=10,
                now=10000,
                failed=failed,
                current={"a": b"after"},
            )
        assert db.execute(
            "SELECT attempts, reserved FROM retry_history"
        ).fetchall() == [
            (2, 1),
            (2, 1),
        ]


def test_numeric_affinity_cannot_alias_distinct_scope_ids() -> None:
    with closing(sqlite3.connect(":memory:")) as db, db:
        db.execute(
            "CREATE TABLE retry_history(scope NUMERIC, attempts INTEGER, "
            "failed_at REAL, reserved INTEGER, failed_digest BLOB)"
        )
        failed = {"a": b"before"}
        db.execute(
            "INSERT INTO retry_history VALUES ('1', 1, 10, 0, ?)",
            (snapshot_digest(failed),),
        )
        assert not reserve_retry(
            db,
            "001",
            expected_attempts=1,
            failed_at=10,
            now=10000,
            failed=failed,
            current={"a": b"after"},
        )
        assert db.execute(
            "SELECT attempts, reserved FROM retry_history"
        ).fetchone() == (1, 0)


def test_text_counter_cannot_authorize_retry() -> None:
    failed = {"a": b"before"}
    with closing(sqlite3.connect(":memory:")) as db, db:
        db.execute(
            "CREATE TABLE retry_history(scope TEXT, attempts TEXT, "
            "failed_at REAL, reserved INTEGER, failed_digest BLOB)"
        )
        db.execute(
            "INSERT INTO retry_history VALUES ('job', '1', 10, 0, ?)",
            (snapshot_digest(failed),),
        )
        assert not reserve_retry(
            db,
            "job",
            expected_attempts=1,
            failed_at=10,
            now=10000,
            failed=failed,
            current={"a": b"after"},
        )
        row = db.execute("SELECT attempts, reserved FROM retry_history").fetchone()
        assert row == ("1", 0)


def test_text_affinity_cannot_forge_retry_state() -> None:
    failed = {"a": b"before"}
    for stamp, flag in (("TEXT", "INTEGER"), ("REAL", "TEXT")):
        with closing(sqlite3.connect(":memory:")) as db, db:
            db.execute(
                "CREATE TABLE retry_history(scope TEXT, attempts INTEGER, "
                f"failed_at {stamp}, reserved {flag}, failed_digest BLOB)"
            )
            db.execute(
                "INSERT INTO retry_history VALUES ('job', 1, 10, 0, ?)",
                (snapshot_digest(failed),),
            )
            before = db.execute("SELECT * FROM retry_history").fetchall()
            assert not reserve_retry(
                db,
                "job",
                expected_attempts=1,
                failed_at=10,
                now=10000,
                failed=failed,
                current={"a": b"after"},
            )
            assert db.execute("SELECT * FROM retry_history").fetchall() == before


def test_busy_writer_can_retry_after_uncommitted_winner_rolls_back(
    tmp_path: Path,
) -> None:
    path = tmp_path / "rollback.sqlite"
    failed = {"a": b"before"}

    def claim(db: sqlite3.Connection) -> bool:
        return reserve_retry(
            db,
            "job",
            expected_attempts=1,
            failed_at=10,
            now=10000,
            failed=failed,
            current={"a": b"after"},
        )

    with (
        closing(sqlite3.connect(path)) as first,
        closing(sqlite3.connect(path, timeout=0)) as second,
    ):
        first.execute(
            "CREATE TABLE retry_history(scope TEXT PRIMARY KEY, attempts INTEGER, "
            "failed_at REAL, reserved INTEGER, failed_digest BLOB)"
        )
        first.execute(
            "INSERT INTO retry_history VALUES ('job', 1, 10, 0, ?)",
            (snapshot_digest(failed),),
        )
        first.commit()
        assert claim(first)
        assert second.execute(
            "SELECT attempts, reserved FROM retry_history"
        ).fetchall() == [(1, 0)]
        try:
            claim(second)
        except sqlite3.OperationalError as exc:
            assert "locked" in str(exc)
        else:
            raise AssertionError("writer contention must not look like ineligibility")
        second.rollback()
        first.rollback()
        with second:
            assert claim(second)
        assert not claim(first)
        assert first.execute(
            "SELECT attempts, reserved FROM retry_history"
        ).fetchall() == [(2, 1)]


def test_wal_stale_reader_must_refresh_after_winner_commits(tmp_path: Path) -> None:
    path = tmp_path / "snapshot.sqlite"
    failed = {"a": b"before"}

    def claim(db: sqlite3.Connection) -> bool:
        return reserve_retry(
            db,
            "job",
            expected_attempts=1,
            failed_at=10,
            now=10000,
            failed=failed,
            current={"a": b"after"},
        )

    with (
        closing(sqlite3.connect(path)) as reader,
        closing(sqlite3.connect(path)) as writer,
    ):
        assert reader.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        reader.execute(
            "CREATE TABLE retry_history(scope TEXT PRIMARY KEY, attempts INTEGER, "
            "failed_at REAL, reserved INTEGER, failed_digest BLOB)"
        )
        reader.execute(
            "INSERT INTO retry_history VALUES ('job', 1, 10, 0, ?)",
            (snapshot_digest(failed),),
        )
        reader.commit()
        query = "SELECT attempts, reserved FROM retry_history"
        reader.execute("BEGIN")
        assert reader.execute(query).fetchall() == [(1, 0)]
        with writer:
            assert claim(writer)
        assert reader.execute(query).fetchall() == [(1, 0)]
        try:
            claim(reader)
        except sqlite3.OperationalError as exc:
            assert exc.sqlite_errorcode == sqlite3.SQLITE_BUSY_SNAPSHOT
        else:
            raise AssertionError("stale snapshot must not silently decide eligibility")
        assert reader.in_transaction
        reader.rollback()
        with reader:
            assert not claim(reader)
        assert writer.execute(query).fetchall() == [(2, 1)]


def test_change_count_bypasses_history_mapper() -> None:
    failed = {"a": b"before"}
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "CREATE TABLE retry_history(scope TEXT PRIMARY KEY, attempts INTEGER, "
            "failed_at REAL, reserved INTEGER, failed_digest BLOB)"
        )
        db.execute(
            "INSERT INTO retry_history VALUES ('job', 1, 10, 0, ?)",
            (snapshot_digest(failed),),
        )
        db.commit()
        db.execute("PRAGMA count_changes = ON")
        db.row_factory = lambda cursor, row: row[1]
        assert reserve_retry(
            db,
            "job",
            expected_attempts=1,
            failed_at=10,
            now=10000,
            failed=failed,
            current={"a": b"after"},
        )
        query = "SELECT scope, attempts FROM retry_history"
        assert db.execute(query).fetchone() == 2
        # A stale claimant also gets a count row (zero), not a history row.
        assert not reserve_retry(
            db,
            "job",
            expected_attempts=1,
            failed_at=10,
            now=10000,
            failed=failed,
            current={"a": b"after"},
        )
        assert db.in_transaction
        assert db.execute(query).fetchone() == 2
        db.rollback()
        assert db.execute(query).fetchone() == 1


def test_unencodable_scope_does_not_abort_batch() -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "CREATE TABLE retry_history(scope TEXT PRIMARY KEY, attempts INTEGER, "
            "failed_at REAL, reserved INTEGER, failed_digest BLOB)"
        )
        db.execute(
            "INSERT INTO retry_history VALUES ('job', 1, 10, 0, ?)",
            (snapshot_digest({"a": b"before"}),),
        )
        for scope, expected in (("bad\udcff", False), ("job", True)):
            assert (
                reserve_retry(
                    db,
                    scope,
                    expected_attempts=1,
                    failed_at=10,
                    now=10000,
                    failed={"a": b"before"},
                    current={"a": b"after"},
                )
                is expected
            )
        assert db.execute(
            "SELECT attempts, reserved FROM retry_history"
        ).fetchall() == [(2, 1)]


@pytest.mark.parametrize(
    "committed", [False, True], ids=["before-commit", "after-commit"]
)
def test_writer_crash_at_commit_boundary(tmp_path: Path, committed: bool) -> None:
    import subprocess

    path = tmp_path / "crash.sqlite"
    before = {"a": b"before"}
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE retry_history(scope TEXT PRIMARY KEY, attempts INTEGER, "
            "failed_at REAL, reserved INTEGER, failed_digest BLOB)"
        )
        db.execute(
            "INSERT INTO retry_history VALUES ('job', 1, 10, 0, ?)",
            (snapshot_digest(before),),
        )
    worker = """
import os, sqlite3, sys
sys.path.insert(0, sys.argv[2])
from project_orchestrator.iron_god_retry_reservation import reserve_retry
db = sqlite3.connect(sys.argv[1])
won = reserve_retry(db, 'job', expected_attempts=1, failed_at=10, now=10000,
                    failed={'a': b'before'}, current={'a': b'after'})
if not won or not db.in_transaction:
    os._exit(38)
if sys.argv[3] == "1":
    db.commit()
os._exit(37)
"""
    src = Path(__file__).resolve().parents[1] / "src"
    child = subprocess.run(
        [sys.executable, "-c", worker, str(path), str(src), str(int(committed))],
        timeout=20,
    )
    assert child.returncode == 37
    with closing(sqlite3.connect(path)) as db, db:
        query = "SELECT attempts, reserved FROM retry_history"
        assert db.execute(query).fetchall() == ([(2, 1)] if committed else [(1, 0)])
        # Replay the original request, then try again with a refreshed counter.
        for attempts in (1, 2):
            won = reserve_retry(
                db,
                "job",
                expected_attempts=attempts,
                failed_at=10,
                now=10000,
                failed=before,
                current={"a": b"after"},
            )
            assert won is (not committed and attempts == 1)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(query).fetchall() == [(2, 1)]


def test_changed_context_never_replenishes_budget(tmp_path: Path) -> None:
    from project_orchestrator.iron_god_retry_policy import (
        MAX_ATTEMPTS,
        next_retry_delay,
    )

    path = tmp_path / "generations.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE retry_history(scope TEXT PRIMARY KEY, attempts INTEGER, "
            "failed_at REAL, reserved INTEGER, failed_digest BLOB)"
        )
        db.execute(
            "INSERT INTO retry_history VALUES ('job', 0, 0, 0, ?)",
            (snapshot_digest({"a": b"0"}),),
        )

    for count in range(MAX_ATTEMPTS + 1):
        failed = {"a": str(count).encode()}
        current = {"a": str(count + 1).encode()}
        stamp = count * 10000
        deadline = stamp + next_retry_delay(count + 1)
        with closing(sqlite3.connect(path)) as db, db:

            def attempt(now: float) -> bool:
                return reserve_retry(
                    db,
                    "job",
                    expected_attempts=count,
                    failed_at=stamp,
                    now=now,
                    failed=failed,
                    current=current,
                )

            assert not attempt(deadline - 1)
            if count == MAX_ATTEMPTS:
                assert not attempt(deadline + 100000)
                break
            assert attempt(deadline)

        # Model the caller recording a new failure after a durable reservation.
        with closing(sqlite3.connect(path)) as db, db:
            assert (
                db.execute(
                    "UPDATE retry_history SET reserved=0, failed_at=?, failed_digest=? "
                    "WHERE scope='job' AND reserved=1 AND attempts=?",
                    (stamp + 10000, snapshot_digest(current), count + 1),
                ).rowcount
                == 1
            )

    with closing(sqlite3.connect(path)) as db:
        assert db.execute(
            "SELECT attempts, reserved FROM retry_history"
        ).fetchall() == [(MAX_ATTEMPTS, 0)]
