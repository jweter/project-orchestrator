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
