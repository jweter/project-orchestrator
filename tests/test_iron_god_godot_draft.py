"""Godot checkpoint publication adapter, with real Git and simulated GitHub PRs."""
from __future__ import annotations

import subprocess

import pytest

from project_orchestrator import iron_god_godot_draft as draft
from project_orchestrator import iron_god_gdscript_lane as gd
from project_orchestrator import iron_god_checkpoint_publication as cp
from project_orchestrator.state_io import atomic_json
from tests.test_iron_god_gdscript_scheduler import request


@pytest.fixture
def world(tmp_path, monkeypatch):
    clone = tmp_path / "clone"
    remote = tmp_path / "remote.git"
    root = tmp_path / "state"
    def git(folder, *args):
        return subprocess.check_output(["git", "-C", str(folder), *args], text=True).strip()
    git(tmp_path, "init", "--bare", str(remote))
    git(tmp_path, "init", "-b", "main", str(clone))
    git(clone, "config", "user.name", "Fixture")
    git(clone, "config", "user.email", "fixture@example.com")
    git(clone, "remote", "add", "origin", str(remote))
    req = request()
    module, test = (req["gdscript"][k] for k in ("module", "test_script"))
    for file, data in ((module, "extends Node\nfunc value(): return 0\n"),
                       (test, "extends SceneTree\nfunc _initialize(): quit(1)\n"),
                       ("game/project.godot", "config_version=5\n")):
        path = clone / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
    git(clone, "add", ".")
    git(clone, "commit", "-qm", "base")
    base = git(clone, "rev-parse", "HEAD")
    req["exact_head"] = base
    repo = req["repository"]
    path = gd.job_path(root, req)
    pid = "godot-" + path.stem
    branch = cp.branch_name(pid)
    state = {"pr": None, "creates": 0, "authorized": True, "protected": True, "foreign": [], "current": req,
             "lose_create": False, "lose_update": False}
    actual_run = cp._run
    def run(*args):
        if "get-url" in args:
            return f"https://github.com/{repo}.git"
        return actual_run(*args)
    monkeypatch.setattr(cp, "_run", run)
    def rows(*_):
        if state["pr"] is None:
            return []
        return [{**state["pr"], "headRefOid": cp.remote_head(clone, branch)}]
    monkeypatch.setattr(cp, "list_prs", rows)
    def open_draft(repo, br, title, body):
        assert br == branch and "remain unverified" in body
        state["creates"] += 1
        state["pr"] = {"number": 42, "url": f"https://github.com/{repo}/pull/42", "state": "OPEN", "isDraft": True,
                       "isCrossRepository": False, "headRefName": branch, "headRepository": {"nameWithOwner": repo}, "baseRefName": "main"}
        if state["lose_create"]:
            raise OSError("lost create response")
    publish = cp.publish_checkpoint
    monkeypatch.setattr(cp, "publish_checkpoint", lambda *a, **kw: publish(*a, **kw, observe_prs=rows, open_draft=open_draft))
    update = cp.update_draft
    def push(clone, br, old, head):
        cp.advance_branch(clone, br, old, head)
        if state["lose_update"]:
            raise OSError("lost update response")
    monkeypatch.setattr(cp, "update_draft", lambda *a, **kw: update(*a, **kw, observe_prs=rows, push=push))
    verify = cp.verify_draft
    monkeypatch.setattr(cp, "verify_draft", lambda *a, **kw: verify(*a, **kw, observe_prs=rows))
    def commit(value):
        (clone / module).write_text(f"extends Node\nfunc value(): return {value}\n")
        git(clone, "add", "--", module)
        git(clone, "commit", "-qm", f"candidate {value}")
        head = git(clone, "rev-parse", "HEAD")
        ref = gd.checkpoint_ref(req, head)
        git(clone, "update-ref", ref, head)
        old = gd.read_job(root, req)
        token = f"{value:012x}"
        atomic_json(path, {**old, "state": "FAILED", "request": req, "base": base, "attempt_token": token,
                           "preserved_checkpoint": {"attempt_token": token, "checkpoint": {
                               "head_sha": head, "base_sha": base, "ref": ref, "failure_stage": "INTERRUPTED",
                               "failure": "Confirmed dead worker; Godot parse, tests and full preflight unverified."}}})
        return head
    def advance():
        return draft.advance(root, req, clone, authorized=lambda: state["authorized"],
            current_request=lambda: state["current"], protection_ready=lambda _: state["protected"],
            foreign_paths=lambda observed: state["foreign"] + ([module] if state["pr"] is not None and observed is None else []))
    return state, req, clone, root, branch, commit, advance


def test_same_draft_survives_lost_create_and_update(world):
    state, req, clone, root, branch, commit, advance = world
    first = commit(1)
    state["lose_create"] = True
    with pytest.raises(OSError, match="lost create"):
        advance()
    assert gd.read_job(root, req)["draft_checkpoint"]["state"] == "CREATE_PENDING"
    state["lose_create"] = False
    state["current"] = {**req, "reserved_conflicts": [req["gdscript"]["module"]]}
    assert advance()["head_sha"] == first and state["creates"] == 1
    second = commit(2)
    state["lose_update"] = True
    with pytest.raises(OSError, match="lost update"):
        advance()
    assert gd.read_job(root, req)["draft_checkpoint"]["state"] == "UPDATE_PENDING"
    assert cp.remote_head(clone, branch) == second
    state["lose_update"] = False
    result = advance()
    assert result["number"] == 42 and result["head_sha"] == second and state["creates"] == 1
    assert advance() == result
    assert gd.read_job(root, req)["state"] == "FAILED"


@pytest.mark.parametrize("mode", ["denied", "unprotected", "foreign", "changed_request", "stale_candidate"])
def test_no_draft_without_current_claim_and_protection(world, mode):
    state, req, clone, root, branch, commit, advance = world
    commit(1)
    if mode == "denied":
        state["authorized"] = False
    elif mode == "unprotected":
        state["protected"] = False
    elif mode == "foreign":
        state["foreign"] = [req["gdscript"]["test_script"]]
    elif mode == "changed_request":
        state["current"] = {**req, "objective": "changed"}
    else:
        job = gd.read_job(root, req)
        job["attempt_token"] = "a" * 12
        atomic_json(gd.job_path(root, req), job)
    with pytest.raises(ValueError, match="UNVERIFIED"):
        advance()
    assert cp.remote_head(clone, branch) is None and state["creates"] == 0


def test_existing_draft_does_not_exempt_another_pr(world):
    state, req, clone, _, branch, commit, advance = world
    head = commit(1)
    assert advance()["head_sha"] == head
    commit(2)
    state["current"] = {**req, "reserved_conflicts": [req["gdscript"]["module"]]}
    state["foreign"] = [req["gdscript"]["module"]]
    with pytest.raises(ValueError, match="CLAIM_UNVERIFIED"):
        advance()
    assert cp.remote_head(clone, branch) == head and state["creates"] == 1


@pytest.mark.parametrize("mode", ["own_draft", "foreign", "oracle", "changed", "head_changed", "exhausted", "denied", "unprotected", "waiting", "stale_attempt", "race"])
def test_adoption_exempts_only_exact_owned_draft(world, monkeypatch, mode):
    state, req, clone, root, branch, commit, advance = world
    head = commit(1)
    pr = advance()
    job = gd.read_job(root, req)
    job["attempts"] = 1
    if mode == "exhausted":
        job["attempts"] = gd.MAX_ATTEMPTS
    if mode == "stale_attempt":
        job["attempt_token"] = "a" * 12
    if mode == "waiting":
        job["state"] = "WAITING"
        job["resume_checkpoint"] = job.pop("preserved_checkpoint")["checkpoint"]
    atomic_json(gd.job_path(root, req), job)
    current = {**req, "reserved_conflicts": [req["gdscript"]["module"]]}
    if mode == "changed":
        current["objective"] = "not the original approved request"
    if mode == "oracle":
        current["reserved_conflicts"].append(req["gdscript"]["test_script"])
    if mode == "head_changed":
        updated = commit(2)
        cp.advance_branch(clone, branch, head, updated)
    if mode == "race":
        verify = cp.verify_draft
        seen = []
        def raced(*args, **kwargs):
            seen.append(1)
            if len(seen) == 2:
                state["authorized"] = False
            return verify(*args, **kwargs)
        monkeypatch.setattr(cp, "verify_draft", raced)
    def foreign(observed):
        assert observed == pr
        return [req["gdscript"]["module"]] if mode == "foreign" else []
    before = gd.read_job(root, req)
    result = draft.adoption(root, current, clone, authorized=lambda: mode != "denied" and state["authorized"],
                            protection_ready=lambda _: mode != "unprotected", foreign_paths=foreign)
    assert result == (req if mode in {"own_draft", "waiting"} else None)
    assert gd.read_job(root, req) == before and state["creates"] == 1


@pytest.mark.parametrize("mode", ["changed", "unchanged", "lost_update", "bad_verification", "dirty", "foreign", "revoked", "wrong_workspace"])
def test_completed_godot_candidate_updates_original_draft_only(world, monkeypatch, mode):
    state, req, clone, root, branch, commit, advance = world
    old_head = commit(1)
    original = advance()
    head = old_head if mode == "unchanged" else commit(2)
    job = gd.read_job(root, req)
    author_branch = gd.attempt_branch(req, job["attempt_token"])
    workspace = clone.parent / "godot-lane" / author_branch.replace("/", "-")
    subprocess.run(["git", "-C", str(clone), "worktree", "add", "-b", author_branch, str(workspace), head], check=True)
    job.update(state="BUILT", result={"request": req["id"], "base": req["exact_head"], "head": head,
        "branch": author_branch, "workspace": str(clone if mode == "wrong_workspace" else workspace),
        "status": "BUILT_AND_VERIFIED", "preflight": {"ok": True, "head_sha": head}})
    atomic_json(gd.job_path(root, req), job)
    if mode == "dirty":
        (workspace / req["gdscript"]["module"]).write_text("extends Node\n")
    if mode == "foreign":
        state["foreign"] = [req["gdscript"]["test_script"]]
    verified = []
    def verify(request, result, **kw):
        verified.append(result["head"])
        if mode == "revoked":
            state["authorized"] = False
        return {"passed": mode != "bad_verification", "head_sha": head, "base_sha": req["exact_head"],
                "checks": [{"name": n, "ok": True} for n in ("parse", "independent_test", "canonical_preflight")]}
    monkeypatch.setattr(gd, "independent_verification", verify)
    reports = {}
    def complete():
        return draft.stage_completed(root, req, clone, authorized=lambda: state["authorized"],
            current_request=lambda: {**req, "reserved_conflicts": [req["gdscript"]["module"]]},
            protection_ready=lambda _: True, foreign_paths=lambda _: state["foreign"],
            save_report=lambda pid, report: reports.update({pid: report}))
    if mode in {"bad_verification", "dirty", "foreign", "revoked", "wrong_workspace"}:
        with pytest.raises(ValueError, match="GODOT_COMPLETION_"):
            complete()
        assert cp.remote_head(clone, branch) == old_head and not reports
        assert state["creates"] == 1
        return
    if mode == "lost_update":
        state["lose_update"] = True
        with pytest.raises(OSError, match="lost update"):
            complete()
        assert gd.read_job(root, req)["draft_checkpoint"]["state"] == "COMPLETE_PENDING"
        state["lose_update"] = False
    assert complete() == {**original, "head_sha": head}
    completed = gd.read_job(root, req)["draft_checkpoint"]
    assert completed["state"] == "COMPLETED_DRAFT" and reports[completed["verified_by"]]["head_sha"] == head
    assert cp.remote_head(clone, branch) == head and state["creates"] == 1
    assert complete() == completed["pr"]
    assert state["pr"]["isDraft"] is True  # normal CI/review handoff remains separate


@pytest.mark.parametrize("mode", ["green", "pending", "missing_canonical", "red", "lost_ready", "lost_register", "foreign", "unprotected", "revoked", "unexpected_ready"])
def test_completed_draft_handoff_to_common_publication_gate(world, monkeypatch, mode):
    import json
    from project_orchestrator import iron_god_product_lane as product
    state, req, clone, root, branch, commit, advance = world
    head = commit(1)
    advance()
    job = gd.read_job(root, req)
    pid = "godot-" + gd.job_path(root, req).stem
    job.update(state="BUILT", result={"request": req["id"], "base": req["exact_head"], "head": head,
        "status": "BUILT_AND_VERIFIED", "branch": gd.attempt_branch(req, job["attempt_token"])})
    job["draft_checkpoint"].update(state="COMPLETED_DRAFT", completion_ref=gd.checkpoint_ref(req, head), verified_by=pid)
    atomic_json(gd.job_path(root, req), job)
    current = {**req, "reserved_conflicts": [req["gdscript"]["module"]]}
    report = {"passed": True, "head_sha": head, "base_sha": req["exact_head"],
              "checks": [{"name": n, "ok": True} for n in ("parse", "independent_test", "canonical_preflight")]}
    checks = [{"name": "Canonical preflight", "status": "COMPLETED", "conclusion": "SUCCESS"}]
    if mode == "pending":
        checks[0]["status"] = "IN_PROGRESS"
    if mode == "missing_canonical":
        checks[0]["name"] = "other"
    if mode == "red":
        checks[0]["conclusion"] = "FAILURE"
    if mode == "unexpected_ready":
        state["pr"]["isDraft"] = False
    actual_run = cp._run
    ready_calls = []
    lose_ready = mode == "lost_ready"
    def run(*args):
        nonlocal lose_ready
        if "view" in args:
            return json.dumps({**state["pr"], "headRefOid": head, "statusCheckRollup": checks})
        if "ready" in args:
            ready_calls.append(1)
            state["pr"]["isDraft"] = False
            if lose_ready:
                lose_ready = False
                raise OSError("lost ready response")
            return ""
        return actual_run(*args)
    monkeypatch.setattr(cp, "_run", run)
    lane = product.ProductLane(root.parent / "runtime")
    # Keep the fixture's existing durable Godot job root while exercising real
    # common packet/publication registration and the resident entry point.
    atomic_json(lane.reports / f"{pid}-verification.json", report)
    registered = []
    lose_register = mode == "lost_register"
    def register(verifier, item):
        nonlocal lose_register
        product._add_godot_publication(lane, verifier, item, req)
        registered.append(verifier)
        if lose_register:
            lose_register = False
            raise OSError("lost registration response")
    context = {"authorized": lambda: mode != "revoked", "current_request": lambda: current,
               "protection_ready": lambda _: mode != "unprotected",
               "foreign_paths": lambda _: [req["gdscript"]["test_script"]] if mode == "foreign" else []}
    def handoff():
        return draft.handoff_completed(root, req, clone, **context, read_report=lambda _: report, register=register)
    if mode in {"foreign", "unprotected", "revoked", "unexpected_ready"}:
        with pytest.raises(ValueError, match="GODOT_READY_CLAIM_UNVERIFIED"):
            handoff()
        assert not ready_calls and not registered
        return
    if mode in {"pending", "missing_canonical", "red"}:
        assert handoff()["status"] == "WAITING_FOR_CHECKPOINT_CI"
        assert gd.read_job(root, req)["draft_checkpoint"]["state"] == "COMPLETED_DRAFT"
        assert not ready_calls and not registered
        return
    if mode in {"lost_ready", "lost_register"}:
        with pytest.raises(OSError, match="lost"):
            handoff()
        assert gd.read_job(root, req)["draft_checkpoint"]["state"] == "READY_INTENT"
    assert handoff()["status"] == "PUBLICATION_REGISTERED"
    assert gd.read_job(root, req)["state"] == "PUBLISHED"
    assert len(ready_calls) == 1 and state["creates"] == 1
    record = lane.publications()["items"][pid]
    assert record["state"] == "AWAITING_CI" and record["pr"]["number"] == 42 and record["pr"]["is_draft"] is False
    assert record["head_sha"] == head and product._verified(lane, pid, head)


@pytest.mark.parametrize("mode", ["complete", "foreign", "revoked_after_lease", "disabled"])
def test_resident_dispatches_and_completes_original_godot_draft(world, monkeypatch, mode):
    import json
    from pathlib import Path
    from types import SimpleNamespace
    from project_orchestrator import iron_god_product_lane as product
    state, req, clone, root, branch, commit, advance = world
    head = commit(1)
    pr = advance()
    job = gd.read_job(root, req)
    job["attempts"] = 1
    atomic_json(gd.job_path(root, req), job)
    current = {**req, "reserved_conflicts": [req["gdscript"]["module"]]}
    lane = product.ProductLane(root.parent / "runtime")
    live = SimpleNamespace(root=root, state_root=lane.state_root, reports=lane.reports,
                           _json=lane._json, workspaces=lane.workspaces, active=lambda: None)
    allowed = {"value": True}
    outcomes, launched, released, acquired = [], [], [], []
    context = {"authorized": lambda: allowed["value"], "current_request": lambda: current,
               "protection_ready": lambda _: True,
               "foreign_paths": lambda _: [req["gdscript"]["module"]] if mode == "foreign" else []}
    monkeypatch.setattr(product, "godot_draft_context", lambda *_: context)
    monkeypatch.setattr(product.owner_controller, "evaluate", lambda *a, **kw: SimpleNamespace(permitted=allowed["value"]))
    monkeypatch.setattr(product, "load_profiles", lambda *_: {})
    monkeypatch.setattr(product, "available_gib", lambda: 8.0)
    monkeypatch.setattr(product, "recent_pressure", lambda: False)
    monkeypatch.setattr(product.model_routing, "route", lambda *a, **kw: SimpleNamespace(model="qwen3.5:4b"))
    monkeypatch.setattr(product.local_drafter, "drafting_in_progress", lambda *_: False)
    monkeypatch.setattr(product.task_decomposer, "planning_in_progress", lambda *_: False)
    monkeypatch.setattr(product.roadmap_progress, "verifying", lambda *_: False)
    monkeypatch.setattr(product, "godot_job_outcome", lambda _l, _r, row: outcomes.append(row))
    monkeypatch.setattr(gd.builder, "toolchain_problems", lambda *_: [])
    def acquire():
        acquired.append(1)
        if mode == "revoked_after_lease":
            allowed["value"] = False
        return "lease"
    monkeypatch.setattr(product, "runtime_lease", lambda _: (acquire, released.append))
    def spawn(release_repo, release_sha, request_file, *args, **kw):
        launched.append(json.loads(request_file.read_text(encoding="utf-8")))
        return {"pid": 9, "host": "fixture", "process_start_fingerprint": "start"}
    monkeypatch.setattr(product, "spawn_godot_author", spawn)
    def step():
        product.build_godot_requests(live, req["repository"], {"local_requests": [current]}, clone, req["exact_head"],
            (clone, req["exact_head"]), object(), checkpoint_workflows=None if mode == "disabled" else {req["repository"]: "a"*40})
    step()
    if mode != "complete":
        assert not launched and state["creates"] == 1
        if mode == "revoked_after_lease":
            assert released == ["lease"] and gd.read_job(root, req)["state"] == "FAILED"
        else:
            assert not acquired
        return
    assert len(launched) == 1 and launched[0]["_resume_checkpoint"]["head_sha"] == head
    active = gd.read_job(root, req)
    author_branch = gd.attempt_branch(req, active["attempt_token"])
    workspace = clone.parent / "godot-lane" / author_branch.replace("/", "-")
    subprocess.run(["git", "-C", str(clone), "worktree", "add", "-b", author_branch, str(workspace), head], check=True)
    (workspace / req["gdscript"]["module"]).write_text("extends Node\nfunc value(): return 2\n")
    subprocess.run(["git", "-C", str(workspace), "add", "--", req["gdscript"]["module"]], check=True)
    subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "completed implementation"], check=True)
    final = subprocess.check_output(["git", "-C", str(workspace), "rev-parse", "HEAD"], text=True).strip()
    result = {"status": "BUILT_AND_VERIFIED", "request": req["id"], "base": req["exact_head"], "head": final,
              "branch": author_branch, "workspace": str(workspace), "preflight": {"ok": True, "head_sha": final}}
    atomic_json(Path(active["result_path"]), result)
    monkeypatch.setattr(product, "worker_liveness", lambda _: "DEAD")
    # A harvest must release the existing lease, but must not create a second PR.
    live.clone = lambda _: clone
    product.harvest_godot_jobs(live, object(), release_sha=req["exact_head"])
    assert released == ["lease"] and gd.read_job(root, req)["state"] == "BUILT"
    monkeypatch.setattr(gd, "independent_verification", lambda *a, **kw: {
        "passed": True, "base_sha": req["exact_head"], "head_sha": final,
        "checks": [{"name": n, "ok": True} for n in ("parse", "independent_test", "canonical_preflight")]})
    actual_run = cp._run
    ready = []
    def run(*args):
        if "view" in args:
            return json.dumps({**state["pr"], "headRefOid": cp.remote_head(clone, branch),
                "statusCheckRollup": [{"name": "Canonical preflight", "status": "COMPLETED", "conclusion": "SUCCESS"}]})
        if "ready" in args:
            ready.append(1)
            state["pr"]["isDraft"] = False
            return ""
        return actual_run(*args)
    monkeypatch.setattr(cp, "_run", run)
    register = product._add_godot_publication
    monkeypatch.setattr(product, "_add_godot_publication", lambda _l, pid, item, request: register(lane, pid, item, request))
    step()
    assert gd.read_job(root, req)["state"] == "PUBLISHED", outcomes
    record = lane.publications()["items"]["godot-" + gd.job_path(root, req).stem]
    assert record["head_sha"] == final and record["pr"]["number"] == pr["number"]
    assert record["state"] == "AWAITING_CI" and state["creates"] == 1 and ready == [1] and len(launched) == 1
