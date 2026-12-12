"""An owner takeover (ENVIRONMENT_FAILURE) must not spend an item's build attempts."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from project_orchestrator import iron_god_backlog as backlog


def _record(lane: Path, packet: str, outcome: str) -> dict:
    return backlog.record_item(lane, "KEC-1", packet_id=packet, outcome=outcome)


def test_environment_failures_do_not_spend_attempts(tmp_path: Path) -> None:
    for n in range(1, 6):  # five takeovers in a row
        _record(tmp_path, f"p{n}", "DISPATCHED")
        row = _record(tmp_path, f"p{n}", "ENVIRONMENT_FAILURE: EXECUTION_AUTHORITY_REVOKED_DURING_IMPLEMENTATION")
    assert row["attempts"] == 0 and len(row["packets"]) == 5  # every packet is still recorded as evidence


def test_a_real_failure_still_spends_an_attempt_and_environment_failures_do_not_hide_it(tmp_path: Path) -> None:
    _record(tmp_path, "p1", "DISPATCHED")
    _record(tmp_path, "p1", "ENVIRONMENT_FAILURE: EXECUTION_AUTHORITY_REVOKED_BEFORE_COMMIT")
    _record(tmp_path, "p2", "DISPATCHED")
    row = _record(tmp_path, "p2", "FAIL: SLICE_TESTS_FAILED")
    assert row["attempts"] == 1


def test_environment_failures_are_bounded_so_a_persistent_fault_cannot_loop(tmp_path: Path) -> None:
    for n in range(backlog.MAX_ENVIRONMENT_RETRIES + 3):
        _record(tmp_path, f"p{n}", "DISPATCHED")
        row = _record(tmp_path, f"p{n}", "ENVIRONMENT_FAILURE: EXECUTION_AUTHORITY_REVOKED_BEFORE_COMMIT")
    assert row["attempts"] == 3


def test_a_packet_that_later_succeeds_is_not_counted_as_environmental(tmp_path: Path) -> None:
    _record(tmp_path, "p1", "ENVIRONMENT_FAILURE: EXECUTION_AUTHORITY_REVOKED_BEFORE_COMMIT")
    row = _record(tmp_path, "p1", "FAIL: SLICE_TESTS_FAILED")
    assert row["attempts"] == 1


def test_other_environment_failures_still_spend_attempts(tmp_path: Path) -> None:
    _record(tmp_path, "p1", "DISPATCHED")
    row = _record(tmp_path, "p1", "ENVIRONMENT_FAILURE: TIMEOUT")
    assert row["attempts"] == 1


def test_exhausted_environment_is_not_model_exhaustion_and_other_work_remains_eligible(tmp_path):
    first = {"id": "KEC-1", "repository": "repo", "status": "approved",
             "assignee": backlog.AGENT_ID, "level": 1, "depends_on": []}
    other = {**first, "id": "KEC-2"}
    for n in range(backlog.MAX_ITEM_ATTEMPTS):
        _record(tmp_path, f"timeout-{n}", "ENVIRONMENT_FAILURE: TIMEOUT")
    state = backlog.load_state(tmp_path)
    items = [first, other]
    assert backlog.exclusion(first, state, items=items, done=set(), max_level=1)[0] == (
        "ENVIRONMENT_ATTEMPTS_EXHAUSTED")
    assert backlog.slice_state(first, state["items"]["KEC-1"], done=set(), conflicting=[]) == (
        "ENVIRONMENT_ATTEMPTS_EXHAUSTED")
    assert backlog.next_item(items, state, "repo", max_level=1) == other
    assert backlog.failed_worker_evidence(state["items"]["KEC-1"]) is None


def test_environment_interrupt_is_not_reported_ready_or_failed_implementation(tmp_path):
    row = _record(tmp_path, "p1", "ENVIRONMENT_FAILURE: TIMEOUT")
    item = {"id": "KEC-1", "status": "approved", "assignee": backlog.AGENT_ID, "depends_on": []}
    assert backlog.slice_state(item, row, done=set(), conflicting=[]) == "ENVIRONMENT_INTERRUPTED"


def test_real_exhaustion_retains_existing_classification(tmp_path):
    item = {"id": "KEC-1", "repository": "repo", "status": "approved",
            "assignee": backlog.AGENT_ID, "level": 1, "depends_on": []}
    for n in range(backlog.MAX_ITEM_ATTEMPTS):
        _record(tmp_path, f"failure-{n}", "FAIL: SLICE_TESTS_FAILED")
    state = backlog.load_state(tmp_path)
    assert backlog.exclusion(item, state, items=[item], done=set(), max_level=1)[0] == "ATTEMPTS_EXHAUSTED"


UNUSABLE = "ENVIRONMENT_FAILURE: SLICE_TEST_ENVIRONMENT_UNUSABLE: ImportError while loading conftest ... No module named 'playwright'"


def test_an_unusable_repository_test_environment_does_not_spend_an_attempt(tmp_path: Path) -> None:
    """2026-12-11: knowledge-engine-web's conftest imports a dev dependency the worker's interpreter lacked, so no slice
    could even be collected. The model's code was never judged; four such packets must not exhaust the item."""
    for n in range(4):
        _record(tmp_path, f"u{n}", "DISPATCHED")
        row = _record(tmp_path, f"u{n}", UNUSABLE)
    assert row["attempts"] == 0 and len(row["packets"]) == 4  # every packet is still recorded as evidence


def test_an_unusable_environment_refund_is_bounded_and_does_not_hide_a_real_failure(tmp_path: Path) -> None:
    for n in range(backlog.MAX_ENVIRONMENT_RETRIES + 2):
        _record(tmp_path, f"u{n}", "DISPATCHED")
        row = _record(tmp_path, f"u{n}", UNUSABLE)
    assert row["attempts"] == 2  # a persistent fault still cannot loop forever
    _record(tmp_path, "real", "DISPATCHED")
    row = _record(tmp_path, "real", "FAIL: SLICE_TESTS_FAILED")
    assert row["attempts"] == 3  # and a genuine failure afterwards is counted in full


def test_a_replayed_unusable_environment_report_is_refunded_once(tmp_path: Path) -> None:
    _record(tmp_path, "u1", "DISPATCHED")
    _record(tmp_path, "u1", UNUSABLE)
    row = _record(tmp_path, "u1", UNUSABLE)  # the same packet reported twice
    assert row["attempts"] == 0 and row["environment_packets"] == ["u1"]


def test_late_environment_report_cannot_replace_newer_worker_state(tmp_path: Path) -> None:
    _record(tmp_path, "old", "DISPATCHED")
    _record(tmp_path, "old", "FAIL: SLICE_TESTS_FAILED")
    for current in ("DISPATCHED", "ACCEPTED_LOCAL", "PR_BLOCKED"):
        before = _record(tmp_path, "new", current)
        for stale in (UNUSABLE, "ENVIRONMENT_FAILURE: TIMEOUT",
                      "ENVIRONMENT_FAILURE: EXECUTION_AUTHORITY_REVOKED_BEFORE_COMMIT", "DISPATCHED"):
            assert _record(tmp_path, "old", stale) == before
            assert backlog.load_state(tmp_path)["items"]["KEC-1"] == before
    assert before["attempts"] == 2


def test_late_dispatch_cannot_undo_current_environment_refund(tmp_path: Path) -> None:
    _record(tmp_path, "p1", "DISPATCHED")
    before = _record(tmp_path, "p1", UNUSABLE)
    assert before["attempts"] == 0
    assert _record(tmp_path, "p1", "DISPATCHED") == before
    assert backlog.load_state(tmp_path)["items"]["KEC-1"] == before
    # A distinct packet can still be dispatched under the ordinary gates.
    current = _record(tmp_path, "p2", "DISPATCHED")
    assert current["outcome"] == "DISPATCHED"
    assert current["attempts"] == 1
    assert current["environment_packets"] == ["p1"]


def test_unusable_environment_cooldown_rotates_to_other_work(tmp_path):
    item = {"id": "KEC-1", "repository": "repo", "status": "approved",
            "assignee": backlog.AGENT_ID, "level": 1, "depends_on": []}
    other = {**item, "id": "KEC-2"}
    items = [item, other]
    _record(tmp_path, "p1", "DISPATCHED")
    _record(tmp_path, "p1", UNUSABLE)
    state = backlog.load_state(tmp_path)
    assert backlog.exclusion(item, state, items=items, done=set(), max_level=1)[0] == (
        "WAITING_FOR_TEST_ENVIRONMENT")
    assert backlog.next_item(items, state, "repo", max_level=1) == other
    row = state["items"]["KEC-1"]
    row["updated_at_utc"] = (datetime.now(UTC) - timedelta(
        seconds=backlog.TEST_ENVIRONMENT_RETRY_COOLDOWN_SECONDS + 1)).isoformat()
    assert backlog.exclusion(item, state, items=items, done=set(), max_level=1) is None
    row["updated_at_utc"] = "invalid"
    assert backlog.exclusion(item, state, items=items, done=set(), max_level=1)[0] == (
        "TEST_ENVIRONMENT_OUTAGE_TIME_UNVERIFIED")
    row["updated_at_utc"] = "2026-12-12T10:00:00"
    assert backlog.exclusion(item, state, items=items, done=set(), max_level=1)[0] == (
        "TEST_ENVIRONMENT_OUTAGE_TIME_UNVERIFIED")


def test_replayed_test_environment_failure_does_not_extend_deadline(tmp_path):
    _record(tmp_path, "p1", "DISPATCHED")
    _record(tmp_path, "p1", UNUSABLE)
    state = backlog.load_state(tmp_path)
    row = state["items"]["KEC-1"]
    row["updated_at_utc"] = "2026-01-01T00:00:00+00:00"
    backlog.atomic_json(backlog.state_path(tmp_path), state)
    assert _record(tmp_path, "p1", UNUSABLE) == row
    assert _record(tmp_path, "p1", UNUSABLE + " additional diagnostic") == row
    assert backlog.load_state(tmp_path)["items"]["KEC-1"] == row
