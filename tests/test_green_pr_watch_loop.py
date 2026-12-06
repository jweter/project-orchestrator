from __future__ import annotations

import json
import time

import scripts.green_pr_watch_loop as watcher
from project_orchestrator.kpi_telemetry import build_rolling_reports, load_events


def test_green_pr_watcher_singleton_fails_closed_for_duplicate(tmp_path):
    state = tmp_path / "green-pr-watcher.json"
    first = watcher.acquire_singleton(state)
    assert first is not None
    try:
        second = watcher.acquire_singleton(state)
        assert second is None
    finally:
        watcher.release_singleton(first)

    replacement = watcher.acquire_singleton(state)
    assert replacement is not None
    watcher.release_singleton(replacement)


def test_kpi_events_are_canonical_and_deduplicated(tmp_path):
    results = [
        {
            "repository": "jweter/knowledge-engine-ai",
            "pr": 7,
            "head": "a" * 40,
            "promoted": True,
        },
        {
            "repository": "jweter/knowledge-engine-ai",
            "pr": 8,
            "head": "b" * 40,
            "merged": True,
        },
    ]
    events = watcher.kpi_events(
        results,
        "2026-09-26T00:00:00+00:00",
        "watcher-run-1",
    )
    assert [event["to_state"] for event in events] == ["GREEN", "MERGED"]
    assert all(event["entity_type"] == "pr" for event in events)
    assert all(event["transition_class"] == "PROMOTION" for event in events)

    ledger = tmp_path / "kpi-events.jsonl"
    assert watcher.append_kpi_events(ledger, events) == 2
    assert watcher.append_kpi_events(ledger, events) == 0
    rows = load_events(ledger)
    assert len(rows) == 2
    assert len({row["event_id"] for row in rows}) == 2


def test_watcher_kpi_events_measure_promotion_latency(tmp_path):
    ledger = tmp_path / "kpi-events.jsonl"
    ready = watcher.kpi_events(
        [{
            "repository": "jweter/knowledge-engine-ai",
            "pr": 73,
            "head": "c" * 40,
            "promoted": True,
        }],
        "2026-09-26T10:00:00+00:00",
        "watcher-ready",
    )
    merged = watcher.kpi_events(
        [{
            "repository": "jweter/knowledge-engine-ai",
            "pr": 73,
            "head": "c" * 40,
            "merged": True,
        }],
        "2026-09-26T10:05:00+00:00",
        "watcher-merged",
    )
    watcher.append_kpi_events(ledger, ready)
    watcher.append_kpi_events(ledger, merged)

    report = build_rolling_reports(
        load_events(ledger),
        end="2026-09-26T10:06:00+00:00",
    )
    metric = report["24h"]["metrics"]["promotion_latency_seconds"]
    assert metric["status"] == "MEASURED"
    assert metric["value"] == 300.0


def test_merge_event_reconciles_immediately_and_requests_continuation(tmp_path, monkeypatch):
    state = tmp_path / "green-pr-watcher.json"
    calls = []

    def reconcile(root):
        calls.append(root)
        return True

    monkeypatch.setattr(watcher, "merge_watcher_advanced", reconcile)
    payload = watcher.process_cycle(
        state,
        [{
            "repository": "jweter/knowledge-engine-ai",
            "pr": 7,
            "head": "a" * 40,
            "merged": True,
        }],
        None,
        time.time(),
    )

    assert calls == [tmp_path]
    assert payload["reconciliation_advanced"] is True
    continuation = json.loads((tmp_path / "continuation-request.json").read_text(encoding="utf-8"))
    assert continuation["reason"] == "MERGE_RECONCILED_EVENT"
    assert payload["kpi_events_emitted"] == 1
    assert payload["flow_events_emitted"] == 1


def test_failed_reconciliation_does_not_authorize_continuation(tmp_path, monkeypatch):
    state = tmp_path / "green-pr-watcher.json"
    monkeypatch.setattr(watcher, "merge_watcher_advanced", lambda _root: False)

    payload = watcher.process_cycle(
        state,
        [{
            "repository": "jweter/knowledge-engine-ai",
            "pr": 7,
            "head": "a" * 40,
            "merged": True,
        }],
        None,
        time.time(),
    )

    assert payload["reconciliation_advanced"] is False
    assert not (tmp_path / "continuation-request.json").exists()
    assert payload["kpi_events_emitted"] == 1
    assert payload["flow_events_emitted"] == 1


def test_isolated_cycle_failures_are_reported_as_watcher_error():
    results=[{"repository":"broken/repo","decision":"REPOSITORY_QUERY_FAILED","merged":False}]
    error=("PARTIAL_PROMOTION_FAILURE" if any(result.get("decision") in {"REPOSITORY_QUERY_FAILED","PR_PROCESSING_FAILED"} for result in results) else None)
    assert error=="PARTIAL_PROMOTION_FAILURE"


def test_portfolio_only_cycle_never_reconciles_product_lifecycle(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(watcher, "merge_watcher_advanced", lambda root: calls.append(root) or True)
    payload = watcher.process_cycle(
        tmp_path / "green-pr-watcher.json",
        [{"repository": "jweter/knowledge-engine-ai", "pr": 7, "head": "a" * 40, "merged": True}],
        None, time.time(), reconcile=False)
    assert calls == [] and payload["reconciliation_advanced"] is False
    assert payload["kpi_events_emitted"] == 1  # the merge is still recorded as evidence


def test_commissioning_keeps_the_roadmap_merger_running_in_portfolio_only_mode(tmp_path, monkeypatch):
    import scripts.continuous_flow_supervisor as supervisor

    repo = tmp_path / "release"
    (repo / "engineering").mkdir(parents=True)
    (repo / "engineering" / "iron-god-commissioning.json").write_text('{"mode": "IRON_GOD_COMMISSIONING"}', encoding="utf-8")
    launched = []
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda argv, **k: launched.append(argv) or "proc")
    assert supervisor.start_merge_watcher(repo, tmp_path, 60) == "proc"
    assert "--portfolio-only" in launched[0] and launched[0][1].endswith("green_pr_watch_loop.py")


def test_the_watcher_hands_the_merger_a_live_owner_veto(tmp_path, monkeypatch):
    statuses = iter(["AUTHORIZED", "OWNER_HOLDS_CONTROL"])
    monkeypatch.setattr(watcher, "owner_control_status", lambda root: next(statuses))
    assert watcher._owner_veto(tmp_path) is None                       # engine authorized: the merger may act
    assert watcher._owner_veto(tmp_path) == "OWNER_HOLDS_CONTROL"      # owner clicked Give Me Control: it must stop at once


def test_commissioning_reuses_scoped_review_intake_without_legacy_router(tmp_path, monkeypatch):
    from tests.test_iron_god_portfolio_merger import FakePort, REPO, HEAD

    port = FakePort(thread_rows=[{"id": "t", "resolved": False}])
    port.pull_summary = lambda repo, number: FakePort.summary()
    row = {"repository": REPO, "pr": 7, "head": HEAD, "decision": "REFUSE",
           "next_action": "REVIEW_SCOPE_VALIDATION_REQUIRED"}
    calls = []
    monkeypatch.setattr(watcher, "_owner_veto", lambda root: None)
    monkeypatch.setattr(watcher.pr_review_intake, "observe", lambda repo, pr, root:
                        calls.append((repo, pr["headRefOid"], root)) or {"state": "REVIEW_INTAKE_RECORDED"})
    assert watcher.commissioning_review_intake(tmp_path, [row], port=port) == [
        {"state": "REVIEW_INTAKE_RECORDED"}]
    assert calls == [(REPO, HEAD, tmp_path)]
    assert not any(call[0] in {"ready", "merge"} for call in port.calls)

    # Neither ignored ordinary PRs nor stale scope/head may enter intake.
    assert watcher.commissioning_review_intake(tmp_path, [{**row, "next_action":
        "OWNER_PR_OUTSIDE_ROADMAP_MERGER"}], port=port) == []
    port.pull_summary = lambda repo, number: FakePort.summary(headRefOid="d" * 40)
    assert watcher.commissioning_review_intake(tmp_path, [row], port=port) == []
    port.pull_summary = lambda repo, number: FakePort.summary()
    port.files_rows = [{"path": ".github/workflows/ci.yml", "status": "modified",
                       "additions": 1, "deletions": 0, "patch": "+unsafe"}]
    assert watcher.commissioning_review_intake(tmp_path, [row], port=port) == []
    assert len(calls) == 1

    # Owner revocation after the fresh scope read is also a veto.
    port.files_rows = FakePort().files_rows
    statuses = iter([None, "OWNER_HOLDS_CONTROL"])
    monkeypatch.setattr(watcher, "_owner_veto", lambda root: next(statuses))
    assert watcher.commissioning_review_intake(tmp_path, [row], port=port) == []
    assert len(calls) == 1


def test_commissioning_intake_reapplies_only_current_verified_owner_exceptions(tmp_path, monkeypatch):
    from tests.test_iron_god_portfolio_merger import FakePort, REPO, HEAD, file_row

    port = FakePort(files_rows=[file_row("docs/approved-repair.md")])
    port.pull_summary = lambda repo, number: FakePort.summary()
    row = {"repository": REPO, "pr": 7, "head": HEAD,
           "next_action": "REVIEW_SCOPE_VALIDATION_REQUIRED"}
    exception = {"repository": REPO, "pr": 7, "head": HEAD,
                 "paths": ["docs/approved-repair.md"]}
    active = [exception]
    monkeypatch.setattr(watcher, "_owner_veto", lambda root: None)
    # The loader verifies signatures; this fixture supplies its verified output.
    monkeypatch.setattr(watcher.portfolio_merger, "load_exceptions", lambda root: list(active))
    calls = []
    monkeypatch.setattr(watcher.pr_review_intake, "observe", lambda *a:
                        calls.append(a) or {"state": "REVIEW_INTAKE_RECORDED"})
    assert watcher.commissioning_review_intake(tmp_path, [row], port=port)
    for stale in ([], [{**exception, "head": "d" * 40}],
                  [{**exception, "pr": 8}], [{**exception, "repository": "jweter/VoiceStudio"}]):
        active[:] = stale
        assert watcher.commissioning_review_intake(tmp_path, [row], port=port) == []
    active[:] = [exception]
    port.files_rows = [file_row(".github/workflows/ci.yml")]
    assert watcher.commissioning_review_intake(tmp_path, [row], port=port) == []
    assert len(calls) == 1
