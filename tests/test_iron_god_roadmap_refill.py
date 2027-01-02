"""Roadmap-directed refill of the strict backlog (issue #594): compiler output becomes a valid backlog item."""

from __future__ import annotations

import copy
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from project_orchestrator import iron_god_backlog as backlog
from project_orchestrator import iron_god_calibration as calibration
from project_orchestrator import iron_god_roadmap_refill as refill

PORTFOLIO = [
    "jweter/knowledge-engine-core",
    "jweter/knowledge-engine-web",
    "jweter/knowledge-engine-ai",
    "jweter/rocksmith-cdlc-generator",
    "jweter/Project-Everward",
    "jweter/VoiceStudio",
]
SOURCE = "engineering/capability-graph.json"


def derive_routed(*args, **kwargs) -> dict:
    """derive() plus the LOCAL route the refill attaches to a request inside the measured capability."""
    derived = refill.derive(*args, **kwargs)
    for request in derived["requests"]:
        request["route"] = {"builder": refill.LOCAL, "reason": "WITHIN_MEASURED_LOCAL_CAPABILITY"}
    return derived
HEAD = "a" * 40


def graph(repository: str, *, state: str = "PLANNED", slices: object = "default", depends_on: tuple[str, ...] = (),
          extra: list[dict] | None = None) -> dict:
    slice_rows = [{"id": "s1", "state": "PLANNED", "capability_level": 1, "objective": "Bound the cache by entry count.",
                   "acceptance": ["pruning keeps the newest entries"],
                   "allowed_paths": ["pkg/**", "tests/**"], "forbidden_paths": ["pkg/secret/**"]}]
    cap = {"id": "cap-cache", "capability": "Bounded cache", "state": state, "depends_on": list(depends_on),
           "completion_evidence": ["docs/ROADMAP.md cache section"],
           "slices": slice_rows if slices == "default" else slices}
    caps = [cap, *(extra or [])]
    return {"schema_version": 1, "repository": repository, "capabilities": caps, "roadmap": [c["id"] for c in caps]}


def run_git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


def product(tmp_path: Path, repository: str, payload: dict | None, *, declare: bool = True) -> tuple[Path, str]:
    clone = tmp_path / "clones" / repository.split("/")[1]
    (clone / "pkg").mkdir(parents=True)
    (clone / "pkg" / "core.py").write_text("def one():\n    return 1\n", encoding="utf-8")
    (clone / "engineering").mkdir()
    if payload is not None:
        (clone / SOURCE).write_text(json.dumps(payload), encoding="utf-8")
    if declare:
        plane = {"schema_version": 1, "capability_graph": SOURCE, "authoritative_documents": [SOURCE]}
        (clone / "engineering" / "control-plane.json").write_text(json.dumps(plane), encoding="utf-8")
    run_git(tmp_path, "init", "-q", "-b", "main", str(clone))
    run_git(clone, "config", "user.email", "o@example.com")
    run_git(clone, "config", "user.name", "Owner")
    run_git(clone, "add", ".")
    run_git(clone, "commit", "-q", "-m", "product")
    return clone, run_git(clone, "rev-parse", "HEAD")


def request_for(repository: str = PORTFOLIO[0], **kw) -> dict:
    derived = derive_routed(repository, HEAD, graph(repository, **kw), SOURCE, items=[], state={})
    assert len(derived["requests"]) == 1, derived
    return derived["requests"][0]


def good_draft(request: dict, *, base: str = HEAD, **over) -> dict:
    draft = {
        "id": request["id"], "repository": request["repository"], "title": "Bound the cache",
        "roadmap_ref": request["roadmap_ref"], "addresses": f"{request['capability']}: entry-count bound",
        "why": "an unbounded cache grows without limit", "consumer": "the retrieval loop calls prune() after each put",
        "objective": "Make BoundedCache.prune keep only the newest max_entries entries.",
        "interfaces": ["pkg/core.py"], "depends_on": [], "acceptance_criteria": ["prune keeps the newest entries"],
        "tests": ["tests/test_core_prune.py"], "level": 2, "complexity": "low", "verification": "preflight",
        "definition_of_done": "merged with green CI", "approved_base": base,
        "direct": {"module_path": "pkg/core.py", "targets": ["one"], "direction": "return the newest entries",
                   "test_path": "tests/test_core_prune.py", "test_source": "def test_x():\n    assert False\n"}}
    draft.update(over)
    return draft


def no_changes(_base: str, _head: str) -> set[str]:
    return set()


def problems(draft, request, *, items=(), reserved=frozenset(), changed=no_changes, max_level=2, head=HEAD):
    return refill.draft_problems(draft, request, items=list(items), reserved=set(reserved), head=head,
                                 changed_since=changed, max_level=max_level)


# --- compiler bridge -----------------------------------------------------------------------------------------


def test_a_ready_capability_becomes_a_traceable_request_with_baseline_and_scope() -> None:
    request = request_for()

    assert request["id"] == refill.item_id(PORTFOLIO[0], "cap-cache", "s1") and request["exact_head"] == HEAD
    assert request["id"].startswith("RM-knowledge-engine-core-cap-cache-s1-")
    assert request["roadmap_ref"] == f"{SOURCE}#cap-cache/s1" and request["capability"] == "cap-cache"
    assert request["allowed_paths"] == ["pkg/**", "tests/**"] and request["forbidden_paths"] == ["pkg/secret/**"]
    assert request["slice_acceptance"] == ["pruning keeps the newest entries"]
    assert request["max_builder_level"] == 2 and request["prior_failures"] == []


@pytest.mark.parametrize("state", ["BLOCKED", "IMPLEMENTED_UNVERIFIED"])
def test_blocked_or_unverified_capabilities_never_produce_work_and_ask_for_direction(state: str) -> None:
    derived = derive_routed(PORTFOLIO[0], HEAD, graph(PORTFOLIO[0], state=state), SOURCE, items=[], state={})

    assert derived["requests"] == [] and derived["direction_required"][0]["question"]


def test_a_capability_with_unmet_dependencies_is_not_eligible() -> None:
    other = {"id": "cap-first", "capability": "First", "state": "PLANNED", "depends_on": [],
             "completion_evidence": ["docs/x.md"], "slices": []}
    derived = derive_routed(PORTFOLIO[0], HEAD, graph(PORTFOLIO[0], depends_on=("cap-first",), extra=[other]),
                            SOURCE, items=[], state={})

    assert derived["requests"] == []  # cap-cache waits for cap-first, which declares no executable slice
    assert derived["direction_required"][0]["reason"] == "EXECUTION_SLICE_REQUIRED"
    assert "cap-first" in json.dumps(derived["direction_required"][0]["evidence"])


def test_an_eligible_capability_without_a_bounded_slice_asks_a_focused_question() -> None:
    derived = derive_routed(PORTFOLIO[0], HEAD, graph(PORTFOLIO[0], slices=[]), SOURCE, items=[], state={})

    (row,) = derived["direction_required"]
    assert row["reason"] == "EXECUTION_SLICE_REQUIRED" and "what bounded slice" in row["question"]


def test_slice_dependencies_are_honoured_so_only_the_ready_slice_is_requested() -> None:
    slices = [{"id": "s2", "state": "PLANNED", "objective": "Second", "acceptance": ["b"], "depends_on": ["s1"],
               "allowed_paths": ["pkg/**"]},
              {"id": "s1", "state": "PLANNED", "objective": "First", "acceptance": ["a"], "allowed_paths": ["pkg/**"]}]
    derived = derive_routed(PORTFOLIO[0], HEAD, graph(PORTFOLIO[0], slices=slices), SOURCE, items=[], state={})

    assert [r["slice"] for r in derived["requests"]] == ["s1"]  # s2 is listed first but depends on s1


def test_a_completed_roadmap_needs_proof_before_it_stops_refilling() -> None:
    done = graph(PORTFOLIO[0], state="VERIFIED_COMPLETE")
    done["capabilities"][0]["verification"] = ["pytest"]
    done["roadmap"] = []
    unproven = derive_routed(PORTFOLIO[0], HEAD, done, SOURCE, items=[], state={})
    assert unproven["requests"] == [] and unproven["direction_required"][0]["reason"] == "PRODUCT_COMPLETION_EVIDENCE_REQUIRED"

    done["product_completion"] = {"verified": True, "exact_head": HEAD, "evidence": ["docs/PROJECT_STATUS.md"],
                                  "checks": [{"name": "product reality", "status": "PASS"}]}
    proven = derive_routed(PORTFOLIO[0], HEAD, done, SOURCE, items=[], state={})
    assert proven["requests"] == [] and proven["direction_required"] == [] and proven["skipped"][0]["reason"] == "ROADMAP_EXHAUSTED"


def test_a_slice_without_allowed_paths_is_direction_required_not_guessed() -> None:
    bare = [{"id": "s1", "state": "PLANNED", "objective": "x", "acceptance": ["y"]}]
    derived = derive_routed(PORTFOLIO[0], HEAD, graph(PORTFOLIO[0], slices=bare), SOURCE, items=[], state={})

    assert derived["requests"] == [] and derived["direction_required"][0]["reason"] == "ALLOWED_PATHS_MISSING"


def test_an_invalid_graph_is_direction_required() -> None:
    broken = graph(PORTFOLIO[0])
    broken["capabilities"][0]["completion_evidence"] = []
    derived = derive_routed(PORTFOLIO[0], HEAD, broken, SOURCE, items=[], state={})

    assert derived["requests"] == [] and derived["direction_required"][0]["reason"] == "CAPABILITY_GRAPH_INVALID"


def seeded_item(request: dict) -> dict:
    return refill.stamp(good_draft(request), request, SOURCE)


def test_in_flight_and_finished_slices_are_skipped_and_a_failed_one_asks_for_a_new_revision() -> None:
    request = request_for()
    item = seeded_item(request)

    def derive_with(state: dict) -> dict:
        return derive_routed(PORTFOLIO[0], HEAD, graph(PORTFOLIO[0]), SOURCE, items=[item], state=state)

    pending = derive_with({"items": {item["id"]: {"attempts": 1, "outcome": "DISPATCHED"}}})
    assert pending["requests"] == [] and pending["skipped"][0]["reason"] == "PENDING"
    merged = derive_with({"items": {item["id"]: {"attempts": 1, "outcome": "MERGED"}}})
    # the only slice is merged: nothing is left to request, so the roadmap asks what comes next
    assert merged["requests"] == [] and merged["direction_required"][0]["reason"] == "NO_EXECUTABLE_SLICE"
    failed = derive_with({"items": {item["id"]: {"attempts": 1, "outcome": "FAIL: canonical preflight failed"}}})
    (again,) = failed["requests"]
    assert again["id"] == item["id"] + "-r1"  # a failed directed edit is re-authored under a new id
    assert again["prior_failures"] == [{"id": item["id"], "outcome": "FAIL: canonical preflight failed", "attempts": 1}]


# --- admission gate ------------------------------------------------------------------------------------------


def test_a_sound_draft_has_no_problems() -> None:
    request = request_for()

    assert problems(good_draft(request), request) == []


@pytest.mark.parametrize("change,code", [
    ({"id": "RM-other"}, "ID_MISMATCH"),
    ({"repository": "jweter/VoiceStudio"}, "REPOSITORY_MISMATCH"),
    ({"roadmap_ref": "docs/anything.md"}, "ROADMAP_REF_MISMATCH"),
    ({"addresses": "something the roadmap never mentions"}, "NOT_TRACEABLE_TO_ROADMAP_OUTCOME"),
    ({"level": 3}, "LEVEL_BEYOND_LOCAL_BUILDER"),
    ({"interfaces": ["other/module.py"]}, "PATH_OUTSIDE_ROADMAP_SCOPE"),
    ({"interfaces": ["pkg/secret/key.py"]}, "PATH_OUTSIDE_ROADMAP_SCOPE"),
    ({"approved_base": ""}, "APPROVED_BASE_MISSING"),
    ({"consumer": "x"}, "CONSUMER_UNIDENTIFIED"),
    ({"tests": "nope"}, "MISSING_TESTS"),
])
def test_a_draft_that_breaks_the_contract_is_rejected_with_a_reason(change: dict, code: str) -> None:
    request = request_for()

    assert code in problems(good_draft(request, **change), request)


def test_a_draft_cannot_widen_scope_through_its_direct_edit() -> None:
    request = request_for()
    draft = good_draft(request)
    draft["direct"] = {**draft["direct"], "module_path": "scripts/unrelated.py"}

    assert "PATH_OUTSIDE_ROADMAP_SCOPE" in problems(draft, request)


def test_a_file_reserved_by_open_work_is_refused() -> None:
    request = request_for()

    assert "FILE_RESERVED_BY_OPEN_WORK" in problems(good_draft(request), request, reserved={"pkg/core.py"})


def test_a_stale_approved_base_is_refused_only_when_main_changed_the_files() -> None:
    request = request_for()
    older = good_draft(request, base="b" * 40)

    assert problems(older, request, changed=lambda *_a: {"README.md"}) == []
    assert "APPROVED_BASE_STALE" in problems(older, request, changed=lambda *_a: {"pkg/core.py"})

    def unreadable(*_args: str) -> set[str]:
        raise RuntimeError("no history")

    assert "APPROVED_BASE_UNVERIFIABLE" in problems(older, request, changed=unreadable)


@pytest.mark.parametrize("path", ["pkg/Core.py", "pkg", "pkg./other.py"])
def test_draft_reservation_and_stale_base_use_conservative_scope(path):
    request = request_for()
    assert "FILE_RESERVED_BY_OPEN_WORK" in problems(good_draft(request), request, reserved={path})
    older = good_draft(request, base="b" * 40)
    assert "APPROVED_BASE_STALE" in problems(older, request, changed=lambda *_: {path})


def test_unreadable_changed_paths_are_not_a_known_empty_inventory():
    request = request_for()
    older = good_draft(request, base="b" * 40)
    assert "APPROVED_BASE_UNVERIFIABLE" in problems(older, request, changed=lambda *_: None)


def test_draft_known_empty_and_disjoint_inventory_remains_eligible():
    request = request_for()
    older = good_draft(request, base="b" * 40)
    assert problems(older, request) == []
    assert problems(older, request, reserved={"pkg/other.py"}, changed=lambda *_: {"pkg/other.py"}) == []


def test_duplicate_objectives_and_targets_are_refused_but_retired_work_is_not_a_duplicate() -> None:
    request = request_for()
    existing = {**seeded_item(request), "id": "OTHER-1"}

    assert "DUPLICATE_OBJECTIVE" in problems(good_draft(request), request, items=[existing])
    renamed = good_draft(request, objective="Another wording of the same edit target.")
    assert "DUPLICATE_TARGET" in problems(renamed, request, items=[existing])
    assert problems(renamed, request, items=[{**existing, "status": "retired"}]) == []


def test_non_object_drafts_are_rejected() -> None:
    assert problems(["not", "an", "object"], request_for()) == ["DRAFT_NOT_AN_OBJECT"]


# --- end to end: real git repository -> request -> draft -> dispatchable backlog item ------------------------------


def write_profile(state: Path, **over) -> dict:
    """A calibration profile for THIS model and hardware, as the owner-held calibration run would write."""
    profile = {"schema_version": 1, "ladder_version": calibration.LADDER_VERSION, "model": calibration.DEFAULT_MODEL,
               "hardware": calibration.hardware_fingerprint(), "max_passing_level": 3, "levels": {}}
    profile.update(over)
    calibration.profile_path(state).write_text(json.dumps(profile), encoding="utf-8")
    return profile


def lane_dirs(tmp_path: Path) -> tuple[Path, Path]:
    lane, state = tmp_path / "lane", tmp_path / "flow-state"
    lane.mkdir()
    state.mkdir()
    write_profile(state)
    return lane, state


def run_refill(tmp_path: Path, repository: str, clone: Path, head: str, **kw) -> dict:
    lane, state = lane_dirs(tmp_path) if not (tmp_path / "lane").exists() else (tmp_path / "lane", tmp_path / "flow-state")
    args = {"items": [], "state": {}, "reserved": set(), "max_level": 2}
    args.update(kw)
    return refill.refill_repository(lane, state, repository, clone, head, **args)


def test_empty_backlog_refill_end_to_end_yields_a_dispatchable_item_without_fabricated_evidence(tmp_path: Path) -> None:
    repository = PORTFOLIO[0]
    clone, head = product(tmp_path, repository, graph(repository))

    first = run_refill(tmp_path, repository, clone, head)
    request = json.loads((tmp_path / "lane" / refill.REQUESTS / (refill.item_id(PORTFOLIO[0], "cap-cache", "s1") + ".json")).read_text("utf-8"))
    assert first["requests"] == [request["id"]] and first["admitted"] == [] and request["exact_head"] == head
    assert refill.admitted_items(tmp_path / "lane") == []  # a request alone grants nothing

    drafts = tmp_path / "lane" / refill.DRAFTS
    drafts.mkdir()
    (drafts / f"{request['id']}.json").write_text(json.dumps(good_draft(request, base=head)), encoding="utf-8")
    second = run_refill(tmp_path, repository, clone, head)

    assert second["admitted"] == [request["id"]]
    (item,) = refill.admitted_items(tmp_path / "lane")
    assert backlog.item_problems(item) == [] and item["origin"] == "roadmap-derived" and item["status"] == "approved"
    assert item["authorization"]["authority"] == SOURCE and item["authorization"]["exact_head"] == head
    assert "no execution" in item["authorization"]["grants"]
    state = backlog.load_state(tmp_path / "lane")
    assert backlog.next_item([item], state, repository, max_level=2) == item  # the existing dispatcher accepts it
    assert state.get("items", {}).get(item["id"]) is None  # nothing is recorded done or attempted
    assert not backlog.is_done(item, state)
    kinds = [row["kind"] for row in refill.load_store(tmp_path / "lane")["ledger"]]
    assert kinds == ["GENERATED", "ADMITTED"]


def test_refill_reads_utf8_git_blobs_independent_of_windows_locale(tmp_path: Path) -> None:
    repository = PORTFOLIO[0]
    payload = graph(repository)
    objective = "Bound the cache — keep “newest” entries."
    payload["capabilities"][0]["slices"][0]["objective"] = objective
    clone, _ = product(tmp_path, repository, payload)
    (clone / SOURCE).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8-sig")
    plane = clone / "engineering" / "control-plane.json"
    plane.write_text(plane.read_text(encoding="utf-8"), encoding="utf-8-sig")
    run_git(clone, "add", ".")
    run_git(clone, "commit", "-q", "-m", "UTF-8 roadmap")
    head = run_git(clone, "rev-parse", "HEAD")
    report = run_refill(tmp_path, repository, clone, head)
    assert report["requests"], report
    assert not report["direction_required"], report
    compiled = json.loads((tmp_path / "flow-state" / "capability-graphs"
                           / f"{repository.replace('/', '__')}.json").read_text(encoding="utf-8"))
    assert compiled["capabilities"][0]["slices"][0]["objective"] == objective


def test_refill_refuses_invalid_utf8_authority_blob(tmp_path: Path) -> None:
    repository = PORTFOLIO[0]
    clone, _ = product(tmp_path, repository, graph(repository))
    (clone / SOURCE).write_bytes(b'{"invalid": "\xff"}')
    run_git(clone, "add", ".")
    run_git(clone, "commit", "-q", "-m", "invalid UTF-8 roadmap")
    report = run_refill(tmp_path, repository, clone, run_git(clone, "rev-parse", "HEAD"))
    assert not report["requests"]
    assert not report["admitted"]
    assert report["direction_required"][0]["reason"] == "AUTHORITY_FILE_INVALID_UTF8"


def test_a_rerun_is_idempotent_and_an_unchanged_rejected_draft_is_not_rejudged(tmp_path: Path) -> None:
    repository = PORTFOLIO[1]
    clone, head = product(tmp_path, repository, graph(repository))
    run_refill(tmp_path, repository, clone, head)
    request = json.loads(next((tmp_path / "lane" / refill.REQUESTS).glob("*.json")).read_text("utf-8"))
    drafts = tmp_path / "lane" / refill.DRAFTS
    drafts.mkdir()
    (drafts / f"{request['id']}.json").write_text(json.dumps(good_draft(request, level=4)), encoding="utf-8")

    first = run_refill(tmp_path, repository, clone, head)
    again = run_refill(tmp_path, repository, clone, head)

    assert first["blocked"] == [request["id"]] and again["blocked"] == [] and again["rejected"] == []
    ledger = refill.load_store(tmp_path / "lane")["ledger"]
    assert [row["kind"] for row in ledger].count("CAPABILITY_BLOCKER") == 1  # recorded, not reinterpreted
    assert refill.admitted_items(tmp_path / "lane") == []
    assert [row["kind"] for row in ledger].count("GENERATED") == 1


def test_a_corrected_draft_is_judged_again_and_admitted_once(tmp_path: Path) -> None:
    repository = PORTFOLIO[2]
    clone, head = product(tmp_path, repository, graph(repository))
    run_refill(tmp_path, repository, clone, head)
    request = json.loads(next((tmp_path / "lane" / refill.REQUESTS).glob("*.json")).read_text("utf-8"))
    drafts = tmp_path / "lane" / refill.DRAFTS
    drafts.mkdir()
    path = drafts / f"{request['id']}.json"
    path.write_text(json.dumps(good_draft(request, roadmap_ref="wrong")), encoding="utf-8")
    assert run_refill(tmp_path, repository, clone, head)["rejected"] == [request["id"]]

    path.write_text(json.dumps(good_draft(request, base=head)), encoding="utf-8")
    assert run_refill(tmp_path, repository, clone, head)["admitted"] == [request["id"]]
    assert run_refill(tmp_path, repository, clone, head)["admitted"] == []
    assert len(refill.admitted_items(tmp_path / "lane")) == 1


def test_all_six_product_repositories_get_independent_requests_and_dispatchable_items(tmp_path: Path) -> None:
    items = []
    for repository in PORTFOLIO:
        clone, head = product(tmp_path / repository.split("/")[1], repository, graph(repository))
        lane = tmp_path / "lane-all"
        lane.mkdir(exist_ok=True)
        (tmp_path / "state-all").mkdir(exist_ok=True)
        write_profile(tmp_path / "state-all")  # calibrated for this model and hardware
        report = refill.refill_repository(lane, tmp_path / "state-all", repository, clone, head, items=items,
                                          state={}, reserved=set(), max_level=2)
        (request_id,) = report["requests"]
        request = json.loads((lane / refill.REQUESTS / f"{request_id}.json").read_text("utf-8"))
        drafts = lane / refill.DRAFTS
        drafts.mkdir(exist_ok=True)
        (drafts / f"{request_id}.json").write_text(json.dumps(good_draft(
            request, base=head, objective=f"Distinct bounded objective for {repository}.")), encoding="utf-8")
        refill.refill_repository(lane, tmp_path / "state-all", repository, clone, head, items=items, state={},
                                 reserved=set(), max_level=2)
        items = refill.admitted_items(lane)
    lane = tmp_path / "lane-all"

    assert sorted(item["repository"] for item in items) == sorted(PORTFOLIO)
    assert len({item["id"] for item in items}) == 6
    for repository in PORTFOLIO:  # fair progression: the existing per-repository selector serves each independently
        chosen = backlog.next_item(items, {}, repository, max_level=2)
        assert chosen is not None and chosen["repository"] == repository
    assert [row["kind"] for row in refill.load_store(lane)["ledger"]].count("ADMITTED") == 6


@pytest.mark.parametrize("scenario", ["undeclared", "not_authoritative", "wrong_repository", "missing_file"])
def test_missing_or_conflicting_roadmap_authority_is_direction_required_and_never_admits(tmp_path: Path, scenario: str) -> None:
    repository = PORTFOLIO[3]
    payload = graph("jweter/someone-else" if scenario == "wrong_repository" else repository)
    clone, head = product(tmp_path, repository, None if scenario == "missing_file" else payload,
                          declare=scenario != "undeclared")
    if scenario == "not_authoritative":
        plane = {"schema_version": 1, "capability_graph": SOURCE, "authoritative_documents": ["docs/other.md"]}
        (clone / "engineering" / "control-plane.json").write_text(json.dumps(plane), encoding="utf-8")
        run_git(clone, "commit", "-qam", "plane")
        head = run_git(clone, "rev-parse", "HEAD")

    report = run_refill(tmp_path, repository, clone, head)

    assert report["requests"] == [] and report["admitted"] == []
    (row,) = report["direction_required"]
    assert row["question"] and row["reason"]
    assert [e["kind"] for e in refill.load_store(tmp_path / "lane")["ledger"]] == ["DIRECTION_REQUIRED"]
    assert refill.admitted_items(tmp_path / "lane") == []


def test_authority_is_read_at_the_exact_head_not_the_working_tree(tmp_path: Path) -> None:
    repository = PORTFOLIO[4]
    clone, head = product(tmp_path, repository, graph(repository))
    (clone / SOURCE).write_text(json.dumps(graph(repository, state="BLOCKED")), encoding="utf-8")  # dirty edit

    report = run_refill(tmp_path, repository, clone, head)

    assert report["requests"] != [] and report["direction_required"] == []


def test_a_repeated_direction_question_is_logged_once(tmp_path: Path) -> None:
    repository = PORTFOLIO[5]
    clone, head = product(tmp_path, repository, graph(repository, slices=[]))

    run_refill(tmp_path, repository, clone, head)
    run_refill(tmp_path, repository, clone, head)

    assert [e["kind"] for e in refill.load_store(tmp_path / "lane")["ledger"]] == ["DIRECTION_REQUIRED"]


# --- store integrity, reservations, recovery, scheduling ---------------------------------------------------------


def test_tampered_or_colliding_runtime_items_are_never_dispatched(tmp_path: Path) -> None:
    request = request_for()
    good = seeded_item(request)
    no_origin = {k: v for k, v in good.items() if k != "origin"} | {"id": "RM-x"}
    malformed = {**good, "id": "RM-y", "consumer": ""}
    release = {**good, "origin": "owner"}
    lane = tmp_path
    refill.store_path(lane).write_text(json.dumps({"items": [good, no_origin, malformed, "junk"]}), encoding="utf-8")

    assert [i["id"] for i in refill.admitted_items(lane)] == [good["id"]]
    assert refill.admitted_items(lane, existing=[release]) == []  # the release backlog wins an id collision


def test_a_crash_inside_a_store_update_leaves_the_last_whole_file(tmp_path: Path) -> None:
    def add(store: dict) -> None:
        store["ledger"].append({"kind": "ONE"})

    refill._mutate(tmp_path, add)

    def crash(store: dict) -> None:
        store["ledger"].append({"kind": "TWO"})
        raise RuntimeError("power loss")

    with pytest.raises(RuntimeError):
        refill._mutate(tmp_path, crash)

    assert [row["kind"] for row in refill.load_store(tmp_path)["ledger"]] == ["ONE"]
    refill._mutate(tmp_path, add)  # the lock was released, so the restarted engine can continue
    assert [row["kind"] for row in refill.load_store(tmp_path)["ledger"]] == ["ONE", "ONE"]


def test_a_corrupt_store_reads_as_empty_rather_than_blocking_the_lane(tmp_path: Path) -> None:
    refill.store_path(tmp_path).write_text("{not json", encoding="utf-8")

    assert refill.load_store(tmp_path)["items"] == [] and refill.admitted_items(tmp_path) == []


def test_the_ledger_is_bounded(tmp_path: Path) -> None:
    for number in range(refill.LEDGER_LIMIT + 40):
        refill._mutate(tmp_path, lambda store, n=number: refill._log(store, "GENERATED", "r", str(n), {}))

    ledger = refill.load_store(tmp_path)["ledger"]
    assert len(ledger) == refill.LEDGER_LIMIT and ledger[-1]["id"] == str(refill.LEDGER_LIMIT + 39)


def test_authority_is_rechecked_on_an_interval_or_when_a_draft_waits(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    assert refill.due(tmp_path, PORTFOLIO[0], now=now)
    refill._mutate(tmp_path, lambda store: store["checked"].update({PORTFOLIO[0]: {"at": now.isoformat(), "head": HEAD}}))
    assert not refill.due(tmp_path, PORTFOLIO[0], now=now + timedelta(minutes=5))
    assert refill.due(tmp_path, PORTFOLIO[0], now=now + timedelta(seconds=refill.CHECK_INTERVAL_SECONDS + 1))
    drafts = tmp_path / refill.DRAFTS
    drafts.mkdir()
    (drafts / (refill.id_prefix(PORTFOLIO[0]) + "anything.json")).write_text("{}", encoding="utf-8")
    assert refill.due(tmp_path, PORTFOLIO[0], now=now + timedelta(minutes=5))
    assert refill.due(tmp_path, PORTFOLIO[1], now=now)  # never checked
    refill._mutate(tmp_path, lambda store: store["checked"].update({PORTFOLIO[1]: {"at": now.isoformat(), "head": HEAD}}))
    assert not refill.due(tmp_path, PORTFOLIO[1], now=now + timedelta(minutes=5))  # a draft for another repo is irrelevant


def test_the_open_publication_reservation_blocks_admission_end_to_end(tmp_path: Path) -> None:
    repository = PORTFOLIO[0]
    clone, head = product(tmp_path, repository, graph(repository))
    run_refill(tmp_path, repository, clone, head)
    request = json.loads(next((tmp_path / "lane" / refill.REQUESTS).glob("*.json")).read_text("utf-8"))
    drafts = tmp_path / "lane" / refill.DRAFTS
    drafts.mkdir()
    (drafts / f"{request['id']}.json").write_text(json.dumps(good_draft(request, base=head)), encoding="utf-8")

    report = run_refill(tmp_path, repository, clone, head, reserved={"pkg/core.py"})

    assert report["rejected"] == [request["id"]] and refill.admitted_items(tmp_path / "lane") == []
    assert "FILE_RESERVED_BY_OPEN_WORK" in refill.load_store(tmp_path / "lane")["ledger"][-1]["detail"]["problems"]


def test_the_owner_policy_enables_refill_and_the_module_grants_no_authority() -> None:
    policy = json.loads((Path(__file__).resolve().parents[1] / "engineering" / "iron-god-commissioning.json")
                        .read_text(encoding="utf-8"))["portfolio_rotation"]
    assert policy["roadmap_refill"] is True and policy["planning"] == "backlog"
    source = (Path(refill.__file__)).read_text(encoding="utf-8")
    for forbidden in ("owner_control", "Enable-ScheduledTask", "gh pr merge", "git push", "branch -D"):
        assert forbidden not in source


def test_drafts_are_not_mutated_by_admission() -> None:
    request = request_for()
    draft = good_draft(request)
    before = copy.deepcopy(draft)

    refill.stamp(draft, request, SOURCE)
    problems(draft, request)

    assert draft == before


# --- review findings on #595: revision duplicates and capability identity ------------------------------------


FAILED = {"attempts": 1, "outcome": "FAIL: canonical preflight failed"}


def failed_chain(count: int = 1) -> tuple[list[dict], dict]:
    """The first request's item plus (count - 1) admitted revisions, every one failed."""
    first = request_for()
    items, state = [seeded_item(first)], {"items": {}}
    state["items"][items[0]["id"]] = dict(FAILED)
    for number in range(1, count):
        derived = derive_routed(PORTFOLIO[0], HEAD, graph(PORTFOLIO[0]), SOURCE, items=items, state=state)
        (request,) = derived["requests"]
        assert request["id"] == f"{first['id']}-r{number}"
        revision = seeded_item(request)
        items.append(revision)
        state["items"][revision["id"]] = dict(FAILED)
    return items, state


def test_slice_ids_include_the_capability_and_survive_sanitization_and_truncation() -> None:
    repository = PORTFOLIO[0]
    ids = {
        refill.item_id(repository, "cap-a", "s1"), refill.item_id(repository, "cap-b", "s1"),
        refill.item_id(repository, "cap a", "s1"), refill.item_id(repository, "cap-a", "s 1"),
        refill.item_id(repository, "x" * 90, "s1"), refill.item_id(repository, "x" * 90 + "y", "s1"),
        refill.item_id(PORTFOLIO[1], "cap-a", "s1")}

    assert len(ids) == 7  # same slice id under another capability, odd characters, long names: all distinct
    assert refill.item_id(repository, "cap-a", "s1") == refill.item_id(repository, "cap-a", "s1")  # and stable
    assert all(len(i) <= 90 and i.startswith(refill.id_prefix(repository)) or i.startswith(refill.id_prefix(PORTFOLIO[1]))
               for i in ids)


def test_a_second_capability_reusing_a_slice_id_does_not_inherit_the_first_ones_completion() -> None:
    first = request_for()  # cap-cache / s1
    merged = seeded_item(first)
    payload = graph(PORTFOLIO[0], state="VERIFIED_COMPLETE")
    payload["capabilities"][0]["verification"] = ["pytest"]
    payload["capabilities"].append({
        "id": "cap-next", "capability": "Next outcome", "state": "PLANNED", "depends_on": ["cap-cache"],
        "completion_evidence": ["docs/ROADMAP.md next"],
        "slices": [{"id": "s1", "state": "PLANNED", "objective": "Different work under the same local slice id.",
                    "acceptance": ["it works"], "allowed_paths": ["pkg/**"]}]})
    payload["roadmap"] = ["cap-next"]

    derived = derive_routed(PORTFOLIO[0], HEAD, payload, SOURCE, items=[merged],
                            state={"items": {merged["id"]: {"attempts": 1, "outcome": "MERGED"}}})

    (request,) = derived["requests"]
    assert request["capability"] == "cap-next" and request["id"] != merged["id"]
    assert derived["skipped"] == []  # not silently treated as DONE


def test_a_corrected_draft_for_failed_work_is_admitted_even_with_the_same_objective_and_target() -> None:
    items, state = failed_chain()
    derived = derive_routed(PORTFOLIO[0], HEAD, graph(PORTFOLIO[0]), SOURCE, items=items, state=state)
    (request,) = derived["requests"]
    same = good_draft(request)  # identical objective and direct target as the failed predecessor
    reworded = good_draft(request, objective="A corrected wording aimed at the same named unit.")

    assert request["prior_failures"][0]["id"] == items[0]["id"]
    assert problems(same, request, items=items) == []
    assert problems(reworded, request, items=items) == []


def test_every_failed_predecessor_is_exempt_but_unrelated_and_active_work_still_counts() -> None:
    items, state = failed_chain(count=3)
    derived = derive_routed(PORTFOLIO[0], HEAD, graph(PORTFOLIO[0]), SOURCE, items=items, state=state)
    (request,) = derived["requests"]
    assert request["id"].endswith("-r3") and len(request["prior_failures"]) == 3
    assert problems(good_draft(request), request, items=items) == []

    unrelated = {**seeded_item(request_for()), "id": "OWNER-ITEM", "status": "approved"}
    assert "DUPLICATE_OBJECTIVE" in problems(good_draft(request), request, items=[*items, unrelated])
    other_target = {**unrelated, "objective": "Something else entirely."}
    assert "DUPLICATE_TARGET" in problems(good_draft(request), request, items=[*items, other_target])


def test_the_re_authoring_path_end_to_end_admits_the_revision_once(tmp_path: Path) -> None:
    repository = PORTFOLIO[0]
    clone, head = product(tmp_path, repository, graph(repository))
    failed_request = derive_routed(repository, head, graph(repository), SOURCE, items=[], state={})["requests"][0]
    failed = refill.stamp(good_draft(failed_request, base=head), failed_request, SOURCE)
    state = {"items": {failed["id"]: dict(FAILED)}}
    first = run_refill(tmp_path, repository, clone, head, items=[failed], state=state)
    (request_id,) = first["requests"]
    assert request_id == failed["id"] + "-r1"
    request = json.loads((tmp_path / "lane" / refill.REQUESTS / f"{request_id}.json").read_text("utf-8"))
    drafts = tmp_path / "lane" / refill.DRAFTS
    drafts.mkdir()
    (drafts / f"{request_id}.json").write_text(json.dumps(good_draft(request, base=head)), encoding="utf-8")

    second = run_refill(tmp_path, repository, clone, head, items=[failed], state=state)

    assert second["admitted"] == [request_id] and second["rejected"] == []
    (admitted,) = refill.admitted_items(tmp_path / "lane", existing=[failed])
    assert admitted["id"] == request_id
    again = run_refill(tmp_path, repository, clone, head, items=[failed, admitted], state=state)
    assert again["requests"] == []  # the revision is now pending; nothing is re-requested


# --- builder routing: who may take a request (measured capability, never assumption) --------------------------


def tempdir() -> Path:
    import tempfile

    return Path(tempfile.mkdtemp(prefix="route-"))


def test_a_declared_level_inside_the_measured_profile_routes_to_the_local_builder() -> None:
    request = {**request_for(), "capability_level": 2}

    result = refill.route(request, profile=write_profile(tempdir()), max_level=2)

    assert result["builder"] == refill.LOCAL and result["reason"] == "WITHIN_MEASURED_LOCAL_CAPABILITY"


@pytest.mark.parametrize("level,reason", [
    (None, "SLICE_CAPABILITY_LEVEL_UNDECLARED"),
    (3, "LEVEL_BEYOND_PRODUCT_LANE"),
    (5, "SLICE_EXCEEDS_CALIBRATED_CAPABILITY"),
])
def test_unproven_or_over_level_work_goes_to_a_stronger_builder_never_the_local_one(level, reason) -> None:
    request = {**request_for(), "capability_level": level}

    result = refill.route(request, profile=write_profile(tempdir()), max_level=2)

    assert result["builder"] == refill.CAPABLE and result["reason"] == reason


def test_the_lane_development_level_caps_local_work_below_the_calibrated_level() -> None:
    request = {**request_for(), "capability_level": 2}

    assert refill.route(request, profile=write_profile(tempdir()), max_level=1)["builder"] == refill.CAPABLE


@pytest.mark.parametrize("profile,reason", [
    (None, "CALIBRATION_REQUIRED"),
    ({"model": "ollama/other-model"}, "CALIBRATION_STALE_MODEL"),
    ({"hardware": {"cpu": "different"}}, "CALIBRATION_STALE_HARDWARE"),
])
def test_a_missing_or_stale_calibration_is_not_evidence_of_local_capability(profile, reason) -> None:
    request = {**request_for(), "capability_level": 1}
    loaded = None if profile is None else write_profile(tempdir(), **profile)

    result = refill.route(request, profile=loaded, max_level=2)

    assert result["builder"] == refill.CAPABLE and result["reason"] == reason


def test_a_repository_the_local_lane_cannot_build_routes_to_the_stronger_builder() -> None:
    """Owner 2026-11-03: include Everward (no Python package) - the stronger builder is for what the local lane cannot do."""
    request = {**request_for(), "capability_level": 1}

    result = refill.route(request, profile=write_profile(tempdir()), max_level=2,
                          unsupported="NO_PYTHON_PACKAGE_FOR_LOCAL_BUILDER")

    assert result["builder"] == refill.CAPABLE and result["reason"] == "NO_PYTHON_PACKAGE_FOR_LOCAL_BUILDER"
    assert refill.route(request, profile=write_profile(tempdir()), max_level=2, unsupported="REPO_UNREADABLE")[
        "builder"] == refill.NONE  # any other reason nobody can build stays unassigned


def test_the_declared_capability_level_travels_into_the_request() -> None:
    assert request_for()["capability_level"] == 1


def level_graph(repository: str, level: int | None) -> dict:
    payload = graph(repository)
    row = payload["capabilities"][0]["slices"][0]
    if level is None:
        row.pop("capability_level")
    else:
        row["capability_level"] = level
    return payload


def test_a_beyond_capability_slice_is_recorded_once_as_a_blocker_and_is_never_simplified(tmp_path: Path) -> None:
    repository = PORTFOLIO[0]
    clone, head = product(tmp_path, repository, level_graph(repository, 4))

    first = run_refill(tmp_path, repository, clone, head)
    run_refill(tmp_path, repository, clone, head)

    (request_id,) = first["requests"]
    assert first["routed"][refill.CAPABLE] == [request_id] and first["routed"][refill.LOCAL] == []
    request = json.loads((tmp_path / "lane" / refill.REQUESTS / f"{request_id}.json").read_text("utf-8"))
    assert request["route"]["builder"] == refill.CAPABLE and request["capability_level"] == 4
    assert request["objective"] == "Bound the cache by entry count."  # the objective is carried verbatim
    ledger = refill.load_store(tmp_path / "lane")["ledger"]
    blockers = [e for e in ledger if e["kind"] == "CAPABILITY_BLOCKER"]
    assert len(blockers) == 1 and blockers[0]["detail"]["builder_needed"] == refill.CAPABLE
    assert refill.admitted_items(tmp_path / "lane") == []


def test_an_unsupported_repository_is_a_blocker_while_other_repositories_keep_getting_requests(tmp_path: Path) -> None:
    lane, state = tmp_path / "lane", tmp_path / "flow-state"
    lane.mkdir()
    state.mkdir()
    write_profile(state)
    results = {}
    for repository, reason in ((PORTFOLIO[4], "NO_PYTHON_PACKAGE_FOR_LOCAL_BUILDER"), (PORTFOLIO[5], None)):
        clone, head = product(tmp_path / repository.split("/")[1], repository, graph(repository))
        results[repository] = refill.refill_repository(
            lane, state, repository, clone, head, items=[], state={}, reserved=set(), max_level=2,
            unsupported=lambda _clone, _head, reason=reason: reason)

    assert results[PORTFOLIO[4]]["routed"][refill.CAPABLE] and not results[PORTFOLIO[4]]["routed"][refill.LOCAL]
    assert results[PORTFOLIO[5]]["routed"][refill.LOCAL]
    kinds = {(e["repository"], e["kind"]) for e in refill.load_store(lane)["ledger"]}
    assert (PORTFOLIO[4], "CAPABILITY_BLOCKER") in kinds and (PORTFOLIO[5], "CAPABILITY_BLOCKER") not in kinds


def test_an_unreadable_repository_tree_is_a_blocker_not_a_crash(tmp_path: Path) -> None:
    repository = PORTFOLIO[2]
    clone, head = product(tmp_path, repository, graph(repository))

    def boom(_clone: Path, _head: str) -> str | None:
        raise OSError("tree unreadable")

    report = run_refill(tmp_path, repository, clone, head, unsupported=boom)

    assert report["routed"][refill.NONE]
    assert "REPOSITORY_UNREADABLE" in json.dumps(refill.load_store(tmp_path / "lane")["ledger"])


# --- review P1 on #603: admission must enforce the route and the declared level -------------------------------


def test_a_valid_looking_draft_for_a_capable_routed_request_is_not_admitted_to_the_local_queue(tmp_path: Path) -> None:
    """The reviewer's reproduction: level-4 slice, profile capped at 3, a level-2 draft supplied for it."""
    repository = PORTFOLIO[0]
    clone, head = product(tmp_path, repository, level_graph(repository, 4))
    first = run_refill(tmp_path, repository, clone, head)
    (request_id,) = first["requests"]
    assert first["routed"][refill.CAPABLE] == [request_id]
    request = json.loads((tmp_path / "lane" / refill.REQUESTS / f"{request_id}.json").read_text("utf-8"))
    drafts = tmp_path / "lane" / refill.DRAFTS
    drafts.mkdir()
    (drafts / f"{request_id}.json").write_text(json.dumps(good_draft(request, base=head, level=2)), encoding="utf-8")

    second = run_refill(tmp_path, repository, clone, head)

    assert second["admitted"] == [] and second["rejected"] == [request_id]
    assert refill.admitted_items(tmp_path / "lane") == []
    assert backlog.next_item(refill.admitted_items(tmp_path / "lane"), {}, repository, max_level=2) is None
    detail = refill.load_store(tmp_path / "lane")["ledger"][-1]["detail"]["problems"]
    assert "REQUEST_NOT_ROUTED_TO_LOCAL_BUILDER" in detail and "DRAFT_UNDERSTATES_DECLARED_LEVEL" in detail


def test_a_draft_may_not_understate_the_slices_declared_level() -> None:
    request = {**request_for(), "capability_level": 2}
    request["route"] = {"builder": refill.LOCAL}

    assert "DRAFT_UNDERSTATES_DECLARED_LEVEL" in problems(good_draft(request, level=1), request)
    assert problems(good_draft(request, level=2), request) == []


def test_a_request_without_a_route_fails_closed() -> None:
    request = request_for()
    request.pop("route")

    assert "REQUEST_NOT_ROUTED_TO_LOCAL_BUILDER" in problems(good_draft(request), request)
    request["route"] = {"builder": refill.NONE}
    assert "REQUEST_NOT_ROUTED_TO_LOCAL_BUILDER" in problems(good_draft(request), request)


def test_an_admitted_item_records_the_declared_level_and_route_and_a_restart_rechecks_them(tmp_path: Path) -> None:
    request = {**request_for(), "capability_level": 2, "route": {"builder": refill.LOCAL}}
    item = refill.stamp(good_draft(request), request, SOURCE)
    assert item["authorization"]["declared_capability_level"] == 2 and item["authorization"]["route"] == refill.LOCAL

    understated = {**item, "id": "RM-low", "level": 1}
    legacy = {**item, "id": "RM-old", "authorization": {k: v for k, v in item["authorization"].items()
                                                       if k != "declared_capability_level"}}
    refill.store_path(tmp_path).write_text(json.dumps({"items": [item, understated, legacy]}), encoding="utf-8")

    assert [i["id"] for i in refill.admitted_items(tmp_path)] == [item["id"]]


def test_a_request_with_a_live_capable_dispatch_is_pending_not_requested_again() -> None:
    first = request_for()
    derived = refill.derive(PORTFOLIO[0], HEAD, graph(PORTFOLIO[0]), SOURCE, items=[], state={},
                            external_pending=frozenset({first["id"]}))

    assert derived["requests"] == [] and derived["skipped"][0]["reason"] == "PENDING_CAPABLE_BUILDER"


def test_the_refill_report_hands_only_capable_routed_requests_to_the_adapter(tmp_path: Path) -> None:
    repository = PORTFOLIO[0]
    clone, head = product(tmp_path, repository, level_graph(repository, 4))

    report = run_refill(tmp_path, repository, clone, head)

    assert [r["id"] for r in report["capable_requests"]] == report["requests"]
    assert report["capable_requests"][0]["route"]["builder"] == refill.CAPABLE
    clone2, head2 = product(tmp_path / "local", PORTFOLIO[1], level_graph(PORTFOLIO[1], 1))
    local = refill.refill_repository(tmp_path / "lane", tmp_path / "flow-state", PORTFOLIO[1], clone2, head2, items=[],
                                     state={}, reserved=set(), max_level=2)
    assert local["capable_requests"] == [] and local["routed"][refill.LOCAL]


def test_log_event_appends_to_the_same_bounded_ledger(tmp_path: Path) -> None:
    refill.log_event(tmp_path, "CAPABLE_DISPATCHED", PORTFOLIO[0], "RM-x", {"reason": "DISPATCHED"})

    (row,) = refill.load_store(tmp_path)["ledger"]
    assert row["kind"] == "CAPABLE_DISPATCHED" and row["id"] == "RM-x"


def test_the_first_ledger_write_creates_a_missing_lane_directory(tmp_path: Path) -> None:
    fresh = tmp_path / "does" / "not" / "exist"

    refill.log_event(fresh, "GENERATED", PORTFOLIO[0], "RM-z", {})

    assert refill.load_store(fresh)["ledger"][0]["id"] == "RM-z"


# --- review P1s on #605 --------------------------------------------------------------------------------------


def test_capable_requests_carry_the_open_pull_request_reservations_that_overlap_their_scope(tmp_path: Path) -> None:
    repository = PORTFOLIO[0]
    clone, head = product(tmp_path, repository, level_graph(repository, 4))

    report = run_refill(tmp_path, repository, clone, head, reserved={"pkg/core.py", "docs/elsewhere.md"})

    (request,) = report["capable_requests"]
    assert request["reserved_conflicts"] == ["pkg/core.py"]  # docs/elsewhere.md is outside the slice's allowed paths


def test_a_merged_capable_builder_pull_request_completes_the_slice() -> None:
    first = request_for()

    derived = derive_routed(PORTFOLIO[0], HEAD, graph(PORTFOLIO[0]), SOURCE, items=[], state={},
                            external_done=frozenset({first["id"]}))

    # the only slice is complete, so nothing is left to request and the roadmap asks what comes next
    assert derived["requests"] == [] and derived["direction_required"][0]["reason"] == "NO_EXECUTABLE_SLICE"


# --- continuation: a merged slice unlocks its dependents without waiting for a graph update ----------------------


def two_slices() -> list[dict]:
    return [{"id": "s1", "state": "PLANNED", "capability_level": 1, "objective": "First step.", "acceptance": ["a"],
             "allowed_paths": ["pkg/**", "tests/**"]},
            {"id": "s2", "state": "PLANNED", "capability_level": 1, "objective": "Second step.", "acceptance": ["b"],
             "allowed_paths": ["pkg/**", "tests/**"], "depends_on": ["s1"]}]


def first_item_of(payload: dict) -> dict:
    (request,) = refill.derive(PORTFOLIO[0], HEAD, payload, SOURCE, items=[], state={})["requests"]
    return seeded_item(request)


def test_a_slice_merged_through_the_lane_unlocks_the_next_dependent_slice() -> None:
    payload = graph(PORTFOLIO[0], slices=two_slices())
    merged = first_item_of(payload)
    state = {"items": {merged["id"]: {"attempts": 1, "outcome": "MERGED", "packet_id": "PRODUCT-X-1"}}}

    derived = refill.derive(PORTFOLIO[0], HEAD, payload, SOURCE, items=[merged], state=state)

    (request,) = derived["requests"]
    assert request["slice"] == "s2" and request["id"] != merged["id"]
    assert payload["capabilities"][0]["slices"][0]["state"] == "PLANNED"  # the input graph is never mutated


@pytest.mark.parametrize("outcome", ["FAIL: canonical preflight failed", "DISPATCHED", "BLOCKED_CONFLICT: open pull request"])
def test_only_a_merged_outcome_unlocks_dependents(outcome: str) -> None:
    payload = graph(PORTFOLIO[0], slices=two_slices())
    item = first_item_of(payload)
    state = {"items": {item["id"]: {"attempts": 1, "outcome": outcome}}}

    derived = refill.derive(PORTFOLIO[0], HEAD, payload, SOURCE, items=[item], state=state)

    assert all(request["slice"] != "s2" for request in derived["requests"])


def test_when_every_slice_is_merged_the_capability_asks_for_direction_instead_of_claiming_completion() -> None:
    payload = graph(PORTFOLIO[0], slices=two_slices()[:1])
    merged = first_item_of(payload)
    state = {"items": {merged["id"]: {"attempts": 1, "outcome": "MERGED"}}}

    derived = refill.derive(PORTFOLIO[0], HEAD, payload, SOURCE, items=[merged], state=state)

    assert derived["requests"] == []
    assert derived["direction_required"][0]["reason"] == "NO_EXECUTABLE_SLICE"
    assert payload["capabilities"][0]["state"] == "PLANNED"  # completion needs evidence, not just merged slices


def test_the_whole_chain_advances_slice_by_slice_with_restart_in_between(tmp_path: Path) -> None:
    repository = PORTFOLIO[0]
    payload = graph(repository, slices=two_slices())
    clone, head = product(tmp_path, repository, payload)
    first = run_refill(tmp_path, repository, clone, head)
    (first_id,) = first["requests"]
    request = json.loads((tmp_path / "lane" / refill.REQUESTS / f"{first_id}.json").read_text("utf-8"))
    drafts = tmp_path / "lane" / refill.DRAFTS
    drafts.mkdir()
    (drafts / f"{first_id}.json").write_text(json.dumps(good_draft(request, base=head)), encoding="utf-8")
    run_refill(tmp_path, repository, clone, head)
    (admitted,) = refill.admitted_items(tmp_path / "lane")
    state = {"items": {admitted["id"]: {"attempts": 1, "outcome": "MERGED"}}}

    # a restarted engine reloads only durable files: store + backlog state
    again = run_refill(tmp_path, repository, clone, head, items=[admitted], state=state)

    (second_id,) = again["requests"]
    assert second_id != first_id and again["skipped"] == [] and first["skipped"] == []


def test_a_merged_capable_builder_pull_request_unlocks_the_next_dependent_slice() -> None:
    payload = graph(PORTFOLIO[0], slices=two_slices())
    (first,) = [r for r in derive_routed(PORTFOLIO[0], HEAD, payload, SOURCE, items=[], state={})["requests"]]

    derived = derive_routed(PORTFOLIO[0], HEAD, payload, SOURCE, items=[], state={},
                            external_done=frozenset({first["id"]}))

    (request,) = derived["requests"]
    assert request["slice"] == "s2" and request["id"] != first["id"]
    assert payload["capabilities"][0]["slices"][0]["state"] == "PLANNED"  # the input graph is untouched


@pytest.mark.parametrize("suffix", ["", "-r1", "-cap"])
def test_delivered_slice_supersedes_failed_local_history(suffix: str) -> None:
    payload = graph(PORTFOLIO[0], slices=two_slices())
    item = first_item_of(payload)
    ident = item["id"]
    state = {"items": {ident: {"attempts": 3, "outcome": "FAIL: SLICE_TESTS_FAILED"}}}
    original_state = copy.deepcopy(state)
    delivered = frozenset({ident + suffix})

    projected = refill.with_lane_progress(PORTFOLIO[0], payload, [item], state, delivered)
    row = projected["capabilities"][0]["slices"][0]
    assert row["state"] == "VERIFIED_COMPLETE"
    assert row["verification"] == [f"capable-builder pull request for {ident + suffix} merged on GitHub"]
    derived = refill.derive(PORTFOLIO[0], HEAD, payload, SOURCE, items=[item], state=state,
                            external_done=delivered)
    assert [request["slice"] for request in derived["requests"]] == ["s2"]
    assert state == original_state
    assert payload["capabilities"][0]["slices"][0]["state"] == "PLANNED"


@pytest.mark.parametrize("suffix", ["-report", "-r1-other", "-r0"])
def test_delivered_prefix_lookalike_cannot_unlock_dependency(suffix: str) -> None:
    payload = graph(PORTFOLIO[0], slices=two_slices())
    item = first_item_of(payload)
    for items in ([], [item]):
        derived = refill.derive(PORTFOLIO[0], HEAD, payload, SOURCE, items=items, state={},
                                external_done=frozenset({item["id"] + suffix}))
        assert all(request["slice"] != "s2" for request in derived["requests"])


@pytest.mark.parametrize("slices", [None, "oops", {"id": "s1"}, 7])
def test_a_non_list_slice_collection_keeps_its_direction_request_instead_of_crashing(slices) -> None:
    """Review P2 on #606: the overlay raised TypeError on `"slices": null` before the compiler could answer."""
    payload = graph(PORTFOLIO[0], slices=slices)

    derived = derive_routed(PORTFOLIO[0], HEAD, payload, SOURCE, items=[], state={})

    assert derived["requests"] == [] and derived["direction_required"][0]["reason"] == "EXECUTION_SLICE_REQUIRED"


# --- exhausted unsuccessful outcomes other than FAIL (VoiceStudio S2, 2026-11-02) ---------------------------------------

S2_OUTCOME = "REVIEW_REQUIRED: CHANGES_OUTSIDE_PLAN: singing_project.py"


def _status(outcome: str, attempts: int, *, chain: int = 1, direct: bool = False, status: str = "approved"):
    base = refill.item_id(PORTFOLIO[0], "cap-a", "s1")
    items = [{"id": base if n == 0 else f"{base}-r{n}", "status": status, **({"direct": {"x": 1}} if direct else {})}
             for n in range(chain)]
    return refill._slice_status(base, items, {"items": {items[-1]["id"]: {"attempts": attempts, "outcome": outcome}}}), base


def test_an_item_that_spent_every_attempt_on_review_required_is_re_authored_not_left_pending() -> None:
    (status, ident), base = _status(S2_OUTCOME, 3)

    assert (status, ident) == ("FAILED", base + "-r1")


@pytest.mark.parametrize("outcome,attempts,direct,expected", [
    (S2_OUTCOME, 2, False, "PENDING"),  # an attempt is left: the existing retry handles it
    ("ENVIRONMENT_FAILURE: AGENT_FAILED", 3, False, "PENDING"),  # the plan was not at fault
    ("DISPATCHED", 3, False, "PENDING"),  # still running
    ("BLOCKED_CONFLICT: open pull request on a.py", 3, False, "PENDING"),  # waiting, not failed
    ("ACCEPTED_LOCAL", 3, False, "PENDING"),
    ("", 3, False, "PENDING"),
    ("FAIL: canonical preflight failed", 3, False, "FAILED"),  # unchanged behaviour
    (S2_OUTCOME, 1, True, "FAILED"),  # a directed edit has a single attempt
    ("DIRECTED_REPLY_REJECTED", 1, True, "PENDING"),  # unknown vocabulary is never guessed into a revision
])
def test_only_exhausted_fail_and_review_required_outcomes_trigger_a_revision(outcome, attempts, direct, expected) -> None:
    (status, _ident), _base = _status(outcome, attempts, direct=direct)

    assert status == expected


def test_a_slice_is_re_authored_a_bounded_number_of_times_and_then_waits_for_the_owner() -> None:
    (status, ident), base = _status(S2_OUTCOME, 3, chain=refill.MAX_ITEMS_PER_SLICE - 1)
    assert (status, ident) == ("FAILED", f"{base}-r{refill.MAX_ITEMS_PER_SLICE - 1}")

    (stopped, last), base = _status(S2_OUTCOME, 3, chain=refill.MAX_ITEMS_PER_SLICE)
    assert (stopped, last) == ("EXHAUSTED", f"{base}-r{refill.MAX_ITEMS_PER_SLICE - 1}")


def test_exhausted_revision_chain_requests_one_stable_owner_decision_without_restarting(tmp_path: Path) -> None:
    repository = PORTFOLIO[0]
    base = refill.item_id(repository, "cap-cache", "s1")
    items = [
        {"id": base if n == 0 else f"{base}-r{n}", "status": "approved"}
        for n in range(refill.MAX_ITEMS_PER_SLICE)
    ]
    state = {"items": {
        item["id"]: {"attempts": backlog.MAX_ITEM_ATTEMPTS,
                     "outcome": "REVIEW_REQUIRED: private diagnostic text"}
        for item in items
    }}
    before = copy.deepcopy(state)

    first = derive_routed(repository, HEAD, graph(repository), SOURCE, items=items, state=state)
    repeated = derive_routed(repository, HEAD, graph(repository), SOURCE, items=items, state=state)

    assert first == repeated and state == before
    assert first["requests"] == [] and first["skipped"] == []
    (decision,) = first["direction_required"]
    assert decision["reason"] == "REAUTHOR_LIMIT_REACHED"
    assert decision["id"] == items[-1]["id"] and decision["slice"] == "s1"
    assert len(decision["evidence"]) == refill.MAX_ITEMS_PER_SLICE
    assert all("REVIEW_REQUIRED" in entry and "private diagnostic text" not in entry
               for entry in decision["evidence"])
    assert "retired" in decision["question"]

    clone, head = product(tmp_path, repository, graph(repository))
    first_run = run_refill(tmp_path, repository, clone, head, items=items, state=state)
    second_run = run_refill(tmp_path, repository, clone, head, items=items, state=state)
    # The owner is not asked while a stronger builder has not tried: the slice is escalated, identically on every pass.
    escalation = base + refill.ESCALATION_SUFFIX
    assert first_run["requests"] == second_run["requests"] == [escalation]
    assert first_run["direction_required"] == second_run["direction_required"] == []
    assert "DIRECTION_REQUIRED" not in [event["kind"] for event in refill.load_store(tmp_path / "lane")["ledger"]]

    # Both builders spent their attempts: now (and only now) the owner decision is recorded, once.
    dispatches = tmp_path / "lane" / "capable-dispatches"
    dispatches.mkdir()
    for attempt in range(2):
        (dispatches / f"d{attempt}.json").write_text(json.dumps({"task_key": f"{escalation}#a{attempt}", "status": "FAILED",
                                                                  "repository": repository, "started_at": 1.0}), encoding="utf-8")
    third_run = run_refill(tmp_path, repository, clone, head, items=items, state=state)
    fourth_run = run_refill(tmp_path, repository, clone, head, items=items, state=state)
    assert third_run["requests"] == fourth_run["requests"] == []
    assert third_run["direction_required"] == fourth_run["direction_required"] and third_run["direction_required"]
    events = [event for event in refill.load_store(tmp_path / "lane")["ledger"] if event["kind"] == "DIRECTION_REQUIRED"]
    assert len(events) == 1 and events[0]["detail"]["reason"] == "REAUTHOR_LIMIT_REACHED"

    state["items"][items[-1]["id"]]["attempts"] = backlog.MAX_ITEM_ATTEMPTS - 1
    pending = derive_routed(repository, HEAD, graph(repository), SOURCE, items=items, state=state)
    assert pending["direction_required"] == [] and pending["requests"] == []
    assert pending["skipped"][0]["reason"] == "PENDING"


def test_the_s2_state_yields_a_revised_request_that_carries_the_failure_history_and_resets_nothing() -> None:
    first = request_for()
    items = [seeded_item(first)]
    state = {"items": {items[0]["id"]: {"attempts": 3, "outcome": S2_OUTCOME, "packets": ["p1", "p2", "p3"]}}}
    before = copy.deepcopy(state)

    derived = derive_routed(PORTFOLIO[0], HEAD, graph(PORTFOLIO[0]), SOURCE, items=items, state=state)

    (request,) = derived["requests"]
    assert request["id"] == first["id"] + "-r1"
    assert request["prior_failures"] == [{"id": first["id"], "outcome": S2_OUTCOME, "attempts": 3}]
    assert state == before  # the failed item's attempts, packets and outcome are evidence and are never reset


def test_an_item_blocked_by_a_repeated_failed_source_is_re_authored_not_left_pending() -> None:
    """VoiceStudio S2-r1 (2026-11-03): two identical failures stop dispatch at 2 of 3 attempts, which stayed PENDING."""
    base = "RM-x-s-1"
    items = [{"id": base, "status": "approved", "build": {"function_name": "f"}}]
    same = {"failed_source_by_packet": {"p1": "abc", "p2": "abc"}}
    row = {"attempts": 2, "outcome": "FAIL: SLICE_TESTS_FAILED", **same}

    assert refill._slice_status(base, items, {"items": {base: row}}) == ("FAILED", base + "-r1")
    # the cached flag is ignored, exactly as the dispatcher ignores it (review P2 on #628)
    flag_only = {**row, "failed_source_by_packet": {"p1": "abc"}, "repeated_failed_source": True}
    assert refill._slice_status(base, items, {"items": {base: flag_only}})[0] == "PENDING"
    distinct = {**row, "failed_source_by_packet": {"p1": "abc", "p2": "def"}, "repeated_failed_source": False}
    assert refill._slice_status(base, items, {"items": {base: distinct}})[0] == "PENDING"  # an attempt is left
    env = {**row, "outcome": "ENVIRONMENT_FAILURE: X"}
    assert refill._slice_status(base, items, {"items": {base: env}})[0] == "PENDING"  # not the plan's fault


# ---- local lookahead: the free local builder is not starved by a head-of-line slice only a stronger builder can take ----------

BIG = {"id": "big", "state": "PLANNED", "capability_level": 3, "objective": "A large slice above the local builder.",
       "acceptance": ["it is done"], "allowed_paths": ["pkg/**", "tests/**"], "forbidden_paths": ["pkg/secret/**"]}
SMALL_EXAMPLES = [{"call": "{fn}(1.5)", "expected": 1500, "why": "1.5 seconds is 1500 milliseconds"},
                  {"call": "{fn}(0.0)", "expected": 0, "why": "zero stays zero"}]


def small_slice(slice_id: str = "small") -> dict:
    return {"id": slice_id, "state": "PLANNED", "capability_level": 1, "objective": "Add one pure helper.",
            "acceptance": ["the helper matches the examples"], "acceptance_examples": SMALL_EXAMPLES,
            "allowed_paths": ["pkg/**", "tests/**"], "forbidden_paths": ["pkg/secret/**"]}


def capability(cap_id: str, slice_row: dict, *, depends_on: tuple[str, ...] = ()) -> dict:
    return {"id": cap_id, "capability": f"capability {cap_id}", "state": "PLANNED", "depends_on": list(depends_on),
            "completion_evidence": ["docs/ROADMAP.md"], "slices": [slice_row]}


def lookahead_report(tmp_path: Path, caps: list[dict]) -> dict:
    repository = PORTFOLIO[0]
    payload = {"schema_version": 1, "repository": repository, "capabilities": caps, "roadmap": [c["id"] for c in caps]}
    clone, head = product(tmp_path, repository, payload)
    return run_refill(tmp_path, repository, clone, head)


def test_a_head_of_line_slice_for_the_stronger_builder_does_not_starve_a_local_sized_slice_behind_it(tmp_path: Path) -> None:
    report = lookahead_report(tmp_path, [capability("cap-big", BIG), capability("cap-small", small_slice())])

    assert [r["slice"] for r in report["capable_requests"]] == ["big"]
    assert [r["slice"] for r in report["local_requests"]] == ["small"]
    assert report["local_lookahead"] == [r["id"] for r in report["local_requests"]]
    assert report["routed"][refill.LOCAL] == report["local_lookahead"]
    ledger = refill.load_store(tmp_path / "lane")["ledger"]
    assert [e["kind"] for e in ledger if e["kind"] == "LOCAL_LOOKAHEAD"] == ["LOCAL_LOOKAHEAD"]


def test_no_lookahead_when_the_head_of_the_line_is_already_local(tmp_path: Path) -> None:
    report = lookahead_report(tmp_path, [capability("cap-first", small_slice("first")), capability("cap-second", small_slice("second"))])

    assert [r["slice"] for r in report["local_requests"]] == ["first"] and report["local_lookahead"] == []


def test_a_pr_reserved_local_head_does_not_starve_unrelated_authorized_local_work(tmp_path: Path) -> None:
    repository = PORTFOLIO[0]
    first = {**small_slice("first"), "allowed_paths": ["pkg/first.py", "tests/test_first.py"]}
    second = {**small_slice("second"), "allowed_paths": ["pkg/second.py", "tests/test_second.py"]}
    caps = [capability("cap-first", first), capability("cap-second", second)]
    payload = {"schema_version": 1, "repository": repository, "capabilities": caps,
               "roadmap": ["cap-first", "cap-second"]}
    clone, head = product(tmp_path, repository, payload)

    report = run_refill(tmp_path, repository, clone, head, reserved={"pkg/first.py"})

    assert [request["slice"] for request in report["local_requests"]] == ["first", "second"]
    assert [request["slice"] for request in report["local_requests"]
            if request["id"] in report["local_lookahead"]] == ["second"]
    assert report["local_requests"][0]["reserved_conflicts"] == ["pkg/first.py"]
    assert report["local_requests"][1]["reserved_conflicts"] == []
    # The reserved first request remains pending and does not gain an attempt or execution grant.
    assert refill.admitted_items(tmp_path / "lane") == []


def test_lookahead_skips_other_reserved_capabilities_and_preserves_graph_ownership(tmp_path: Path) -> None:
    repository = PORTFOLIO[0]
    caps = [
        capability(f"cap-{name}", {**small_slice(name),
                                  "allowed_paths": [f"pkg/{name}.py", f"tests/test_{name}.py"]})
        for name in ("first", "second", "third")
    ]
    payload = {"schema_version": 1, "repository": repository, "capabilities": caps,
               "roadmap": [cap["id"] for cap in caps]}
    clone, head = product(tmp_path, repository, payload)
    report = run_refill(tmp_path, repository, clone, head,
                        reserved={"pkg/first.py", "pkg/second.py"})

    assert [request["slice"] for request in report["local_requests"]
            if request["id"] in report["local_lookahead"]] == ["third"]
    assert next(r for r in report["local_requests"] if r["slice"] == "third")["reserved_conflicts"] == []

    # If a PR reserves the graph itself, none of these slices has a disjoint
    # effective scope: do not work around the ownership boundary.
    guard = run_refill(tmp_path / "graph-reserved", repository, *product(
        tmp_path / "graph-reserved", repository, payload), reserved={SOURCE})
    assert guard["local_lookahead"] == []


def test_the_lookahead_steps_past_several_stronger_builder_slices_but_only_a_few(tmp_path: Path) -> None:
    caps = [capability(f"cap-big-{n}", {**BIG, "id": f"big-{n}"}) for n in range(3)] + [capability("cap-small", small_slice())]
    assert [r["slice"] for r in lookahead_report(tmp_path / "near", caps)["local_requests"]] == ["small"]

    far = [capability(f"cap-big-{n}", {**BIG, "id": f"big-{n}"}) for n in range(refill.LOCAL_LOOKAHEAD_CAPABILITIES + 1)]
    far.append(capability("cap-small", small_slice()))
    assert lookahead_report(tmp_path / "far", far)["local_requests"] == []  # out of reach, not unbounded scanning


def test_the_lookahead_never_offers_a_capability_that_depends_on_an_unfinished_one(tmp_path: Path) -> None:
    caps = [capability("cap-big", BIG), capability("cap-small", small_slice(), depends_on=("cap-big",))]

    report = lookahead_report(tmp_path, caps)

    assert [r["slice"] for r in report["capable_requests"]] == ["big"]
    assert report["local_requests"] == [] and report["local_lookahead"] == []


def test_a_local_sized_slice_behind_a_stronger_one_still_needs_its_independent_examples_to_route_local(tmp_path: Path) -> None:
    no_examples = {**small_slice(), "capability_level": 3}  # level 3 is above the local lane, so it is not looked-ahead into
    report = lookahead_report(tmp_path, [capability("cap-big", BIG), capability("cap-also-big", no_examples)])

    assert report["local_requests"] == [] and report["local_lookahead"] == []


def test_a_lookahead_failure_leaves_the_head_of_line_behaviour_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args, **kwargs):
        raise RuntimeError("compiler exploded")

    monkeypatch.setattr(refill, "local_lookahead", boom)
    report = lookahead_report(tmp_path, [capability("cap-big", BIG), capability("cap-small", small_slice())])

    assert [r["slice"] for r in report["capable_requests"]] == ["big"] and report["local_requests"] == []
    assert report["local_lookahead"] == []


def _lookahead_payload(caps: list[dict]) -> dict:
    return {"schema_version": 1, "repository": PORTFOLIO[0], "capabilities": caps, "roadmap": [c["id"] for c in caps]}


def _route_by_level(request: dict) -> dict:
    builder = refill.LOCAL if request["capability_level"] == 1 else refill.CAPABLE
    request["route"] = {"builder": builder, "reason": "test"}
    return request["route"]


def test_a_head_capability_already_open_in_the_capable_lane_is_looked_past(tmp_path: Path) -> None:
    """Review (Codex P2): derive() returns nothing for a capability with an open capable request and lists it under skipped."""
    repository = PORTFOLIO[0]
    caps = [capability("cap-big", BIG), capability("cap-small", small_slice())]
    open_head = frozenset({refill.item_id(repository, "cap-big", "big")})

    found = refill.local_lookahead(repository, HEAD, _lookahead_payload(caps), SOURCE, items=[], state={},
                                   route_request=_route_by_level, skip=set(), external_pending=open_head)

    assert [r["slice"] for r in found] == ["small"]


def test_a_pending_capability_in_the_middle_does_not_stop_the_search(tmp_path: Path) -> None:
    repository = PORTFOLIO[0]
    caps = [capability("cap-big", BIG), capability("cap-mid", {**BIG, "id": "mid"}), capability("cap-small", small_slice())]
    open_mid = frozenset({refill.item_id(repository, "cap-mid", "mid")})

    found = refill.local_lookahead(repository, HEAD, _lookahead_payload(caps), SOURCE, items=[], state={},
                                   route_request=_route_by_level, skip={"cap-big"}, external_pending=open_mid)

    assert [r["slice"] for r in found] == ["small"]


def test_the_refill_looks_past_a_head_of_line_request_that_is_already_pending_with_the_capable_builder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repository = PORTFOLIO[0]
    head_id = refill.item_id(repository, "cap-big", "big")
    monkeypatch.setattr(refill.capable_builder, "open_request_ids", lambda lane_root: frozenset({head_id}))

    report = lookahead_report(tmp_path, [capability("cap-big", BIG), capability("cap-small", small_slice())])

    assert report["capable_requests"] == [] and [r["slice"] for r in report["local_requests"]] == ["small"]
    assert report["local_lookahead"] == [r["id"] for r in report["local_requests"]]


# ---- a LOCAL-routed head the local lane cannot start must not switch the lookahead off ------------------------------------

DIRECTED_TEST = "from pkg.core import one\n\n\ndef test_one_is_two():\n    assert one() == 2\n"


def level_2_slice(slice_id: str, *, directed: bool) -> dict:
    row = {"id": slice_id, "state": "PLANNED", "capability_level": 2, "objective": "Change one() so it returns two.",
           "acceptance": ["one() returns 2"], "allowed_paths": ["pkg/**", "tests/**"], "forbidden_paths": ["pkg/secret/**"]}
    if directed:
        row["directed_edit"] = {"module_path": "pkg/core.py", "test_path": "tests/test_core_one.py",
                                "test_source": DIRECTED_TEST, "targets": ["one"]}
    return row


def test_a_level_2_head_with_no_directed_edit_routes_local_but_cannot_start_and_does_not_block_the_lookahead(tmp_path: Path) -> None:
    """Observed 2026-11-12 in knowledge-engine-ai: neither builder took the slice and the lookahead stayed off."""
    report = lookahead_report(tmp_path, [capability("cap-l2", level_2_slice("l2", directed=False)),
                                         capability("cap-small", small_slice())])

    assert [r["slice"] for r in report["local_requests"]] == ["l2", "small"]  # the stuck head is still reported, never rewritten
    assert report["local_lookahead"] == [r["id"] for r in report["local_requests"] if r["slice"] == "small"]


def test_a_level_2_head_with_a_complete_directed_edit_is_local_work_and_no_lookahead_is_needed(tmp_path: Path) -> None:
    report = lookahead_report(tmp_path, [capability("cap-l2", level_2_slice("l2", directed=True)),
                                         capability("cap-small", small_slice())])

    assert [r["slice"] for r in report["local_requests"]] == ["l2"] and report["local_lookahead"] == []


def test_a_level_1_head_without_independent_examples_cannot_start_so_the_lookahead_runs(tmp_path: Path) -> None:
    no_examples = {**small_slice("head"), "acceptance_examples": []}
    report = lookahead_report(tmp_path, [capability("cap-head", no_examples), capability("cap-small", small_slice())])

    assert [r["slice"] for r in report["local_requests"]] == ["head", "small"]  # the stuck head stays reported, untouched
    assert report["local_lookahead"] == [r["id"] for r in report["local_requests"] if r["slice"] == "small"]


def test_the_lookahead_only_keeps_requests_the_local_lane_can_actually_start(tmp_path: Path) -> None:
    """A stuck Level 2 slice found by the search is not offered either, or the lane would be handed a second dead end."""
    caps = [capability("cap-big", BIG), capability("cap-stuck", level_2_slice("stuck", directed=False)),
            capability("cap-small", small_slice())]

    report = lookahead_report(tmp_path, caps)

    assert [r["slice"] for r in report["local_requests"]] == ["small"]  # the stuck Level 2 slice behind the head is not offered
    assert len(report["local_lookahead"]) == 1


# --- 2026-11-13: the engine reads its own failed build and tells the next attempt what went wrong ----------------------

SECTION_FAILURE = (
    "tests/test_section_agreement.py:13: in section_agreement\n    generated = set(generated_sections)\n"
    "E   TypeError: unhashable type: 'list'\n"
    "FAILED tests/test_section_agreement.py::test_section_agreement_example_5 - TypeError: unhashable type: 'list'\n"
    "6 failed, 1 passed in 0.51s")


def test_the_error_of_a_failed_build_is_distilled_from_the_engine_own_handback() -> None:
    evidence = refill.distill_failure({"first_test_failure": SECTION_FAILURE,
                                       "verification": [{"ok": False, "output_tail": "E   TypeError: unhashable type: 'list'"},
                                                        {"ok": True, "output_tail": "ValueError: not a failure"}]})

    assert evidence == "TypeError: unhashable type: 'list'"  # one distinct line, the passing check ignored
    assert refill.distill_failure({"first_test_failure": "3 failed"}) == ""  # nothing invented when no error is named
    many = "\n".join(f"E{i}Error: {'x' * 300}" for i in range(9))
    assert len(refill.distill_failure({"first_test_failure": many})) <= refill.FAILURE_EVIDENCE_CHARS


def test_a_re_authored_request_carries_what_its_earlier_attempts_hit(tmp_path: Path) -> None:
    """The real case: four section-agreement attempts, and the retry was told only 'FAIL: SLICE_TESTS_FAILED'."""
    (tmp_path / "handbacks").mkdir()
    (tmp_path / "handbacks" / "P-2.json").write_text(json.dumps({"first_test_failure": SECTION_FAILURE}), encoding="utf-8")
    (tmp_path / "handbacks" / "P-9.json").write_text("{not json", encoding="utf-8")
    state = {"items": {"RM-a": {"packets": ["P-1", "P-2", "P-9"]}, "RM-b": {"packets": []}}}
    requests = [{"id": "RM-a-r1", "prior_failures": [{"id": "RM-a", "outcome": "FAIL: SLICE_TESTS_FAILED", "attempts": 2},
                                                      {"id": "RM-b", "outcome": "FAIL"}]},
                {"id": "RM-new", "prior_failures": []}]

    refill.attach_failure_evidence(tmp_path, state, requests)

    first, second = requests[0]["prior_failures"]
    assert first["evidence"] == "TypeError: unhashable type: 'list'"  # newest readable handback; the unreadable one skipped
    assert "evidence" not in second  # no packet, no evidence: never guessed
    assert refill.failure_lessons(requests[0]) == ["TypeError: unhashable type: 'list'"]
    assert refill.failure_lessons(requests[1]) == []

@pytest.mark.parametrize("outage", [False, True])
def test_draft_attempt_exhaustion_does_not_starve_independent_lookahead(tmp_path, outage):
    from project_orchestrator import iron_god_local_drafter as d

    repository = PORTFOLIO[0]
    caps = [capability("cap-first", small_slice("first")), capability("cap-second", small_slice("second"))]
    payload = {"schema_version": 1, "repository": repository, "capabilities": caps,
               "roadmap": [c["id"] for c in caps]}
    clone, head = product(tmp_path, repository, payload)
    first = run_refill(tmp_path, repository, clone, head)
    rid = first["local_requests"][0]["id"]
    lane = tmp_path / "lane"
    for folder in (d.JOBS, d.RESULTS):
        (lane / folder).mkdir(exist_ok=True)
    for n in range(d.MAX_ATTEMPTS):
        result = lane / d.RESULTS / f"{rid}.a{n}.json"
        reason = d._OLLAMA_REFUSAL if outage else "PlanRejected: actual failure"
        result.write_text(json.dumps({"ok": False, "id": rid, "base": head, "reason": reason}))
        (lane / d.JOBS / f"{rid}.a{n}.json").write_text(json.dumps({
            "id": rid, "attempt": n, "stage": "FAILED", "base": head, "reason": reason, "result": str(result)
        }))
    report = run_refill(tmp_path, repository, clone, head)
    assert [r["slice"] for r in report["local_requests"]] == (["first"] if outage else ["first", "second"])
    assert len(report["local_lookahead"]) == (0 if outage else 1)

@pytest.mark.parametrize("outcome,category", [
    ("FAIL: BACKLOG_SLICE_INVALID: PLAN_EXAMPLES_INSUFFICIENT: 9 usable", "INVALID_ADMITTED_PLAN"),
    ("FAIL: canonical preflight failed", "NATIVE_PREFLIGHT_FAILED"),
])
def test_repeated_engineering_failures_hold_lineage_without_offload(tmp_path, outcome, category):
    repository = PORTFOLIO[0]
    req = request_for()
    base = req["id"]
    items = [seeded_item(req)]
    lane = tmp_path / "lane"
    lane.mkdir()
    backlog.record_item(lane, base, packet_id="p1", outcome=outcome)
    backlog.record_item(lane, base, packet_id="p1", outcome=outcome)
    assert backlog.engineering_recovery_required(backlog.load_state(lane), base) is None
    backlog.record_item(lane, base, packet_id="p2", outcome=outcome)
    state = backlog.load_state(lane)
    assert backlog.engineering_recovery_required(state, base+"-r1") == (category, 2)
    assert refill._slice_status(base, items, state)[0] == "ENGINEERING_RECOVERY_REQUIRED"
    assert backlog.exclusion(items[0], state, items=items, done=set(), max_level=2)[0] == "ENGINEERING_RECOVERY_REQUIRED"
    clone, head = product(tmp_path, repository, graph(repository))
    report = run_refill(tmp_path, repository, clone, head, items=items, state=state)
    assert not report["requests"]
    assert report["direction_required"][0]["reason"] == "ENGINEERING_RECOVERY_REQUIRED"
    assert report["direction_required"][0]["evidence"]["distinct_failed_packets"] == 2


def test_legacy_engineering_failure_only_counts_latest_distinct_packet():
    base = "RM-example"
    outcome = "FAIL: canonical preflight failed"
    state = {"items": {base: {"packets": ["p1", "p2"], "outcome": outcome},
                       base+"-r1": {"packets": ["p2"], "outcome": outcome}}}
    assert backlog.engineering_recovery_required(state, base) is None
    state["items"][base+"-r1"]["packets"] = ["p3"]
    assert backlog.engineering_recovery_required(state, base) == ("NATIVE_PREFLIGHT_FAILED", 2)

def test_replay_of_old_engineering_failure_does_not_charge_newer_packet(tmp_path):
    lane = tmp_path / "lane"
    lane.mkdir()
    base = "RM-example"
    failure = "FAIL: canonical preflight failed"
    backlog.record_item(lane, base, packet_id="p1", outcome=failure)
    backlog.record_item(lane, base, packet_id="p2", outcome="DISPATCHED")
    backlog.record_item(lane, base, packet_id="p2", outcome="ENVIRONMENT_FAILURE: timeout")
    before = backlog.load_state(lane)
    backlog.record_item(lane, base, packet_id="p1", outcome=failure)
    assert backlog.load_state(lane) == before
    assert backlog.engineering_recovery_required(before, base) is None


def test_explicit_empty_engineering_evidence_does_not_infer_legacy_failure():
    state = {"items": {"RM-a": {"packets": ["p1"], "outcome": "FAIL: canonical preflight failed",
                               "engineering_failure_packets": {}},
                       "RM-a-r1": {"packets": ["p2"], "outcome": "FAIL: canonical preflight failed"}}}
    assert backlog.engineering_recovery_required(state, "RM-a") is None

def test_level_one_draft_test_list_participates_in_scope_and_reservations():
    request = request_for()
    draft = good_draft(request, level=1, direct=None, interfaces=["pkg/extra.py"],
                       build={"module_path": "pkg/extra.py", "function_name": "extra",
                              "signature": "def extra(x):", "objective": "Return the bounded cache entry.",
                              "examples": [{"call": "extra(1)", "expected": 1, "why": "identity"}]},
                       tests=["outside/test_extra.py"])
    assert "PATH_OUTSIDE_ROADMAP_SCOPE" in problems(draft, request)
    draft["tests"] = ["tests/test_extra.py"]
    assert "FILE_RESERVED_BY_OPEN_WORK" in problems(draft, request, reserved={"tests/test_extra.py"})
    draft["tests"] = ["tests/test_extra.py", "tests/test_other.py"]
    assert "APPROVED_TEST_PATH_UNVERIFIABLE" in problems(draft, request)


# --- canonical revision identity: numeric order, exact ids, next id past the highest revision ---------------------------


def _chain(base: str, *suffixes: str) -> list[dict]:
    return [{"id": base + suffix, "status": "approved"} for suffix in suffixes]


def test_revisions_are_ordered_by_number_not_by_list_order() -> None:
    base = "repo-cap-s1"
    expected = [base, base + "-r1", base + "-r2", base + "-r10"]
    for order in (("", "-r1", "-r2", "-r10"), ("-r10", "-r2", "-r1", ""), ("-r2", "", "-r10", "-r1")):
        assert [i["id"] for i in refill.revisions(base, _chain(base, *order))] == expected  # r10 after r2


@pytest.mark.parametrize("lookalike", ["-rework", "-r0", "-r01", "-r", "-r1x", "-cap", "-r1-other"])
def test_a_prefix_lookalike_is_not_a_revision(lookalike: str) -> None:
    base = "repo-cap-s1"
    items = _chain(base, "", "-r1") + [{"id": base + lookalike, "status": "approved"},
                                        {"id": "repo-cap-s10-r1", "status": "approved"}]
    assert [i["id"] for i in refill.revisions(base, items)] == [base, base + "-r1"]


@pytest.mark.parametrize("order", [("", "-r1"), ("-r1", "")])
def test_the_latest_revision_decides_the_status_whatever_the_list_order(order) -> None:
    base = refill.item_id(PORTFOLIO[0], "cap-a", "s1")
    items = _chain(base, *order)
    state = {"items": {base: {"attempts": 3, "outcome": "FAIL: SLICE_TESTS_FAILED"},
                       base + "-r1": {"attempts": 0, "outcome": "DISPATCHED"}}}
    assert refill._slice_status(base, items, state) == ("PENDING", base + "-r1")  # the live r1, never the spent base


def test_the_next_revision_id_never_collides_with_an_existing_one() -> None:
    base = refill.item_id(PORTFOLIO[0], "cap-a", "s1")
    items = _chain(base, "", "-r2")  # r1 is missing: the old len(chain) rule proposed r2 again
    state = {"items": {base + "-r2": {"attempts": 3, "outcome": "FAIL: SLICE_TESTS_FAILED"}}}
    assert refill._slice_status(base, items, state) == ("FAILED", base + "-r3")
    contiguous = _chain(base, "", "-r1")
    state = {"items": {base + "-r1": {"attempts": 3, "outcome": "FAIL: SLICE_TESTS_FAILED"}}}
    assert refill._slice_status(base, contiguous, state) == ("FAILED", base + "-r2")  # unchanged for a normal chain


@pytest.mark.parametrize("mode", ["empty_mapping", "missing_mapping", "missing_repo", "verified"])
def test_local_dependency_evidence_requested_cannot_be_silently_skipped(tmp_path, mode):
    from project_orchestrator.iron_god_milestone_refs import create_milestone

    first = {
        "id": "cap-first", "capability": "First", "state": "VERIFIED_COMPLETE",
        "depends_on": [], "completion_evidence": ["docs/x.md"],
        "verification": ["native tests passed"], "slices": [],
    }
    payload = graph(PORTFOLIO[0], depends_on=("cap-first",), extra=[first])
    payload["roadmap"] = ["cap-cache"]
    clone, head = product(tmp_path, PORTFOLIO[0], payload)
    if mode == "verified":
        create_milestone(clone, "M-first", head)
    args = {
        "empty_mapping": {"repo_root": clone, "milestones": {}},
        "missing_mapping": {"repo_root": clone},
        "missing_repo": {"milestones": {"cap-first": "M-first"}},
        "verified": {"repo_root": clone, "milestones": {"cap-first": "M-first"}},
    }[mode]
    result = refill.derive(PORTFOLIO[0], head, payload, SOURCE, items=[], state={}, **args)
    if mode == "verified":
        assert len(result["requests"]) == 1
    else:
        assert not result["requests"]
        assert result["direction_required"][0]["reason"] == "DEPENDENCY_UNMAPPED"
    # No evidence parameters retains the existing graph-only path.
    legacy = refill.derive(PORTFOLIO[0], head, payload, SOURCE, items=[], state={})
    assert len(legacy["requests"]) == 1

def test_invalid_slicespec_baseline_never_creates_request():
    result = refill.derive(PORTFOLIO[0], "0" * 40, graph(PORTFOLIO[0]), SOURCE, items=[], state={})
    assert result["requests"] == []
    assert result["direction_required"]


@pytest.mark.parametrize("suffix", ["-r1-r2", "-r10-r3", "-r2-r1-r4"])
def test_q11_canonical_nested_revision_delivery_advances_slice(suffix):
    payload = graph(PORTFOLIO[0], slices=two_slices())
    item = first_item_of(payload)
    base = item["id"]
    ident = base + suffix
    assert refill.revision_key(base, ident) is not None
    delivered = frozenset({ident})
    before = copy.deepcopy(payload)
    projected = refill.with_lane_progress(PORTFOLIO[0], payload, [item], {},
                                          durable_done=delivered)
    row = projected["capabilities"][0]["slices"][0]
    assert row["state"] == "VERIFIED_COMPLETE"
    assert row["verification"] == [f"authenticated durable publication for {ident} merged on GitHub"]
    result = refill.derive(PORTFOLIO[0], HEAD, payload, SOURCE, items=[item], state={},
                           durable_done=delivered)
    assert [request["slice"] for request in result["requests"]] == ["s2"]
    assert payload == before


@pytest.mark.parametrize("suffix", ["-r1-r0", "-r1-r01", "-r1-r2-other", "-r01-r2"])
def test_q11_malformed_nested_revision_never_advances_slice(suffix):
    payload = graph(PORTFOLIO[0], slices=two_slices())
    item = first_item_of(payload)
    assert refill.revision_key(item["id"], item["id"] + suffix) is None
    result = refill.derive(PORTFOLIO[0], HEAD, payload, SOURCE, items=[item], state={},
                           durable_done=frozenset({item["id"] + suffix}))
    assert all(request["slice"] != "s2" for request in result["requests"])


def test_q4_refill_records_measured_smaller_levels_without_changing_parent(tmp_path):
    repository = PORTFOLIO[0]
    clone, head = product(tmp_path, repository, level_graph(repository, 2))
    (tmp_path / "flow-state").mkdir()
    write_profile(tmp_path / "flow-state")
    report = refill.refill_repository(tmp_path / "lane", tmp_path / "flow-state", repository, clone, head,
                                      items=[], state={}, reserved=set(), max_level=1)
    (parent,) = report["capable_requests"]
    assert parent["capability_level"] == 2
    assert parent["qualified_local_levels"] == [1]
    from project_orchestrator import iron_god_task_decomposer
    assert iron_god_task_decomposer.decomposable(parent)
def test_repeated_exhaustion_preserves_other_ledger_evidence(tmp_path: Path) -> None:
    refill.log_event(tmp_path, "GENERATED", PORTFOLIO[0], "RM-independent", {})
    for _ in range(501):
        refill.log_event(tmp_path, "CAPABLE_NOT_DISPATCHED", PORTFOLIO[0], "RM-spent",
                         {"reason": "ATTEMPTS_EXHAUSTED"})
    rows = refill.load_store(tmp_path)["ledger"]
    assert len(rows) == 2
    assert rows[0]["id"] == "RM-independent"
    assert rows[1]["observations"] == 501
    refill.log_event(tmp_path, "CAPABLE_DISPATCHED", PORTFOLIO[0], "RM-spent", {})
    refill.log_event(tmp_path, "CAPABLE_NOT_DISPATCHED", PORTFOLIO[0], "RM-spent",
                     {"reason": "ATTEMPTS_EXHAUSTED"})
    assert len(refill.load_store(tmp_path)["ledger"]) == 4


def test_spent_capable_head_does_not_hide_independent_capable_work(tmp_path, monkeypatch):
    head_id = refill.item_id(PORTFOLIO[0], "cap-big", "big")
    monkeypatch.setattr(refill.capable_builder, "spent_request_ids", lambda root: {head_id})
    report = lookahead_report(tmp_path, [capability("cap-big", BIG),
                                         capability("cap-next", {**BIG, "id": "next"})])
    assert [r["slice"] for r in report["capable_requests"]] == ["big", "next"]
