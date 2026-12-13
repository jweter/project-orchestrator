"""Godot scheduler integration: owner gates, one lease, crash recovery and publication."""
from __future__ import annotations

import json

from pathlib import Path
from types import SimpleNamespace

import pytest

from project_orchestrator import iron_god_gdscript_lane as gd
from project_orchestrator import iron_god_product_lane as product
from project_orchestrator import iron_god_roadmap_refill as refill
from project_orchestrator.state_io import atomic_json

BASE = "a" * 40
HEAD = "b" * 40
REPO = "jweter/Project-Everward"


def request() -> dict:
    return {
        "schema_version": 1, "id": "everward-godot-local-001",
        "repository": REPO, "exact_head": BASE, "owner_approved": True,
        "capability_level": 1, "route": {"builder": "LOCAL"},
        "objective": "Implement approved GDScript behavior",
        "gdscript": {"project_root": "game", "module": "game/src/move.gd",
                     "test_script": "game/tests/test_move.gd"},
        "allowed_paths": ["game/src/move.gd"],
        "slice_acceptance": ["Existing headless test must pass"],
        "reserved_conflicts": [],
    }


def test_request_must_be_exact_head_and_explicitly_owner_authorized():
    req = request()
    assert gd.eligible(req, repository=REPO, base=BASE)
    for update in (
        {"owner_approved": False}, {"exact_head": HEAD},
        {"repository": "jweter/another"}, {"capability_level": 2},
        {"route": {"builder": "CAPABLE"}}, {"gdscript": None},
        {"reserved_conflicts": ["game/src/move.gd"]},
    ):
        changed = {**req, **update}
        assert not gd.eligible(changed, repository=REPO, base=BASE)
    assert not gd.eligible(req, repository=REPO, base="not-a-sha")


def test_existing_request_or_result_json_is_not_a_worker(tmp_path):
    req = request()
    path = gd.job_path(tmp_path, req)
    path.parent.mkdir(parents=True)
    atomic_json(path.with_suffix(".request.json"), req)
    atomic_json(path.with_suffix(".result.json"),
                {"request": req["id"], "status": "FAILED"})
    assert not gd.in_progress(tmp_path)
    assert gd.pending_jobs(tmp_path) == []
    atomic_json(path, {"id": req["id"], "repository": REPO, "state": "STARTING"})
    assert gd.in_progress(tmp_path)


def test_dispatch_requires_one_exclusive_lease_and_binds_exact_request(tmp_path, monkeypatch):
    req = request()
    monkeypatch.setattr(gd.builder, "validate", lambda *_: [])
    monkeypatch.setattr(gd.builder, "toolchain_problems", lambda: [])
    launched = []
    leased = []
    released = []
    def reserve():
        leased.append("lease-1")
        return "lease-1"
    def spawn(source, result, clone, base):
        launched.append((str(source), str(result), clone, base))
        return {"pid": 456, "host": "host", "process_start_fingerprint": "f123"}
    out = gd.advance(
        tmp_path, req, base=BASE, clone=tmp_path, may_start=False, reserve=reserve,
        release=released.append, spawn=spawn, liveness=lambda _: "DEAD",
    )
    assert out["status"] == "WAITING_FOR_OTHER_LOCAL_WORK"
    assert leased == []
    out = gd.advance(
        tmp_path, req, base=BASE, clone=tmp_path, may_start=True, reserve=reserve,
        release=released.append, spawn=spawn, liveness=lambda _: "ALIVE",
    )
    assert out["status"] == "STARTED"
    assert len(launched) == 1 and leased == ["lease-1"]
    assert launched[0][-1] == BASE
    assert gd.in_progress(tmp_path)
    assert gd.pending_jobs(tmp_path)[0]["request"] == req
    # Restart may observe the same worker, but never launches another.
    out = gd.advance(
        tmp_path, req, base=BASE, clone=tmp_path, may_start=True, reserve=reserve,
        release=released.append, spawn=spawn, liveness=lambda _: "ALIVE",
    )
    assert out["status"] == "RUNNING" and len(launched) == 1
    result_file = Path(gd.read_job(tmp_path, req)["result_path"])
    atomic_json(result_file, {
        "request": req["id"], "base": BASE, "head": HEAD,
        "status": "BUILT_AND_VERIFIED", "workspace": str(tmp_path),
    })
    out = gd.advance(
        tmp_path, req, base=BASE, clone=tmp_path, may_start=False, reserve=reserve,
        release=released.append, spawn=spawn, liveness=lambda _: "DEAD",
    )
    assert out["status"] == "BUILT" and released == ["lease-1"]
    assert gd.read_job(tmp_path, req)["attempts"] == 1
    assert gd.advance(
        tmp_path, req, base=BASE, clone=tmp_path, may_start=True, reserve=reserve,
        release=released.append, spawn=spawn, liveness=lambda _: "DEAD",
    )["status"] == "BUILT"
    assert len(launched) == 1


def test_unconfirmed_launch_preserves_lease_for_reconciliation(tmp_path, monkeypatch):
    req = request()
    monkeypatch.setattr(gd.builder, "validate", lambda *_: [])
    monkeypatch.setattr(gd.builder, "toolchain_problems", lambda: [])
    released = []
    out = gd.advance(
        tmp_path, req, base=BASE, clone=tmp_path, may_start=True,
        reserve=lambda: "lease-1", release=released.append,
        spawn=lambda *_: {"pid": 455}, liveness=lambda _: "DEAD",
    )
    assert out["status"] == "NEEDS_RECONCILIATION"
    assert released == [] and gd.in_progress(tmp_path)
    assert gd.advance(
        tmp_path, req, base=BASE, clone=tmp_path, may_start=True,
        reserve=lambda: "lease-2", release=released.append,
        spawn=lambda *_: pytest.fail("never launch while unresolved"),
        liveness=lambda _: "DEAD",
    )["status"] == "NEEDS_RECONCILIATION"


def test_failed_worker_result_does_not_publish(tmp_path, monkeypatch):
    req = request()
    path = gd.job_path(tmp_path, req)
    path.parent.mkdir(parents=True)
    atomic_json(path, {"id": req["id"], "repository": REPO, "state": "BUILT",
                       "result": {"status": "BUILT_AND_VERIFIED", "head": HEAD,
                                  "base": BASE, "workspace": str(tmp_path)}})
    monkeypatch.setattr(gd, "independent_verification",
                        lambda *args, **kw: {"passed": False, "head_sha": HEAD,
                                            "reason": "INDEPENDENT_TEST_FAILED"})
    publications = []
    reports = []
    result = gd.finalize(tmp_path, req, save_report=lambda *x: reports.append(x),
                         add_publication=lambda *x: publications.append(x))
    assert result["status"] == "VERIFICATION_FAILED"
    assert reports and not publications
    assert gd.read_job(tmp_path, req)["state"] == "FAILED"


def test_only_supervisor_green_exact_head_can_register_publication(tmp_path, monkeypatch):
    req = request()
    path = gd.job_path(tmp_path, req)
    path.parent.mkdir(parents=True)
    atomic_json(path, {"id": req["id"], "repository": REPO, "state": "BUILT",
                       "result": {"status": "BUILT_AND_VERIFIED", "head": HEAD,
                                  "base": BASE, "branch": "ig/godot-1",
                                  "workspace": str(tmp_path)}})
    monkeypatch.setattr(gd, "independent_verification",
                        lambda *args, **kw: {"passed": True, "head_sha": HEAD})
    publications = []
    reports = []
    result = gd.finalize(tmp_path, req, save_report=lambda *x: reports.append(x),
                         add_publication=lambda *x: publications.append(x))
    assert result["status"] == "PUBLICATION_REGISTERED"
    assert len(publications) == 1
    verifier, publication = publications[0]
    assert publication["verified_by"] == verifier
    assert publication["state"] == "PUBLISH_PENDING"
    assert publication["head_sha"] == HEAD
    assert gd.read_job(tmp_path, req)["state"] == "PUBLISHED"


def test_local_lookahead_knows_owner_declared_godot_without_python_drafter():
    req = request()
    assert refill.can_start_locally(req)
    assert not refill.can_start_locally({**req, "owner_approved": False})
    assert not refill.can_start_locally({**req, "route": {"builder": "CAPABLE"}})


def test_product_rotation_calls_godot_scheduler_and_harvest(monkeypatch):
    assert callable(product.build_godot_requests)
    assert callable(product.harvest_godot_jobs)
    assert callable(product.spawn_godot_author)
    # Same release-bound scheduler and canonical publication functions;
    # no independent PR creation or auto-merge path exists here.
    import inspect
    src = inspect.getsource(product.refill_from_roadmaps)
    assert "harvest_existing_planning_jobs(lane" in src
    harvest = inspect.getsource(product.harvest_existing_planning_jobs)
    assert "harvest_godot_jobs(lane, lease_pool, release_sha=release[1])" in harvest
    assert "build_godot_requests(lane, name, report, clone, head, release, lease_pool)" in src
    assert "build_native_requests(lane, name, report, clone, head, release)" in src


def test_owner_authorization_is_checked_in_product_lane(monkeypatch):
    req = request()
    class Lane:
        root = Path("/not-used")
        state_root = Path("/not-used")
    monkeypatch.setattr(product.owner_controller, "evaluate",
                        lambda *a, **kw: SimpleNamespace(permitted=False))
    monkeypatch.setattr(product.owner_controller, "control_root", lambda x: x)
    monkeypatch.setattr(product.gdscript_lane, "advance",
                        lambda *a, **kw: pytest.fail("owner veto must prevent dispatch"))
    product.build_godot_requests(
        Lane(), REPO, {"local_requests": [req]}, Path("/not-used"), BASE,
        (Path("/not-used"), BASE), lease_pool=object(),
    )


def test_model_not_admitted_becomes_refundable_wait_result(tmp_path, monkeypatch):
    """No result-file disappearance or leaked model lease on temporary shortage."""
    from scripts import iron_god_gdscript_author as author

    req = request()
    monkeypatch.setattr(author, "evaluate_execution_authority",
                        lambda **kw: SimpleNamespace(permitted=True))
    _allow_test_calibration(monkeypatch, author)

    def fake_git(folder, *args):
        if args[:2] == ("rev-parse", "HEAD"):
            return SimpleNamespace(returncode=0, stdout=BASE, stderr="")
        if args[:2] == ("rev-parse", "origin/main"):
            return SimpleNamespace(returncode=0, stdout=BASE, stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(author, "git", fake_git)

    def fake_task(request, workspace):
        path = workspace / request["gdscript"]["test_script"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("extends SceneTree\\nfunc _initialize(): quit(1)\\n")
        return SimpleNamespace(test=["godot", "--headless", "--script", "tests/test_move.gd"])

    monkeypatch.setattr(author.gdscript, "make_task", fake_task)
    monkeypatch.setattr(author.bounded, "default_run", lambda *args: (1, "assert failed"))

    def unavailable(*args, **kwargs):
        raise author.local_model.ModelNotAdmitted("model slot busy")

    monkeypatch.setattr(author.bounded, "build_change", unavailable)
    result = author.run_once(req, tmp_path, BASE, tmp_path, BASE,
                             model="qwen3.5:4b", state_root=tmp_path)
    assert result["status"] == "WAITING_FOR_MEMORY"
    assert "ModelNotAdmitted" in result["reason"]


def test_godot_publication_writes_packet_before_common_merger(tmp_path, monkeypatch):
    req = request()
    lane = product.ProductLane(tmp_path)
    lane.root.mkdir(parents=True)
    result = {"base": BASE, "head": HEAD, "branch": "ig/godot-test"}
    item = gd.publication_item(req, result, "godot-verified")
    product._add_godot_publication(lane, "godot-verified", item, req)
    packet_file = lane.packets / "godot-verified.json"
    assert packet_file.exists()
    packet = json.loads(packet_file.read_text(encoding="utf-8"))
    assert packet["packet_id"] == "godot-verified"
    assert packet["base_sha"] == BASE
    assert packet["slice"]["id"] == req["id"]
    assert lane.publications()["items"]["godot-verified"] == item
    # Replaying the registration is idempotent rather than overwriting evidence.
    product._add_godot_publication(lane, "godot-verified", item, req)
    with pytest.raises(RuntimeError, match="PUBLICATION_PACKET_CONFLICT"):
        modified = {**req, "objective": "different task"}
        product._add_godot_publication(lane, "godot-verified", item, modified)


def test_only_verified_merged_godot_publications_complete_graph(tmp_path):
    req = request()
    lane = product.ProductLane(tmp_path)
    lane.root.mkdir(parents=True)
    item = gd.publication_item(
        req, {"base": BASE, "head": HEAD, "branch": "ig/godot-test"},
        "godot-verified",
    )
    product._add_godot_publication(lane, "godot-verified", item, req)
    assert gd.merged_request_ids(lane.root) == frozenset()
    records = lane.publications()["items"]
    records["godot-verified"].update(state="MERGED", merged_sha="f" * 40)
    product._save_publications(lane, records)
    assert gd.merged_request_ids(lane.root) == frozenset({req["id"]})


def test_godot_review_findings_block_wrong_python_repair_path(tmp_path, monkeypatch):
    req = request()
    lane = product.ProductLane(tmp_path)
    lane.root.mkdir(parents=True)
    item = gd.publication_item(
        req, {"base": BASE, "head": HEAD, "branch": "ig/godot-test"},
        "godot-verified",
    )
    product._add_godot_publication(lane, "godot-verified", item, req)
    monkeypatch.setattr(product.working_memory, "record", lambda *a, **kw: None)
    product._request_review_repair(
        lane, "godot-verified", item,
        SimpleNamespace(findings=[{"path": req["gdscript"]["module"]}]),
    )
    assert item["state"] == "BLOCKED"
    assert item["reason"] == "GODOT_REVIEW_REPAIR_REQUIRES_APPROVED_GDSCRIPT_PATH"


def test_executable_godot_stays_local_without_python_examples():
    req = request()
    assert "acceptance_examples" not in req
    report = {"local_requests": [req], "capable_requests": []}
    moved = product.reroute_slices_the_local_lane_cannot_verify(report)
    assert moved == []
    assert report["local_requests"] == [req]
    assert report["capable_requests"] == []


def test_failed_godot_job_has_one_capped_retry_and_keeps_attempt_evidence(
    tmp_path, monkeypatch,
):
    req = request()
    monkeypatch.setattr(gd.builder, "validate", lambda *_: [])
    monkeypatch.setattr(gd.builder, "toolchain_problems", lambda: [])
    history = []
    releases = []
    def spawn(_source, _result, _clone, _base):
        history.append(len(history) + 1)
        return {"pid": len(history), "host": "local", "process_start_fingerprint": str(len(history))}

    for index in (1, 2):
        first = gd.advance(tmp_path, req, base=BASE, clone=tmp_path,
                           may_start=True, reserve=lambda: "lease-"+str(index),
                           release=releases.append, spawn=spawn, liveness=lambda _: "DEAD")
        assert first["status"] == "STARTED"
        job = gd.read_job(tmp_path, req)
        assert job["attempts"] == index
        atomic_json(Path(job["result_path"]), {
            "request": req["id"], "base": BASE, "status": "FAILED",
            "reason": "TEST_FAILED_"+str(index),
        })
        failed = gd.advance(tmp_path, req, base=BASE, clone=tmp_path,
                            may_start=False, reserve=lambda: None,
                            release=releases.append, spawn=spawn, liveness=lambda _: "DEAD")
        assert failed["status"] == "FAILED"
    job = gd.read_job(tmp_path, req)
    assert job["attempts"] == gd.MAX_ATTEMPTS
    assert len(job["prior_results"]) == 1
    assert job["prior_results"][0]["worker_result"]["reason"] == "TEST_FAILED_1"
    assert gd.advance(tmp_path, req, base=BASE, clone=tmp_path,
                      may_start=True, reserve=lambda: "should-not-spend",
                      release=releases.append, spawn=lambda *_: pytest.fail("third attempt forbidden"),
                      liveness=lambda _: "DEAD")["status"] == "ATTEMPTS_EXHAUSTED"
    assert len(history) == 2
    assert releases == ["lease-1", "lease-2"]


def test_failed_independent_verification_can_retry_within_existing_budget(
    tmp_path, monkeypatch,
):
    req = request()
    path = gd.job_path(tmp_path, req)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, {
        "id": req["id"], "repository": REPO, "state": "FAILED",
        "attempts": 1, "reason": "INDEPENDENT_TEST_FAILED",
        "result": {"status": "BUILT_AND_VERIFIED", "base": BASE},
        "base": BASE, "request": req,
    })
    monkeypatch.setattr(gd.builder, "validate", lambda *_: [])
    monkeypatch.setattr(gd.builder, "toolchain_problems", lambda: [])
    launched = []
    result = gd.advance(tmp_path, req, base=BASE, clone=tmp_path, may_start=True,
                        reserve=lambda: "lease-2", release=lambda _: None,
                        spawn=lambda *_: launched.append(True) or {
                            "pid": 22, "host": "local", "process_start_fingerprint": "f2",
                        }, liveness=lambda _: "DEAD")
    assert result["status"] == "STARTED"
    assert launched == [True]
    job = gd.read_job(tmp_path, req)
    assert job["prior_results"][0]["independent_failure"] == "INDEPENDENT_TEST_FAILED"
    assert job["attempts"] == 2


def test_godot_generation_has_live_owner_abort_and_no_commit_after_takeover(
    tmp_path, monkeypatch,
):
    from scripts import iron_god_gdscript_author as author

    req = request()
    permission = {"allowed": True}
    monkeypatch.setattr(
        author, "evaluate_execution_authority",
        lambda **_kw: SimpleNamespace(permitted=permission["allowed"]),
    )
    def git_ok(_folder, *args):
        if args[:2] == ("rev-parse", "HEAD"):
            return SimpleNamespace(returncode=0, stdout=BASE, stderr="")
        if args[:2] == ("rev-parse", "origin/main"):
            return SimpleNamespace(returncode=0, stdout=BASE, stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(author, "git", git_ok)
    def task_from_test(request, workspace):
        test = workspace / request["gdscript"]["test_script"]
        test.parent.mkdir(parents=True, exist_ok=True)
        test.write_text("extends SceneTree\nfunc _initialize(): quit(1)\n", encoding="utf-8")
        return SimpleNamespace(test=["godot", "test"], build=["godot", "parse"])
    monkeypatch.setattr(author.gdscript, "make_task", task_from_test)
    monkeypatch.setattr(author.bounded, "default_run", lambda *_: (1, "baseline fails"))
    evidence = []
    def fake_build(task, ask, **kwargs):
        evidence.append(kwargs)
        assert kwargs["should_abort"]() is None
        permission["allowed"] = False
        assert kwargs["should_abort"]() == "OWNER_AUTHORIZATION_REVOKED"
        return {"status": "CANCELLED_BY_GUARD", "reason": "OWNER_AUTHORIZATION_REVOKED"}
    monkeypatch.setattr(author.bounded, "build_change", fake_build)
    _allow_test_calibration(monkeypatch, author)
    result = author.run_once(req, tmp_path, BASE, tmp_path, BASE,
                             model="qwen3.5:4b", state_root=tmp_path)
    assert evidence and result["status"] == "BLOCKED"
    assert result["reason"] == "OWNER_AUTHORIZATION_REVOKED_DURING_BUILD"
    assert result.get("head") is None


def _allow_test_calibration(monkeypatch, author):
    """Production validates actual hardware fingerprints; isolated tests inject one."""
    monkeypatch.setattr(
        author, "load_profiles",
        lambda _root: {"ollama/qwen3.5:4b": {"model": "ollama/qwen3.5:4b"}},
    )
    monkeypatch.setattr(
        author, "capability_gate",
        lambda profile, *_args, **_kw: None if profile else "CALIBRATION_REQUIRED",
    )


def test_godot_author_blocks_uncalibrated_model_before_worktree_or_model(tmp_path, monkeypatch):
    from scripts import iron_god_gdscript_author as author

    monkeypatch.setattr(author, "evaluate_execution_authority",
                        lambda **_kw: SimpleNamespace(permitted=True))
    calls = []
    monkeypatch.setattr(
        author, "git",
        lambda *_a: calls.append(True) or pytest.fail("uncalibrated must not run git"),
    )
    req = request()
    response = author.run_once(req, tmp_path, BASE, tmp_path, BASE,
                               model="qwen3.5:4b", state_root=tmp_path)
    assert response["status"] == "BLOCKED"
    assert response["reason"].startswith("GODOT_MODEL_CALIBRATION_INVALID")
    assert calls == []
    response = author.run_once(req, tmp_path, BASE, tmp_path, BASE,
                               model="unapproved-model", state_root=tmp_path)
    assert response["status"] == "BLOCKED"
    assert response["reason"] == "GODOT_MODEL_NOT_IN_APPROVED_LADDER"


def test_godot_author_explicitly_requests_qualified_routed_model(tmp_path, monkeypatch):
    from scripts import iron_god_gdscript_author as author

    _allow_test_calibration(monkeypatch, author)
    monkeypatch.setattr(author, "evaluate_execution_authority",
                        lambda **_kw: SimpleNamespace(permitted=True))
    def fake_git(_folder, *args):
        if args[:2] == ("rev-parse", "HEAD"):
            return SimpleNamespace(returncode=0, stdout=BASE, stderr="")
        if args[:2] == ("rev-parse", "origin/main"):
            return SimpleNamespace(returncode=0, stdout=BASE, stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(author, "git", fake_git)

    def fake_task(request, workspace):
        path = workspace / request["gdscript"]["test_script"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("extends SceneTree\nfunc _initialize(): quit(1)\n", encoding="utf-8")
        return SimpleNamespace(test=["godot", "test"], build=["godot", "parse"])
    monkeypatch.setattr(author.gdscript, "make_task", fake_task)
    monkeypatch.setattr(author.bounded, "default_run", lambda *_: (1, "baseline failed"))
    calls = []
    def generate(_prompt, **kwargs):
        calls.append(kwargs["requested"])
        return {"response": "INVALID_REPLY_FORMAT", "model_used": kwargs["requested"]}
    monkeypatch.setattr(author.local_model, "guarded_generate", generate)
    monkeypatch.setattr(
        author.bounded, "build_change",
        lambda task, ask, **_kwargs: {"status": "MODEL_UNAVAILABLE", "reason": ask("code")},
    )
    out = author.run_once(request(), tmp_path, BASE, tmp_path, BASE,
                          model="qwen3.5:4b", state_root=tmp_path)
    assert calls == ["qwen3.5:4b"]
    assert out["model"] == "qwen3.5:4b"
    assert out["status"] == "FAILED"


def test_product_godot_dispatch_passes_actual_calibrated_model_and_state_root(
    tmp_path, monkeypatch,
):
    class LocalLane:
        state_root = tmp_path / "state"
        root = tmp_path / "lane"
        workspaces = tmp_path / "workspaces"
        reports = tmp_path / "reports"

        def active(self):
            return None

    lane = LocalLane()
    req = request()
    launched = []
    monkeypatch.setattr(product.owner_controller, "evaluate",
                        lambda *_a, **_kw: SimpleNamespace(permitted=True))
    monkeypatch.setattr(product.owner_controller, "control_root", lambda x: x)
    monkeypatch.setattr(product, "load_profiles", lambda *_: {"ollama/qwen3.5:4b": {}})
    monkeypatch.setattr(product, "available_gib", lambda: 6.0)
    monkeypatch.setattr(product, "recent_pressure", lambda: False)
    monkeypatch.setattr(
        product.model_routing, "route",
        lambda *_a, **_kw: SimpleNamespace(model="qwen3.5:4b", reason="QUALIFIED_LOCAL"),
    )
    monkeypatch.setattr(product, "runtime_lease",
                        lambda *_: (lambda: "lease", lambda _: None))
    monkeypatch.setattr(product.local_drafter, "drafting_in_progress", lambda *_: False)
    monkeypatch.setattr(product.task_decomposer, "planning_in_progress", lambda *_: False)
    monkeypatch.setattr(product.roadmap_progress, "verifying", lambda *_: False)
    monkeypatch.setattr(product, "godot_job_outcome", lambda *_: None)
    monkeypatch.setattr(
        product, "spawn_godot_author",
        lambda *args, **kwargs: launched.append(kwargs) or {
            "pid": 11, "host": "local", "process_start_fingerprint": "test",
        },
    )
    def fake_advance(root, request, **kwargs):
        kwargs["spawn"](tmp_path / "req.json", tmp_path / "res.json", tmp_path, BASE)
        return {"status": "STARTED"}
    monkeypatch.setattr(product.gdscript_lane, "advance", fake_advance)
    product.build_godot_requests(
        lane, REPO, {"local_requests": [req]}, tmp_path, BASE,
        (tmp_path, BASE), lease_pool=object(),
    )
    assert len(launched) == 1
    assert launched[0]["model"] == "qwen3.5:4b"
    assert launched[0]["state_root"] == lane.state_root


def test_godot_model_admission_denial_never_spawns_worker(tmp_path, monkeypatch):
    class LocalLane:
        state_root = tmp_path / "state"
        root = tmp_path / "lane"
        workspaces = tmp_path / "workspaces"
        reports = tmp_path / "reports"

    monkeypatch.setattr(product.owner_controller, "evaluate",
                        lambda *_a, **_kw: SimpleNamespace(permitted=True))
    monkeypatch.setattr(product.owner_controller, "control_root", lambda x: x)
    monkeypatch.setattr(product, "load_profiles", lambda *_: {})
    monkeypatch.setattr(product, "available_gib", lambda: 0.1)
    monkeypatch.setattr(product, "recent_pressure", lambda: False)
    monkeypatch.setattr(product.model_routing, "route",
                        lambda *_a, **_kw: SimpleNamespace(
                            model=None, reason="WAITING_FOR_MEMORY: locally qualified, not admitted"))
    monkeypatch.setattr(product, "runtime_lease",
                        lambda *_: (lambda: pytest.fail("no lease"), lambda _: None))
    monkeypatch.setattr(product.gdscript_lane, "advance",
                        lambda *_a, **_kw: pytest.fail("no unqualified spawn"))
    outcomes = []
    monkeypatch.setattr(product, "godot_job_outcome",
                        lambda _lane, _req, report: outcomes.append(report))
    product.build_godot_requests(
        LocalLane(), REPO, {"local_requests": [request()]}, tmp_path, BASE,
        (tmp_path, BASE), lease_pool=object(),
    )
    assert len(outcomes) == 1
    assert outcomes[0]["status"] == "WAITING_FOR_MEMORY"


@pytest.mark.parametrize("mode", ["dead", "unknown", "alive", "corrupt_result", "wrong_result", "crash_release", "crash_finalize"])
def test_godot_interruption_releases_only_proven_dead_generation(tmp_path, monkeypatch, mode):
    req = request()
    monkeypatch.setattr(gd.builder, "validate", lambda *_: [])
    monkeypatch.setattr(gd.builder, "toolchain_problems", lambda: [])
    launches, released = [], []
    worker = {"pid": 47, "host": "local", "process_start_fingerprint": "fingerprint"}
    def spawn(*args):
        launches.append(args)
        return worker
    def advance(*, may_start=False, release=released.append, lease="lease-1"):
        return gd.advance(tmp_path, req, base=BASE, clone=tmp_path, may_start=may_start,
                          reserve=lambda: lease, release=release, spawn=spawn,
                          liveness=lambda _: {"unknown": "UNKNOWN", "alive": "ALIVE"}.get(mode, "DEAD"))
    assert advance(may_start=True)["status"] == "STARTED"
    path = gd.job_path(tmp_path, req)
    result = Path(gd.read_job(tmp_path, req)["result_path"])
    if mode == "corrupt_result":
        result.write_text("{broken", encoding="utf-8")
    if mode == "wrong_result":
        atomic_json(result, {"request": "another-task", "base": BASE})
    if mode in {"unknown", "alive", "corrupt_result", "wrong_result"}:
        assert advance()["status"] in {"RUNNING", "NEEDS_RECONCILIATION"}
        assert not released and gd.in_progress(tmp_path) and len(launches) == 1
        return
    if mode == "crash_release":
        def crash(lease):
            raise RuntimeError("crash before releasing lease")
        with pytest.raises(RuntimeError, match="crash before"):
            advance(release=crash)
    elif mode == "crash_finalize":
        original = gd.atomic_json
        def crash(file, value):
            if file == path and value.get("state") == "FAILED":
                raise RuntimeError("crash after releasing lease")
            return original(file, value)
        with monkeypatch.context() as patch:
            patch.setattr(gd, "atomic_json", crash)
            with pytest.raises(RuntimeError, match="crash after"):
                advance()
    if mode.startswith("crash"):
        assert gd.read_job(tmp_path, req)["state"] == "RELEASE_PENDING"
        assert gd.in_progress(tmp_path) and len(gd.pending_jobs(tmp_path)) == 1
    assert advance()["status"] == "FAILED"
    job = gd.read_job(tmp_path, req)
    assert job["interruption"] == {"worker": worker, "base": BASE, "liveness": "DEAD", "result_missing": True}
    assert job["attempts"] == 1 and "result" not in job and not gd.in_progress(tmp_path)
    assert job["released_lease_id"] == "lease-1"
    assert released == (["lease-1", "lease-1"] if mode == "crash_finalize" else ["lease-1"])
    assert advance(may_start=True, lease="lease-2")["status"] == "STARTED"
    assert gd.read_job(tmp_path, req)["prior_results"][0]["interruption"] == job["interruption"]
    assert advance()["status"] == "FAILED"
    assert advance(may_start=True, lease="lease-3")["status"] == "ATTEMPTS_EXHAUSTED"
    assert len(launches) == 2 and released[-1] == "lease-2"


def test_godot_corrupt_job_is_not_new(tmp_path):
    req = request()
    path = gd.job_path(tmp_path, req)
    path.parent.mkdir(parents=True)
    path.write_text("{invalid", encoding="utf-8")
    assert gd.read_job(tmp_path, req)["state"] == "NEEDS_RECONCILIATION"
    assert gd.in_progress(tmp_path)


@pytest.mark.parametrize("mode", ["valid", "oracle_changed", "wrong_head", "unrelated", "no_evidence", "wrong_branch", "waiting", "worker_green", "worker_repair", "worker_revoked"])
def test_godot_preflight_checkpoint_is_pinned_and_reused(tmp_path, monkeypatch, mode):
    import hashlib
    import subprocess
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
    git("init", "-q", "-b", "main")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.com")
    req = request()
    spec = req["gdscript"]
    module, oracle = repo / spec["module"], repo / spec["test_script"]
    module.parent.mkdir(parents=True)
    oracle.parent.mkdir(parents=True)
    module.write_text("extends Node\nfunc value(): return 0\n")
    oracle.write_text("extends SceneTree\nfunc _initialize(): quit(1)\n")
    (repo / "game/project.godot").write_text("config_version=5\n")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    req["exact_head"] = base
    git("update-ref", "refs/remotes/origin/main", base)
    key = hashlib.sha256(req["id"].encode()).hexdigest()[:12]
    branch = f"ig/godot-{key}-abcdef123456"
    git("checkout", "-qb", branch)
    module.write_text("extends Node\nfunc value(): return 2\n")
    if mode == "oracle_changed":
        oracle.write_text("extends SceneTree\nfunc _initialize(): quit(0)\n")
    if mode == "unrelated":
        (repo / "other.txt").write_text("outside scope")
    git("add", ".")
    git("commit", "-qm", "partial")
    head = git("rev-parse", "HEAD")
    git("checkout", "-q", "main")
    root = tmp_path / "state"
    job = {"id": req["id"], "repository": REPO, "state": "FAILED", "attempts": 1, "request": req, "base": base,
           "result": {"request": req["id"], "base": base, "branch": branch if mode != "wrong_branch" else "ig/godot-000000000000-abcdef123456",
                      "head": head, "status": "FAILED", "reason": "CANONICAL_FULL_PREFLIGHT_NOT_GREEN",
                      "preflight": {"ok": False, "head_sha": base if mode == "wrong_head" else head,
                                    "detail": "NO_PREFLIGHT_EVIDENCE" if mode == "no_evidence" else f"exit 1, status FAILED, mode FULL, head {head[:12]}: fixture"}}}
    atomic_json(gd.job_path(root, req), job)
    monkeypatch.setattr(gd.builder, "toolchain_problems", lambda *_: [])
    launched = []
    def spawn(source, result, clone, exact):
        launched.append(json.loads(source.read_text(encoding="utf-8")))
        return {"pid": 7, "host": "fixture", "process_start_fingerprint": "start"}
    def step(may_start=True):
        return gd.advance(root, req, base=base, clone=repo, may_start=may_start, reserve=lambda: "lease", release=lambda _: None,
                          spawn=spawn, liveness=lambda _: "DEAD", authorized=lambda: True)
    assert step()["status"] == "STARTED"
    if mode not in {"valid", "waiting", "worker_green", "worker_repair", "worker_revoked"}:
        assert "_resume_checkpoint" not in launched[0]
        return
    resume = launched[0]["_resume_checkpoint"]
    assert resume["head_sha"] == head and git("rev-parse", resume["ref"]) == head
    assert gd.verify_resume(req, repo, resume)
    assert not gd.verify_resume(req, repo, {**resume, "head_sha": base})
    assert git("rev-parse", "HEAD") == base
    if mode == "waiting":
        result_file = Path(gd.read_job(root, req)["result_path"])
        atomic_json(result_file, {"request": req["id"], "base": base, "status": "WAITING_FOR_MEMORY"})
        assert step(False)["status"] == "WAITING"
        assert gd.read_job(root, req)["attempts"] == 1
        assert step()["status"] == "STARTED"
        assert launched[-1]["_resume_checkpoint"] == resume

    if mode.startswith("worker_"):
        from scripts import iron_god_gdscript_author as author
        _allow_test_calibration(monkeypatch, author)
        permission = {"allowed": True}
        monkeypatch.setattr(author, "evaluate_execution_authority", lambda **kw: SimpleNamespace(permitted=permission["allowed"]))
        task_factory = author.gdscript.make_task
        monkeypatch.setattr(author.gdscript, "make_task", lambda req, ws: task_factory(req, ws, which=lambda _: "godot"))
        monkeypatch.setattr(author.bounded, "default_run", lambda *_: (0, "fixture Godot passed"))
        checks = []
        def preflight(ws, exact):
            checks.append(exact)
            assert author.git(ws, "rev-parse", "HEAD").stdout.strip() == exact
            if mode == "worker_revoked":
                permission["allowed"] = False
            return {"ok": mode != "worker_repair" or len(checks) > 1, "head_sha": exact, "detail": "fixture"}
        monkeypatch.setattr(author.common, "preflight_record", preflight)
        prompts = []
        def build(task, ask, **kw):
            assert mode == "worker_repair"
            assert task.context_files[0] == spec["module"]
            assert "Previous full preflight diagnostic" in task.objective
            target = task.workspace / spec["module"]
            assert "return 2" in target.read_text()
            prompts.append(task.objective)
            target.write_text("extends Node\nfunc value(): return 3\n")
            return {"status": author.bounded.SUCCESS}
        monkeypatch.setattr(author.bounded, "build_change", build)
        result = author.run_once(req, repo, base, repo, base, model="qwen3.5:4b", state_root=root, resume=resume)
        assert result["resumed_from"] == head
        if mode == "worker_revoked":
            assert result["status"] == "BLOCKED" and not prompts
            return
        assert result["status"] == "BUILT_AND_VERIFIED", result
        assert gd.checkpoint_scope(req, repo, base, result["head"])
        assert (result["head"] == head) == (mode == "worker_green")
        assert len(prompts) == (1 if mode == "worker_repair" else 0)
        assert git("rev-parse", "HEAD") == base


@pytest.mark.parametrize("mode", ["dirty", "staged", "committed", "outside", "oracle", "denied", "unknown", "replay", "exhausted", "snapshot_error"])
def test_interrupted_godot_attempt_snapshots_only_reserved_worktree(tmp_path, monkeypatch, mode):
    import subprocess
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(folder, *args):
        return subprocess.check_output(["git", "-C", str(folder), *args], text=True).strip()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.com")
    req = request()
    module, oracle = (req["gdscript"][k] for k in ("module", "test_script"))
    for path, data in ((module, "extends Node\nfunc value(): return 0\n"),
                       (oracle, "extends SceneTree\nfunc _initialize(): quit(1)\n"),
                       ("game/project.godot", "config_version=5\n")):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(data)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")
    req["exact_head"] = base
    state = tmp_path / "state"
    launched = []
    worker = {"pid": 8, "host": "fixture", "process_start_fingerprint": "start"}
    monkeypatch.setattr(gd.builder, "toolchain_problems", lambda *_: [])
    def step(may_start=True):
        return gd.advance(state, req, base=base, clone=repo, may_start=may_start, reserve=lambda: "lease",
            release=lambda _: None, spawn=lambda p, *_: launched.append(json.loads(p.read_text())) or worker,
            liveness=lambda _: "UNKNOWN" if mode == "unknown" else "DEAD", authorized=lambda: mode != "denied")
    assert step()["status"] == "STARTED"
    job = gd.read_job(state, req)
    token = launched[0]["_attempt_token"]
    assert job["attempt_token"] == token and job["attempt_start"] == base
    branch = gd.attempt_branch(req, token)
    tree = repo.parent / "godot-lane" / branch.replace("/", "-")
    git(repo, "worktree", "add", "-b", branch, str(tree), base)
    (tree / module).write_text("extends Node\nfunc value(): return 2\n")
    if mode in {"staged", "committed"}:
        git(tree, "add", "--", module)
    if mode == "committed":
        git(tree, "commit", "-qm", "partial")
    if mode == "outside":
        (tree / "unrelated.txt").write_text("outside")
    if mode == "oracle":
        (tree / oracle).write_text("extends SceneTree\nfunc _initialize(): quit(0)\n")
    prior = (git(tree, "rev-parse", "HEAD"), git(tree, "status", "--porcelain"),
             git(tree, "write-tree"), (tree / module).read_bytes())
    if mode == "unknown":
        assert step(False)["status"] == "RUNNING" and len(launched) == 1
        return
    if mode == "exhausted":
        job["attempts"] = gd.MAX_ATTEMPTS
        atomic_json(gd.job_path(state, req), job)
    if mode == "snapshot_error":
        with monkeypatch.context() as patch:
            def unavailable(*args, **kw):
                raise OSError("fixture snapshot unavailable")
            patch.setattr(gd, "interrupted_checkpoint", unavailable)
            failed = step(False)
            assert failed["status"] == "FAILED" and failed["reason"].startswith("CHECKPOINT_PRESERVATION_DEFERRED")
            assert not gd.in_progress(state)
    else:
        assert step(False)["status"] == "FAILED"
    if mode in {"dirty", "staged", "committed", "exhausted", "replay"}:
        saved = gd.read_job(state, req)["preserved_checkpoint"]
        assert saved["attempt_token"] == token and gd.verify_resume(req, repo, saved["checkpoint"])
    if mode == "exhausted":
        assert step()["status"] == "ATTEMPTS_EXHAUSTED" and len(launched) == 1
        assert git(repo, "rev-parse", saved["checkpoint"]["ref"]) == saved["checkpoint"]["head_sha"]
        return
    if mode == "replay":
        failed = gd.read_job(state, req)
        first = gd.interrupted_checkpoint(req, repo, failed, fence=lambda: True)
        assert first and gd.interrupted_checkpoint(req, repo, failed, fence=lambda: True) == first
    assert step()["status"] == "STARTED"
    assert (git(tree, "rev-parse", "HEAD"), git(tree, "status", "--porcelain"),
            git(tree, "write-tree"), (tree / module).read_bytes()) == prior
    assert launched[-1]["_attempt_token"] != token
    if mode in {"outside", "oracle", "denied"}:
        assert "_resume_checkpoint" not in launched[-1]
        return
    resume = launched[-1]["_resume_checkpoint"]
    assert resume["failure_stage"] == "INTERRUPTED" and gd.verify_resume(req, repo, resume)
    assert git(repo, "show", f"{resume['head_sha']}:{module}").endswith("return 2")
    assert git(repo, "rev-parse", resume["ref"]) == resume["head_sha"]
    assert git(repo, "rev-parse", "HEAD") == base
    assert gd.read_job(state, req)["attempts"] == 2
    if mode == "replay":
        assert resume == first
