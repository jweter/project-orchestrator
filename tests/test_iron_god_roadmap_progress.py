"""Durable roadmap progress: a mechanical, verified pull request that records merged slices in the capability graph."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from project_orchestrator import iron_god_calibration as calibration
from project_orchestrator import iron_god_roadmap_progress as progress
from project_orchestrator import iron_god_roadmap_refill as refill
from scripts.project_capability_graph import validate

REPO = "jweter/knowledge-engine-core"
SOURCE = "engineering/capability-graph.json"


def graph_payload() -> dict:
    def piece(sid: str, deps: list[str]) -> dict:
        row = {"id": sid, "state": "PLANNED", "capability_level": 1, "objective": f"Do {sid}.", "acceptance": [f"{sid} works"],
               "allowed_paths": ["pkg/**", "tests/**"]}
        if deps:
            row["depends_on"] = deps
        return row

    return {"schema_version": 1, "repository": REPO, "roadmap": ["cap-a"], "capabilities": [{
        "id": "cap-a", "capability": "Cap A", "state": "PLANNED", "depends_on": [], "completion_evidence": ["docs/x.md"],
        "slices": [piece("s1", []), piece("s2", ["s1"])]}]}


def run(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def world(tmp_path: Path):
    """A bare 'GitHub' origin, a clone whose main carries the declared graph, and the engine's runtime state."""
    origin, clone = tmp_path / "origin.git", tmp_path / "clone"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(clone)], check=True)
    (clone / "pkg").mkdir()
    (clone / "pkg" / "core.py").write_text("x = 1\n", encoding="utf-8")
    (clone / "engineering").mkdir()
    (clone / SOURCE).write_text(json.dumps(graph_payload(), indent=2) + "\n", encoding="utf-8", newline="\n")
    plane = {"schema_version": 1, "capability_graph": SOURCE, "authoritative_documents": [SOURCE]}
    (clone / "engineering" / "control-plane.json").write_text(json.dumps(plane), encoding="utf-8")
    run(clone, "config", "user.email", "o@example.com")
    run(clone, "config", "user.name", "Owner")
    run(clone, "add", ".")
    run(clone, "commit", "-q", "-m", "seed")
    run(clone, "remote", "add", "origin", str(origin))
    run(clone, "push", "-q", "origin", "main")
    head = run(clone, "rev-parse", "HEAD")
    lane, state_root = tmp_path / "lane", tmp_path / "flow-state"
    lane.mkdir()
    state_root.mkdir()
    calibration.profile_path(state_root).write_text(json.dumps({
        "schema_version": 1, "ladder_version": calibration.LADDER_VERSION, "model": calibration.DEFAULT_MODEL,
        "hardware": calibration.hardware_fingerprint(), "max_passing_level": 3, "levels": {}}), encoding="utf-8")
    refill.refill_repository(lane, state_root, REPO, clone, head, items=[], state={}, reserved=set(), max_level=2)
    return {"tmp": tmp_path, "origin": origin, "clone": clone, "head": head, "lane": lane, "state_root": state_root}


def merged_item(world: dict) -> tuple[list[dict], dict, dict]:
    (request_path,) = (world["lane"] / refill.REQUESTS).glob("*.json")
    request = json.loads(request_path.read_text(encoding="utf-8"))
    item = refill.stamp({"id": request["id"], "repository": REPO, "level": 1}, request, SOURCE)
    state = {"items": {item["id"]: {"attempts": 1, "outcome": "MERGED", "packets": ["PRODUCT-X-1"]}}}
    publications = {"PRODUCT-X-1": {"state": "MERGED", "merged_sha": "a" * 40, "pr": {"url": f"https://github.com/{REPO}/pull/7"}}}
    return [item], state, publications


# --- the pure edit ----------------------------------------------------------------------------------------------


def test_only_the_named_slices_state_and_verification_change() -> None:
    text = json.dumps(graph_payload(), indent=2) + "\n"

    edited = progress.apply_completions(text, [{"capability": "cap-a", "slice": "s1", "evidence": ["PR 7 merged as aaaa"]}])

    before, after = json.loads(text), json.loads(edited)
    assert after["capabilities"][0]["slices"][0]["state"] == "VERIFIED_COMPLETE"
    assert after["capabilities"][0]["slices"][0]["verification"] == ["PR 7 merged as aaaa"]
    after["capabilities"][0]["slices"][0].update(state="PLANNED")
    del after["capabilities"][0]["slices"][0]["verification"]
    assert after == before  # nothing else moved
    assert validate(json.loads(edited))["status"] != "DIRECTION_REQUIRED"


def test_the_edit_preserves_the_files_line_endings() -> None:
    text = (json.dumps(graph_payload(), indent=2) + "\n").replace("\n", "\r\n")

    edited = progress.apply_completions(text, [{"capability": "cap-a", "slice": "s1", "evidence": ["e"]}])

    assert "\r\n" in edited and "\n" not in edited.replace("\r\n", "")


@pytest.mark.parametrize("indent", [None, 4, "\t"])
def test_noncanonical_graph_edit_preserves_unrelated_bytes(indent) -> None:
    text = json.dumps(graph_payload(), indent=indent, ensure_ascii=False) + "\n"
    edited = progress.apply_completions(text, [{"capability": "cap-a", "slice": "s1", "evidence": ["e"]}])
    # Undo exactly the two intended field changes; everything else must be byte-identical.
    restored = edited.replace('"VERIFIED_COMPLETE"', '"PLANNED"', 1)
    import re
    restored = re.sub(r',\s*"verification": \["e"\]', "", restored, count=1)
    assert restored == text


def test_mixed_format_existing_verification_and_unicode_are_preserved() -> None:
    payload = graph_payload()
    payload["capabilities"][0]["slices"][0]["verification"] = ["old"]
    text = json.dumps(payload, indent=2, ensure_ascii=False).replace(
        '"Cap A"', '"Cap caf?"').replace('"pkg/**",\n            "tests/**"', '"pkg/**", "tests/**"')
    text = text.replace("\n", "\r\n")
    edited = progress.apply_completions(text, [{"capability": "cap-a", "slice": "s1", "evidence": ["new"]}])
    restored = edited.replace('"VERIFIED_COMPLETE"', '"PLANNED"', 1).replace('["new"]', '[\r\n            "old"\r\n          ]', 1)
    assert restored == text


def test_mixed_line_endings_are_not_normalized() -> None:
    text = json.dumps(graph_payload(), indent=2) + "\n"
    text = text.replace("\n", "\r\n", 1)
    edited = progress.apply_completions(text, [{"capability": "cap-a", "slice": "s1", "evidence": ["e"]}])
    assert edited.startswith("{\r\n")
    assert edited.count("\r\n") == 2  # original first newline plus the inserted field
    assert json.loads(edited)["capabilities"][0]["slices"][0]["state"] == "VERIFIED_COMPLETE"


def test_duplicate_json_keys_are_refused() -> None:
    text = json.dumps(graph_payload()).replace('"state": "PLANNED"', '"state": "PLANNED", "state": "PLANNED"', 1)
    with pytest.raises(progress.ProgressRefused, match="DUPLICATE_GRAPH_KEY"):
        progress.apply_completions(text, [{"capability": "cap-a", "slice": "s1", "evidence": ["e"]}])


def test_an_unknown_slice_is_refused() -> None:
    with pytest.raises(progress.ProgressRefused, match="SLICE_NOT_FOUND_IN_GRAPH"):
        progress.apply_completions(json.dumps(graph_payload(), indent=2) + "\n",
                                   [{"capability": "cap-a", "slice": "nope", "evidence": ["e"]}])


# --- evidence ---------------------------------------------------------------------------------------------------


def test_a_lane_merged_slice_is_reported_with_its_pull_request_and_merge_sha(world: dict) -> None:
    items, state, publications = merged_item(world)
    compiled = json.loads((world["state_root"] / "capability-graphs" / f"{REPO.replace('/', '__')}.json").read_text("utf-8"))

    (found,) = progress.completed_slices(REPO, compiled, items, state, publications, world["lane"])

    assert (found["capability"], found["slice"]) == ("cap-a", "s1")
    assert found["evidence"] == [f"https://github.com/{REPO}/pull/7 merged as {'a' * 12}"]


@pytest.mark.parametrize("outcome", ["FAIL: canonical preflight failed", "DISPATCHED", "ACCEPTED_LOCAL"])
def test_only_merged_work_is_recorded(world: dict, outcome: str) -> None:
    items, state, publications = merged_item(world)
    state["items"][items[0]["id"]]["outcome"] = outcome
    compiled = json.loads((world["state_root"] / "capability-graphs" / f"{REPO.replace('/', '__')}.json").read_text("utf-8"))

    assert progress.completed_slices(REPO, compiled, items, state, publications, world["lane"]) == []


# --- publishing: native preflight BEFORE a pull request exists, resumable at every step -------------------------


class Publisher:
    def __init__(self, fail_times: int = 0) -> None:
        self.calls: list[tuple] = []
        self.fail_times = fail_times

    def __call__(self, repository: str, branch: str, title: str, body: str) -> str:
        if self.fail_times:
            self.fail_times -= 1
            raise RuntimeError("PROGRESS_PR_FAILED: gh unavailable")
        self.calls.append((repository, branch, title, body))
        return f"https://github.com/{repository}/pull/99"


def write_terminal_result(path: Path, payload: dict) -> None:
    intent = json.loads(path.with_suffix(".launch.json").read_text(encoding="utf-8"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": 2, "returncode": 0 if payload.get("ok") else 1,
                                "launch_id": intent["launch_id"], "terminal": True, **payload}),
                    encoding="utf-8")


class Preflight:
    """Stands in for the separate preflight process; optionally finishes at once by writing the runner's result file."""

    def __init__(self, ok: bool = True, finish: bool = True, head: str | None = None, tail: str = "") -> None:
        self.ok, self.finish, self.head, self.tail = ok, finish, head, tail
        self.spawned: list[tuple[Path, Path]] = []

    def __call__(self, worktree: Path, result: Path) -> int:
        self.spawned.append((worktree, result))
        if self.finish:
            head = self.head or run(worktree, "rev-parse", "HEAD")
            result.parent.mkdir(parents=True, exist_ok=True)
            write_terminal_result(result, {"ok": self.ok, "head": head, "output_tail": self.tail})
        return 4242


def step(world: dict, items, state, publications, *, publisher=None, preflight=None, lookup=None, may_start=True,
         now=None, reserve=None, release=None, pr_state=None, dependency_inputs=None) -> dict:
    return progress.record_progress(
        world["lane"], world["state_root"], REPO, world["clone"], world["head"], items=items, state=state,
        publications=publications, workspace=world["tmp"] / "scratch", publisher=publisher or Publisher(),
        spawn=preflight or Preflight(), pr_lookup=lookup or (lambda _r, _b: None), may_start=may_start,
        now=now or (lambda: 1000.0), reserve=reserve, release=release, pr_state=pr_state or (lambda _url: "OPEN"),
        dependency_inputs=dependency_inputs)


def remote_branches(world: dict) -> list[str]:
    return run(world["origin"], "for-each-ref", "--format=%(refname:short)", "refs/heads").split()


def test_nothing_is_pushed_or_published_until_the_repository_preflight_has_passed(world: dict) -> None:
    items, state, publications = merged_item(world)
    publisher, preflight = Publisher(), Preflight(finish=False)

    first = step(world, items, state, publications, publisher=publisher, preflight=preflight)
    still = step(world, items, state, publications, publisher=publisher, preflight=preflight, now=lambda: 1500.0)

    assert first["status"] == "VERIFYING" and still["status"] == "VERIFYING"
    assert len(preflight.spawned) == 1  # started once, not once per pass
    assert publisher.calls == [] and remote_branches(world) == ["main"]  # the review P1: no push before verification


def test_a_passing_preflight_for_the_exact_commit_then_publishes_one_pull_request_touching_only_the_graph(world: dict) -> None:
    items, state, publications = merged_item(world)
    publisher, preflight = Publisher(), Preflight()

    assert step(world, items, state, publications, publisher=publisher, preflight=preflight)["status"] == "VERIFYING"
    result = step(world, items, state, publications, publisher=publisher, preflight=preflight)

    assert result["status"] == "OPENED" and result["pr"].endswith("/pull/99") and result["slices"] == ["s1"]
    ((repository, branch, title, body),) = publisher.calls
    assert repository == REPO and branch.startswith(progress.BRANCH_PREFIX) and "record 1 merged slice" in title
    assert "pull/7 merged as" in body and "native preflight passed at this exact commit" in body
    pushed = run(world["origin"], "rev-parse", f"refs/heads/{branch}")
    assert run(world["origin"], "diff", "--name-only", world["head"], pushed).split() == [SOURCE]
    edited = json.loads(run(world["origin"], "show", f"{pushed}:{SOURCE}"))
    assert edited["capabilities"][0]["slices"][0]["state"] == "VERIFIED_COMPLETE"
    assert edited["capabilities"][0]["slices"][1]["state"] == "PLANNED"  # s2 is untouched
    assert edited["capabilities"][0]["state"] == "PLANNED"  # a capability is never completed here


@pytest.mark.parametrize("verdict", [
    {"ok": False, "tail": "ruff failed"},
    {"ok": True, "head": "f" * 40},  # a pass bound to a DIFFERENT commit is not a pass for this one
])
def test_a_failed_or_mismatched_preflight_publishes_nothing_and_blocks_with_a_reason(world: dict, verdict: dict) -> None:
    items, state, publications = merged_item(world)
    publisher = Publisher()
    preflight = Preflight(ok=verdict["ok"], head=verdict.get("head"), tail=verdict.get("tail", ""))
    step(world, items, state, publications, publisher=publisher, preflight=preflight)

    result = step(world, items, state, publications, publisher=publisher, preflight=preflight)
    again = step(world, items, state, publications, publisher=publisher, preflight=preflight)

    assert result["status"] == "BLOCKED" and result["reason"] == "PREFLIGHT_FAILED"
    assert again["status"] == "BLOCKED" and len(preflight.spawned) == 1  # sticky: no retry loop on the same base
    assert publisher.calls == [] and remote_branches(world) == ["main"]


def test_an_aged_preflight_requires_reconciliation_without_terminal_receipt(world: dict) -> None:
    items, state, publications = merged_item(world)
    preflight = Preflight(finish=False)
    step(world, items, state, publications, preflight=preflight, now=lambda: 0.0)

    result = step(world, items, state, publications, preflight=preflight,
                  now=lambda: progress.PREFLIGHT_TIMEOUT_S + 601.0)

    assert result["status"] == "VERIFYING" and result["reason"] == "PREFLIGHT_TIMEOUT_RECONCILIATION_REQUIRED"


def test_heavy_verification_waits_for_an_idle_lane(world: dict) -> None:
    items, state, publications = merged_item(world)
    preflight = Preflight()

    waiting = step(world, items, state, publications, preflight=preflight, may_start=False)
    started = step(world, items, state, publications, preflight=preflight, may_start=True)

    assert waiting["status"] == "WAITING_FOR_IDLE" and started["status"] == "VERIFYING" and len(preflight.spawned) == 1


def test_a_failed_publish_after_the_push_resumes_instead_of_reporting_an_open_pull_request(world: dict) -> None:
    """Review P2: the push succeeded, PR creation failed, and every retry said ALREADY_OPEN without publishing."""
    items, state, publications = merged_item(world)
    publisher, preflight = Publisher(fail_times=1), Preflight()
    step(world, items, state, publications, publisher=publisher, preflight=preflight)
    with pytest.raises(RuntimeError, match="PROGRESS_PR_FAILED"):
        step(world, items, state, publications, publisher=publisher, preflight=preflight)
    assert len(remote_branches(world)) == 2 and publisher.calls == []  # the branch is on the remote, no PR exists

    resumed = step(world, items, state, publications, publisher=publisher, preflight=preflight)

    assert resumed["status"] == "OPENED" and len(publisher.calls) == 1
    waiting = step(world, items, state, publications, publisher=publisher, preflight=preflight)
    assert waiting["status"] == "WAITING_FOR_PROGRESS_PR"
    assert step(world, items, state, publications, publisher=publisher, preflight=preflight,
                pr_state=lambda _url: "CLOSED")["status"] == "ALREADY_OPEN"  # same set and base, closed: not retried blindly
    assert len(publisher.calls) == 1 and len(preflight.spawned) == 1  # nothing re-verified or re-published


def test_an_existing_pull_request_is_adopted_not_duplicated(world: dict) -> None:
    items, state, publications = merged_item(world)
    publisher = Publisher()
    existing = {"url": f"https://github.com/{REPO}/pull/55", "state": "OPEN"}
    step(world, items, state, publications, publisher=publisher)

    result = step(world, items, state, publications, publisher=publisher, lookup=lambda _r, _b: existing)

    assert result["status"] == "OPENED" and result["pr"].endswith("/pull/55") and publisher.calls == []


def test_an_unanswered_pull_request_lookup_never_creates_a_duplicate(world: dict) -> None:
    items, state, publications = merged_item(world)
    publisher = Publisher()
    step(world, items, state, publications, publisher=publisher)

    def unreachable(_repo: str, _branch: str):
        raise RuntimeError("PROGRESS_PR_LOOKUP_FAILED")

    with pytest.raises(RuntimeError, match="LOOKUP_FAILED"):
        step(world, items, state, publications, publisher=publisher, lookup=unreachable)
    assert publisher.calls == []


def test_a_verified_commit_that_changed_is_never_pushed(world: dict) -> None:
    items, state, publications = merged_item(world)
    preflight = Preflight()
    step(world, items, state, publications, preflight=preflight)
    tree = preflight.spawned[0][0]
    (tree / "pkg").mkdir(exist_ok=True)
    (tree / "pkg" / "sneaky.py").write_text("x = 2\n", encoding="utf-8")
    run(tree, "add", ".")
    run(tree, "-c", "user.name=x", "-c", "user.email=x@y", "commit", "-q", "-m", "tamper after verification")

    result = step(world, items, state, publications, preflight=preflight)

    assert result == {"status": "BLOCKED", "reason": "VERIFIED_COMMIT_CHANGED", "branch": result["branch"],
                      "detail": ""} and remote_branches(world) == ["main"]


def test_one_unfinished_job_per_repository_is_resumed_before_anything_newer(world: dict) -> None:
    items, state, publications = merged_item(world)
    preflight = Preflight(finish=False)
    first = step(world, items, state, publications, preflight=preflight)

    second = step(world, [], {}, {}, preflight=preflight)  # even with nothing newer to record, the open job is served

    assert first["status"] == "VERIFYING" and second["status"] == "VERIFYING" and len(preflight.spawned) == 1


def test_nothing_merged_means_nothing_is_started(world: dict) -> None:
    publisher, preflight = Publisher(), Preflight()

    result = step(world, [], {}, {}, publisher=publisher, preflight=preflight)

    assert result["status"] == "NOTHING_TO_RECORD" and publisher.calls == [] and preflight.spawned == []


def test_noncanonical_graph_still_requires_preflight_before_publication(world: dict) -> None:
    items, state, publications = merged_item(world)
    (world["clone"] / SOURCE).write_text(json.dumps(graph_payload()) + "\n", encoding="utf-8", newline="\n")
    run(world["clone"], "commit", "-qam", "compact graph")
    run(world["clone"], "push", "-q", "origin", "main")
    world["head"] = run(world["clone"], "rev-parse", "HEAD")
    refill.refill_repository(world["lane"], world["state_root"], REPO, world["clone"], world["head"], items=[], state={},
                             reserved=set(), max_level=2)
    preflight = Preflight()

    result = step(world, items, state, publications, preflight=preflight)

    assert result["status"] == "VERIFYING" and len(preflight.spawned) == 1
    assert remote_branches(world) == ["main"]


@pytest.mark.parametrize("bom", [False, True])
def test_progress_reads_exact_utf8_blob_and_preserves_unrelated_bytes(world: dict, bom: bool) -> None:
    items, state, publications = merged_item(world)
    payload = graph_payload()
    payload["capabilities"][0]["capability"] = "Research \u2014 \u03b1 \u6c34"
    original = (json.dumps(payload, indent=4, ensure_ascii=False) + "\n").replace("\n", "\r\n")
    raw = (b"\xef\xbb\xbf" if bom else b"") + original.encode("utf-8")
    run(world["clone"], "config", "core.autocrlf", "false")
    (world["clone"] / SOURCE).write_bytes(raw)
    run(world["clone"], "commit", "-qam", "Unicode graph")
    run(world["clone"], "push", "-q", "origin", "main")
    world["head"] = run(world["clone"], "rev-parse", "HEAD")
    refill.refill_repository(world["lane"], world["state_root"], REPO, world["clone"], world["head"],
                             items=[], state={}, reserved=set(), max_level=2)
    publisher, preflight = Publisher(), Preflight()
    first = step(world, items, state, publications, publisher=publisher, preflight=preflight)
    assert first["status"] == "VERIFYING", first
    assert remote_branches(world) == ["main"]
    result = step(world, items, state, publications, publisher=publisher, preflight=preflight)
    assert result["status"] == "OPENED", result
    pushed = subprocess.run(["git", "-C", str(world["origin"]), "show", f"{result['branch']}:{SOURCE}"],
                            capture_output=True, check=True).stdout
    expected = progress.apply_completions(original, [{"capability": "cap-a", "slice": "s1",
                       "evidence": [f"https://github.com/{REPO}/pull/7 merged as {'a' * 12}"]}])
    assert pushed == (b"\xef\xbb\xbf" if bom else b"") + expected.encode("utf-8")


def test_progress_refuses_invalid_utf8_without_creating_a_branch(world: dict) -> None:
    items, state, publications = merged_item(world)
    (world["clone"] / SOURCE).write_bytes(b'{"invalid": "\xff"}')
    run(world["clone"], "commit", "-qam", "invalid bytes")
    world["head"] = run(world["clone"], "rev-parse", "HEAD")
    # Simulate an existing compiled projection; the writer independently validates the raw blob.
    compiled_path = world["state_root"] / "capability-graphs" / f"{REPO.replace('/', '__')}.json"
    compiled = json.loads(compiled_path.read_text(encoding="utf-8"))
    compiled["authority"]["exact_head"] = world["head"]
    compiled_path.write_text(json.dumps(compiled), encoding="utf-8")
    preflight, publisher = Preflight(), Publisher()
    result = step(world, items, state, publications, preflight=preflight, publisher=publisher)
    assert result == {"status": "BLOCKED", "reason": "GRAPH_FILE_INVALID_UTF8"}
    assert not preflight.spawned and not publisher.calls
    assert remote_branches(world) == ["main"]
    assert run(world["clone"], "branch", "--list") == "* main"


def test_a_graph_compiled_for_a_different_head_is_not_used(world: dict) -> None:
    items, state, publications = merged_item(world)
    world["head"] = "f" * 40

    assert step(world, items, state, publications)["status"] == "GRAPH_NOT_AT_HEAD"


def test_a_missing_compiled_graph_is_reported_not_guessed(world: dict) -> None:
    for path in (world["state_root"] / "capability-graphs").glob("*.json"):
        path.unlink()

    assert step(world, [], {}, {})["status"] == "NO_COMPILED_GRAPH"


def test_the_writer_never_merges_or_touches_owner_controls() -> None:
    source = Path(progress.__file__).read_text(encoding="utf-8")
    for forbidden in ("gh pr merge", "Enable-ScheduledTask", "owner_control", "branch -D", "--force", "reset --hard"):
        assert forbidden not in source


# --- the heavy preflight shares the runtime exclusion (found while rehearsing the whole loop) --------------------------


class LeasePool:
    def __init__(self, held: str | None = None) -> None:
        self.held, self.released = held, []

    def reserve(self) -> str | None:
        if self.held:
            return None
        self.held = "lease-p"
        return self.held

    def release(self, lease_id: str) -> None:
        self.released.append(lease_id)
        self.held = None


def test_the_preflight_holds_the_runtime_lease_while_it_runs_and_returns_it_when_the_result_is_in(world: dict) -> None:
    items, state, publications = merged_item(world)
    pool, preflight = LeasePool(), Preflight(finish=False)

    started = step(world, items, state, publications, preflight=preflight, reserve=pool.reserve, release=pool.release)

    assert started["status"] == "VERIFYING" and pool.held == "lease-p" and pool.reserve() is None and progress.verifying(
        world["tmp"] / "scratch")
    result_dir = world["tmp"] / "scratch" / "results"
    (job,) = progress._jobs(world["tmp"] / "scratch")
    Path(job["result"]).parent.mkdir(parents=True, exist_ok=True)
    write_terminal_result(Path(job["result"]), {"ok": True, "head": job["commit_sha"]})
    finished = step(world, items, state, publications, preflight=preflight, reserve=pool.reserve, release=pool.release)

    assert finished["status"] == "OPENED" and pool.held is None and pool.released == ["lease-p"] and result_dir.exists()
    assert not progress.verifying(world["tmp"] / "scratch")


def test_the_preflight_waits_while_the_local_model_is_in_use(world: dict) -> None:
    items, state, publications = merged_item(world)
    pool, preflight = LeasePool(held="a-worker"), Preflight()

    waiting = step(world, items, state, publications, preflight=preflight, reserve=pool.reserve, release=pool.release)

    assert waiting["status"] == "WAITING_FOR_IDLE" and preflight.spawned == []
    pool.held = None
    assert step(world, items, state, publications, preflight=preflight, reserve=pool.reserve,
                release=pool.release)["status"] == "VERIFYING"


def test_a_failed_a_hung_or_an_unlaunchable_preflight_still_returns_the_lease(world: dict) -> None:
    items, state, publications = merged_item(world)
    pool = LeasePool()
    step(world, items, state, publications, preflight=Preflight(ok=False), reserve=pool.reserve, release=pool.release)
    failed = step(world, items, state, publications, reserve=pool.reserve, release=pool.release)
    assert failed["reason"] == "PREFLIGHT_FAILED" and pool.held is None and pool.released == ["lease-p"]


def test_an_aged_preflight_retains_its_lease_without_terminal_receipt(world: dict) -> None:
    items, state, publications = merged_item(world)
    pool = LeasePool()
    step(world, items, state, publications, preflight=Preflight(finish=False), reserve=pool.reserve,
         release=pool.release, now=lambda: 0.0)

    result = step(world, items, state, publications, reserve=pool.reserve, release=pool.release,
                  now=lambda: progress.PREFLIGHT_TIMEOUT_S + 601.0)

    assert result["reason"] == "PREFLIGHT_TIMEOUT_RECONCILIATION_REQUIRED" and pool.held == "lease-p"


def test_an_ambiguous_launch_retains_its_lease(world: dict) -> None:
    items, state, publications = merged_item(world)
    pool = LeasePool()

    def broken(*_a):
        raise OSError("cannot launch")

    result = step(world, items, state, publications, preflight=broken, reserve=pool.reserve, release=pool.release)
    assert result["reason"] == "PREFLIGHT_LAUNCH_UNCONFIRMED"
    assert pool.held == "lease-p" and pool.released == []


# --- one open progress pull request per repository (found while rehearsing the whole loop) -------------------------------


def second_slice_merged(world: dict, items: list, state: dict, publications: dict) -> tuple[list, dict, dict]:
    request = {"exact_head": world["head"], "capability": "cap-a", "slice": "s2", "route": {"builder": "LOCAL"},
               "capability_level": 1}
    item = refill.stamp({"id": refill.item_id(REPO, "cap-a", "s2"), "repository": REPO, "level": 1}, request, SOURCE)
    state = {"items": {**state["items"], item["id"]: {"attempts": 1, "outcome": "MERGED", "packets": ["PRODUCT-X-2"]}}}
    publications = {**publications, "PRODUCT-X-2": {"state": "MERGED", "merged_sha": "b" * 40,
                                                    "pr": {"url": f"https://github.com/{REPO}/pull/8"}}}
    return [*items, item], state, publications


def test_a_second_progress_pr_waits_while_the_first_is_open_and_proceeds_once_it_merged(world: dict) -> None:
    items, state, publications = merged_item(world)
    publisher = Publisher()
    step(world, items, state, publications, publisher=publisher)
    assert step(world, items, state, publications, publisher=publisher)["status"] == "OPENED"
    items, state, publications = second_slice_merged(world, items, state, publications)

    waiting = step(world, items, state, publications, publisher=publisher, pr_state=lambda _url: "OPEN")
    unknown = step(world, items, state, publications, publisher=publisher, pr_state=lambda _url: None)

    assert waiting["status"] == "WAITING_FOR_PROGRESS_PR" and unknown["status"] == "WAITING_FOR_PROGRESS_PR"
    assert len(publisher.calls) == 1  # no second, conflicting pull request on the same file
    # the first progress PR merges: main now shows s1 complete, so the next one records only s2
    run(world["origin"], "update-ref", "refs/heads/main", run(world["origin"], "rev-parse", f"refs/heads/{publisher.calls[0][1]}"))
    run(world["clone"], "fetch", "-q", "origin", "main")
    run(world["clone"], "merge", "-q", "--ff-only", "origin/main")
    world["head"] = run(world["clone"], "rev-parse", "HEAD")
    refill.refill_repository(world["lane"], world["state_root"], REPO, world["clone"], world["head"], items=[], state={},
                             reserved=set(), max_level=2)
    step(world, items, state, publications, publisher=publisher, pr_state=lambda _url: "MERGED")
    done = step(world, items, state, publications, publisher=publisher, pr_state=lambda _url: "MERGED")

    assert done["status"] == "OPENED" and done["slices"] == ["s2"] and len(publisher.calls) == 2


# --- review P2 on #609: verification is settled independently of repository sync ----------------------------------------


def test_a_finished_preflight_is_settled_and_its_lease_returned_with_no_repository_access(world: dict) -> None:
    items, state, publications = merged_item(world)
    pool = LeasePool()
    step(world, items, state, publications, preflight=Preflight(finish=False), reserve=pool.reserve, release=pool.release)
    (job,) = progress._jobs(world["tmp"] / "scratch")
    Path(job["result"]).parent.mkdir(parents=True, exist_ok=True)
    write_terminal_result(Path(job["result"]), {"ok": True, "head": job["commit_sha"]})
    assert progress.verifying(world["tmp"] / "scratch") and pool.held == "lease-p"

    failures = progress.harvest(world["tmp"] / "scratch", release=pool.release)  # no clone, no graph, no GitHub

    assert failures == [] and not progress.verifying(world["tmp"] / "scratch")
    assert pool.held is None and progress._jobs(world["tmp"] / "scratch")[0]["stage"] == "VERIFIED"


def test_global_harvest_keeps_aged_unconfirmed_preflight_excluded(world: dict) -> None:
    items, state, publications = merged_item(world)
    pool = LeasePool()
    step(world, items, state, publications, preflight=Preflight(finish=False), reserve=pool.reserve,
         release=pool.release, now=lambda: 0.0)

    assert progress.harvest(world["tmp"] / "scratch", now=lambda: 60.0, release=pool.release) == []  # still within its time
    failures = progress.harvest(world["tmp"] / "scratch", now=lambda: progress.PREFLIGHT_TIMEOUT_S + 601.0,
                                release=pool.release)

    assert failures == []
    assert pool.held == "lease-p" and progress.verifying(world["tmp"] / "scratch")
    assert progress.harvest(world["tmp"] / "scratch") == []  # still awaiting terminal evidence


def test_a_verified_job_published_later_still_pushes_only_the_verified_commit(world: dict) -> None:
    items, state, publications = merged_item(world)
    publisher, preflight = Publisher(), Preflight()
    step(world, items, state, publications, publisher=publisher, preflight=preflight)
    assert progress.harvest(world["tmp"] / "scratch") == []  # verification settled by the global pass

    result = step(world, items, state, publications, publisher=publisher, preflight=preflight)

    assert result["status"] == "OPENED" and len(publisher.calls) == 1 and len(preflight.spawned) == 1


# --- provisioning must survive what a failed attempt leaves behind (Project-Everward, 2026-11-03: 31 identical refusals) ---

def planned_branch(world: dict) -> str:
    return progress.branch_name(REPO, [{"capability": "cap-a", "slice": "s1"}], world["head"])


def test_a_branch_left_behind_at_the_base_commit_is_reused_not_a_permanent_block(world: dict) -> None:
    """git creates the branch before it checks files out, so a failed checkout leaves it with no job record."""
    items, state, publications = merged_item(world)
    branch = planned_branch(world)
    run(world["clone"], "branch", branch, world["head"])  # the leftover

    result = step(world, items, state, publications, preflight=Preflight(finish=False))

    assert result["status"] == "VERIFYING" and result["branch"] == branch
    # the branch was extended by exactly the one graph-update commit on top of the base; nothing was reset or rewritten
    assert run(world["clone"], "rev-parse", f"refs/heads/{branch}~1") == world["head"]
    assert run(world["clone"], "diff", "--name-only", world["head"], branch).split() == [SOURCE]


def test_a_branch_that_holds_its_own_work_is_never_touched_and_a_numbered_variant_is_used(world: dict) -> None:
    items, state, publications = merged_item(world)
    branch = planned_branch(world)
    run(world["clone"], "branch", branch, world["head"])
    run(world["clone"], "checkout", "-q", branch)
    (world["clone"] / "extra.txt").write_text("someone's work\n", encoding="utf-8")
    run(world["clone"], "add", "extra.txt")
    run(world["clone"], "commit", "-q", "-m", "work that must survive")
    own = run(world["clone"], "rev-parse", branch)
    run(world["clone"], "checkout", "-q", "main")

    result = step(world, items, state, publications, preflight=Preflight(finish=False))

    assert result["status"] == "VERIFYING" and result["branch"] == f"{branch}-2"
    assert run(world["clone"], "rev-parse", branch) == own  # the existing branch is exactly as it was
    assert (world["clone"] / "extra.txt").exists() is False  # main's working tree was never disturbed


def test_a_retry_after_a_variant_was_used_resumes_it_instead_of_provisioning_another(world: dict) -> None:
    items, state, publications = merged_item(world)
    branch = planned_branch(world)
    run(world["clone"], "branch", branch, world["head"])
    run(world["clone"], "checkout", "-q", branch)
    (world["clone"] / "extra.txt").write_text("x\n", encoding="utf-8")
    run(world["clone"], "add", "extra.txt")
    run(world["clone"], "commit", "-q", "-m", "occupied")
    run(world["clone"], "checkout", "-q", "main")
    preflight = Preflight(finish=False)

    first = step(world, items, state, publications, preflight=preflight)
    second = step(world, items, state, publications, preflight=preflight, now=lambda: 1500.0)

    assert first["branch"] == second["branch"] == f"{branch}-2"
    assert len(preflight.spawned) == 1
    assert not any(b.endswith("-3") for b in run(world["clone"], "branch", "--format=%(refname:short)").split())


def test_when_every_variant_is_unusable_it_blocks_with_a_reason_and_deletes_nothing(world: dict) -> None:
    items, state, publications = merged_item(world)
    branch = planned_branch(world)
    for name in progress.branch_variants(branch):
        run(world["clone"], "checkout", "-q", "-b", name, "main")
        (world["clone"] / f"{name.replace('/', '_')}.txt").write_text("w\n", encoding="utf-8")
        run(world["clone"], "add", ".")
        run(world["clone"], "commit", "-q", "-m", f"work on {name}")
        run(world["clone"], "checkout", "-q", "main")
    before = {name: run(world["clone"], "rev-parse", name) for name in progress.branch_variants(branch)}

    result = step(world, items, state, publications)

    assert result["status"] == "BLOCKED" and result["reason"] == "WORKTREE_PROVISION_FAILED"
    assert before == {name: run(world["clone"], "rev-parse", name) for name in progress.branch_variants(branch)}


def test_the_scratch_worktree_path_is_short_whatever_the_branch_name(world: dict) -> None:
    """The long branch name used to be the directory name, which pushed deep repositories past Windows MAX_PATH."""
    items, state, publications = merged_item(world)
    result = step(world, items, state, publications, preflight=Preflight(finish=False))
    (job,) = [j for j in progress._jobs(world["tmp"] / "scratch") if j["branch"] == result["branch"]]
    tree = Path(job["worktree"])
    assert tree.name.startswith("t-") and len(tree.name) == 14
    assert tree == progress.tree_path(world["tmp"] / "scratch", result["branch"])
    assert len(result["branch"]) > 50 > len(tree.name)


def test_every_progress_git_call_enables_long_paths(world: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    real = subprocess.run

    def spy(args, *a, **k):
        seen.append(list(args))
        return real(args, *a, **k)

    monkeypatch.setattr(progress.subprocess, "run", spy)
    progress._git(world["clone"], "status")
    assert seen and seen[0][:5] == ["git", "-C", str(world["clone"]), "-c", "core.longpaths=true"]


def test_variants_of_a_branch_are_recognised_but_unrelated_branches_are_not() -> None:
    base = "iron-god/roadmap-progress/x-abc-12345678"
    assert progress.is_variant_of(base, base) and progress.is_variant_of(base + "-2", base) and progress.is_variant_of(base + "-4", base)
    assert not progress.is_variant_of(base + "-beta", base) and not progress.is_variant_of(base + "9", base)
    assert not progress.is_variant_of("iron-god/roadmap-progress/y-abc-12345678", base)


def _godot_progress(world: dict, *, state: str = "MERGED",
                    with_url: bool = True, merge_sha: str = "f" * 40,
                    repository: str = REPO) -> tuple[dict, dict]:
    """Real persisted common-publication shape, without a synthetic backlog item."""
    request_id = refill.item_id(REPO, "cap-a", "s1")
    pub = {
        "lane": "godot", "repository": repository,
        "source_request_id": request_id,
        "state": state,
        "merged_sha": merge_sha,
        "pr": {"url": f"https://github.com/{REPO}/pull/41"} if with_url else {},
    }
    publications = {"godot-verified": pub}
    (world["lane"] / "publications.json").write_text(
        json.dumps({"items": publications}), encoding="utf-8",
    )
    payload = json.loads(
        (world["state_root"] / "capability-graphs" / f"{REPO.replace('/', '__')}.json").read_text("utf-8")
    )
    return payload, publications


def test_common_merged_godot_publication_advances_durable_capability_graph(world):
    payload, pubs = _godot_progress(world)
    found = progress.completed_slices(REPO, payload, [], {"items": {}}, pubs, world["lane"])
    assert len(found) == 1
    assert found[0]["capability"] == "cap-a"
    assert found[0]["slice"] == "s1"
    assert found[0]["evidence"] == [
        f"https://github.com/{REPO}/pull/41 merged as {'f' * 12} (verified Godot publication)"
    ]
    updated = progress.apply_completions(
        json.dumps(graph_payload(), indent=2) + "\n", found,
    )
    row = json.loads(updated)["capabilities"][0]["slices"][0]
    assert row["state"] == "VERIFIED_COMPLETE"
    assert row["verification"] == found[0]["evidence"]
    assert json.loads(updated)["capabilities"][0]["slices"][1]["state"] == "PLANNED"


@pytest.mark.parametrize("changes", [
    {"state": "PUBLISH_PENDING"},
    {"with_url": False},
    {"merge_sha": "unverified"},
    {"repository": "jweter/SomeOtherRepository"},
])
def test_unverified_or_cross_repository_godot_receipts_cannot_complete_graph(world, changes):
    payload, pubs = _godot_progress(world, **changes)
    assert progress.completed_slices(
        REPO, payload, [], {"items": {}}, pubs, world["lane"],
    ) == []


def test_unpersisted_godot_status_cannot_claim_graph_progress(world):
    payload, pubs = _godot_progress(world)
    (world["lane"] / "publications.json").unlink()
    assert progress.completed_slices(
        REPO, payload, [], {"items": {}}, pubs, world["lane"],
    ) == []


@pytest.mark.parametrize(("head", "reason"), [
    ("a" * 40, "PREFLIGHT_DEPENDENCY_BLOCKED"),
    ("b" * 40, "PREFLIGHT_FAILED"),
])
def test_dependency_blocked_progress_receipt_never_authorizes_publication(tmp_path: Path, head: str,
                                                                    reason: str) -> None:
    result = tmp_path / "verdict.json"
    result.write_text(json.dumps({"head": head, "ok": False, "environment": "DEPENDENCY_BLOCKED",
                                  "output_tail": "CORE_CLI_MISSING: ke"}), encoding="utf-8")
    job = {"branch": "iron-god/progress/test", "commit_sha": "a" * 40,
           "result": str(result), "stage": "VERIFYING", "lease_id": "test-lease"}
    released: list[str] = []
    outcome = progress.settle_verification(tmp_path, job, now=lambda: 1.0, release=released.append)
    assert outcome is not None and outcome["status"] == "BLOCKED" and outcome["reason"] == reason
    assert job["stage"] == "FAILED" and released == ["test-lease"]

@pytest.mark.parametrize("blocker", [None, "same_context", "legacy", "generic_failure", "dirty", "retry_failed",
                                      "wrong_head", "old_schema", "missing_context"])
def test_dependency_retry_preserves_original_receipt_and_reuses_exact_commit(world, blocker):
    items, state, publications = merged_item(world)
    spawned = []
    def spawn(tree, result):
        spawned.append((tree, result))
        result.parent.mkdir(parents=True, exist_ok=True)
        first = len(spawned) == 1
        write_terminal_result(result, {
            "schema_version": 2,
            "head": "f"*40 if blocker == "wrong_head" and first else run(tree, "rev-parse", "HEAD"),
            "ok": not first and blocker != "retry_failed",
            "environment": None if blocker == "generic_failure" else "DEPENDENCY_BLOCKED",
            "returncode": None if first or blocker == "retry_failed" else 0,
            "output_tail": "CORE_CLI_MISSING"
        })
        if blocker == "old_schema" and first:
            saved = json.loads(result.read_text(encoding="utf-8"))
            saved["schema_version"] = 1
            result.write_text(json.dumps(saved), encoding="utf-8")
        return 4242
    previous = None if blocker == "legacy" else "a"*64
    current = "a"*64 if blocker == "same_context" else None if blocker == "missing_context" else "b"*64
    assert step(world, items, state, publications, preflight=spawn, dependency_inputs=previous)["status"] == "VERIFYING"
    failed = step(world, items, state, publications, preflight=spawn, dependency_inputs=previous)
    if blocker == "old_schema":
        assert failed["status"] == "VERIFYING" and len(spawned) == 1
        return
    assert failed["status"] == "BLOCKED"
    tree, original = spawned[0]
    saved = original.read_bytes()
    if blocker == "dirty":
        (tree / "unexpected.py").write_text("x=1", encoding="utf-8")
    retry = step(world, items, state, publications, preflight=spawn, dependency_inputs=current)
    if blocker not in (None, "retry_failed"):
        assert retry["status"] == "BLOCKED" and len(spawned) == 1
        return
    assert retry["status"] == "VERIFYING" and len(spawned) == 2
    assert spawned[1][0] == tree and spawned[1][1] != original
    assert original.read_bytes() == saved
    outcome = step(world, items, state, publications, preflight=spawn, dependency_inputs=current)
    if blocker == "retry_failed":
        assert outcome["status"] == "BLOCKED"
        assert step(world, items, state, publications, preflight=spawn,
                    dependency_inputs="c"*64)["status"] == "BLOCKED"
    else:
        assert outcome["status"] == "OPENED"
    assert len(spawned) == 2 and original.read_bytes() == saved

def test_uncertain_progress_launch_keeps_durable_intent_and_lease(world):
    items, state, publications = merged_item(world)
    workspace = world["tmp"] / "scratch"
    started, released = [], []
    def spawn(tree, result):
        started.append(result)
        job = progress._jobs(workspace)[0]
        assert job["stage"] == "LAUNCH_UNCONFIRMED" and job["lease_id"] == "lease"
        raise OSError("launch result unknown")
    kwargs = {"preflight": spawn, "reserve": lambda: "lease", "release": released.append,
              "dependency_inputs": "a"*64}
    for _ in range(2):
        assert step(world, items, state, publications, **kwargs)["reason"] == "PREFLIGHT_LAUNCH_UNCONFIRMED"
    assert len(started) == 1 and released == [] and progress.verifying(workspace)
    assert progress.harvest(workspace, now=lambda: 100000.0, release=released.append) == []
    assert released == []

@pytest.mark.parametrize("defect", [None, "wrong_nonce", "not_terminal", "wrong_head", "failed", "old_schema"])
def test_ambiguous_progress_launch_harvests_only_bound_completion(world, defect):
    items, state, publications = merged_item(world)
    workspace = world["tmp"] / "scratch"
    pool, publisher = LeasePool(), Publisher()
    started = []
    def spawn(tree, result):
        started.append(result)
        raise OSError("lost launch return")
    kwargs = {"preflight": spawn, "reserve": pool.reserve, "release": pool.release, "publisher": publisher}
    assert step(world, items, state, publications, **kwargs)["reason"] == "PREFLIGHT_LAUNCH_UNCONFIRMED"
    job = progress._jobs(workspace)[0]
    verdict = {"ok": defect != "failed", "head": "f"*40 if defect == "wrong_head" else job["commit_sha"]}
    if defect == "wrong_nonce":
        verdict["launch_id"] = "0"*32
    elif defect == "not_terminal":
        verdict["terminal"] = False
    elif defect == "old_schema":
        verdict["schema_version"] = 1
    write_terminal_result(started[0], verdict)
    failures = progress.harvest(workspace, release=pool.release)
    if defect in {"wrong_nonce", "not_terminal", "old_schema"}:
        assert failures == [] and pool.held == "lease-p" and progress.verifying(workspace)
        assert step(world, items, state, publications, **kwargs)["reason"] == "PREFLIGHT_TERMINAL_RECEIPT_UNVERIFIED"
        assert not publisher.calls
    elif defect in {"wrong_head", "failed"}:
        assert failures[0]["reason"] == "PREFLIGHT_FAILED" and pool.held is None
        assert not publisher.calls and not progress.verifying(workspace)
    else:
        assert failures == [] and pool.held is None and not progress.verifying(workspace)
        assert step(world, items, state, publications, **kwargs)["status"] == "OPENED"
        assert len(publisher.calls) == 1
    assert len(started) == 1

def test_dependency_retry_budget_and_context_are_bound_only_when_lease_is_admitted(world):
    items, state, publications = merged_item(world)
    workspace = world["tmp"] / "scratch"
    pool = LeasePool()
    spawned = []
    def spawn(tree, result):
        spawned.append(result)
        first = len(spawned) == 1
        write_terminal_result(result, {"head": run(tree, "rev-parse", "HEAD"),
            "ok": not first, "environment": "DEPENDENCY_BLOCKED" if first else None,
            "returncode": None if first else 0})
        return 4242
    kwargs = {"preflight": spawn, "reserve": pool.reserve, "release": pool.release}
    assert step(world, items, state, publications, dependency_inputs="a"*64, **kwargs)["status"] == "VERIFYING"
    assert step(world, items, state, publications, dependency_inputs="a"*64, **kwargs)["status"] == "BLOCKED"
    original = progress._jobs(workspace)[0]
    original_receipt = spawned[0].read_bytes()
    pool.held = "other"
    for context in ("b"*64, "c"*64):
        assert step(world, items, state, publications, dependency_inputs=context, **kwargs)["status"] == "WAITING_FOR_IDLE"
        assert progress._jobs(workspace)[0] == original
        assert len(spawned) == 1
    pool.held = None
    assert step(world, items, state, publications, dependency_inputs="d"*64, **kwargs)["status"] == "VERIFYING"
    retry = progress._jobs(workspace)[0]
    assert retry["dependency_retry_count"] == 1 and retry["dependency_context"] == "d"*64
    assert retry["prior_dependency_failure"]["context"] == "a"*64
    assert step(world, items, state, publications, dependency_inputs="d"*64, **kwargs)["status"] == "OPENED"
    assert len(spawned) == 2 and spawned[0].read_bytes() == original_receipt
