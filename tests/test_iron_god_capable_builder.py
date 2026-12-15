"""Capable-builder hand-off: bounded, off by default, and never a way to bypass the repository's own gates."""

from __future__ import annotations

import importlib.util

import json
import time
from pathlib import Path

import pytest

from project_orchestrator import iron_god_capable_builder as cb
from project_orchestrator.claude_dispatch import ROUTINES, specialist_scorecard

TOKEN = ROUTINES[cb.ROUTINE][1]
NOW = time.time()  # claude_dispatch stamps started_at with the real clock; every test time is relative to it


def request(ident: str = "RM-demo-1", repository: str = "jweter/VoiceStudio", builder: str = "CAPABLE") -> dict:
    return {"id": ident, "repository": repository, "exact_head": "a" * 40,
            "roadmap_ref": "engineering/capability-graph.json#cap/slice", "objective": "Add the thing.",
            "slice_acceptance": ["it works", "tests cover it"], "allowed_paths": ["backend/**", "tests/**"],
            "forbidden_paths": [".github/**", "engineering/**"], "prior_failures": [], "development_rules": [],
            "route": {"builder": builder, "reason": "SLICE_EXCEEDS_CALIBRATED_CAPABILITY"}}


class Opener:
    """A stand-in for the routine API: records every fired request and answers with a session."""

    def __init__(self) -> None:
        self.fired: list[dict] = []

    def __call__(self, req, timeout=None):
        self.fired.append({"url": req.full_url, "auth": req.headers.get("Authorization"), "body": json.loads(req.data)})
        number = len(self.fired)
        body = json.dumps({"claude_code_session_id": f"s{number}", "claude_code_session_url": f"https://claude/s{number}"})

        class Response:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *_a):
                return False

            def read(self_inner):
                return body.encode()

        return Response()


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    global NOW
    NOW = time.time()  # restart the baseline per test so earlier tests' runtime cannot skew the age arithmetic
    monkeypatch.setenv(TOKEN, "test-token-not-real")


def go(tmp_path: Path, opener: Opener, req: dict | None = None, **kw) -> dict:
    kw.setdefault("enabled", True)
    kw.setdefault("now", NOW)
    return cb.dispatch_request(req or request(), lane_root=tmp_path, opener=opener, **kw)


# --- decisions -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("builder", ["LOCAL", "NONE"])
def test_only_capable_routed_requests_are_ever_dispatched(tmp_path: Path, configured: None, builder: str) -> None:
    opener = Opener()

    result = go(tmp_path, opener, request(builder=builder))

    assert result == {"dispatched": False, "dispatch": False, "reason": "NOT_ROUTED_TO_CAPABLE_BUILDER"}
    assert opener.fired == [] and not cb.dispatch_state(tmp_path).exists()


def test_dispatch_is_off_by_default_and_fires_nothing(tmp_path: Path, configured: None) -> None:
    opener = Opener()

    result = go(tmp_path, opener, enabled=False)

    assert result["reason"] == "CAPABLE_BUILDER_DISABLED" and opener.fired == []


@pytest.mark.parametrize("transport", [cb.ROUTINE_TRANSPORT, cb.ENGINE_TRANSPORT])
def test_local_only_proving_mode_never_spends_claude_tokens_even_when_enabled(
    tmp_path: Path, configured: None, transport: str,
) -> None:
    opener = Opener()
    result = go(tmp_path, opener, transport=transport, local_only=True, daily_limit=12)

    assert result == {"dispatched": False, "dispatch": False, "reason": "LOCAL_ONLY_PROVING_MODE"}
    assert opener.fired == [] and not cb.dispatch_state(tmp_path).exists()
    # ENGINE transport is explicitly denied BEFORE attempting to locate/spawn a Claude CLI runner.


def test_a_missing_token_records_a_blocker_reason_and_fires_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(TOKEN, raising=False)
    opener = Opener()

    result = go(tmp_path, opener)

    assert result["reason"] == "CAPABLE_BUILDER_UNCONFIGURED" and result["needs"] == TOKEN and opener.fired == []


def test_a_configured_enabled_request_fires_one_routine_with_a_self_contained_prompt(tmp_path: Path, configured: None) -> None:
    opener = Opener()

    result = go(tmp_path, opener)

    assert result["dispatched"] is True and result["task_key"] == "RM-demo-1#a0"
    (fired,) = opener.fired
    assert fired["auth"] == "Bearer test-token-not-real"
    prompt = fired["body"]["text"]
    for needed in ("RM-demo-1", "engineering/capability-graph.json#cap/slice", "Add the thing.", "it works",
                   "backend/**", "Forbidden paths (never touch): .github/**, engineering/**",
                   "open ONE pull request whose title starts with 'Iron God [RM-demo-1]'", "Do not merge",
                   "canonical preflight"):
        assert needed in prompt
    assert "test-token-not-real" not in prompt  # the credential never travels in the task text


def test_one_open_dispatch_per_repository_and_a_daily_budget(tmp_path: Path, configured: None) -> None:
    opener = Opener()
    assert go(tmp_path, opener, request("RM-a", "jweter/A"))["dispatched"]

    busy = go(tmp_path, opener, request("RM-b", "jweter/A"))
    other = go(tmp_path, opener, request("RM-c", "jweter/B"))
    capped = go(tmp_path, opener, request("RM-d", "jweter/C"))

    assert busy["reason"] == "REPOSITORY_HAS_OPEN_DISPATCH"
    assert other["dispatched"] is True  # other repositories are not blocked by one busy repository
    assert capped["reason"] == "DAILY_BUDGET_EXHAUSTED" and len(opener.fired) == 2
    later = go(tmp_path, opener, request("RM-d", "jweter/C"), now=NOW + 25 * 3600)
    assert later["dispatched"] is True  # the budget is a rolling day, not a permanent lock


def test_a_failed_request_gets_a_bounded_number_of_attempts(tmp_path: Path, configured: None) -> None:
    opener = Opener()
    moment = NOW
    for attempt in range(cb.MAX_ATTEMPTS):
        assert go(tmp_path, opener, now=moment, daily_limit=10)["task_key"] == f"RM-demo-1#a{attempt}"
        moment += cb.STALE_SECONDS + 1
        cb.reconcile(tmp_path, now=moment, lookup=lambda _repo, _id: None)  # no pull request ever appeared

    result = go(tmp_path, opener, now=moment, daily_limit=10)

    assert result["reason"] == "ATTEMPTS_EXHAUSTED" and len(opener.fired) == cb.MAX_ATTEMPTS


# --- completion is observed, not claimed -----------------------------------------------------------------------


def test_an_observed_pull_request_closes_the_dispatch_and_feeds_the_scorecard(tmp_path: Path, configured: None) -> None:
    opener = Opener()
    go(tmp_path, opener)
    assert cb.open_request_ids(tmp_path, now=NOW + 60) == {"RM-demo-1"}

    changed = cb.reconcile(tmp_path, now=NOW + 120, lookup=lambda repo, ident: f"https://github.com/{repo}/pull/9",
                           state_of=lambda _url: "OPEN")

    assert changed[0]["outcome"] == "PRODUCT_PR" and changed[0]["pr_url"].endswith("/pull/9")
    assert cb.open_request_ids(tmp_path, now=NOW + 130) == {"RM-demo-1"}  # still being delivered until merged or closed
    score = specialist_scorecard(cb.dispatch_state(tmp_path))[cb.ROUTINE]
    assert score["completed"] == 1 and score["advancement_rate"] == 1.0 and score["role_adherence_rate"] == 1.0


def test_a_hung_session_is_failed_by_age_not_waited_on_forever(tmp_path: Path, configured: None) -> None:
    opener = Opener()
    go(tmp_path, opener)

    assert cb.reconcile(tmp_path, now=NOW + 3600, lookup=lambda _r, _i: None) == []
    changed = cb.reconcile(tmp_path, now=NOW + cb.STALE_SECONDS + 1, lookup=lambda _r, _i: None)

    assert changed[0]["outcome"] == "FAIL"
    assert specialist_scorecard(cb.dispatch_state(tmp_path))[cb.ROUTINE]["completed"] == 1


def test_a_stale_dispatch_no_longer_counts_as_pending(tmp_path: Path, configured: None) -> None:
    go(tmp_path, Opener())

    assert cb.open_request_ids(tmp_path, now=NOW + cb.STALE_SECONDS + 1) == set()


def test_pull_request_lookup_only_accepts_a_title_that_names_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    class Done:
        returncode = 0
        stdout = json.dumps([{"url": "https://x/pull/1", "title": "Something else mentioning Iron God [RM-demo-1]"},
                             {"url": "https://x/pull/2", "title": "Iron God [RM-demo-1] add the thing"}])

    monkeypatch.setattr(cb.subprocess, "run", lambda *a, **k: Done())

    assert cb.find_pull_request("jweter/VoiceStudio", "RM-demo-1") == "https://x/pull/2"


def test_a_failing_lookup_is_unknown_not_a_missing_pull_request(monkeypatch: pytest.MonkeyPatch) -> None:
    class Failed:
        returncode = 1
        stdout = ""

    monkeypatch.setattr(cb.subprocess, "run", lambda *a, **k: Failed())

    with pytest.raises(cb.LookupUnavailable):
        cb.find_pull_request("jweter/VoiceStudio", "RM-demo-1")

    class Empty:
        returncode = 0
        stdout = "[]"

    monkeypatch.setattr(cb.subprocess, "run", lambda *a, **k: Empty())
    assert cb.find_pull_request("jweter/VoiceStudio", "RM-demo-1") is None  # answered: there is none


def test_an_unavailable_lookup_never_fails_a_dispatch_on_either_path(tmp_path: Path, configured: None) -> None:
    """Review P1 on #636: a failed PR query plus an empty branch probe must not record FAIL (the PR may exist)."""
    go(tmp_path, Opener())

    def unavailable(_repo: str, _ident: str) -> str | None:
        raise cb.LookupUnavailable("down")

    for age in (cb.QUIET_SECONDS + 60, cb.STALE_SECONDS + 60):
        assert cb.reconcile(tmp_path, now=NOW + age, lookup=unavailable, activity=_quiet_probe(False)) == []
    assert cb._rows(cb.dispatch_state(tmp_path))[0]["status"] == "DISPATCHED"
    found = cb.reconcile(tmp_path, now=NOW + cb.STALE_SECONDS + 120, lookup=lambda r, _i: f"https://github.com/{r}/pull/7",
                         state_of=lambda _u: "MERGED", activity=_quiet_probe(False))
    assert found[0]["outcome"] == "PRODUCT_PR"  # once GitHub answers, the delivery is still recognised


def test_the_adapter_never_touches_the_owner_controls_or_merges() -> None:
    source = Path(cb.__file__).read_text(encoding="utf-8")
    for forbidden in ("gh pr merge", "Enable-ScheduledTask", "git push", "owner_control", "branch -D"):
        assert forbidden not in source
    assert time.time() > 0


# --- review P1s on #605: one owner per slice while a pull request is open; reservations are respected ----------


def deliver(tmp_path: Path, opener: Opener, state: str | None = None) -> None:
    """Dispatch the default request and observe its pull request (and optionally that pull request's state)."""
    go(tmp_path, opener)
    cb.reconcile(tmp_path, now=NOW + 60, lookup=lambda repo, ident: f"https://github.com/{repo}/pull/9",
                 state_of=lambda _url: state)


def test_an_open_pull_request_keeps_the_request_pending_so_it_is_never_dispatched_twice(tmp_path: Path, configured: None) -> None:
    """Review P1: after the PR was observed the dispatch left 'pending' and the next refill fired attempt #a1."""
    opener = Opener()
    deliver(tmp_path, opener, state="OPEN")

    assert cb.open_request_ids(tmp_path, now=NOW + 120) == {"RM-demo-1"}
    again = go(tmp_path, opener, now=NOW + 120, daily_limit=10)

    assert again["reason"] == "REQUEST_ALREADY_DELIVERED_OR_PENDING" and len(opener.fired) == 1
    assert cb.attempts_for(cb.dispatch_state(tmp_path), "RM-demo-1") == 1


def test_a_pull_request_not_yet_inspected_still_counts_as_pending(tmp_path: Path, configured: None) -> None:
    deliver(tmp_path, Opener(), state=None)  # GitHub could not be asked for its state

    assert cb.open_request_ids(tmp_path, now=NOW + 120) == {"RM-demo-1"}


def test_a_merged_pull_request_is_completion_not_a_reason_to_redispatch(tmp_path: Path, configured: None) -> None:
    opener = Opener()
    deliver(tmp_path, opener, state="OPEN")

    changed = cb.reconcile(tmp_path, now=NOW + 300, state_of=lambda _url: "MERGED")

    assert changed[0]["pr_state"] == "MERGED"
    assert cb.open_request_ids(tmp_path, now=NOW + 400) == set()
    assert cb.merged_request_ids(tmp_path) == {"RM-demo-1"}
    assert go(tmp_path, opener, now=NOW + 400, daily_limit=10)["reason"] == "REQUEST_ALREADY_DELIVERED_OR_PENDING"
    assert cb.reconcile(tmp_path, now=NOW + 500, state_of=lambda _url: "OPEN") == []  # a final state is never revisited


def test_a_closed_unmerged_pull_request_frees_the_request_but_the_attempt_stays_counted(tmp_path: Path, configured: None) -> None:
    opener = Opener()
    deliver(tmp_path, opener, state="OPEN")
    cb.reconcile(tmp_path, now=NOW + 300, state_of=lambda _url: "CLOSED")

    assert cb.open_request_ids(tmp_path, now=NOW + 400) == set() and cb.merged_request_ids(tmp_path) == set()
    second = go(tmp_path, opener, now=NOW + 400, daily_limit=10)

    assert second["dispatched"] is True and second["task_key"] == "RM-demo-1#a1"
    assert cb.attempts_for(cb.dispatch_state(tmp_path), "RM-demo-1") == 2


def test_open_pull_requests_that_own_files_block_the_dispatch_without_using_an_attempt(tmp_path: Path, configured: None) -> None:
    """Review P1: the cloud path skipped the file-reservation rule the local path enforces."""
    opener = Opener()
    blocked = {**request(), "reserved_conflicts": ["backend/api/routers/engines.py"]}

    result = go(tmp_path, opener, blocked)

    assert result["reason"] == "BLOCKED_CONFLICT" and result["files"] == ["backend/api/routers/engines.py"]
    assert opener.fired == [] and cb.attempts_for(cb.dispatch_state(tmp_path), "RM-demo-1") == 0
    assert go(tmp_path, opener, {**request(), "reserved_conflicts": []})["dispatched"] is True  # clears with the PR


def test_pull_request_state_accepts_only_the_three_real_states(monkeypatch: pytest.MonkeyPatch) -> None:
    class Run:
        returncode = 0

        def __init__(self, stdout: str) -> None:
            self.stdout = stdout

    for raw, expected in (("OPEN\n", "OPEN"), ("MERGED\n", "MERGED"), ("CLOSED\n", "CLOSED"), ("DRAFT\n", None), ("", None)):
        monkeypatch.setattr(cb.subprocess, "run", lambda *a, _raw=raw, **k: Run(_raw))
        assert cb.pull_request_state("https://github.com/x/y/pull/1") == expected


def test_the_usage_report_counts_sessions_in_the_rolling_day_against_the_budget(tmp_path):

    spec = importlib.util.spec_from_file_location(
        "report_capable_usage", Path(__file__).resolve().parents[1] / "scripts" / "report_capable_usage.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    directory = cb.dispatch_state(tmp_path)
    directory.mkdir(parents=True)
    for n, age in enumerate((100, 3600, 30 * 3600)):
        (directory / f"{n}.json").write_text(json.dumps({"started_at": 1_000_000 - age, "status": "DISPATCHED"}))

    report = module.summarize(tmp_path, 4, now=1_000_000)

    assert report["sessions_last_24h"] == 2 and report["remaining_today"] == 2 and report["sessions_total"] == 3


# --- an already-delivered slice has an observable outcome, and a retry learns from a no-PR attempt (KE core/web/ai, 2026-11-03) ---

def test_the_prompt_gives_an_already_delivered_slice_a_pull_request_outcome_instead_of_silence() -> None:
    prompt = cb.render_prompt(request())
    assert "ALREADY delivered" in prompt and "do not rebuild it" in prompt
    assert "changes only engineering/capability-graph.json" in prompt and "VERIFIED_COMPLETE" in prompt
    assert "title starts with 'Iron God [RM-demo-1]'" in prompt
    assert "spends the daily budget" in prompt
    assert "Earlier attempt" not in prompt  # a first attempt carries no history


def test_a_retry_after_a_no_pull_request_attempt_says_so_and_differs_from_the_first_prompt(tmp_path: Path, configured: None) -> None:
    opener = Opener()
    go(tmp_path, opener, daily_limit=10)
    moment = NOW + cb.STALE_SECONDS + 1
    cb.reconcile(tmp_path, now=moment, lookup=lambda _repo, _id: None)  # the session opened no pull request

    assert cb.no_pr_attempts(cb.dispatch_state(tmp_path), "RM-demo-1") == 1
    go(tmp_path, opener, now=moment, daily_limit=10)

    first, second = (fired["body"]["text"] for fired in opener.fired)
    assert first != second and "Earlier attempt" not in first
    assert "Earlier attempt(s) at this request (1) ended with no pull request" in second
    assert "already delivered" in second


def test_failed_attempts_that_did_open_a_pull_request_are_not_counted_as_no_pr(tmp_path: Path, configured: None) -> None:
    go(tmp_path, Opener())
    cb.reconcile(tmp_path, now=NOW + 60, lookup=lambda repo, _id: f"https://github.com/{repo}/pull/3", state_of=lambda _u: "CLOSED")
    assert cb.no_pr_attempts(cb.dispatch_state(tmp_path), "RM-demo-1") == 0


def test_a_graph_only_evidence_pull_request_completes_the_request_when_merged(tmp_path: Path, configured: None) -> None:
    go(tmp_path, Opener())
    cb.reconcile(tmp_path, now=NOW + 60, lookup=lambda repo, _id: f"https://github.com/{repo}/pull/4", state_of=lambda _u: "OPEN")
    cb.reconcile(tmp_path, now=NOW + 120, lookup=lambda *_a: None, state_of=lambda _u: "MERGED")
    assert cb.merged_request_ids(tmp_path) == {"RM-demo-1"}


def test_the_evidence_pull_request_targets_the_repositorys_declared_graph_path() -> None:
    declared = dict(request(), graph_path="docs/roadmap/graph.json")
    prompt = cb.render_prompt(declared)
    assert "changes only docs/roadmap/graph.json" in prompt and "changes only engineering/capability-graph.json" not in prompt
    assert "changes only engineering/capability-graph.json" in cb.render_prompt(request())  # the conventional default


# --- one capable dispatch leaves work the free local builder can do (owner, 2026-11-13: "build that") ----------------------

def test_a_build_dispatch_asks_for_local_sized_follow_on_slices_with_the_measured_contract() -> None:
    prompt = cb.render_prompt(request())
    assert "Leave work for the free local builder" in prompt
    assert "append all justified local slices" in prompt and "engineering/capability-graph.json" in prompt
    assert "no fixed count limit" in prompt and "up to 3 local slices" not in prompt
    assert "no fixed count limit" in cb.render_prompt(request(), in_engine=True)
    # the clauses the local lane's validator and the measured failures require
    for clause in ("ONE new pure function in a NEW module", "capability_level 1", "at most 580 characters",
                   "FIRST sentence is the exact rule", "at least three items", "COMPUTED by running a reference implementation",
                   "no file, path, stream, clock, random or network input", "never edit or remove an existing slice"):
        assert clause in prompt, clause
    # never busywork, and never at the expense of the slice it was dispatched for
    assert "adding none is the correct result" in prompt and "do not weaken this slice" in prompt
    assert prompt.index("Leave work for the free local builder") < prompt.index("Delivery: implement exactly this slice")


def test_a_follow_on_written_as_instructed_passes_the_merger_and_one_with_only_the_requests_fences_does_not() -> None:
    # Codex P2 on #698: the merger wants the graph-wide union of forbidden paths, not the dispatched slice's own
    from project_orchestrator.iron_god_portfolio_merger import graph_change_problems

    prompt = cb.render_prompt(request())
    assert "the union of the forbidden_paths of EVERY existing slice in the graph" in prompt

    def graph(*extra: dict) -> dict:
        built = {"id": "built", "state": "PLANNED", "allowed_paths": ["backend/**"], "forbidden_paths": [".github/**"]}
        other = {"id": "other", "state": "PLANNED", "allowed_paths": ["backend/**"], "forbidden_paths": ["private/**"]}
        return {"capabilities": [{"id": "cap", "state": "PLANNED", "slices": [built, other, *extra]}]}

    def follow_on(forbidden: list[str]) -> dict:
        return {"id": "new-helper", "state": "PLANNED", "capability_level": 1, "allowed_paths": ["backend/**", "tests/**"],
                "forbidden_paths": forbidden}

    assert graph_change_problems(graph(), graph(follow_on([".github/**", "private/**"]))) == []
    assert graph_change_problems(graph(), graph(follow_on([".github/**"]))) == ["NEW_SLICE_FORBIDDEN_NOT_INHERITED:cap/new-helper"]


def test_the_follow_on_names_the_repositorys_declared_graph() -> None:
    prompt = cb.render_prompt(dict(request(), graph_path="docs/roadmap/graph.json"))
    assert "Append to docs/roadmap/graph.json" in prompt


def test_a_repository_the_local_builder_cannot_build_is_not_asked_for_local_slices() -> None:
    unbuildable = dict(request(), route={"builder": "CAPABLE", "reason": "NO_PYTHON_PACKAGE_FOR_LOCAL_BUILDER"})
    assert "Leave work for the free local builder" not in cb.render_prompt(unbuildable)


def test_a_planning_task_carries_its_own_rules_and_gets_no_second_instruction() -> None:
    planning = dict(request(), slice=cb.PLANNING_SLICE, route={"builder": "CAPABLE", "reason": "ROADMAP_PLANNING_TASK"})
    assert "Leave work for the free local builder" not in cb.render_prompt(planning)


def test_the_builder_and_the_refill_agree_on_the_names_they_share() -> None:
    from project_orchestrator import iron_god_roadmap_refill as refill

    assert cb.PLANNING_SLICE == refill.PLANNING_SLICE
    assert cb.NO_LOCAL_BUILDER_PREFIX == refill.NO_LOCAL_BUILDER_PREFIX
    # the length both prompts quote is the one the local drafter really cuts at
    from project_orchestrator.iron_god_local_drafter import ROADMAP_OBJECTIVE_CHARS

    limit = f"at most {ROADMAP_OBJECTIVE_CHARS} characters"
    assert limit in cb.local_slice_contract("g.json") and limit in refill.LOCAL_SLICE_CONTRACT


# --- a session that went quiet releases the repository early, without weakening the attempt cap ----------------------


def _quiet_probe(answer):
    calls: list[tuple[str, float]] = []

    def probe(repository: str, since: float):
        calls.append((repository, since))
        return answer

    probe.calls = calls  # type: ignore[attr-defined]
    return probe


def _row(tmp_path: Path) -> dict:
    return cb._rows(cb.dispatch_state(tmp_path))[0]


def _scoped(ident: str, paths: list[str], repository: str = "jweter/VoiceStudio") -> dict:
    return {**request(ident, repository), "allowed_paths": paths}


def test_a_quiet_session_is_only_suspected_stale_never_failed_or_counted(tmp_path: Path, configured: None) -> None:
    go(tmp_path, Opener(), _scoped("RM-demo-1", ["docs/**"]))
    probe = _quiet_probe(False)  # no pull request and no session branch commit since dispatch

    assert cb.reconcile(tmp_path, now=NOW + cb.QUIET_SECONDS - 1, lookup=lambda _r, _i: None, activity=probe) == []
    assert probe.calls == []  # inside the window GitHub is not even asked
    changed = cb.reconcile(tmp_path, now=NOW + cb.QUIET_SECONDS + 1, lookup=lambda _r, _i: None, activity=probe)

    assert changed == [{"dispatch_id": _row(tmp_path)["dispatch_id"], "id": "RM-demo-1", "suspicion": cb.SUSPECTED_STALE}]
    row = _row(tmp_path)
    assert row["status"] == "DISPATCHED" and row["suspicion"] == cb.SUSPECTED_STALE and not row.get("confirmation")
    assert cb.no_pr_attempts(cb.dispatch_state(tmp_path), "RM-demo-1") == 0  # no attempt spent, no failure recorded
    assert cb.attempts_for(cb.dispatch_state(tmp_path), "RM-demo-1") == 1
    # observing it again changes nothing (idempotent, no churn per cycle)
    assert cb.reconcile(tmp_path, now=NOW + cb.QUIET_SECONDS + 600, lookup=lambda _r, _i: None, activity=probe) == []


def test_a_suspected_stale_session_never_gets_a_duplicate_of_its_own_request(tmp_path: Path, configured: None) -> None:
    opener = Opener()
    go(tmp_path, opener, _scoped("RM-demo-1", ["docs/**"]), daily_limit=10)
    cb.reconcile(tmp_path, now=NOW + cb.QUIET_SECONDS + 1, lookup=lambda _r, _i: None, activity=_quiet_probe(False))

    again = go(tmp_path, opener, _scoped("RM-demo-1", ["docs/**"]), now=NOW + cb.QUIET_SECONDS + 2, daily_limit=10)

    assert again["dispatched"] is False and len(opener.fired) == 1
    assert cb.open_request_ids(tmp_path, now=NOW + cb.QUIET_SECONDS + 2) == {"RM-demo-1"}  # still pending, not retried
    assert cb.decide(_scoped("RM-demo-1", ["docs/**"]), lane_root=tmp_path, enabled=True,
                     now=NOW + cb.QUIET_SECONDS + 2, daily_limit=10)["reason"] == "REQUEST_ALREADY_DELIVERED_OR_PENDING"


def test_suspected_stale_blocks_overlapping_unscoped_and_graph_sharing_work_in_the_same_repository(
        tmp_path: Path, configured: None) -> None:
    opener = Opener()
    go(tmp_path, opener, _scoped("RM-held", ["backend/services/**", "docs/**"]), daily_limit=10)
    later = NOW + cb.QUIET_SECONDS + 1

    before = go(tmp_path, opener, _scoped("RM-unrelated", ["frontend/**"]), now=later, daily_limit=10)
    assert before["reason"] == "REPOSITORY_HAS_OPEN_DISPATCH"  # merely quiet is not yet suspected: keep blocking
    assert before["holders"][0]["state"] == "ACTIVE"

    cb.reconcile(tmp_path, now=later, lookup=lambda _r, _i: None, activity=_quiet_probe(False))
    overlap = go(tmp_path, opener, _scoped("RM-overlap", ["docs/projects/x.md"]), now=later, daily_limit=10)
    glob = go(tmp_path, opener, _scoped("RM-glob", ["**"]), now=later, daily_limit=10)
    unscoped = go(tmp_path, opener, request("RM-unscoped"), now=later, daily_limit=10)
    other_repo = go(tmp_path, opener, _scoped("RM-elsewhere", ["docs/**"], "jweter/Other"), now=later, daily_limit=10)
    unrelated = go(tmp_path, opener, _scoped("RM-unrelated", ["frontend/**"]), now=later, daily_limit=10)

    assert overlap["reason"] == "REPOSITORY_HAS_OPEN_DISPATCH" and overlap["holders"][0]["state"] == cb.SUSPECTED_STALE
    assert glob["reason"] == "REPOSITORY_HAS_OPEN_DISPATCH" and unscoped["reason"] == "REPOSITORY_HAS_OPEN_DISPATCH"
    assert other_repo["dispatched"] is True
    assert unrelated["reason"] == "REPOSITORY_HAS_OPEN_DISPATCH"  # both would edit the shared graph (review P2)


def test_the_shared_capability_graph_is_part_of_every_session_scope(tmp_path: Path, configured: None) -> None:
    """Review P2 on #637: two sessions with disjoint allowed paths may both edit the one capability graph."""
    opener = Opener()
    go(tmp_path, opener, _scoped("RM-held", ["backend/**"]), daily_limit=10)
    assert "engineering/capability-graph.json" in _row(tmp_path)["allowed_paths"]
    later = NOW + cb.QUIET_SECONDS + 1
    cb.reconcile(tmp_path, now=later, lookup=lambda _r, _i: None, activity=_quiet_probe(False))

    graph_owner = go(tmp_path, opener, _scoped("RM-graph", ["engineering/**"]), now=later, daily_limit=10)
    elsewhere = go(tmp_path, opener, _scoped("RM-front", ["frontend/**"]), now=later, daily_limit=10)

    assert graph_owner["reason"] == "REPOSITORY_HAS_OPEN_DISPATCH"
    assert elsewhere["reason"] == "REPOSITORY_HAS_OPEN_DISPATCH"  # its own scope includes the graph both would edit
    custom = {**_scoped("RM-custom", ["frontend/**"]), "graph_path": "docs/graph.json"}
    assert cb.effective_scope(custom) == ["frontend/**", "docs/graph.json"]  # a declared graph path is honoured


def test_a_legacy_row_without_a_recorded_scope_keeps_blocking_even_when_suspected(tmp_path: Path, configured: None) -> None:
    opener = Opener()
    go(tmp_path, opener)  # no allowed_paths on the request: the row records an empty scope
    row = _row(tmp_path)
    row.pop("allowed_paths", None)
    cb._write_row(cb.dispatch_state(tmp_path), row)
    later = NOW + cb.QUIET_SECONDS + 1
    cb.reconcile(tmp_path, now=later, lookup=lambda _r, _i: None, activity=_quiet_probe(False))

    result = go(tmp_path, opener, _scoped("RM-new", ["frontend/**"]), now=later, daily_limit=10)

    assert _row(tmp_path)["suspicion"] == cb.SUSPECTED_STALE
    assert result["reason"] == "REPOSITORY_HAS_OPEN_DISPATCH"


def test_activity_or_an_unknown_answer_never_marks_a_session_suspected(tmp_path: Path, configured: None) -> None:
    go(tmp_path, Opener(), _scoped("RM-demo-1", ["docs/**"]))
    for answer in (True, None):
        assert cb.reconcile(tmp_path, now=NOW + cb.QUIET_SECONDS + 60, lookup=lambda _r, _i: None,
                            activity=_quiet_probe(answer)) == []
    assert "suspicion" not in _row(tmp_path) or _row(tmp_path)["suspicion"] is None


def test_suspicion_is_withdrawn_when_the_session_shows_activity_again(tmp_path: Path, configured: None) -> None:
    go(tmp_path, Opener(), _scoped("RM-demo-1", ["docs/**"]))
    cb.reconcile(tmp_path, now=NOW + cb.QUIET_SECONDS + 1, lookup=lambda _r, _i: None, activity=_quiet_probe(False))

    changed = cb.reconcile(tmp_path, now=NOW + cb.QUIET_SECONDS + 600, lookup=lambda _r, _i: None,
                           activity=_quiet_probe(True))

    assert changed[0]["suspicion"] is None and _row(tmp_path)["suspicion"] is None
    assert _row(tmp_path)["status"] == "DISPATCHED"


def test_a_pull_request_found_after_suspicion_is_a_normal_delivery(tmp_path: Path, configured: None) -> None:
    go(tmp_path, Opener(), _scoped("RM-demo-1", ["docs/**"]))
    cb.reconcile(tmp_path, now=NOW + cb.QUIET_SECONDS + 1, lookup=lambda _r, _i: None, activity=_quiet_probe(False))

    changed = cb.reconcile(tmp_path, now=NOW + cb.QUIET_SECONDS + 900,
                           lookup=lambda repo, _i: f"https://github.com/{repo}/pull/5", state_of=lambda _u: "OPEN",
                           activity=_quiet_probe(False))

    assert changed[0]["outcome"] == "PRODUCT_PR" and _row(tmp_path)["status"] == "PASS"


def test_only_the_hard_timeout_confirms_a_failure_and_that_alone_spends_the_attempt(tmp_path: Path, configured: None) -> None:
    opener = Opener()
    go(tmp_path, opener, _scoped("RM-demo-1", ["docs/**"]), daily_limit=10)
    cb.reconcile(tmp_path, now=NOW + cb.QUIET_SECONDS + 1, lookup=lambda _r, _i: None, activity=_quiet_probe(False))

    changed = cb.reconcile(tmp_path, now=NOW + cb.STALE_SECONDS + 1, lookup=lambda _r, _i: None,
                           activity=_quiet_probe(False))

    row = _row(tmp_path)
    assert changed[0]["confirmation"] == cb.CONFIRMED_FAILED
    assert row["status"] == "FAIL" and row["confirmation"] == cb.CONFIRMED_FAILED and row["suspicion"] is None
    assert row["notes"] == cb.NO_PR_NOTE and cb.no_pr_attempts(cb.dispatch_state(tmp_path), "RM-demo-1") == 1
    retry = go(tmp_path, opener, _scoped("RM-demo-1", ["docs/**"]), now=NOW + cb.STALE_SECONDS + 2, daily_limit=10)
    assert retry["task_key"] == "RM-demo-1#a1"  # the bounded retry the existing attempt cap already allowed


def test_a_late_pull_request_after_a_confirmed_failure_is_recorded_so_the_slice_is_not_retried(
        tmp_path: Path, configured: None) -> None:
    opener = Opener()
    go(tmp_path, opener, _scoped("RM-demo-1", ["docs/**"]), daily_limit=10)
    cb.reconcile(tmp_path, now=NOW + cb.STALE_SECONDS + 1, lookup=lambda _r, _i: None)
    assert _row(tmp_path)["status"] == "FAIL"

    assert cb.reconcile(tmp_path, now=NOW + cb.STALE_SECONDS + 60, lookup=lambda _r, _i: None) == []  # nothing yet
    changed = cb.reconcile(tmp_path, now=NOW + cb.STALE_SECONDS + 120, state_of=lambda _u: "MERGED",
                           lookup=lambda repo, _i: f"https://github.com/{repo}/pull/8")

    assert changed[0]["late"] is True and _row(tmp_path)["outcome_kind"] == "PRODUCT_PR"
    assert cb.merged_request_ids(tmp_path) == set()  # state is followed on the next pass
    cb.reconcile(tmp_path, now=NOW + cb.STALE_SECONDS + 180, state_of=lambda _u: "MERGED", lookup=lambda *_: None)
    assert cb.merged_request_ids(tmp_path) == {"RM-demo-1"}
    assert go(tmp_path, opener, _scoped("RM-demo-1", ["docs/**"]), now=NOW + cb.STALE_SECONDS + 200,
              daily_limit=10)["reason"] == "REQUEST_ALREADY_DELIVERED_OR_PENDING"

    # outside the re-check window an old failure is left alone and GitHub is not asked again
    def must_not_ask(*_a):
        raise AssertionError("looked up a failure older than the late-delivery window")
    go(tmp_path, opener, _scoped("RM-old", ["docs/**"], "jweter/Old"), now=NOW, daily_limit=10)
    cb.reconcile(tmp_path, now=NOW + cb.STALE_SECONDS + 1, lookup=lambda _r, _i: None)
    assert cb.reconcile(tmp_path, now=NOW + cb.LATE_DELIVERY_WINDOW + 10, lookup=must_not_ask,
                        state_of=lambda _u: "MERGED") == []


def test_path_overlap_is_conservative() -> None:
    assert cb.paths_overlap(["docs/**"], ["docs/projects/x.md"]) and cb.paths_overlap(["**"], ["a/b"])
    assert cb.paths_overlap(["backend/services/**"], ["backend/**"]) and cb.paths_overlap(["a/*.md"], ["a/sub/x.py"])
    assert not cb.paths_overlap(["docs/**"], ["frontend/**"]) and not cb.paths_overlap(["docs/a.md"], ["docs/b.md"])
    assert not cb.paths_overlap(["src\\a/**"], ["tests/**"])


@pytest.mark.parametrize(("left", "right"), [
    (["pkg/Core.py"], ["pkg/core.py"]),
    (["pkg./core.py"], ["pkg/other.py"]),
    ([], ["pkg/core.py"]),
])
def test_capable_scope_overlap_matches_shared_conservative_rule(left, right):
    assert cb.paths_overlap(left, right)


@pytest.mark.parametrize(("held", "wanted"), [
    ("abc", ["pkg/core.py"]),
    ({"abc": True}, ["pkg/core.py"]),
    (["pkg/core.py"], "abc"),
    (["pkg/core.py"], {"abc": True}),
])
def test_suspected_stale_cannot_release_malformed_scope_inventory(held, wanted):
    row = {"suspicion": cb.SUSPECTED_STALE, "task_key": "RM-held#a1", "allowed_paths": held}
    request = {"id": "RM-new", "allowed_paths": wanted, "graph_path": "docs/graph.json"}
    assert not cb.releases_repository_for(row, request)


def test_suspected_stale_allows_proven_disjoint_scope_inventory():
    row = {"suspicion": cb.SUSPECTED_STALE, "task_key": "RM-held#a1", "allowed_paths": ["pkg/core.py"]}
    request = {"id": "RM-new", "allowed_paths": ["pkg/other.py"], "graph_path": "docs/graph.json"}
    assert cb.releases_repository_for(row, request)


def test_session_activity_probe_reads_session_branches_and_fails_open(monkeypatch: pytest.MonkeyPatch) -> None:
    since = 1_800_000_000.0
    stamp = lambda delta: __import__("datetime").datetime.fromtimestamp(since + delta, tz=__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731

    def runner(dates, refs_ok=True):
        class Done:
            def __init__(self, out, code=0):
                self.stdout, self.returncode = out, code

        def run(argv, **_kw):
            if "matching-refs" in argv[2]:
                return Done("refs/heads/claude/a\nrefs/heads/claude/b\n" if refs_ok else "", 0 if refs_ok else 1)
            return Done(dates[argv[2].rsplit("claude/", 1)[1]] + "\n")
        return run

    monkeypatch.setattr(cb.subprocess, "run", runner({"a": stamp(-86400), "b": stamp(-600)}))
    assert cb.session_activity_since("o/r", since) is False  # only older session branches
    monkeypatch.setattr(cb.subprocess, "run", runner({"a": stamp(-86400), "b": stamp(5)}))
    assert cb.session_activity_since("o/r", since) is True
    monkeypatch.setattr(cb.subprocess, "run", runner({}, refs_ok=False))
    assert cb.session_activity_since("o/r", since) is None  # GitHub unreachable is unknown, not abandoned
