"""Development memory: observed facts per attempt, rules only from repeated, independent failures."""

from __future__ import annotations

import json

import pytest

from project_orchestrator import iron_god_development_memory as dm


def packet(packet_id, item_id, repo="jweter/knowledge-engine-ai"):
    return {"packet_id": packet_id, "repository": repo, "base_sha": "b" * 40,
            "slice": {"id": item_id} if item_id else None}


def handback(status, summary, **directed):
    return {"status": status, "summary": summary,
            "plan": {"mode": "directed", "module_path": "pkg/mod.py", "targets": ["f"], "direction": "do it"},
            "directed": {"model": "ollama/qwen2.5-coder:7b", "prompt": "P", "reply": "R", **directed}}


# The pilot's real worker summaries, 2026-10-28/29.
@pytest.mark.parametrize(("status", "summary", "directed", "expected"), [
    ("FAIL", "SLICE_TESTS_FAILED", {"test_failure": "x.py:18: error: Function is missing a return type annotation  "
                                                   "[no-untyped-def]"}, "STATIC_MYPY_UNTYPED"),
    ("FAIL", "DIRECTED_REPLY_REJECTED: UNEXPECTED_UNIT: TextExtractor", {}, "REPLY_UNEXPECTED_UNIT"),
    ("FAIL", "DIRECTED_REPLY_REJECTED: MALFORMED_BLOCK: block 1: illegal target for annotation line 1", {},
     "REPLY_MALFORMED_BLOCK"),
    ("FAIL", "BACKLOG_SLICE_INVALID: DIRECT_PATH_FORBIDDEN_OR_UNDER_REVIEW: a.py", {}, "BLOCKED_CONFLICT"),
    ("FAIL", "COMPLETED_EXTERNALLY: the approved tests pass on abc", {}, "COMPLETED_EXTERNALLY"),
    ("FAIL", "SLICE_TESTS_FAILED", {"test_failure": "E   assert 1 == 2"}, "SLICE_TESTS_FAILED"),
    ("FAIL", "SLICE_TESTS_FAILED", {"test_failure": "a.py:3:101: E501 Line too long"}, "STATIC_LINE_LENGTH"),
    ("PASS", "ok", {}, "PASSED"),
    ("ENVIRONMENT_FAILURE", "DIRECTED_WORKER_ERROR: OSError", {}, "ENVIRONMENT"),
])
def test_failures_are_classified_from_the_workers_own_result(status, summary, directed, expected):
    assert dm.classify(status, summary, directed) == expected


def test_an_attempt_keeps_its_observed_facts(tmp_path):
    dm.record_attempt(tmp_path, packet("P1", "KEA-7"), handback("FAIL", "UNEXPECTED_UNIT: X"), "FAIL: x")
    dm.record_attempt(tmp_path, packet("P1", "KEA-7"), handback("FAIL", "UNEXPECTED_UNIT: X"), "FAIL: x")  # idempotent
    import sqlite3
    with sqlite3.connect(dm.db_path(tmp_path)) as connection:
        rows = connection.execute("SELECT item_id, base_sha, model, prompt, reply, failure_class, targets "
                                  "FROM attempts").fetchall()
    assert rows == [("KEA-7", "b" * 40, "ollama/qwen2.5-coder:7b", "P", "R", "REPLY_UNEXPECTED_UNIT", '["f"]')]


def test_a_rule_needs_the_same_failure_on_two_different_slices_and_cites_them(tmp_path):
    untyped = {"test_failure": "a.py:1: error: Function is missing a type annotation  [no-untyped-def]"}
    dm.record_attempt(tmp_path, packet("P1", "KEA-6"), handback("FAIL", "SLICE_TESTS_FAILED", **untyped), "FAIL")
    dm.record_attempt(tmp_path, packet("P2", "KEA-6"), handback("FAIL", "SLICE_TESTS_FAILED", **untyped), "FAIL")
    assert dm.rules_for(tmp_path) == []  # one slice failing twice is not independent evidence
    dm.record_attempt(tmp_path, packet("P3", "KEC-9", "jweter/knowledge-engine-core"),
                      handback("FAIL", "SLICE_TESTS_FAILED", **untyped), "FAIL")
    [rule] = dm.rules_for(tmp_path)
    assert rule["failure_class"] == "STATIC_MYPY_UNTYPED" and rule["kind"] == "INFERRED_RECOMMENDATION"
    assert rule["evidence"] == {"KEA-6": ["P1", "P2"], "KEC-9": ["P3"]} and "strict-mypy" in rule["rule"]
    assert dm.rules_for(tmp_path, "jweter/knowledge-engine-core") == [rule]
    assert dm.rules_for(tmp_path, "jweter/VoiceStudio") == []


def test_first_attempt_acceptance_counts_each_slice_once_and_ignores_what_the_model_never_judged(tmp_path):
    dm.record_attempt(tmp_path, packet("P1", "A"), handback("FAIL", "UNEXPECTED_UNIT: X"), "FAIL")
    dm.record_attempt(tmp_path, packet("P2", "A"), handback("PASS", "ok"), "ACCEPTED_LOCAL")  # second try
    dm.record_attempt(tmp_path, packet("P3", "B"), handback("PASS", "ok"), "ACCEPTED_LOCAL")
    dm.record_attempt(tmp_path, packet("P4", "C"), handback("FAIL", "COMPLETED_EXTERNALLY: x"), "COMPLETED")
    dm.record_attempt(tmp_path, packet("P5", None), handback("PASS", "ok"), "ACCEPTED_LOCAL")  # self-planned
    result = dm.stats(tmp_path)
    assert result["slices"] == 3 and result["first_attempt_judged"] == 2 and result["first_attempt_accepted"] == 1
    assert result["first_attempt_rate"] == 0.5


def test_backfill_reads_the_lane_records_already_on_disk(tmp_path, capsys):
    for sub in ("packets", "handbacks", "reports"):
        (tmp_path / sub).mkdir()
    (tmp_path / "packets" / "P1.json").write_text(json.dumps(packet("P1", "KEC-7")), encoding="utf-8")
    (tmp_path / "handbacks" / "P1.json").write_text(json.dumps(
        {"status": "FAIL", "summary": "DIRECTED_REPLY_REJECTED: MALFORMED_BLOCK: block 1"}), encoding="utf-8")
    (tmp_path / "reports" / "P1-handback-diagnostics.json").write_text(json.dumps(
        {"directed": {"reply": "R"}, "plan": {"mode": "directed", "targets": ["T"]}}), encoding="utf-8")
    (tmp_path / "backlog-state.json").write_text(json.dumps(
        {"items": {"KEC-7": {"packets": ["P1"], "outcome": "FAIL: DIRECTED_REPLY_REJECTED"}}}), encoding="utf-8")
    assert dm.main(["backfill", "--lane-root", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out) == {"recorded": 1}
    assert dm.stats(tmp_path)["failure_classes"] == {"REPLY_MALFORMED_BLOCK": 1}


def test_conflicting_packet_replay_never_overwrites_original_failure_or_source(tmp_path):
    """Worker replay or forged handback cannot rewrite learning for an existing packet."""
    import sqlite3

    initial = packet("P1", "KEA-7")
    dm.record_attempt(tmp_path, initial, handback("FAIL", "UNEXPECTED_UNIT: X"), "FAIL: original")
    db_file = dm.db_path(tmp_path)
    with sqlite3.connect(db_file) as db:
        original = db.execute("SELECT * FROM attempts WHERE packet_id='P1'").fetchone()

    # Same packet and exact input is a genuine no-op, even at a later timestamp.
    assert dm.record_attempt(tmp_path, initial, handback("FAIL", "UNEXPECTED_UNIT: X"),
                             "FAIL: original") == "REPLY_UNEXPECTED_UNIT"
    with sqlite3.connect(db_file) as db:
        assert db.execute("SELECT * FROM attempts WHERE packet_id='P1'").fetchone() == original

    # A changed model result, source, repository, or outcome cannot erase history.
    edits = [
        (initial, handback("PASS", "ok"), "ACCEPTED_LOCAL"),
        (initial, handback("FAIL", "UNEXPECTED_UNIT: X"), "FAIL: changed"),
        ({**initial, "base_sha": "c" * 40}, handback("FAIL", "UNEXPECTED_UNIT: X"),
         "FAIL: original"),
        ({**initial, "repository": "jweter/VoiceStudio"},
         handback("FAIL", "UNEXPECTED_UNIT: X"), "FAIL: original"),
    ]
    for changed_packet, changed_handback, outcome in edits:
        with pytest.raises(sqlite3.IntegrityError, match="ATTEMPT_REPLAY_CONFLICT"):
            dm.record_attempt(tmp_path, changed_packet, changed_handback, outcome)
        with sqlite3.connect(db_file) as db:
            assert db.execute("SELECT * FROM attempts WHERE packet_id='P1'").fetchone() == original
    assert dm.stats(tmp_path)["failure_classes"] == {"REPLY_UNEXPECTED_UNIT": 1}


def test_new_packet_id_keeps_independent_attempt_history(tmp_path):
    dm.record_attempt(tmp_path, packet("P1", "S1"), handback("FAIL", "UNEXPECTED_UNIT: x"), "FAIL")
    dm.record_attempt(tmp_path, packet("P2", "S1"), handback("PASS", "ok"), "ACCEPTED_LOCAL")
    assert dm.stats(tmp_path)["attempts"] == 2
    assert dm.stats(tmp_path)["first_attempt_judged"] == 1


def _write_backfill_packet(root, ident, attempt, *, status, summary="SLICE_TESTS_FAILED"):
    root.joinpath("packets").mkdir(exist_ok=True)
    root.joinpath("handbacks").mkdir(exist_ok=True)
    root.joinpath("packets", ident + ".json").write_text(json.dumps(attempt), encoding="utf-8")
    root.joinpath("handbacks", ident + ".json").write_text(json.dumps({
        "status": status, "summary": summary, "plan": {"mode": "directed", "module_path": "pkg/mod.py",
                                                       "targets": ["f"], "direction": "do it"},
        "directed": {"model": "ollama/qwen2.5-coder:7b", "prompt": "P", "reply": "R"},
    }), encoding="utf-8")


def test_backfill_after_retry_preserves_original_failure_and_imports_other_packets(tmp_path):
    """A mutable latest outcome must not replace the first packet's recorded failure."""
    import sqlite3

    p1 = packet("P1", "S1")
    p2 = packet("P2", "S1")
    p3 = packet("P3", "S2")
    dm.record_attempt(tmp_path, p1, handback("FAIL", "UNEXPECTED_UNIT: X"), "FAIL: first")
    with sqlite3.connect(dm.db_path(tmp_path)) as db:
        before = db.execute("SELECT * FROM attempts WHERE packet_id='P1'").fetchone()
    _write_backfill_packet(tmp_path, "P1", p1, status="FAIL", summary="UNEXPECTED_UNIT: X")
    _write_backfill_packet(tmp_path, "P2", p2, status="PASS", summary="ok")
    _write_backfill_packet(tmp_path, "P3", p3, status="FAIL")
    tmp_path.joinpath("backlog-state.json").write_text(json.dumps({
        "items": {
            "S1": {"packets": ["P1", "P2"], "outcome": "ACCEPTED_LOCAL"},
            "S2": {"packets": ["P3"], "outcome": "FAIL: SLICE_TESTS_FAILED"},
        },
    }), encoding="utf-8")
    assert dm.backfill(tmp_path) == 2
    assert dm.backfill(tmp_path) == 0
    with sqlite3.connect(dm.db_path(tmp_path)) as db:
        assert db.execute("SELECT * FROM attempts WHERE packet_id='P1'").fetchone() == before
        records = dict(db.execute("SELECT packet_id,outcome FROM attempts").fetchall())
    assert records == {"P1": "FAIL: first", "P2": "ACCEPTED_LOCAL",
                       "P3": "FAIL: SLICE_TESTS_FAILED"}


def test_backfill_missing_original_attempt_does_not_inherit_last_retry_pass(tmp_path):
    import sqlite3

    for ident, status, summary in [("P1", "FAIL", "SLICE_TESTS_FAILED"),
                                   ("P2", "PASS", "ok")]:
        _write_backfill_packet(tmp_path, ident, packet(ident, "S1"),
                               status=status, summary=summary)
    tmp_path.joinpath("backlog-state.json").write_text(json.dumps({
        "items": {"S1": {"packets": ["P1", "P2"], "outcome": "ACCEPTED_LOCAL"}},
    }), encoding="utf-8")
    assert dm.backfill(tmp_path) == 2
    with sqlite3.connect(dm.db_path(tmp_path)) as db:
        records = dict(db.execute("SELECT packet_id,outcome FROM attempts").fetchall())
    assert records == {"P1": "FAIL", "P2": "ACCEPTED_LOCAL"}


def test_backfill_rejects_conflicting_packet_identity_even_if_packet_already_recorded(tmp_path):
    import sqlite3

    dm.record_attempt(tmp_path, packet("P1", "S1"), handback("FAIL", "UNEXPECTED_UNIT: X"), "FAIL")
    _write_backfill_packet(tmp_path, "P1",
                           {**packet("P1", "S1"), "repository": "jweter/VoiceStudio"},
                           status="FAIL")
    with pytest.raises(sqlite3.IntegrityError, match="ATTEMPT_REPLAY_CONFLICT"):
        dm.backfill(tmp_path)
    assert dm.stats(tmp_path)["attempts"] == 1


def _stored_models(tmp_path):
    import sqlite3
    with sqlite3.connect(dm.db_path(tmp_path)) as connection:
        return connection.execute("SELECT packet_id, model FROM attempts ORDER BY packet_id").fetchall()


def build_handback(status, summary, **extra):
    """A Level-1 build handback: no directed block, the way the product worker writes it."""
    return {"status": status, "summary": summary,
            "plan": {"mode": "build", "module_path": "pkg/mod.py", "targets": []}, **extra}


def test_a_build_attempt_records_the_model_the_worker_reports(tmp_path):
    """Regression: 235 of 249 recorded attempts had no model, because only directed handbacks carried one."""
    dm.record_attempt(tmp_path, packet("B1", "KEW-1"),
                      build_handback("FAIL", "SLICE_TESTS_FAILED", model="ollama/qwen2.5-coder:7b"), "FAIL: x")
    assert _stored_models(tmp_path) == [("B1", "ollama/qwen2.5-coder:7b")]


def test_the_directed_model_still_wins_over_the_handback_model(tmp_path):
    shown = handback("FAIL", "UNEXPECTED_UNIT: X")
    shown["model"] = "ollama/qwen2.5-coder:3b"
    dm.record_attempt(tmp_path, packet("D1", "KEA-7"), shown, "FAIL: x")
    assert _stored_models(tmp_path) == [("D1", "ollama/qwen2.5-coder:7b")]


@pytest.mark.parametrize("reported", [None, "", "   ", 7, ["ollama/qwen2.5-coder:7b"]])
def test_a_missing_or_malformed_model_is_stored_as_unknown_not_guessed(tmp_path, reported):
    shown = build_handback("FAIL", "SLICE_TESTS_FAILED")
    if reported is not None:
        shown["model"] = reported
    dm.record_attempt(tmp_path, packet("U1", "KEW-1"), shown, "FAIL: x")
    assert _stored_models(tmp_path) == [("U1", None)]


def test_a_legacy_handback_without_a_model_replays_without_conflict(tmp_path):
    """Historical packets stay immutable: replaying one must not become an ATTEMPT_REPLAY_CONFLICT."""
    legacy = build_handback("FAIL", "SLICE_TESTS_FAILED", transcript_tail="> Model: ollama/qwen2.5-coder:7b with whole")
    dm.record_attempt(tmp_path, packet("L1", "KEW-1"), legacy, "FAIL: x")
    dm.record_attempt(tmp_path, packet("L1", "KEW-1"), legacy, "FAIL: x")
    assert _stored_models(tmp_path) == [("L1", None)]
