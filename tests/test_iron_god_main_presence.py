from project_orchestrator.iron_god_main_presence import REASON, already_on_main

IMPL = "knowledge_engine/online_evidence_claim_coverage.py"
TEST = "tests/test_online_evidence_claim_coverage.py"


def _request(*paths):
    return {"allowed_paths": list(paths)}


def test_slice_with_impl_and_test_on_main_is_superseded():
    got = already_on_main(_request(IMPL, TEST), {IMPL, TEST}.__contains__)
    assert got is not None and got[0] == REASON
    assert IMPL in got[1] and TEST in got[1]


def test_missing_implementation_is_not_superseded():
    assert already_on_main(_request(IMPL, TEST), {TEST}.__contains__) is None


def test_implementation_without_a_test_on_main_is_not_superseded():
    assert already_on_main(_request(IMPL, TEST), {IMPL}.__contains__) is None
    assert already_on_main(_request(IMPL), {IMPL}.__contains__) is None


def test_globs_docs_and_unsafe_paths_never_count_as_evidence():
    everything = lambda path: True  # noqa: E731
    assert already_on_main(_request("knowledge_engine/*.py", "tests/test_*.py"), everything) is None
    assert already_on_main(_request("docs/plan.md", TEST), everything) is None
    assert already_on_main(_request("../escape.py", TEST), everything) is None
    assert already_on_main(_request("/abs/mod.py", TEST), everything) is None
    # A glob entry beside a concrete pair is ignored, not trusted.
    assert already_on_main(_request(IMPL, TEST, "tests/fixtures/**"), {IMPL, TEST}.__contains__)


def test_tree_lookup_failure_is_unknown_not_present():
    def broken(path):
        raise OSError("tree unreadable")

    assert already_on_main(_request(IMPL, TEST), broken) is None


def test_malformed_request_is_not_superseded():
    assert already_on_main({}, lambda p: True) is None
    assert already_on_main({"allowed_paths": None}, lambda p: True) is None
    assert already_on_main({"allowed_paths": [3, None]}, lambda p: True) is None


# --- wiring: truthful reasons for spent slices -------------------------------------------------------------
from project_orchestrator import iron_god_backlog as backlog  # noqa: E402
from project_orchestrator import iron_god_main_presence as presence  # noqa: E402


def _spent_item(item_id="KEC-1", **extra):
    base = {"id": item_id, "repository": "repo", "status": "approved", "assignee": backlog.AGENT_ID,
            "level": 1, "depends_on": [], "build": {"module_path": IMPL, "test_path": TEST}}
    return {**base, **extra}


def _state(item_id="KEC-1", attempts=backlog.MAX_ITEM_ATTEMPTS, outcome="FAIL: SLICE_TESTS_FAILED"):
    return {"items": {item_id: {"attempts": attempts, "outcome": outcome}}}


def test_spent_slice_with_deliverable_on_main_gets_a_truthful_reason_and_stays_excluded():
    item, state = _spent_item(), _state()
    assert backlog.exclusion(item, state, items=[item], done=set(), max_level=1)[0] == "ATTEMPTS_EXHAUSTED"
    out = presence.annotate_failed_slices([item], state, {"repo": frozenset({IMPL, TEST})}, max_level=1)
    reason, detail = backlog.exclusion(out[0], state, items=out, done=set(), max_level=1)
    assert reason == backlog.MAIN_PRESENCE and "ATTEMPTS_EXHAUSTED" in detail
    assert backlog.next_item(out, state, "repo", max_level=1) is None  # still not dispatchable
    assert not backlog.is_done(out[0], state)  # never marks complete, dependents stay blocked


def test_fresh_in_flight_and_unmatched_items_are_left_alone():
    fresh, fresh_state = _spent_item(), _state(attempts=0, outcome="")
    out = presence.annotate_failed_slices([fresh], fresh_state, {"repo": frozenset({IMPL, TEST})}, max_level=1)
    assert out == [fresh] and "main_presence" not in out[0]  # eligible work is never touched
    spent, state = _spent_item(), _state()
    only_test = presence.annotate_failed_slices([spent], state, {"repo": frozenset({TEST})}, max_level=1)
    assert "main_presence" not in only_test[0]
    unknown_repo = presence.annotate_failed_slices([spent], state, {"other": frozenset({IMPL, TEST})}, max_level=1)
    assert "main_presence" not in unknown_repo[0]


def test_annotation_does_not_mutate_inputs_and_repositories_to_check_is_minimal():
    spent, fresh = _spent_item(), _spent_item("KEC-2", repository="elsewhere")
    state = {"items": {**_state()["items"], "KEC-2": {"attempts": 0, "outcome": ""}}}
    assert presence.repositories_to_check([spent, fresh], state, max_level=1) == {"repo"}
    presence.annotate_failed_slices([spent], state, {"repo": frozenset({IMPL, TEST})}, max_level=1)
    assert "main_presence" not in spent


def test_deliverable_is_the_slices_module_and_test_not_its_interfaces():
    item = _spent_item(interfaces=["knowledge_engine/shared.py"])
    assert presence.deliverable_request(item) == {"allowed_paths": [IMPL, TEST]}
    assert presence.deliverable_request({"build": None}) == {"allowed_paths": []}


def test_lane_step_explains_from_the_fetched_tree_and_survives_a_failed_fetch(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from project_orchestrator import iron_god_product_lane as lane_mod

    lane = SimpleNamespace(state_root=tmp_path)
    monkeypatch.setattr(lane_mod, "_git", lambda clone, *a, **k: subprocess.CompletedProcess(
        a, 0, stdout=f"{IMPL}\n{TEST}\n", stderr=""))
    monkeypatch.setattr(lane_mod.working_memory, "record", lambda *a, **k: None)
    item, state = _spent_item(), _state()
    out = lane_mod.explain_idle_backlog(lane, [item], state, lambda ln, name: (tmp_path, "a" * 40),
                                        max_level=1, select_level=1)
    assert out[0]["reason"] == backlog.MAIN_PRESENCE and not out[0]["eligible"]

    def broken(ln, name):
        raise RuntimeError("PRODUCT_FETCH_FAILED")

    kept = lane_mod.explain_idle_backlog(lane, [item], state, broken, max_level=1, select_level=1)
    assert kept == backlog.explain_candidates([item], state, max_level=1)


def test_level_one_test_path_in_top_level_tests_counts_as_the_deliverable_test():
    item = _spent_item(build={"module_path": IMPL}, tests=[TEST])
    assert presence.deliverable_request(item) == {"allowed_paths": [IMPL, TEST]}
    state = _state()
    out = presence.annotate_failed_slices([item], state, {"repo": frozenset({IMPL, TEST})}, max_level=1)
    assert backlog.exclusion(out[0], state, items=out, done=set(), max_level=1)[0] == backlog.MAIN_PRESENCE
    # a higher-level slice's `tests` list is not the canonical destination
    assert presence.deliverable_request({**item, "level": 2}) == {"allowed_paths": [IMPL]}


def test_dispatch_does_not_fetch_unrelated_history_and_idle_still_explains_it(tmp_path_factory):
    from project_orchestrator import iron_god_product_lane as lane_mod
    from tests.test_iron_god_product_lane import FakeGitHub, PERMIT, REPOS, backlog_env, backlog_item, make_env, remote

    root = tmp_path_factory.mktemp("ig-dispatch")
    templates = root / "templates"
    for repo in REPOS:
        remote(templates, repo.split("/")[1])
    env = make_env(root / "isolated", templates)
    old_repo, ready_repo = REPOS[:2]
    spent = backlog_item("OLD-1", old_repo)
    spent["build"]["module_path"] = "pkg/core.py"
    spent["tests"] = ["tests/test_core.py"]
    ready = backlog_item("READY-1", ready_repo)
    lane = lane_mod.ProductLane(env.state)
    lane.root.mkdir(parents=True)
    for attempt in range(backlog.MAX_ITEM_ATTEMPTS):
        backlog.record_item(lane.root, spent["id"], packet_id=f"fixture-{attempt}", outcome="FAIL: fixture")
    fetches = []
    launched = []

    def sync(product_lane, repo):
        fetches.append(repo)
        return env.sync(product_lane, repo)

    def spawn(_release, packet, _handback, **_kw):
        launched.append(packet)
        return {"pid": 1, "process_start_fingerprint": "fixture:1", "host": "fixture"}

    def step(items):
        backlog_env(env, items)
        env.policy["portfolio_rotation"].update(roadmap_refill=False, dev_mode=None)
        return lane_mod.advance_product_lane(
            env.state, env.release, supervisor={}, release_sha="a" * 40, allow_dispatch=True,
            decide=lambda: PERMIT, capability=lambda _: None, resources=lambda: {"admitted": True},
            sync=sync, owned_paths=lambda _: [], spawn=spawn, lease_pool=env.pool,
            github=FakeGitHub(), policy=env.policy)

    idle = step([spent])
    assert idle["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM"
    assert fetches == [old_repo] and not launched
    assert idle["exclusions"][old_repo]["excluded"][backlog.MAIN_PRESENCE] == 1
    fetches.clear()

    dispatched = step([spent, ready])
    assert dispatched["status"] == "DISPATCHED", dispatched
    assert dispatched["backlog_item"] == ready["id"]
    assert fetches == [ready_repo] and len(launched) == 1


def test_idle_diagnostics_rechecks_once_after_fetch_without_reusing_selection(tmp_path, monkeypatch):
    import subprocess
    from collections import Counter
    from types import SimpleNamespace

    from project_orchestrator import iron_god_product_lane as lane_mod

    items = [_spent_item("spent"), _spent_item("flight"), _spent_item("high", level=2),
             _spent_item("done-later"), _spent_item("ready")]
    state = {"items": {**_state("spent")["items"], **_state("high")["items"],
                       **_state("done-later")["items"],
                       "flight": {"attempts": 1, "outcome": "DISPATCHED"}}}
    original = backlog.exclusion
    calls = Counter()

    def counted(item, *args, **kwargs):
        calls[item["id"]] += 1
        return original(item, *args, **kwargs)

    def sync(_lane, _name):
        # Evidence can change while fetching. Never reuse the pre-fetch decision.
        state["items"]["done-later"]["outcome"] = "MERGED"
        return tmp_path, "a" * 40

    monkeypatch.setattr(backlog, "exclusion", counted)
    monkeypatch.setattr(lane_mod, "_git", lambda clone, *a, **k: subprocess.CompletedProcess(
        a, 0, stdout=f"{IMPL}\n{TEST}\n", stderr=""))
    rows = lane_mod.explain_idle_backlog(SimpleNamespace(state_root=tmp_path), items, state, sync,
                                         max_level=2, select_level=1)
    assert calls == Counter({item["id"]: 2 for item in items})
    assert [row["reason"] for row in rows] == [
        backlog.MAIN_PRESENCE, "IN_FLIGHT", "LEVEL_ABOVE_MEASURED_CAPABILITY", "ALREADY_COMPLETE", "ELIGIBLE"]
    assert all("main_presence" not in item for item in items)
    assert rows[0]["eligible"] is False
    assert rows[0]["attempts"] == backlog.MAX_ITEM_ATTEMPTS


def test_idle_explanation_matches_existing_annotation_at_each_level():
    items = [_spent_item("spent"), _spent_item("high", level=2), _spent_item("ready"),
             _spent_item("missing", repository="unknown")]
    state = {"items": {**_state("spent")["items"], **_state("high")["items"], **_state("missing")["items"]}}
    heads = {"repo": frozenset({IMPL, TEST})}
    for level in (1, 2):
        expected = backlog.explain_candidates(
            presence.annotate_failed_slices(items, state, heads, max_level=2),
            state, max_level=level)
        assert presence.explain_failed_slices(items, state, heads, max_level=level) == expected


def test_previous_tree_cannot_mask_spent_reason_after_removal():
    items = [_spent_item("spent")]
    state = _state("spent")
    stale = presence.annotate_failed_slices(items, state, {"repo": {IMPL, TEST}}, max_level=2)
    assert "main_presence" in stale[0]
    for heads in ({}, {"repo": {TEST}}):
        assert presence.annotate_failed_slices(stale, state, heads, max_level=2) == items
        assert presence.explain_failed_slices(stale, state, heads, max_level=2) == backlog.explain_candidates(
            items, state, max_level=2)
    assert "main_presence" in stale[0]
