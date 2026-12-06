"""Bounded local Ollama outage recovery without granting work or changing worker authority."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from project_orchestrator import iron_god_backlog as backlog
from project_orchestrator import iron_god_local_model
from scripts import iron_god_product_worker as worker


BASE = "b" * 40
REPO = "jweter/knowledge-engine-ai"


def approved_directed_item():
    return {
        "id": "AI-LOCAL-1",
        "repository": REPO,
        "status": "approved",
        "assignee": "iron-god",
        "level": 2,
        "depends_on": [],
        "direct": {"module_path": "src/pkg/feature.py", "test_path": "tests/test_feature.py"},
    }


def rejection(item, state):
    return backlog.exclusion(item, state, items=[item], done=set(), max_level=2)


def test_only_the_guarded_local_ollama_call_tags_a_refused_connection(monkeypatch):
    def refused(*_args, **_kwargs):
        raise ConnectionRefusedError(10061, "connection refused")

    monkeypatch.setattr(iron_god_local_model, "guarded_generate", refused)
    with pytest.raises(worker.LocalOllamaConnectionRefused, match="LOCAL_OLLAMA_CONNECTION_REFUSED"):
        worker.production_generate("bounded prompt", 128, lambda: None)

    def other_failure(*_args, **_kwargs):
        raise RuntimeError("repository test failure")

    monkeypatch.setattr(iron_god_local_model, "guarded_generate", other_failure)
    with pytest.raises(RuntimeError, match="repository test failure"):
        worker.production_generate("bounded prompt", 128, lambda: None)


class _QuietTrace:
    def __init__(self, *_args, **_kwargs):
        pass

    def phase(self, *_args):
        pass

    def wrap(self, _phase, fn):
        return fn


def _directed_handback(tmp_path, monkeypatch, failure, *, after_reply=False):
    monkeypatch.setattr(worker.execution_status, "Trace", _QuietTrace)
    monkeypatch.setattr(worker.execution_status, "dir_from_env", lambda: tmp_path)
    monkeypatch.setattr(worker, "_git", lambda _root, *args: SimpleNamespace(
        returncode=0, stdout="repair-branch" if "--abbrev-ref" in args else BASE
    ))
    monkeypatch.setattr(worker, "changed_paths", lambda _worktree: [])
    monkeypatch.setattr(worker, "validate_direct", lambda *_args: {"note": "approved directed edit"})

    def fail(_packet, _plan, _worktree, _base, handback, _finish, **_kwargs):
        if after_reply:
            handback["directed"] = {"prompt_tokens": 30, "output_tokens": 20}
        raise failure

    monkeypatch.setattr(worker, "execute_directed_slice", fail)
    packet = {
        "packet_id": "PRODUCT-TEST", "project": "Knowledge Engine AI", "repository": REPO,
        "branch": "repair-branch", "base_sha": BASE, "worktree": str(tmp_path),
        "slice": {"direct": {"approved": True}},
    }
    return worker.execute_product_packet(packet, authority=lambda: True)


def test_pre_reply_refusal_has_an_explicit_non_attempting_worker_outcome(tmp_path, monkeypatch):
    result = _directed_handback(
        tmp_path, monkeypatch, worker.LocalOllamaConnectionRefused("local endpoint refused"),
    )
    assert result["status"] == "ENVIRONMENT_FAILURE"
    assert result["summary"] == "LOCAL_OLLAMA_REFUSED_BEFORE_FIRST_MODEL_REPLY"


def test_refusal_after_a_reply_or_from_repository_tests_is_not_refunded(tmp_path, monkeypatch):
    after = _directed_handback(
        tmp_path, monkeypatch, worker.LocalOllamaConnectionRefused("local endpoint refused"),
        after_reply=True,
    )
    assert after["summary"].startswith("DIRECTED_SLICE_FAILED_TO_RUN")
    assert "BEFORE_FIRST_MODEL_REPLY" not in after["summary"]

    generic = _directed_handback(tmp_path, monkeypatch, ConnectionRefusedError("test server refused"))
    assert generic["summary"].startswith("DIRECTED_SLICE_FAILED_TO_RUN")
    assert "BEFORE_FIRST_MODEL_REPLY" not in generic["summary"]


def test_pre_reply_endpoint_outage_preserves_ledger_and_cools_down(tmp_path):
    item = approved_directed_item()
    row = backlog.record_item(
        tmp_path, item["id"], packet_id="P1", outcome=backlog.LOCAL_OLLAMA_REFUSAL,
    )
    assert row["packets"] == ["P1"]
    assert row["environment_packets"] == ["P1"]
    assert row["attempts"] == 0

    # Duplicate handback receipt must not manufacture another free attempt.
    same = backlog.record_item(
        tmp_path, item["id"], packet_id="P1", outcome=backlog.LOCAL_OLLAMA_REFUSAL,
    )
    assert same["packets"] == ["P1"] and same["attempts"] == 0
    current = backlog.load_state(tmp_path)
    assert rejection(item, current)[0] == "WAITING_FOR_LOCAL_OLLAMA"

    # The existing owner/lease/model gates still apply to subsequent dispatch;
    # the backlog's narrow cooldown alone does not confer execution authority.
    old = (datetime.now(UTC) - timedelta(
        seconds=backlog.LOCAL_OLLAMA_RETRY_COOLDOWN_SECONDS + 2
    )).isoformat()
    current["items"][item["id"]]["updated_at_utc"] = old
    assert rejection(item, current) is None

    current["items"][item["id"]]["updated_at_utc"] = "not-a-timestamp"
    assert rejection(item, current)[0] == "LOCAL_OLLAMA_OUTAGE_TIME_UNVERIFIED"


def test_general_environment_and_after_reply_failures_still_spend_attempts(tmp_path):
    item = approved_directed_item()
    for packet_id, outcome in (
        ("P1", "ENVIRONMENT_FAILURE: DIRECTED_SLICE_FAILED_TO_RUN: ConnectionRefusedError"),
        ("P2", "ENVIRONMENT_FAILURE: DIRECTED_SLICE_FAILED_TO_RUN: LOCAL_OLLAMA_REFUSED_AFTER_MODEL_REPLY"),
    ):
        row = backlog.record_item(tmp_path, item["id"], packet_id=packet_id, outcome=outcome)
    assert row["attempts"] == 2
    assert row["environment_packets"] == []


def test_endpoint_outage_refunds_remain_bounded_by_existing_attempt_budget(tmp_path):
    item = approved_directed_item()
    total = backlog.MAX_ENVIRONMENT_RETRIES + backlog.MAX_ITEM_ATTEMPTS
    for number in range(total):
        row = backlog.record_item(
            tmp_path, item["id"], packet_id=f"P{number}", outcome=backlog.LOCAL_OLLAMA_REFUSAL,
        )
    assert row["attempts"] == backlog.MAX_ITEM_ATTEMPTS
    assert len(row["packets"]) == total
    assert rejection(item, backlog.load_state(tmp_path))[0] == "ENVIRONMENT_ATTEMPTS_EXHAUSTED"


def test_replayed_refusal_preserves_original_cooldown_timestamp(tmp_path, monkeypatch):
    item = approved_directed_item()
    old = (datetime.now(UTC) - timedelta(
        seconds=backlog.LOCAL_OLLAMA_RETRY_COOLDOWN_SECONDS + 2
    )).isoformat()
    monkeypatch.setattr(backlog, "_now", lambda: old)
    backlog.record_item(tmp_path, item["id"], packet_id="P1", outcome=backlog.LOCAL_OLLAMA_REFUSAL)
    monkeypatch.setattr(backlog, "_now", lambda: datetime.now(UTC).isoformat())
    row = backlog.record_item(tmp_path, item["id"], packet_id="P1", outcome=backlog.LOCAL_OLLAMA_REFUSAL)
    assert row["updated_at_utc"] == old
    assert row["attempts"] == 0
    assert rejection(item, backlog.load_state(tmp_path)) is None


def test_late_refusal_cannot_overwrite_newer_worker_outcome(tmp_path):
    item = approved_directed_item()
    backlog.record_item(tmp_path, item["id"], packet_id="P1", outcome=backlog.LOCAL_OLLAMA_REFUSAL)
    for newer in ("DISPATCHED", "FAIL: SLICE_TESTS_FAILED"):
        before = backlog.record_item(tmp_path, item["id"], packet_id="P2", outcome=newer)
        after = backlog.record_item(tmp_path, item["id"], packet_id="P1", outcome=backlog.LOCAL_OLLAMA_REFUSAL)
        assert after == before
        assert backlog.load_state(tmp_path)["items"][item["id"]] == before


def test_dependency_outage_cooldown_and_replay_are_bounded(tmp_path, monkeypatch):
    item = approved_directed_item()
    failure = backlog.CORE_DEPENDENCY_BLOCK + " CORE_CLI_MISSING: ke"
    old = (datetime.now(UTC) - timedelta(seconds=backlog.CORE_DEPENDENCY_RETRY_COOLDOWN_SECONDS + 2)).isoformat()
    monkeypatch.setattr(backlog, "_now", lambda: old)
    backlog.record_item(tmp_path, item["id"], packet_id="P1", outcome="DISPATCHED")
    first = backlog.record_item(tmp_path, item["id"], packet_id="P1", outcome=failure)
    assert first["attempts"] == 0 and first["environment_packets"] == ["P1"]
    assert rejection(item, backlog.load_state(tmp_path)) is None
    monkeypatch.setattr(backlog, "_now", lambda: datetime.now(UTC).isoformat())
    # A replay with different diagnostic text must not change time or history.
    replay = backlog.record_item(tmp_path, item["id"], packet_id="P1",
                                 outcome=backlog.CORE_DEPENDENCY_BLOCK + " changed detail")
    assert replay == first
    backlog.record_item(tmp_path, item["id"], packet_id="P2", outcome="DISPATCHED")
    second = backlog.record_item(tmp_path, item["id"], packet_id="P2", outcome=failure)
    assert second["attempts"] == 0
    assert rejection(item, backlog.load_state(tmp_path))[0] == "WAITING_FOR_CORE_DEPENDENCY"
    state = backlog.load_state(tmp_path)
    state["items"][item["id"]]["updated_at_utc"] = "invalid"
    assert rejection(item, state)[0] == "CORE_DEPENDENCY_OUTAGE_TIME_UNVERIFIED"
    state["items"][item["id"]]["updated_at_utc"] = old
    assert rejection(item, state) is None
    state["items"][item["id"]]["attempts"] = backlog.MAX_ITEM_ATTEMPTS
    assert rejection(item, state)[0] == "ENVIRONMENT_ATTEMPTS_EXHAUSTED"


def test_delayed_dependency_failure_does_not_overwrite_newer_or_completed_work(tmp_path):
    item = approved_directed_item()
    failure = backlog.CORE_DEPENDENCY_BLOCK + " CORE_CLI_MISSING"
    backlog.record_item(tmp_path, item["id"], packet_id="P1", outcome="DISPATCHED")
    backlog.record_item(tmp_path, item["id"], packet_id="P1", outcome=failure)
    before = backlog.record_item(tmp_path, item["id"], packet_id="P2", outcome="DISPATCHED")
    assert backlog.record_item(tmp_path, item["id"], packet_id="P1", outcome=failure) == before
    before = backlog.record_item(tmp_path, item["id"], packet_id="P2", outcome="ACCEPTED_LOCAL")
    assert backlog.record_item(tmp_path, item["id"], packet_id="P2", outcome=failure) == before
    assert backlog.load_state(tmp_path)["items"][item["id"]] == before


def test_dependency_cooldown_does_not_block_unrelated_work(tmp_path):
    item = approved_directed_item()
    alternative = {**item, "id": "AI-LOCAL-2"}
    failure = backlog.CORE_DEPENDENCY_BLOCK + " stale CLI"
    backlog.record_item(tmp_path, item["id"], packet_id="P1", outcome=failure)
    state = backlog.load_state(tmp_path)
    assert backlog.next_item([item, alternative], state, REPO, max_level=2) == alternative
    # A post-build failure must still consume the real attempt.
    row = backlog.record_item(tmp_path, alternative["id"], packet_id="P2",
                              outcome="ENVIRONMENT_FAILURE: CORE_FIXTURE_DEPENDENCY_BLOCKED: after build")
    assert row["attempts"] == 1 and not row["environment_packets"]
@pytest.mark.parametrize("failure", [RuntimeError("EXECUTION_AUTHORITY_REVOKED"), OSError("controller unavailable")])
@pytest.mark.parametrize("planner", [False, True])
def test_product_model_door_receives_live_authority_callback(monkeypatch, failure, planner):
    revoked = False

    def check():
        if revoked:
            raise failure

    def guarded(*args, **kwargs):
        nonlocal revoked
        abort = kwargs["should_abort"]
        assert abort() is None
        revoked = True
        reason = abort()
        assert reason == "EXECUTION_AUTHORITY_REVOKED_OR_UNVERIFIED"
        raise iron_god_local_model.ModelCancelled(reason)

    monkeypatch.setattr(iron_god_local_model, "guarded_generate", guarded)
    with pytest.raises(iron_god_local_model.ModelCancelled, match="EXECUTION_AUTHORITY_REVOKED"):
        if planner:
            worker.ollama_json("plan", check=check)
        else:
            worker.production_generate("build", 128, check)


def test_production_planner_forwards_authority_to_json_door(tmp_path, monkeypatch):
    check = lambda: None  # noqa: E731
    monkeypatch.setattr(worker, "repository_brief", lambda *args: "")
    monkeypatch.setattr(worker, "planning_prompt", lambda *args: "plan")

    def plan(prompt, *, model, check):
        assert prompt == "plan" and model == "local-model"
        assert check is expected
        return {"plan": "ok"}

    expected = check
    monkeypatch.setattr(worker, "ollama_json", plan)
    assert worker.production_planner(tmp_path, {"base_sha": BASE, "paths": [], "planner_model": "local-model"},
                                     check) == {"plan": "ok"}


class _RecoveryClient:
    host, port = "127.0.0.1", 11434

    def __init__(self, *, healthy=False, model=True):
        self.healthy, self.model = healthy, model

    def loaded(self):
        if not self.healthy:
            raise ConnectionRefusedError("down")
        return []

    def _request(self, method, path, timeout):
        assert (method, path, timeout) == ("GET", "/api/tags", 3.0)
        if not self.healthy:
            raise ConnectionRefusedError("down")
        return {"models": [{"name": "approved-model"}] if self.model else []}


class _RecoveryChild:
    returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 1

    def wait(self, timeout):
        return self.returncode


def test_recovery_only_starts_installed_local_binary_and_requires_model(tmp_path, monkeypatch):
    lm = iron_god_local_model
    binary = tmp_path / "ollama.exe"
    binary.touch()
    monkeypatch.setattr(lm, "installed_ollama", lambda: binary)
    client, child, launches = _RecoveryClient(), _RecoveryChild(), []

    def launch(args, **kwargs):
        launches.append(args)
        assert kwargs["env"]["OLLAMA_HOST"] == "127.0.0.1:11434"
        assert kwargs["env"]["OLLAMA_NO_CLOUD"] == "1"
        client.healthy = True
        return child

    monkeypatch.setattr(lm.subprocess, "Popen", launch)
    assert lm.recover_local_ollama(client, "approved-model", lambda: None) == []
    assert launches == [[str(binary), "serve"]]
    assert child.poll() is None
    # Already healthy, no duplicate launch.
    assert lm.recover_local_ollama(client, "approved-model", lambda: None) == []
    assert len(launches) == 1


@pytest.mark.parametrize("revoked", [False, True])
def test_unverified_recovery_terminates_only_its_own_child(tmp_path, monkeypatch, revoked):
    lm = iron_god_local_model
    client, child = _RecoveryClient(model=revoked), _RecoveryChild()
    binary = tmp_path / "ollama.exe"
    binary.touch()
    monkeypatch.setattr(lm, "installed_ollama", lambda: binary)

    def launch(*args, **kwargs):
        client.healthy = True
        return child

    def check():
        if revoked and client.healthy:
            raise lm.ModelCancelled("EXECUTION_AUTHORITY_REVOKED")

    monkeypatch.setattr(lm.subprocess, "Popen", launch)
    with pytest.raises(OSError, match="EXECUTION_AUTHORITY_REVOKED" if revoked else "OLLAMA_REQUIRED_MODEL_UNAVAILABLE"):
        lm.recover_local_ollama(client, "approved-model", check)
    assert child.poll() == 1


def test_recovery_never_launches_for_remote_endpoint_or_missing_binary(monkeypatch):
    lm = iron_god_local_model
    client = _RecoveryClient()
    monkeypatch.setattr(lm, "installed_ollama", lambda: None)
    monkeypatch.setattr(lm.subprocess, "Popen", lambda *a, **k: pytest.fail("unexpected service start"))
    client.host = "remote.example"
    with pytest.raises(ConnectionRefusedError, match="NONDEFAULT_ENDPOINT"):
        lm.recover_local_ollama(client, "approved-model", lambda: None)
    client.host = "127.0.0.1"
    with pytest.raises(ConnectionRefusedError, match="BINARY_UNAVAILABLE"):
        lm.recover_local_ollama(client, "approved-model", lambda: None)


def test_recovery_timeout_stops_its_unresponsive_child(tmp_path, monkeypatch):
    lm = iron_god_local_model
    binary = tmp_path / "ollama.exe"
    binary.touch()
    child = _RecoveryChild()
    monkeypatch.setattr(lm, "installed_ollama", lambda: binary)
    monkeypatch.setattr(lm.subprocess, "Popen", lambda *a, **k: child)
    with pytest.raises(ConnectionRefusedError, match="STARTUP_TIMEOUT"):
        lm.recover_local_ollama(_RecoveryClient(), "approved-model", lambda: None, startup_timeout=0)
    assert child.poll() == 1
@pytest.mark.parametrize(("reason", "summary"), [
    ("EXECUTION_AUTHORITY_REVOKED_OR_UNVERIFIED", "EXECUTION_AUTHORITY_REVOKED_DURING_PLANNING"),
    ("MEMORY_PRESSURE: test", "PLANNER_CANCELLED: MEMORY_PRESSURE: test"),
])
def test_planner_cancellation_is_environment_not_model_failure(tmp_path, monkeypatch, reason, summary):
    monkeypatch.setattr(worker.execution_status, "Trace", _QuietTrace)
    monkeypatch.setattr(worker.execution_status, "dir_from_env", lambda: tmp_path)
    monkeypatch.setattr(worker, "_git", lambda _root, *args: SimpleNamespace(
        returncode=0, stdout="repair-branch" if "--abbrev-ref" in args else BASE))
    monkeypatch.setattr(worker, "changed_paths", lambda _worktree: [])
    packet = {
        "packet_id": "PRODUCT-TEST", "project": "Knowledge Engine AI", "repository": REPO,
        "branch": "repair-branch", "base_sha": BASE, "worktree": str(tmp_path),
        "paths": [], "slice": {},
    }

    def cancelled(*args):
        raise iron_god_local_model.ModelCancelled(reason)

    result = worker.execute_product_packet(packet, authority=lambda: True, plan=cancelled)
    assert result["status"] == "ENVIRONMENT_FAILURE"
    assert result["summary"] == summary
    (tmp_path / "ledger").mkdir()
    row = backlog.record_item(tmp_path / "ledger", "slice", packet_id="P1",
                              outcome=result["status"] + ": " + result["summary"])
    assert row["attempts"] == 0


def test_directed_authority_cancellation_preserves_environment_refund(tmp_path, monkeypatch):
    result = _directed_handback(tmp_path, monkeypatch,
                                iron_god_local_model.ModelCancelled("EXECUTION_AUTHORITY_REVOKED_OR_UNVERIFIED"))
    assert result["status"] == "ENVIRONMENT_FAILURE"
    assert result["summary"] == "EXECUTION_AUTHORITY_REVOKED_DURING_DIRECTED_SLICE"
