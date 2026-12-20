from pathlib import Path
from unittest.mock import Mock, patch

from project_orchestrator.iron_god_verified_reserve import reserve_verified_change


def test_invalid_evidence_never_reserves(tmp_path: Path) -> None:
    reserve = Mock()
    assert not reserve_verified_change(
        tmp_path, frozenset({"a"}), "old", "new", {}, {}, reserve
    )
    reserve.assert_not_called()


def test_reservation_conflict_is_not_retried(tmp_path: Path) -> None:
    reserve = Mock(return_value=False)
    with patch(
        "project_orchestrator.iron_god_verified_reserve.verified_change",
        return_value={"a": b"verified"},
    ):
        assert not reserve_verified_change(
            tmp_path, frozenset({"a"}), "old", "new",
            {"a": b"before"}, {"a": b"after"}, reserve,
        )
    reserve.assert_called_once_with("old", "new", {"a": b"verified"})


def test_sqlite_competing_reservations(tmp_path):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from project_orchestrator.iron_god_verified_reserve import sqlite_reserver

    path = tmp_path / "ledger.db"
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("CREATE TABLE attempts (pin TEXT)")
    barrier = Barrier(2)

    def claim(conn, old, new, snapshot):
        if conn.execute("SELECT count(*) FROM attempts").fetchone()[0]:
            return False
        conn.execute("INSERT INTO attempts VALUES (?)", (new,))
        return True

    def compete(_):
        conn = sqlite3.connect(path, isolation_level=None)
        try:
            barrier.wait(timeout=5)
            return sqlite_reserver(conn, claim)("old", "new", {})
        finally:
            conn.close()

    def reject(conn, *_):
        conn.execute("INSERT INTO attempts VALUES ('rejected')")
        return False

    assert not sqlite_reserver(db, reject)("old", "new", {})
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(compete, range(2))) == [False, True]
    assert db.execute("SELECT * FROM attempts").fetchall() == [("new",)]
    db.close()
