"""Owner 2026-12-14: re-admit rows whose failures came from since-fixed defects, and nothing else.

A held row is released only when the recorded evidence of a counted failure is wholly explained by a registered
defect whose fix is on remote main. History is append-only: the packet stays in ``packets``; a separate
``invalidated_packets`` record stops it counting. Anything uncertain leaves the row held.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from project_orchestrator import iron_god_backlog as backlog
from project_orchestrator import iron_god_development_memory as memory
from project_orchestrator import iron_god_fixed_defects as fixed

STRUCT = "tests/test_structure_doc.py::test_service_count_matches_the_tree"
FLAKY = "tests/test_worker_identity.py::test_saved_key_is_not_world_readable"
FIX_COMMIT = "a" * 40
REPO = "jweter/VoiceStudio"
LINEAGE = "RM-VoiceStudio-singing-s5-workspace-s5-full-render-cap-status-b2beea76"
PREFLIGHT_FAIL = "FAIL: canonical preflight failed"


def defect_dict(**overrides) -> dict:
    base = {
        "id": "VS-STRUCTURE-COUNT",
        "repository": REPO,
        "failure_category": "NATIVE_PREFLIGHT_FAILED",
        "allowed_new_failures": [STRUCT],
        "fixed_by": {"repository": REPO, "pull": 55, "commit": FIX_COMMIT},
        "recorded_before_utc": "2026-12-12T02:04:04+00:00",
        "owner_authorization": "owner chat 2026-12-14: re-admit rows whose failures came from since-fixed defects",
    }
    base.update(overrides)
    return base


def registry_text(*defects: dict) -> str:
    return json.dumps({"schema_version": 1, "defects": list(defects) or [defect_dict()]})


def preflight_tests_json(*new_failures: str) -> str:
    return json.dumps([{"command": "python engineering/preflight.py", "ok": False, "baseline": {
        "verdict": "CHECK_FAILED",
        "checks": [{"id": "backend_tests", "baseline": "NEW_FAILURES", "new_failures": list(new_failures)}]}}])


def attempt(*new_failures: str, repository: str = REPO, outcome: str = PREFLIGHT_FAIL,
            recorded: str = "2026-12-07T12:00:00+00:00") -> dict:
    return {"repository": repository, "outcome": outcome, "tests": preflight_tests_json(*new_failures),
            "recorded_at_utc": recorded}


def item_id(suffix: str = "") -> str:
    return LINEAGE + suffix


def seed(lane: Path, plan: dict[str, list[str]]) -> dict[str, dict]:
    """Rows for ``{item suffix: [packet, ...]}``; every packet fails preflight on the same byte-identical source."""
    for suffix, packets in plan.items():
        for packet in packets:
            backlog.record_item(lane, item_id(suffix), packet_id=packet, outcome="DISPATCHED")
            backlog.record_item(lane, item_id(suffix), packet_id=packet, outcome=PREFLIGHT_FAIL,
                                failed_source_fingerprint="f" * 64)
    return backlog.load_state(lane)["items"]


def on_main(_defect) -> bool:
    return True


LINEAGE_PLAN = {"": ["P0"], "-r1": ["P1"], "-r2": ["P2"], "-r3": ["P3"]}


# --- registry -----------------------------------------------------------------------------------------------------

def test_a_valid_registry_loads() -> None:
    (defect,) = fixed.parse_registry(registry_text())
    assert (defect.id, defect.repository, defect.category) == ("VS-STRUCTURE-COUNT", REPO, "NATIVE_PREFLIGHT_FAILED")
    assert defect.allowed_new_failures == frozenset({STRUCT})
    assert defect.recorded_before == datetime(2026, 12, 12, 2, 4, 4, tzinfo=UTC)


@pytest.mark.parametrize("broken", [
    {"id": ""},
    {"repository": "VoiceStudio"},
    {"failure_category": "SLICE_TESTS_FAILED"},
    {"allowed_new_failures": []},
    {"allowed_new_failures": ["not-a-node-id", 3]},
    {"fixed_by": {"repository": REPO, "pull": 55, "commit": "abc123"}},
    {"fixed_by": {"repository": "jweter/other", "pull": 55, "commit": FIX_COMMIT}},
    {"fixed_by": {"repository": REPO, "pull": 0, "commit": FIX_COMMIT}},
    {"recorded_before_utc": "2026-12-12T02:04:04"},
    {"recorded_before_utc": "yesterday"},
    {"owner_authorization": "   "},
])
def test_a_malformed_registry_entry_is_rejected_not_skipped(broken: dict) -> None:
    with pytest.raises(ValueError, match="FIXED_DEFECT_REGISTRY_INVALID"):
        fixed.parse_registry(registry_text(defect_dict(**broken)))


def test_a_duplicate_id_or_unknown_field_or_bad_envelope_is_rejected() -> None:
    for text in (registry_text(defect_dict(), defect_dict()),
                 registry_text(defect_dict(surprise=True)),
                 json.dumps({"schema_version": 2, "defects": []}),
                 "not json", json.dumps([])):
        with pytest.raises(ValueError, match="FIXED_DEFECT_REGISTRY_INVALID"):
            fixed.parse_registry(text)


# --- matching -----------------------------------------------------------------------------------------------------

def test_new_failures_are_read_from_the_recorded_baseline_checks() -> None:
    assert fixed.new_failures(preflight_tests_json(STRUCT, FLAKY)) == (STRUCT, FLAKY)
    for unreadable in (None, "", "not json", "[]", json.dumps([{"baseline": {"checks": []}}]),
                       json.dumps([{"baseline": {"checks": [{"new_failures": "oops"}]}}])):
        assert fixed.new_failures(unreadable) is None


def covers(**changes) -> bool:
    (defect,) = fixed.parse_registry(registry_text())
    record = attempt(STRUCT) | changes
    return fixed.covers(defect, record)


def test_an_attempt_wholly_explained_by_the_defect_is_covered() -> None:
    assert covers()


@pytest.mark.parametrize("record", [
    {"tests": preflight_tests_json(STRUCT, FLAKY)},          # another, unexplained failure: mixed cause
    {"tests": preflight_tests_json()},                        # no recorded failure: nothing explains it
    {"tests": None},                                # no evidence at all
    {"repository": "jweter/knowledge-engine-web"},  # a different repository
    {"outcome": "FAIL: SLICE_TESTS_FAILED"},       # a different failure category
    {"recorded_at_utc": "2026-12-12T02:04:05+00:00"},  # recorded after the fix existed
    {"recorded_at_utc": "2026-12-07T12:00:00"},        # no UTC offset: time cannot be trusted
    {"recorded_at_utc": "garbage"},
])
def test_anything_short_of_a_full_explanation_is_not_covered(record: dict) -> None:
    assert not covers(**record)


# --- planning and applying ----------------------------------------------------------------------------------------

def attempts_for(**by_packet: dict) -> dict[str, dict]:
    return by_packet


def plan_fixture(state, attempts, defects, *, fix_on_main):
    # Synthetic attempt mappings mirror the exact owner identity from the seeded
    # backlog; explicit mismatches are retained for negative cases.
    owners = {packet: ident for ident, row in state["items"].items() for packet in row["packets"]}
    bound = {packet: {"item_id": owners.get(packet), **record} for packet, record in attempts.items()}
    return fixed.plan(state, bound, defects, fix_on_main=fix_on_main)


def test_plan_names_only_covered_counted_packets(tmp_path: Path) -> None:
    seed(tmp_path, LINEAGE_PLAN)
    attempts = attempts_for(P0=attempt(STRUCT, FLAKY), P1=attempt(STRUCT), P2=attempt(STRUCT), P3=attempt(STRUCT))
    state = backlog.load_state(tmp_path)
    planned = plan_fixture(state, attempts, fixed.parse_registry(registry_text()), fix_on_main=on_main)
    assert sorted((p["item_id"][len(LINEAGE):], p["packet_id"]) for p in planned) == [
        ("-r1", "P1"), ("-r2", "P2"), ("-r3", "P3")]
    assert all(p["defect_id"] == "VS-STRUCTURE-COUNT" and len(p["evidence_sha256"]) == 64 for p in planned)


def test_nothing_is_planned_while_the_fix_is_not_on_remote_main(tmp_path: Path) -> None:
    seed(tmp_path, LINEAGE_PLAN)
    attempts = {p: attempt(STRUCT) for p in ("P0", "P1", "P2", "P3")}
    planned = plan_fixture(backlog.load_state(tmp_path), attempts, fixed.parse_registry(registry_text()),
                         fix_on_main=lambda _d: False)
    assert planned == []


def test_a_packet_with_no_recorded_attempt_is_never_covered(tmp_path: Path) -> None:
    seed(tmp_path, LINEAGE_PLAN)
    assert plan_fixture(backlog.load_state(tmp_path), {}, fixed.parse_registry(registry_text()),
                      fix_on_main=on_main) == []


def apply(tmp_path: Path, attempts: dict[str, dict]) -> int:
    defects = fixed.parse_registry(registry_text())
    planned = plan_fixture(backlog.load_state(tmp_path), attempts, defects, fix_on_main=on_main)
    return fixed.apply(tmp_path, planned, now=datetime(2026, 12, 14, 3, 0, tzinfo=UTC))


def test_covering_enough_packets_releases_the_engineering_hold(tmp_path: Path) -> None:
    seed(tmp_path, LINEAGE_PLAN)
    assert backlog.engineering_recovery_required(backlog.load_state(tmp_path), item_id("-r3")) == (
        "NATIVE_PREFLIGHT_FAILED", 4)
    assert apply(tmp_path, attempts_for(P0=attempt(STRUCT, FLAKY), P1=attempt(STRUCT), P2=attempt(STRUCT),
                                        P3=attempt(STRUCT))) == 3
    state = backlog.load_state(tmp_path)
    assert backlog.engineering_recovery_required(state, item_id("-r3")) is None  # one counted failure remains


def test_not_enough_coverage_leaves_the_row_held(tmp_path: Path) -> None:
    seed(tmp_path, LINEAGE_PLAN)
    apply(tmp_path, attempts_for(P0=attempt(STRUCT), P1=attempt(STRUCT, FLAKY), P2=attempt(STRUCT, FLAKY),
                                 P3=attempt(STRUCT)))
    state = backlog.load_state(tmp_path)
    assert backlog.engineering_recovery_required(state, item_id("-r3")) == ("NATIVE_PREFLIGHT_FAILED", 2)


def test_history_is_kept_and_the_record_says_why(tmp_path: Path) -> None:
    seed(tmp_path, LINEAGE_PLAN)
    before = backlog.load_state(tmp_path)["items"][item_id("-r1")]
    apply(tmp_path, attempts_for(P1=attempt(STRUCT)))
    after = backlog.load_state(tmp_path)["items"][item_id("-r1")]
    assert after["packets"] == before["packets"] and after["outcome"] == before["outcome"]
    record = after["invalidated_packets"]["P1"]
    assert record["defect_id"] == "VS-STRUCTURE-COUNT" and record["category"] == "NATIVE_PREFLIGHT_FAILED"
    assert record["invalidated_at_utc"].startswith("2026-12-14T03:00:00")
    assert record["evidence_sha256"] and record["attempts_released"] == 1


def test_attempts_and_repeated_source_stop_counting_an_invalidated_packet(tmp_path: Path) -> None:
    seed(tmp_path, {"": ["P0", "P1"]})
    row = backlog.load_state(tmp_path)["items"][item_id()]
    assert row["attempts"] == 2 and backlog.repeated_failed_source(row)
    apply(tmp_path, attempts_for(P0=attempt(STRUCT), P1=attempt(STRUCT)))
    row = backlog.load_state(tmp_path)["items"][item_id()]
    assert row["attempts"] == 0 and not backlog.repeated_failed_source(row)
    assert backlog.effective_attempts(row) == 0


def test_applying_twice_changes_nothing_the_second_time(tmp_path: Path) -> None:
    seed(tmp_path, LINEAGE_PLAN)
    attempts = attempts_for(P1=attempt(STRUCT), P2=attempt(STRUCT))
    assert apply(tmp_path, attempts) == 2
    snapshot = (tmp_path / "backlog-state.json").read_bytes()
    assert apply(tmp_path, attempts) == 0
    assert (tmp_path / "backlog-state.json").read_bytes() == snapshot


def test_a_later_outcome_cannot_recount_or_unrecord_an_invalidated_packet(tmp_path: Path) -> None:
    seed(tmp_path, {"": ["P0", "P1"]})
    apply(tmp_path, attempts_for(P0=attempt(STRUCT), P1=attempt(STRUCT)))
    backlog.record_item(tmp_path, item_id(), packet_id="P1", outcome=PREFLIGHT_FAILED_AGAIN)  # a delayed replay
    backlog.record_item(tmp_path, item_id(), packet_id="P2", outcome="DISPATCHED")
    row = backlog.record_item(tmp_path, item_id(), packet_id="P2", outcome="FAIL: SLICE_TESTS_FAILED")
    assert set(row["invalidated_packets"]) == {"P0", "P1"}
    assert row["attempts"] == 1  # only the new packet counts


PREFLIGHT_FAILED_AGAIN = PREFLIGHT_FAIL


@pytest.mark.parametrize("outcome", ["MERGED", "COMPLETED_EXTERNALLY: tests pass on main", "DISPATCHED",
                                     backlog.EXTERNAL_MERGE_REVALIDATION_REQUIRED])
def test_finished_or_in_flight_rows_are_never_touched(tmp_path: Path, outcome: str) -> None:
    seed(tmp_path, {"": ["P0"]})
    path = tmp_path / "backlog-state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["items"][item_id()]["outcome"] = outcome
    path.write_text(json.dumps(state), encoding="utf-8")
    planned = plan_fixture(backlog.load_state(tmp_path), attempts_for(P0=attempt(STRUCT)),
                         fixed.parse_registry(registry_text()), fix_on_main=on_main)
    assert planned == []


def test_apply_revalidates_at_write_time(tmp_path: Path) -> None:
    """A plan made before a row merged must not rewrite that row."""
    seed(tmp_path, {"": ["P0"]})
    planned = plan_fixture(backlog.load_state(tmp_path), attempts_for(P0=attempt(STRUCT)),
                         fixed.parse_registry(registry_text()), fix_on_main=on_main)
    assert planned
    backlog.record_item(tmp_path, item_id(), packet_id="P9", outcome="DISPATCHED")
    backlog.record_item(tmp_path, item_id(), packet_id="P9", outcome="MERGED")
    assert fixed.apply(tmp_path, planned, now=datetime(2026, 12, 14, 3, 0, tzinfo=UTC)) == 0
    assert "invalidated_packets" not in backlog.load_state(tmp_path)["items"][item_id()]


def test_a_malformed_invalidation_record_counts_for_nothing(tmp_path: Path) -> None:
    seed(tmp_path, {"": ["P0", "P1"]})
    path = tmp_path / "backlog-state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["items"][item_id()]["invalidated_packets"] = {"P0": "yes", "P1": {"defect_id": ""}, "nope": {}}
    path.write_text(json.dumps(state), encoding="utf-8")
    row = backlog.load_state(tmp_path)["items"][item_id()]
    assert backlog.invalidated_packets(row) == set()
    assert backlog.effective_attempts(row) == 2


def write_attempts(lane: Path, attempts: dict[str, dict]) -> None:
    """Rows in the real attempts table, written the way the lane's own database lays them out."""
    from contextlib import closing

    owners = {packet: ident for ident, row in backlog.load_state(lane)["items"].items() for packet in row["packets"]}
    with closing(memory._connect(lane)) as connection, connection:
        for packet, record in attempts.items():
            connection.execute(
                "INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (packet, record.get("item_id", owners.get(packet)), record["repository"], "b" * 40, None, "[]", "build", None, "{}", None, None,
                 record["tests"], None, "OTHER", record["outcome"], record["recorded_at_utc"]))


def test_the_command_line_is_a_dry_run_unless_told_otherwise(tmp_path: Path, monkeypatch, capsys) -> None:
    seed(tmp_path, LINEAGE_PLAN)
    registry = tmp_path / "fixed-defects.json"
    registry.write_text(registry_text(), encoding="utf-8")
    write_attempts(tmp_path, {p: attempt(STRUCT) for p in ("P0", "P1", "P2", "P3")})
    monkeypatch.setattr(fixed, "gh_fix_is_on_main", lambda _defect: True)
    before = (tmp_path / "backlog-state.json").read_bytes()
    assert fixed.main(["--lane-root", str(tmp_path), "--registry", str(registry)]) == 0
    assert (tmp_path / "backlog-state.json").read_bytes() == before
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "DRY_RUN" and report["planned"] == 4 and report["applied"] == 0
    assert fixed.main(["--lane-root", str(tmp_path), "--registry", str(registry), "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["applied"] == 4
    assert backlog.engineering_recovery_required(backlog.load_state(tmp_path), item_id("-r3")) is None


def test_an_unreadable_attempt_record_stops_the_command_instead_of_guessing(tmp_path: Path, monkeypatch) -> None:
    seed(tmp_path, LINEAGE_PLAN)
    registry = tmp_path / "fixed-defects.json"
    registry.write_text(registry_text(), encoding="utf-8")
    (tmp_path / "development-memory.sqlite3").write_bytes(b"this is not a database")
    monkeypatch.setattr(fixed, "gh_fix_is_on_main", lambda _defect: True)
    with pytest.raises(ValueError, match="FIXED_DEFECT_ATTEMPTS_UNREADABLE"):
        fixed.main(["--lane-root", str(tmp_path), "--registry", str(registry), "--apply"])


def test_the_shipped_registry_parses_and_every_entry_names_its_owner_authorization() -> None:
    root = Path(__file__).resolve().parents[1]
    defects = fixed.load_registry(root / fixed.REGISTRY_PATH)
    assert defects and all(d.authorization and d.fixed_commit and d.allowed_new_failures for d in defects)

def mixed_checks(*checks):
    return json.dumps([{"baseline": {"verdict": "CHECK_FAILED", "checks": list(checks)}}])


@pytest.mark.parametrize("verdict", ["PASSED", "PASSED_ON_RERUN", "MATCHES_BASE"])
def test_explicitly_passed_checks_do_not_hide_subsequent_known_failure(verdict):
    passed = {"baseline": verdict, "ok": True}
    if verdict == "MATCHES_BASE":
        passed["new_failures"] = []
    failed = {"baseline": "NEW_FAILURES", "ok": False, "new_failures": [STRUCT],
              "post_failures": 2, "base_failures": 1}
    assert fixed.new_failures(mixed_checks(passed, failed)) == (STRUCT,)
    assert covers(tests=mixed_checks(passed, failed))


@pytest.mark.parametrize("bad", [
    {"baseline": "PASSED", "ok": False},
    {"baseline": "PASSED", "ok": True, "new_failures": [FLAKY]},
    {"baseline": "FAILED", "ok": False},
    {"baseline": "UNEXCUSABLE_FAILURE", "ok": False, "new_failures": [STRUCT]},
    {"baseline": "NEW_FAILURES", "new_failures": [STRUCT], "post_failures": 26, "base_failures": 0},
    {"baseline": "NEW_FAILURES", "new_failures": [STRUCT, STRUCT]},
    {"baseline": "NEW_FAILURES", "new_failures": ["not a test"]},
])
def test_incomplete_or_contradictory_baseline_evidence_stays_held(bad):
    known = {"baseline": "NEW_FAILURES", "ok": False, "new_failures": [STRUCT]}
    assert not covers(tests=mixed_checks(bad, known))


def test_apply_rejects_recategorized_packet(tmp_path: Path) -> None:
    seed(tmp_path, {"": ["P0"]})
    planned = plan_fixture(backlog.load_state(tmp_path), attempts_for(P0=attempt(STRUCT)),
                         fixed.parse_registry(registry_text()), fix_on_main=on_main)
    assert planned
    path = backlog.state_path(tmp_path)
    state = backlog.load_state(tmp_path)
    row = state["items"][item_id()]
    row["engineering_failure_packets"]["P0"] = "INVALID_ADMITTED_PLAN"
    row["outcome"] = "FAIL: BACKLOG_SLICE_INVALID: PLAN_EXAMPLES_INSUFFICIENT"
    path.write_text(json.dumps(state), encoding="utf-8")
    before = path.read_bytes()
    assert backlog.counted_engineering_packets(row)["P0"] == "INVALID_ADMITTED_PLAN"
    assert fixed.apply(tmp_path, planned, now=datetime(2026, 12, 14, 3, 0, tzinfo=UTC)) == 0
    assert path.read_bytes() == before


def test_missing_baseline_on_unexplained_failed_command_stays_held() -> None:
    entries = json.loads(preflight_tests_json(STRUCT))
    entries.append({"command": "another check", "ok": False})
    assert not covers(tests=json.dumps(entries))
    entries[-1]["ok"] = True
    assert covers(tests=json.dumps(entries))


def recovery_fixture(lane: Path) -> Path:
    release = lane / "release"
    registry = release / fixed.REGISTRY_PATH
    registry.parent.mkdir(parents=True)
    registry.write_text(registry_text(), encoding="utf-8")
    seed(lane, {"": ["P0", "P1"]})
    write_attempts(lane, attempts_for(P0=attempt(STRUCT), P1=attempt(STRUCT)))
    return release


def test_runtime_reconciliation_is_bounded_and_idempotent(tmp_path: Path) -> None:
    release = recovery_fixture(tmp_path)
    kwargs = {"authorized": lambda: True, "fix_on_main": on_main, "max_packets": 1,
              "now": datetime(2026, 12, 14, 3, 0, tzinfo=UTC)}
    assert fixed.reconcile_registered_defects(tmp_path, release, **kwargs) == 1
    assert backlog.load_state(tmp_path)["items"][item_id()]["attempts"] == 1
    assert fixed.reconcile_registered_defects(tmp_path, release, **kwargs) == 1
    before = backlog.state_path(tmp_path).read_bytes()
    assert fixed.reconcile_registered_defects(tmp_path, release, **kwargs) == 0
    assert backlog.state_path(tmp_path).read_bytes() == before


def test_runtime_reconciliation_without_authority_does_not_read_missing_registry(tmp_path: Path) -> None:
    assert fixed.reconcile_registered_defects(
        tmp_path, tmp_path / "missing", authorized=lambda: False, fix_on_main=on_main,
        max_packets=1, now=datetime(2026, 12, 14, 3, 0, tzinfo=UTC)) == 0


@pytest.mark.parametrize("authority", [(True, False), (True, True, False)])
def test_runtime_reconciliation_rechecks_owner_before_write(tmp_path: Path, authority: tuple[bool, ...]) -> None:
    release = recovery_fixture(tmp_path)
    before = backlog.state_path(tmp_path).read_bytes()
    checks = iter(authority)
    assert fixed.reconcile_registered_defects(
        tmp_path, release, authorized=lambda: next(checks), fix_on_main=on_main,
        max_packets=1, now=datetime(2026, 12, 14, 3, 0, tzinfo=UTC)) == 0
    assert backlog.state_path(tmp_path).read_bytes() == before


def test_recorded_attempt_must_identify_the_exact_backlog_row(tmp_path: Path) -> None:
    seed(tmp_path, {"": ["P0", "P1", "P2"]})
    write_attempts(tmp_path, {"P0": attempt(STRUCT) | {"item_id": item_id("-r1")},
                              "P1": attempt(STRUCT) | {"item_id": None},
                              "P2": attempt(STRUCT)})
    records = fixed.read_attempts(memory.db_path(tmp_path))
    assert records["P0"]["item_id"] == item_id("-r1") and records["P1"]["item_id"] is None
    planned = fixed.plan(backlog.load_state(tmp_path), records, fixed.parse_registry(registry_text()),
                         fix_on_main=on_main)
    assert [entry["packet_id"] for entry in planned] == ["P2"]
    assert fixed.apply(tmp_path, planned, now=datetime(2026, 12, 14, 3, 0, tzinfo=UTC)) == 1
    assert backlog.counted_engineering_packets(backlog.load_state(tmp_path)["items"][item_id()]) == {
        "P0": "NATIVE_PREFLIGHT_FAILED", "P1": "NATIVE_PREFLIGHT_FAILED"}


def test_shipped_registry_replays_historical_failure_shape_through_real_memory(tmp_path: Path, monkeypatch) -> None:
    """Reconstructed, redacted fixture from the registered VoiceStudio #55 defect and baseline shape.

    Not a copy of the owner's live database. Use the shipped registry, real
    memory writer, original observed check identity and 37/36 baseline shape,
    and the ordinary backlog selector. The transport verifier is a fixture.
    """
    from contextlib import closing

    root = Path(__file__).resolve().parents[1]
    release = tmp_path / "release"
    registry = release / fixed.REGISTRY_PATH
    registry.parent.mkdir(parents=True)
    registry.write_bytes((root / fixed.REGISTRY_PATH).read_bytes())
    defect = next(d for d in fixed.load_registry(registry) if d.id == "VS-STRUCTURE-SERVICE-COUNT-2026-12-12")
    assert defect.fixed_pull == 55 and defect.fixed_commit == "bd1b563d620bc2308b71031ee44069643e67039f"
    variants = ("covered", "mixed", "truncated", "after-fix", "wrong-row", "wrong-repo", "missing")
    items = [{"id": name, "repository": REPO, "status": "approved", "assignee": backlog.AGENT_ID,
              "level": 1, "depends_on": []} for name in variants]
    for name in variants:
        for n in range(3):
            pid = f"{name}-{n}"
            backlog.record_item(tmp_path, name, packet_id=pid, outcome="DISPATCHED")
            backlog.record_item(tmp_path, name, packet_id=pid, outcome=PREFLIGHT_FAIL)
            if name == "missing":
                continue
            recorded = "2026-12-13T12:00:00+00:00" if name == "after-fix" else "2026-12-07T11:03:57+00:00"
            monkeypatch.setattr(memory, "_now", lambda value=recorded: value)
            check = {"id": "backend_tests", "ok": False, "baseline": "NEW_FAILURES",
                     "post_failures": 37, "base_failures": 36, "new_failures": [STRUCT]}
            if name == "mixed":
                check["new_failures"] = [STRUCT, FLAKY]
                check["post_failures"] = 38
            elif name == "truncated":
                check["post_failures"] = 38
            repo = "jweter/other" if name == "wrong-repo" else REPO
            packet = {"packet_id": pid, "repository": repo, "base_sha": "b" * 40,
                      "slice": {"id": "unrelated-item" if name == "wrong-row" else name}}
            handback = {"status": "FAIL", "summary": "canonical preflight failed",
                        "verification": [{"command": "python engineering/preflight.py", "ok": False,
                                          "baseline": {"checks": [check]}}]}
            memory.record_attempt(tmp_path, packet, handback, PREFLIGHT_FAIL)

    def recorded_attempts():
        with closing(memory._connect(tmp_path)) as conn:
            return [tuple(row) for row in conn.execute("SELECT * FROM attempts ORDER BY packet_id")]

    immutable_before = recorded_attempts()
    before = backlog.load_state(tmp_path)
    assert backlog.next_item(items, before, REPO, max_level=1) is None
    assert {row["reason"] for row in backlog.explain_candidates(items, before, max_level=1)} == {
        "ENGINEERING_RECOVERY_REQUIRED"}
    checked = []

    def landed_fix(candidate):
        checked.append(candidate.fixed_commit)
        return candidate == defect

    kwargs = {"authorized": lambda: True, "fix_on_main": landed_fix, "max_packets": 8,
              "now": datetime(2026, 12, 20, 6, 55, tzinfo=UTC)}
    assert fixed.reconcile_registered_defects(tmp_path, release, **kwargs) == 3
    assert checked == [defect.fixed_commit]
    after = backlog.load_state(tmp_path)
    assert recorded_attempts() == immutable_before
    assert set(after["items"]["covered"]["invalidated_packets"]) == {"covered-0", "covered-1", "covered-2"}
    for name in variants[1:]:
        assert after["items"][name] == before["items"][name]
    summary = backlog.summarize_exclusions(backlog.explain_candidates(items, after, max_level=1))
    assert summary == {REPO: {"eligible": ["covered"], "excluded": {"ENGINEERING_RECOVERY_REQUIRED": 6}}}
    chosen = backlog.next_item(items, after, REPO, max_level=1)
    assert chosen is not None and chosen["id"] == "covered"
    # Normal dispatch records ownership, rather than a special recovery grant.
    backlog.record_item(tmp_path, chosen["id"], packet_id="fixture-next-packet", outcome="DISPATCHED")
    reserved = backlog.load_state(tmp_path)
    assert backlog.next_item(items, reserved, REPO, max_level=1) is None
    reservations = [row["reservation"] for row in backlog.ownership(items, reserved) if row["reservation"]]
    assert len(reservations) == 1 and reservations[0]["packet_id"] == "fixture-next-packet"
    snapshot = backlog.state_path(tmp_path).read_bytes()
    assert fixed.reconcile_registered_defects(tmp_path, release, **kwargs) == 0
    assert backlog.state_path(tmp_path).read_bytes() == snapshot and recorded_attempts() == immutable_before
