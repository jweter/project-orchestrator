from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from project_orchestrator import iron_god_product_lane as lane
from project_orchestrator import iron_god_product_slots as slots
from project_orchestrator import iron_god_worktree_cleanup as cleanup
from project_orchestrator import supervisor_runtime
from project_orchestrator.state_io import atomic_json
from tests.test_iron_god_product_lane import (
    FakeGitHub, REPOS, backlog_env, backlog_item, git, make_env, remote,
)

OWNER = SimpleNamespace(permitted=True, generation=31, supervisor_instance_id="supervisor-one")
DENIED = SimpleNamespace(permitted=False, reasons=("OWNER_CONTROL_ACTIVE",))
RELEASE = "a" * 40


@pytest.fixture(scope="module")
def slot_remote_templates(tmp_path_factory):
    """Seed once; make_env copies every repository into a private test root."""
    templates = tmp_path_factory.mktemp("slot-seeds")
    for repo in REPOS:
        remote(templates, repo.split("/")[1])
    return templates


@pytest.fixture
def world(tmp_path_factory, monkeypatch, slot_remote_templates):
    root = tmp_path_factory.mktemp("ig-slots")
    env = make_env(root / "isolated", slot_remote_templates)
    cfg = env.policy["portfolio_rotation"]
    backlog_env(env, [])
    env.policy["portfolio_rotation"].update(cfg, planning="backlog", development_slots=19,
                                            roadmap_refill=False, dev_mode=None)
    processes = {}
    launches = []
    product = lane.ProductLane(env.state)
    github = FakeGitHub()
    identity = {"decision": OWNER}

    def spawn(_release, packet_path, _handback, **_kwargs):
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
        active = slots.worker_reservation(product.root, packet) if packet.get("development_slot", {}).get("lease_worker_id") else product.active()
        assert active["launch_state"] == "SPAWN_UNCONFIRMED"
        assert active["packet_id"] == packet["packet_id"]
        assert slots.worker_reservation(product.root, packet) == active
        pid = len(launches) + 100
        processes[pid] = "ALIVE"
        launches.append(packet)
        return {"pid": pid, "process_start_fingerprint": f"fixture:{pid}", "host": "fixture"}

    def stop(row):
        processes[row["pid"]] = "DEAD"

    def step(**overrides):
        return lane.advance_product_lane(
            env.state, env.release, supervisor={}, release_sha=RELEASE,
            allow_dispatch=True, decide=lambda: identity["decision"], spawn=spawn, stop=stop,
            liveness=lambda worker: processes[worker["pid"]], resources=lambda: {"admitted": True},
            lease_pool=env.pool, capability=lambda _: None, github=github, sync=env.sync,
            owned_paths=lambda _: [], gates=lambda *_: None, policy=env.policy, **overrides)

    env.product, env.processes, env.launches, env.step, env.identity, env.github = (
        product, processes, launches, step, identity, github)
    return env


def test_slot_world_keeps_shared_templates_isolated(world, slot_remote_templates, tmp_path):
    repo = REPOS[0]
    name = repo.split("/")[1]
    template = slot_remote_templates / "github" / f"{name}.git"
    original = git(template, "rev-parse", "main")
    other = make_env(tmp_path / "other", slot_remote_templates)
    assert git(world.remotes[repo], "rev-parse", "main") == original
    git(world.remotes[repo], "branch", "private-slot-test", original)
    git(world.remotes[repo], "config", "user.name", "Slot test identity")
    for remote_path in (other.remotes[repo], template):
        assert "private-slot-test" not in git(remote_path, "branch")
        assert "Slot test identity" not in (remote_path / "config").read_text(encoding="utf-8")
        assert git(remote_path, "rev-parse", "main") == original
    for env in (world, other):
        assert Path(git(env.remotes[repo], "remote", "get-url", "origin")).resolve() == (
            env.tmp / "seed" / name
        ).resolve()


def install_milestone(env, monkeypatch, n, *, conflicting=False):
    repo = REPOS[1]
    parent = "MISSION"
    items = []
    for i in range(n):
        name = f"module_{i:02d}" if not conflicting or i != 1 else "MODULE_00"
        item = backlog_item(f"{parent}-t{i:02d}", repo)
        item.update(interfaces=[], tests=[f"tests/test_{name}.py"], roadmap_ref=f"roadmap#mission.t{i:02d}")
        item["build"]["module_path"] = f"pkg/{name}.py"
        items.append(item)
    policy = env.policy
    backlog_env(env, items)
    env.policy = policy
    plan = {"status": "ACTIVE", "parent_id": parent, "repository": repo, "roadmap_ref": "roadmap#mission",
            "subtasks": [{"key": f"t{i:02d}", "depends_on": []} for i in range(n)],
            "created_at": "2026-12-13", "slice_acceptance": ["Deliver the shared feature"],
            "objective": "Add independent helpers"}
    monkeypatch.setattr(lane.task_decomposer, "load_plans", lambda _root: [plan])
    return items


def commit_ready(env, *, with_oracle=False):
    packet = env.launches[-1]
    active = env.product.active()
    tree = Path(packet["worktree"])
    source = tree / packet["slice"]["build"]["module_path"]
    source.write_text("def add_two(value):\n    return value + 2\n", encoding="utf-8")
    if with_oracle:
        test = tree / packet["slice"]["tests"][0]
        test.write_text("from pkg.module_00 import add_two\ndef test_value():\n    assert add_two(1) == 3\n", encoding="utf-8")
    git(tree, "add", ".")
    git(tree, "-c", "user.name=Fixture", "-c", "user.email=f@example.com", "commit", "-qm", "Implement helper")
    head = git(tree, "rev-parse", "HEAD")
    slots.mark_verification_ready(env.product.root, packet, head, active["worker"]["pid"])
    return packet, active, head


def finish(env, packet, active, head, *, evidence_head=None):
    assert subprocess.run([sys.executable, "engineering/preflight.py"],
                          cwd=packet["worktree"], check=True, capture_output=True).stdout.strip() == b"ok"
    atomic_json(env.product.handbacks / (packet["packet_id"] + ".json"), {
        "schema_version": 1, "packet_id": packet["packet_id"], "project": packet["project"],
        "repository": packet["repository"], "branch": packet["branch"], "head_sha": head,
        "probe_id": packet["packet_id"], "pattern_id": "iron-god-product-turn",
        "evidence_ref": "local://fixture", "observed_at": "2026-12-13T12:00:00Z",
        "status": "PASS", "summary": "native preflight ran",
        "changed_paths": [packet["slice"]["build"]["module_path"]],
        "verification": [{"command": "python engineering/preflight.py", "ok": True,
                          "returncode": 0, "head_sha": evidence_head or head}],
    })
    env.processes[active["worker"]["pid"]] = "DEAD"


def test_nineteen_real_worktrees_refill_after_exact_head_acceptance(world, monkeypatch):
    install_milestone(world, monkeypatch, 20)
    first = None
    for i in range(19):
        turn = world.step()
        assert turn["status"] == "DISPATCHED", turn
        assert turn["workforce"]["occupied"] == i + 1
        ready = commit_ready(world)
        if i == 0:
            first = ready
    blocked = world.step()
    assert blocked["status"] == "WAITING_FOR_PRODUCT_SLOT", blocked
    assert blocked["workforce"]["occupied"] == len(world.launches) == 19
    assert len({p["branch"] for p in world.launches}) == 19
    assert all(cleanup.classify(world.product.root, Path(p["worktree"]))["class"] == "ACTIVE"
               for p in world.launches)
    assert supervisor_runtime.resident_worker_count(
        world.state, SimpleNamespace(snapshot=lambda: {"running_total": 0})) == 19
    # Recreate the durable lease reader, as the next process would.
    world.pool = type(world.pool)(world.pool.snapshot()["capacities"], world.pool.state_path)
    assert world.step()["status"] == "WAITING_FOR_PRODUCT_SLOT"
    finish(world, *first)
    turn = world.step()
    assert turn["status"] == "DISPATCHED", turn
    assert turn["harvested"] == [{"status": "ACCEPTED_LOCAL", "packet_id": first[0]["packet_id"]}]
    assert len(world.launches) == 20 and turn["workforce"]["occupied"] == 19
    ref = f"refs/iron-god/accepted/{first[0]['packet_id'].lower()}"
    assert git(world.product.clone(first[0]["repository"]), "rev-parse", ref) == first[2]
    assert len({p["packet_id"] for p in world.launches}) == len(world.launches)


def test_windows_alias_conflict_does_not_launch_sibling(world, monkeypatch):
    install_milestone(world, monkeypatch, 2, conflicting=True)
    assert world.step()["status"] == "DISPATCHED"
    commit_ready(world)
    assert world.step()["status"] == "VERIFYING_PRODUCT_SLOTS"
    assert len(world.launches) == 1


def test_preflight_for_different_head_cannot_advance_ref(world, monkeypatch):
    install_milestone(world, monkeypatch, 1)
    assert world.step()["status"] == "DISPATCHED"
    packet, active, head = commit_ready(world)
    assert world.step()["status"] == "VERIFYING_PRODUCT_SLOTS"
    finish(world, packet, active, head, evidence_head=RELEASE)
    result = world.step()
    assert result["harvested"] == [{"status": "BLOCKED", "packet_id": packet["packet_id"]}]
    receipt = world.product.reports / (packet["packet_id"] + "-verification.json")
    assert json.loads(receipt.read_text(encoding="utf-8"))["passed"] is False
    assert not world.product.publications()["items"]


def test_unknown_liveness_and_owner_revocation_preserve_worktrees(world, monkeypatch):
    install_milestone(world, monkeypatch, 2)
    assert world.step()["status"] == "DISPATCHED"
    packet, active, _ = commit_ready(world)
    pid = active["worker"]["pid"]
    world.processes[pid] = "UNKNOWN"
    assert world.step()["status"] == "PRODUCT_WORKER_LIVENESS_UNVERIFIED"
    assert len(world.launches) == 1
    world.processes[pid] = "ALIVE"
    assert world.step()["status"] == "DISPATCHED"
    world.identity["decision"] = DENIED
    assert world.step()["status"] == "WORKER_STOPPED_AUTHORITY_REVOKED"
    assert Path(packet["worktree"]).exists()
    assert world.product.occupied() == 0
    assert len(world.launches) == 2


def test_verification_does_not_occupy_ollama_lease_while_waiting_for_native_admission(world):
    blocker = world.pool.acquire("native-windows", slots.PREFLIGHT_WORKER)
    waited = []

    def wait(seconds):
        waited.append(seconds)
        assert world.pool.release(slots.PREFLIGHT_WORKER, blocker.lease_id)

    def verify():
        assert world.pool.snapshot()["running"].get("resource:ollama", 0) == 0
        return "verified"

    assert slots.preflight_turn(world.pool, pid=blocker.owner_pid, check=lambda: None,
                                admitted=lambda: True, verify=verify, wait=wait) == "verified"
    assert waited == [2.0]


def test_worker_waits_for_bound_process_and_never_runs_another_identity(world, monkeypatch):
    install_milestone(world, monkeypatch, 1)
    world.step()
    packet = world.launches[0]
    active = world.product.active()
    worker = active["worker"]
    atomic_json(world.product.active_path, {**active, "launch_state": "SPAWN_UNCONFIRMED", "worker": None})

    def finish_launch(_seconds):
        atomic_json(world.product.active_path, active)

    assert slots.await_confirmed_worker(world.product.root, packet, worker,
                                        authorized=lambda: True, wait=finish_launch)
    assert not slots.await_confirmed_worker(world.product.root, packet, {**worker, "pid": 99},
                                            authorized=lambda: True, wait=finish_launch)
    assert not slots.await_confirmed_worker(world.product.root, packet, worker, authorized=lambda: False)


def test_generation_drain_harvests_without_dispatching_new_slices(world, monkeypatch):
    install_milestone(world, monkeypatch, 2)
    assert world.step()["status"] == "DISPATCHED"
    started = commit_ready(world)
    assert world.step(draining=True)["reason"] == "SUPERVISOR_GENERATION_DRAIN"
    finish(world, *started)
    assert world.step(draining=True)["reason"] == "SUPERVISOR_GENERATION_DRAIN"
    assert world.product.occupied() == 0
    assert len(world.launches) == 1


def fail_committed_preflight(world, monkeypatch, *, wrong_head=False, dirty=False, with_oracle=False):
    install_milestone(world, monkeypatch, 1)
    assert world.step()["status"] == "DISPATCHED"
    packet, active, head = commit_ready(world, with_oracle=with_oracle)
    assert world.step()["status"] == "VERIFYING_PRODUCT_SLOTS"
    # Simulate the native failure handback with a real nonzero process exit.
    proc = subprocess.run([sys.executable, "-c", "raise SystemExit(1)"],
                          cwd=packet["worktree"], capture_output=True)
    atomic_json(world.product.handbacks / (packet["packet_id"] + ".json"), {
        "schema_version": 1, "packet_id": packet["packet_id"], "project": packet["project"],
        "repository": packet["repository"], "branch": packet["branch"], "head_sha": head,
        "probe_id": packet["packet_id"], "pattern_id": "iron-god-product-turn",
        "evidence_ref": "local://fixture", "observed_at": "2026-12-13T12:00:00Z",
        "status": "FAIL", "summary": "canonical preflight failed",
        "changed_paths": [packet["slice"]["build"]["module_path"]],
        "verification": [{"command": "python engineering/preflight.py", "ok": False,
                          "returncode": proc.returncode, "head_sha": RELEASE if wrong_head else head}],
    })
    if dirty:
        (Path(packet["worktree"]) / "uncommitted.txt").write_text("not committed", encoding="utf-8")
    world.processes[active["worker"]["pid"]] = "DEAD"
    return packet, active, head


def test_failed_exact_head_is_pinned_as_incomplete_before_slot_release(world, monkeypatch):
    packet, active, head = fail_committed_preflight(world, monkeypatch)
    result = world.step(draining=True)
    assert result["harvested"][0]["status"] == "BLOCKED"
    receipt = json.loads((world.product.reports / (packet["packet_id"] + "-checkpoint.json")).read_text())
    assert receipt["head_sha"] == head and receipt["lease_id"] == active["lease_id"]
    assert receipt["slice_id"] == packet["slice"]["id"]
    assert receipt["remaining_criteria"] == packet["planning"]["acceptance_criteria"]
    assert receipt["published"] is False and receipt["completion_verified"] is False
    assert git(world.product.clone(packet["repository"]), "rev-parse", receipt["ref"]) == head
    assert world.product.occupied() == 0 and not world.product.publications()["items"]
    assert not world.github.pushed
    assert world.product.ledger()["packets"][packet["packet_id"]]["state"] == "BLOCKED"


@pytest.mark.parametrize("condition", ["wrong_head", "dirty", "scope"])
def test_incomplete_checkpoint_rejects_unverified_source(world, monkeypatch, condition):
    packet, _, _ = fail_committed_preflight(world, monkeypatch, wrong_head=condition == "wrong_head",
                                            dirty=condition == "dirty")
    if condition == "scope":
        monkeypatch.setattr(lane, "supervisor_recheck", lambda *_: (False, [{"name": "scope", "ok": False}]))
    world.step(draining=True)
    assert not (world.product.reports / (packet["packet_id"] + "-checkpoint.json")).exists()
    assert not world.github.pushed and not world.product.publications()["items"]


def test_crash_after_checkpoint_ledger_save_recovers_slot_without_second_attempt(world, monkeypatch):
    packet, _, head = fail_committed_preflight(world, monkeypatch)
    original = lane.backlog.record_item
    def crash(*args, **kwargs):
        if kwargs.get("outcome") == "FAIL: canonical preflight failed":
            raise OSError("simulated crash after ledger save")
        return original(*args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(lane.backlog, "record_item", crash)
        result = world.step(draining=True)
        assert result["status"] == "PRODUCT_VERIFICATION_STATE_UNVERIFIED"
    assert world.product.occupied() == 1
    assert world.product.ledger()["packets"][packet["packet_id"]]["exact_head_sha"] == head
    result = world.step(draining=True)
    assert result["harvested"] == [{"status": "INCOMPLETE_CHECKPOINT_RECOVERED", "packet_id": packet["packet_id"]}]
    assert world.product.occupied() == 0 and len(world.launches) == 1
    row = lane.backlog.load_state(world.product.root)["items"][packet["slice"]["id"]]
    assert row["outcome"] == "FAIL: canonical preflight failed" and row["attempts"] == 1
    assert not world.github.pushed


def test_crash_before_checkpoint_ledger_save_replays_same_pin(world, monkeypatch):
    packet, _, head = fail_committed_preflight(world, monkeypatch)
    original = lane.ProductLane.save
    def crash(self, updated, before):
        if updated["packets"][packet["packet_id"]]["state"] == "BLOCKED":
            raise OSError("simulated crash before ledger save")
        return original(self, updated, before)
    with monkeypatch.context() as patch:
        patch.setattr(lane.ProductLane, "save", crash)
        assert world.step(draining=True)["status"] == "PRODUCT_VERIFICATION_STATE_UNVERIFIED"
    path = world.product.reports / (packet["packet_id"] + "-checkpoint.json")
    previous = path.read_bytes()
    row = json.loads(previous)
    assert world.product.occupied() == 1
    assert git(world.product.clone(packet["repository"]), "rev-parse", row["ref"]) == head
    world.step(draining=True)
    assert path.read_bytes() == previous and world.product.occupied() == 0
    assert len(world.launches) == 1 and not world.github.pushed


def test_corrupt_checkpoint_pin_never_releases_crashed_reservation(world, monkeypatch):
    packet, _, head = fail_committed_preflight(world, monkeypatch)
    original = lane.backlog.record_item
    def crash(*args, **kwargs):
        if kwargs.get("outcome") == "FAIL: canonical preflight failed":
            raise OSError("simulated crash after ledger save")
        return original(*args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(lane.backlog, "record_item", crash)
        world.step(draining=True)
    row = json.loads((world.product.reports / (packet["packet_id"] + "-checkpoint.json")).read_text())
    git(world.product.clone(packet["repository"]), "update-ref", row["ref"], packet["base_sha"], head)
    world.step(draining=True)
    assert world.product.occupied() == 1 and len(world.launches) == 1 and not world.github.pushed


def checkpoint_commissioning(world, monkeypatch, *, interrupted=False, with_oracle=False, real_git=False):
    from project_orchestrator import iron_god_resident_checkpoints as cp
    packet, active, head = fail_committed_preflight(world, monkeypatch, with_oracle=with_oracle)
    world.step(draining=True)  # preserve, release old worker; no publication on a generation drain
    calls = []
    world.policy["portfolio_rotation"]["checkpoint_publication"] = True
    monkeypatch.setattr(cp, "protection_ready", lambda _: True)
    def publish(clone, row, *, authorized, current_claim, protection_ready):
        assert authorized() and current_claim() and protection_ready(row["repository"])
        assert row["head_sha"] == head and row["packet_id"] == packet["packet_id"]
        assert world.product.occupied() == 0
        calls.append(row["head_sha"])
        if real_git:
            cp.transport.create_branch(clone, cp.transport.branch_name(row["packet_id"]), head)
        if interrupted and len(calls) == 1:
            raise OSError("simulated response lost")
        return {"number": 42, "url": f"https://github.com/{row['repository']}/pull/42",
                "head_sha": head, "branch": cp.transport.branch_name(row["packet_id"]), "is_draft": True}
    monkeypatch.setattr(cp.transport, "publish_checkpoint", publish)
    return cp, packet, active, head, calls


def test_resident_publishes_exact_incomplete_draft_without_acceptance(world, monkeypatch):
    cp, packet, _, head, calls = checkpoint_commissioning(world, monkeypatch)
    world.step()
    pub = world.product.publications()["items"][packet["packet_id"]]
    assert pub["state"] == "CHECKPOINT_DRAFT" and pub["pr"]["head_sha"] == head
    state = lane.backlog.load_state(world.product.root)["items"][packet["slice"]["id"]]
    assert state["outcome"] == lane.backlog.CHECKPOINT_INCOMPLETE and state["attempts"] == 1
    assert state["engineering_failure_packets"][packet["packet_id"]] == "NATIVE_PREFLIGHT_FAILED"
    assert world.product.ledger()["packets"][packet["packet_id"]]["state"] == "BLOCKED"
    assert cp.checkpoint_owned_paths(world.product, lambda _: [], packet["repository"]) == pub["reserved_paths"]
    assert cp.checkpoint_owned_paths(world.product, lambda _: [], REPOS[0]) == []
    assert cleanup.classify(world.product.root, Path(packet["worktree"]))["class"] == "PUBLICATION_OPEN"
    world.step()
    assert len(calls) == len(world.launches) == 1 and not world.github.pushed


def test_resident_recovers_publication_intent_after_transport_error(world, monkeypatch):
    _, packet, _, head, calls = checkpoint_commissioning(world, monkeypatch, interrupted=True)
    world.step()
    pub = world.product.publications()["items"][packet["packet_id"]]
    assert pub["state"] == "CHECKPOINT_PENDING" and "response lost" in pub["reason"]
    # A stale worker result or scheduling note cannot steal the pending claim.
    lane.backlog.record_item(world.product.root, packet["slice"]["id"], packet_id=packet["packet_id"], outcome="FAIL")
    lane.backlog.record_block(world.product.root, packet["slice"]["id"], outcome="BLOCKED_CONFLICT")
    world.step()
    assert world.product.publications()["items"][packet["packet_id"]]["state"] == "CHECKPOINT_DRAFT"
    assert calls == [head, head] and len(world.launches) == 1


def test_checkpoint_publication_denied_owner_never_calls_transport(world, monkeypatch):
    _, packet, _, _, calls = checkpoint_commissioning(world, monkeypatch)
    world.identity["decision"] = DENIED
    world.step()
    assert not calls and packet["packet_id"] not in world.product.publications()["items"]


def test_checkpoint_publication_never_treats_corrupt_ledger_as_empty(world, monkeypatch):
    _, _, _, _, calls = checkpoint_commissioning(world, monkeypatch)
    world.product.publications_path.write_text("{broken", encoding="utf-8")
    assert world.step()["status"] == "PRODUCT_PUBLICATION_STATE_UNVERIFIED"
    assert not calls and world.product.publications_path.read_text() == "{broken"


def test_checkpoint_holds_only_its_slice_and_unrelated_work_still_dispatches(world, monkeypatch):
    _, packet, _, _, calls = checkpoint_commissioning(world, monkeypatch)
    path = world.release / lane.backlog.BACKLOG_PATH
    data = json.loads(path.read_text())
    other = backlog_item("OTHER", REPOS[0])
    data["items"].append(other)
    path.write_text(json.dumps(data), encoding="utf-8")
    result = world.step()
    assert result["status"] == "DISPATCHED" and result["repository"] == REPOS[0], result
    assert len(calls) == 1 and len(world.launches) == 2
    assert world.product.publications()["items"][packet["packet_id"]]["state"] == "CHECKPOINT_DRAFT"


def test_checkpoint_commissioning_does_not_run_when_protection_is_missing(world, monkeypatch):
    cp, packet, _, _, calls = checkpoint_commissioning(world, monkeypatch)
    monkeypatch.setattr(cp, "protection_ready", lambda _: False)
    world.step()
    assert not calls and packet["packet_id"] not in world.product.publications()["items"]


@pytest.mark.parametrize("mode", ["complete", "test_tamper", "no_change", "outside", "failed_preflight", "stale_preflight", "baseline_match"])
def test_checkpoint_worker_resumes_exact_code_and_preserves_oracle(world, monkeypatch, mode):
    import copy
    from scripts import iron_god_product_worker as worker
    packet, _, head = fail_committed_preflight(world, monkeypatch, with_oracle=True)
    world.step(draining=True)
    clone = world.product.clone(packet["repository"])
    branch = "checkpoint-test-" + mode
    tree = world.tmp / "ct"
    git(clone, "worktree", "add", "-b", branch, str(tree), head)
    resumed = copy.deepcopy(packet)
    resumed.update(packet_id="CONTINUATION-1", base_sha=head, branch=branch, worktree=str(tree))
    resumed["planning"]["source_head_sha"] = head
    resumed["continuation"] = {"original_base_sha": packet["base_sha"], "checkpoint_packet_id": packet["packet_id"],
        "head_sha": head, "failure_tail": "fixture native check failure", "pr": {"number": 42,
        "branch": "iron-god/checkpoint/" + packet["packet_id"].lower(), "head_sha": head, "is_draft": True,
        "url": f"https://github.com/{packet['repository']}/pull/42"}}
    module = resumed["slice"]["build"]["module_path"]
    test = resumed["slice"]["tests"][0]
    oracle = (tree / test).read_bytes()
    checks = []
    def agent(ws, prompt, files, check):
        check()
        assert files == [module] and "fixture native check failure" in prompt
        if mode != "no_change":
            with (ws / module).open("a", encoding="utf-8") as f:
                f.write("\n# corrected candidate\n")
        if mode == "test_tamper":
            (ws / test).write_text("# replaced oracle", encoding="utf-8")
        if mode == "outside":
            (ws / "unauthorized.py").write_text("# out of scope", encoding="utf-8")
    def gate(ws, base, paths):
        assert base == packet["base_sha"] and set(paths) == {module, test}
        checks.append(base)
    def native(ws, check, timeout):
        check()
        ok = mode != "failed_preflight"
        return {"command": "python engineering/preflight.py", "head_sha": head if mode == "stale_preflight" else git(ws, "rev-parse", "HEAD"),
                "ok": ok, "returncode": 0 if ok else 1, "baseline_match": mode == "baseline_match",
                "output_tail": "fixture"}
    result = worker.execute_product_packet(resumed, authority=lambda: True, run_agent=agent, gates=gate,
        preflight=native, format_files=lambda *_: "unchanged", directed_tests=lambda *_: {"ok": True})
    expected = {"complete": "PASS", "test_tamper": "REVIEW_REQUIRED", "outside": "REVIEW_REQUIRED",
                "no_change": "FAIL", "failed_preflight": "FAIL", "stale_preflight": "ENVIRONMENT_FAILURE",
                "baseline_match": "ENVIRONMENT_FAILURE"}[mode]
    assert result["status"] == expected, result
    if mode in {"complete", "failed_preflight"}:
        assert result["head_sha"] != head and checks == [packet["base_sha"]]
        assert (tree / test).read_bytes() == oracle
        assert git(tree, "rev-parse", "HEAD^") == head
        assert result["verification"][-1]["head_sha"] == result["head_sha"]
    elif mode in {"stale_preflight", "baseline_match"}:
        assert result["head_sha"] != head and checks == [packet["base_sha"]]
        assert "CHECKPOINT_NATIVE_EVIDENCE_UNVERIFIED" in result["summary"]
    else:
        assert git(tree, "rev-parse", "HEAD") == head and not checks


@pytest.mark.parametrize("early_partial", [False, True, "interrupted", "interrupted_after_ledger"])
def test_resident_repeated_continuation_of_same_draft_until_completion(world, monkeypatch, early_partial):
    from scripts import iron_god_product_worker as worker
    cp, packet, _, head, creates = checkpoint_commissioning(world, monkeypatch, with_oracle=True, real_git=True)
    pid = packet["packet_id"]
    world.step()
    draft = world.product.publications()["items"][pid]["pr"]
    updated = []
    ready = []
    def observe(clone, repo, pid, pr):
        assert cp.transport.remote_head(clone, pr["branch"]) == pr["head_sha"]
        return pr
    monkeypatch.setattr(cp.transport, "verify_draft", observe)
    monkeypatch.setattr(cp.transport, "other_pr_paths", lambda *_: [])
    def update(clone, repo, checkpoint_id, pr, new_head, *, candidate_ref, authorized, current_claim, protection_ready):
        assert authorized() and current_claim() and protection_ready(repo)
        assert checkpoint_id == pid and pr["number"] == draft["number"] and pr["is_draft"]
        assert git(clone, "rev-parse", candidate_ref) == new_head
        git(clone, "merge-base", "--is-ancestor", pr["head_sha"], new_head)
        cp.transport.advance_branch(clone, pr["branch"], pr["head_sha"], new_head)
        updated.append(new_head)
        return {**pr, "head_sha": new_head}
    monkeypatch.setattr(cp.transport, "update_draft", update)
    def mark_ready(repo, checkpoint_id, pr, *, authorized, current_claim, ready_intent):
        assert authorized() and current_claim() and ready_intent and checkpoint_id == pid
        assert cp.transport.remote_head(world.product.clone(repo), pr["branch"]) == pr["head_sha"]
        ready.append(pr["head_sha"])
        world.github.branches[pr["number"]] = pr["branch"]
        world.github.heads[pr["branch"]] = pr["head_sha"]
        world.github.settled = False
        return True
    monkeypatch.setattr(cp.transport, "ready_checkpoint", mark_ready)
    # Exercise scheduler -> canonical dispatch -> actual worker -> exact-head slot harvest -> original PR.
    interruption_case = isinstance(early_partial, str)
    world.policy["portfolio_rotation"].update(checkpoint_continuation=True, early_test_checkpoints=early_partial is True,
                                                interrupted_checkpoints=interruption_case)
    previous = head
    for complete in (False, True):
        turn = world.step() if len(world.launches) == 1 else {"status": "DISPATCHED"}
        assert turn["status"] == "DISPATCHED", turn
        resumed = world.launches[-1]
        active = world.product.active()
        assert resumed["base_sha"] == previous and resumed["continuation"]["checkpoint_packet_id"] == pid
        assert resumed["continuation"]["original_base_sha"] == packet["base_sha"]
        assert slots.worker_reservation(world.product.root, resumed) == active
        module = resumed["slice"]["build"]["module_path"]
        test = resumed["slice"]["tests"][0]
        tree = Path(resumed["worktree"])
        oracle = (tree / test).read_bytes()
        def agent(ws, prompt, files, check):
            check()
            assert files == [module]
            with (ws / module).open("a", encoding="utf-8") as f:
                f.write("\n# continued " + str(complete) + "\n")
        def native(ws, check, timeout):
            check()
            return {"command": "python engineering/preflight.py", "head_sha": git(ws, "rev-parse", "HEAD"),
                    "ok": complete, "returncode": 0 if complete else 1, "output_tail": "fixture check"}
        def targeted(ws, mod, test_path, check):
            check()
            if early_partial and not complete:
                return {"ok": False, "returncode": 1, "command": f"python -m pytest -q {test_path}",
                        "output_tail": f"E   assert 1 == 2\nFAILED {test_path}::test_value - AssertionError"}
            return {"ok": True}
        if interruption_case and not complete:
            original_head = git(tree, "rev-parse", "HEAD")
            agent(tree, "", [module], lambda: None)
            original_status = git(tree, "status", "--porcelain")
            world.processes[active["worker"]["pid"]] = "DEAD"
            if early_partial == "interrupted_after_ledger":
                old_save = lane.ProductLane.save
                def save(self, updated, prior):
                    if updated["packets"][resumed["packet_id"]]["state"] == "PARKED":
                        old_save(self, updated, prior)
                        raise RuntimeError("interrupted continuation ledger crash")
                    return old_save(self, updated, prior)
                with monkeypatch.context() as patch:
                    patch.setattr(lane.ProductLane, "save", save)
                    with pytest.raises(RuntimeError, match="interrupted continuation ledger crash"):
                        world.step(draining=True)
            world.step(draining=True)
            assert git(tree, "rev-parse", "HEAD") == original_head
            assert git(tree, "status", "--porcelain") == original_status
            assert (tree / test).read_bytes() == oracle
            partial = world.product.publications()["items"][pid]
            assert partial["state"] == "CHECKPOINT_UPDATE_PENDING" and not partial["pending_complete"]
            assert partial["last_resume"]["status"] == "ENVIRONMENT_FAILURE"
            assert world.product.occupied() == 0
            previous = partial["pending_head"]
            world.step()
            assert updated[-1] == previous and len(creates) == 1
            continue
        original_mark = slots.mark_verification_ready
        with monkeypatch.context() as patch:
            patch.setattr(slots, "mark_verification_ready", lambda root, packet, head, _pid:
                          original_mark(root, packet, head, active["worker"]["pid"]))
            handback = worker.execute_product_packet(resumed, authority=lambda: True, run_agent=agent,
                gates=lambda *_: None, preflight=native, format_files=lambda *_: "unchanged",
                directed_tests=targeted)
        assert handback["status"] == ("PASS" if complete else "FAIL"), handback
        if early_partial and not complete:
            assert handback["summary"] == "CHECKPOINT_CONTINUATION_TESTS_FAILED"
            assert handback["verification"][-1]["checkpoint_stage"] == "SLICE_TESTS"
        assert (tree / test).read_bytes() == oracle
        atomic_json(world.product.handbacks / (resumed["packet_id"] + ".json"), handback)
        world.processes[active["worker"]["pid"]] = "DEAD"
        world.step(draining=True)  # move receipt to verification
        world.step(draining=True)  # harvest, stage durable update
        assert world.product.publications()["items"][pid]["state"] == "CHECKPOINT_UPDATE_PENDING"
        assert world.product.occupied() == 0
        previous = handback["head_sha"]
        # For the first failed resume, the same pass updates the draft and starts its next worker.
        world.step()
        assert updated[-1] == previous and len(creates) == 1
    pub = world.product.publications()["items"][pid]
    assert pub["state"] == "CHECKPOINT_READY_PENDING" and pub["head_sha"] == previous
    assert len(world.launches) == 3 and len(updated) == 2 and not ready
    world.step()
    pub = world.product.publications()["items"][pid]
    assert pub["state"] == "AWAITING_CI" and pub["pr"]["is_draft"] is False and ready == [previous]
    row = lane.backlog.load_state(world.product.root)["items"][packet["slice"]["id"]]
    assert row["outcome"] == "ACCEPTED_LOCAL" and row["checkpoint_completion"]["head_sha"] == previous
    assert row["checkpoint_completion"]["resume_packets"] == [p["packet_id"] for p in world.launches[1:]]
    assert len(world.product.publications()["items"]) == 1 and not world.github.merged
    assert pub["readiness"]["reason"] == "REVIEW_SETTLE_WINDOW"
    world.github.settled = True
    world.step()
    assert world.github.merged == [(packet["repository"], draft["number"], previous)]
    assert world.product.publications()["items"][pid]["state"] == "MERGED"
    assert lane.backlog.load_state(world.product.root)["items"][packet["slice"]["id"]]["outcome"] == "MERGED"


@pytest.mark.parametrize("mode", ["assertion", "disabled", "collection", "tampered", "stale", "forged_oracle"])
def test_initial_failed_slice_test_checkpoint(world, monkeypatch, mode):
    from scripts import iron_god_product_worker as worker
    from project_orchestrator import iron_god_resident_checkpoints as cp
    install_milestone(world, monkeypatch, 1)
    world.policy["portfolio_rotation"].update(checkpoint_publication=True, checkpoint_continuation=True,
                                                early_test_checkpoints=mode != "disabled")
    assert world.step()["status"] == "DISPATCHED"
    packet = world.launches[-1]
    active = world.product.active()
    module = packet["slice"]["build"]["module_path"]
    test = packet["slice"]["tests"][0]
    tree = Path(packet["worktree"])
    runs = []
    def agent(ws, prompt, files, check):
        check()
        assert files == [module]
        (ws / module).write_text("def add_two(value):\n    return value + 1\n", encoding="utf-8")
    def quick(ws, mod, path, check):
        check()
        runs.append(path)
        if mode == "assertion":
            return worker.quick_test(ws, path)
        if mode == "tampered" and len(runs) >= 2:
            (ws / test).write_text("def test_fake(): pass\n", encoding="utf-8")
        return {"command": f"python -m pytest -q {path}", "returncode": 2 if mode == "collection" else 1,
                "ok": False, "output_tail": f"E   assert 2 == 3\nFAILED {path}::test_example - AssertionError"}
    monkeypatch.setattr(worker, "slice_checks", quick)
    original_mark = slots.mark_verification_ready
    monkeypatch.setattr(slots, "mark_verification_ready", lambda root, packet, head, _pid:
                        original_mark(root, packet, head, active["worker"]["pid"]))
    handback = worker.execute_product_packet(packet, authority=lambda: True, run_agent=agent,
        gates=lambda *_: None, preflight=lambda *_: pytest.fail("failed targeted tests must not run native preflight"),
        format_files=lambda *_: "unchanged")
    assert handback["status"] == "FAIL", handback
    assert handback["summary"] == "SLICE_TESTS_FAILED", handback
    pid = packet["packet_id"]
    if mode == "stale":
        handback["verification"][-1]["head_sha"] = packet["base_sha"]
    if mode == "forged_oracle":
        # Even an exact receipt from a faulty worker cannot replace the admitted test oracle.
        (tree / test).write_text("def test_fake(): pass\n", encoding="utf-8")
        git(tree, "add", "--", test)
        git(tree, "-c", "user.name=Fixture", "-c", "user.email=f@example.com", "commit", "-qm", "alter oracle")
        head = git(tree, "rev-parse", "HEAD")
        handback["head_sha"] = handback["verification"][-1]["head_sha"] = head
        original_mark(world.product.root, packet, head, active["worker"]["pid"])
    atomic_json(world.product.handbacks / (pid + ".json"), handback)
    world.processes[active["worker"]["pid"]] = "DEAD"
    world.step(draining=True)
    world.step(draining=True)
    report = world.product.reports / (pid + "-checkpoint.json")
    if mode != "assertion":
        assert not report.exists()
        assert not world.product.publications()["items"]
        return
    row = json.loads(report.read_text())
    assert row["failure_stage"] == "SLICE_TESTS" and row["preflight_returncode"] is None
    assert row["completion_verified"] is False and row["preflight_passed"] is False
    assert git(world.product.clone(packet["repository"]), "rev-parse", row["ref"]) == handback["head_sha"]
    history = lane.backlog.load_state(world.product.root)["items"][packet["slice"]["id"]]
    assert history["outcome"] == "FAIL: SLICE_TESTS_FAILED" and history["test_failed_packets"] == [pid]
    calls = []
    monkeypatch.setattr(cp, "protection_ready", lambda _: True)
    monkeypatch.setattr(cp.transport, "publish_checkpoint", lambda clone, row, **kw:
        calls.append(row) or {"number": 42, "url": f"https://github.com/{row['repository']}/pull/42",
            "head_sha": row["head_sha"], "branch": cp.transport.branch_name(pid), "is_draft": True})
    monkeypatch.setattr(cp.transport, "verify_draft", lambda *_: (_ for _ in ()).throw(RuntimeError("fixture pause")))
    world.step()
    assert len(calls) == 1 and world.product.publications()["items"][pid]["state"] == "CHECKPOINT_DRAFT"
    history = lane.backlog.load_state(world.product.root)["items"][packet["slice"]["id"]]
    assert history["outcome"] == lane.backlog.CHECKPOINT_INCOMPLETE and history["test_failed_packets"] == [pid]
    assert not world.github.merged and len(world.launches) == 1


@pytest.mark.parametrize("mode", ["dirty", "committed", "outside", "tampered", "alive", "denied", "disabled", "corrupt", "crash_before_ledger", "crash_after_ledger"])
def test_interrupted_worker_preserves_only_exact_approved_work(world, monkeypatch, mode):
    from scripts import iron_god_product_worker as worker
    from project_orchestrator import iron_god_resident_checkpoints as cp
    install_milestone(world, monkeypatch, 1)
    world.policy["portfolio_rotation"].update(checkpoint_publication=True, checkpoint_continuation=True,
                                                interrupted_checkpoints=mode != "disabled")
    assert world.step()["status"] == "DISPATCHED"
    packet = world.launches[-1]
    active = world.product.active()
    tree = Path(packet["worktree"])
    plan = worker.validate_plan(packet["slice"]["build"], tree, packet["base_sha"], packet)
    module, test = plan["module_path"], plan["test_path"]
    (tree / module).write_text("def add_two(value):\n    return value + 1\n", encoding="utf-8")
    (tree / test).write_text(worker.render_tests(plan), encoding="utf-8")
    if mode == "outside":
        (tree / "unrelated.py").write_text("# not approved\n", encoding="utf-8")
    if mode == "tampered":
        (tree / test).write_text("def test_fake(): pass\n", encoding="utf-8")
    if mode == "committed":
        git(tree, "add", "--", module, test)
        git(tree, "-c", "user.name=Fixture", "-c", "user.email=f@example.com", "commit", "-qm", "partial code")
        slots.mark_verification_ready(world.product.root, packet, git(tree, "rev-parse", "HEAD"), active["worker"]["pid"])
        world.step(draining=True)
    if mode == "corrupt":
        world.product.handbacks.mkdir(parents=True, exist_ok=True)
        (world.product.handbacks / (packet["packet_id"] + ".json")).write_text("{broken", encoding="utf-8")
    original_head = git(tree, "rev-parse", "HEAD")
    original_status = git(tree, "status", "--porcelain", "--untracked-files=all")
    original_index = git(tree, "write-tree")
    original_bytes = (tree / module).read_bytes(), (tree / test).read_bytes()
    if mode != "alive":
        world.processes[active["worker"]["pid"]] = "DEAD"
    if mode == "denied":
        world.identity["decision"] = DENIED
    pid = packet["packet_id"]
    report = world.product.reports / (pid + "-checkpoint.json")
    if mode in {"crash_before_ledger", "crash_after_ledger"}:
        old_save = lane.ProductLane.save
        def save(self, updated, previous):
            if updated["packets"][pid]["state"] == "PARKED":
                if mode == "crash_after_ledger":
                    old_save(self, updated, previous)
                raise RuntimeError("simulated resident crash")
            return old_save(self, updated, previous)
        with monkeypatch.context() as patch:
            patch.setattr(lane.ProductLane, "save", save)
            with pytest.raises(RuntimeError, match="simulated resident crash"):
                world.step(draining=True)
        first = json.loads(report.read_text())
        assert world.product.active()["packet_id"] == pid
        world.step(draining=True)
        assert json.loads(report.read_text()) == first
    else:
        world.step(draining=True)
    if mode not in {"dirty", "committed", "crash_before_ledger", "crash_after_ledger"}:
        assert not report.exists()
        assert not world.product.publications()["items"]
        return
    row = json.loads(report.read_text())
    assert row["failure_stage"] == "INTERRUPTED" and row["liveness"] == "DEAD"
    assert row["completion_verified"] is False and row["preflight_passed"] is False
    assert git(tree, "rev-parse", "HEAD") == original_head
    assert git(tree, "status", "--porcelain", "--untracked-files=all") == original_status
    assert git(tree, "write-tree") == original_index
    assert ((tree / module).read_bytes(), (tree / test).read_bytes()) == original_bytes
    clone = world.product.clone(packet["repository"])
    assert git(clone, "rev-parse", row["ref"]) == row["head_sha"]
    assert git(clone, "show", f"{row['head_sha']}:{module}") == original_bytes[0].decode().replace("\r\n", "\n").strip()
    record = world.product.ledger()["packets"][pid]
    assert record["state"] == "PARKED" and record["worker_status"] == "ENVIRONMENT_FAILURE"
    assert record["exact_head_sha"] == row["head_sha"]
    history = lane.backlog.load_state(world.product.root)["items"][packet["slice"]["id"]]
    assert history["outcome"] == "ENVIRONMENT_FAILURE: WORKER_EXITED_WITHOUT_HANDBACK"
    assert history["attempts"] == 1 and not history.get("test_failed_packets")
    assert world.product.occupied() == 0
    calls = []
    monkeypatch.setattr(cp, "protection_ready", lambda _: True)
    monkeypatch.setattr(cp.transport, "publish_checkpoint", lambda clone, row, **kw:
        calls.append(row) or {"number": 42, "url": f"https://github.com/{row['repository']}/pull/42",
            "head_sha": row["head_sha"], "branch": cp.transport.branch_name(pid), "is_draft": True})
    monkeypatch.setattr(cp.transport, "verify_draft", lambda *_: (_ for _ in ()).throw(RuntimeError("fixture pause")))
    world.step()
    assert len(calls) == 1 and world.product.publications()["items"][pid]["state"] == "CHECKPOINT_DRAFT"
    assert len(world.launches) == 1 and not world.github.merged
    monkeypatch.setattr(cp.transport, "verify_draft", lambda clone, repo, pid, pr: pr)
    monkeypatch.setattr(cp.transport, "other_pr_paths", lambda *_: [])
    result = world.step()
    assert result["status"] == "DISPATCHED", result
    next_packet = world.launches[-1]
    assert next_packet["base_sha"] == row["head_sha"] and next_packet["continuation"]["checkpoint_packet_id"] == pid
    assert "interrupted" in next_packet["continuation"]["failure_tail"].lower() or "exited" in next_packet["continuation"]["failure_tail"].lower()
    assert (Path(next_packet["worktree"]) / module).read_text() == original_bytes[0].decode().replace("\r\n", "\n")


@pytest.mark.parametrize("mode", ["ready", "dead", "unknown", "revoked", "unconfirmed", "stale_generation"])
def test_resident_reconciles_packet_coding_claim(world, monkeypatch, mode):
    from project_orchestrator import iron_god_coding_slots as coding
    from project_orchestrator.iron_god_canon_lane import WORKER_LEASE_ID
    install_milestone(world, monkeypatch, 1)
    assert world.step()["status"] == "DISPATCHED"
    packet, active = world.launches[-1], world.product.active()
    pid = packet["packet_id"]
    worker = active["worker"]
    # Migrate only this isolated fixture's already-issued packet to the new
    # format; actual production dispatch remains singleton in this slice.
    assert world.pool.release(WORKER_LEASE_ID, active["lease_id"])
    lease = world.pool.acquire(coding.RUNTIME, coding.worker_id(pid))
    packet["development_slot"].update(lease_id=lease.lease_id, lease_worker_id=lease.worker_id)
    atomic_json(world.product.packets / (pid + ".json"), packet)
    row = {**active, "lease_id": lease.lease_id, "lease_worker_id": lease.worker_id,
           "launch_state": "SPAWN_UNCONFIRMED"}
    row.pop("worker")
    world.product.active_path.unlink()
    coding.reserve(world.product.root, row, world.pool, limit=19, supervisor_pid=lease.owner_pid, authority=lambda: OWNER)
    if mode != "unconfirmed":
        row = coding.confirm(world.product.root, row, worker)
    path = coding.path_for(world.product.root, pid)
    assert slots.worker_reservation(world.product.root, packet) == row
    if mode == "ready":
        tree = Path(packet["worktree"])
        (tree / packet["slice"]["build"]["module_path"]).write_text("def add_two(value):\n    return value + 2\n")
        git(tree, "add", ".")
        git(tree, "-c", "user.name=Fixture", "-c", "user.email=f@example.com", "commit", "-qm", "Implementation")
        head = git(tree, "rev-parse", "HEAD")
        slots.mark_verification_ready(world.product.root, packet, head, worker["pid"])
        turn = world.step()
        assert not path.exists() and slots.verification_slots(world.product.root)[0][1]["verification_head"] == head, turn
        assert world.pool.running(coding.RUNTIME) == 0
        finish(world, packet, row, head)
        world.step()
        assert world.product.ledger()["packets"][pid]["state"] == "ACCEPTED_LOCAL"
    elif mode in {"revoked", "stale_generation"}:
        world.identity["decision"] = DENIED if mode == "revoked" else SimpleNamespace(permitted=True, generation=32, supervisor_instance_id="supervisor-two")
        lane.reconcile_coding_slots(world.product, world.release, world.pool, permitted=mode != "revoked",
            stop=lambda w: world.processes.update({w["pid"]: "DEAD"}), gates=lambda *_: None,
            liveness=lambda w: world.processes[w["pid"]], authority_check=lambda: world.identity["decision"])
        assert world.processes[worker["pid"]] == "DEAD"
        assert not path.exists() and world.pool.running(coding.RUNTIME) == 0
        assert world.product.ledger()["packets"][pid]["state"] == "CANCELLED"
    elif mode == "dead":
        world.processes[worker["pid"]] = "DEAD"
        turn = lane.reconcile_coding_slots(world.product, world.release, world.pool, permitted=True,
            stop=lambda _: None, gates=lambda *_: None, liveness=lambda w: world.processes[w["pid"]], authority_check=lambda: OWNER)
        assert not path.exists() and world.pool.running(coding.RUNTIME) == 0, turn
        assert world.product.ledger()["packets"][pid]["state"] == "PARKED"
    else:
        world.processes[worker["pid"]] = "UNKNOWN"
        turn = world.step()
        assert turn["status"] == "PACKET_CODING_RECONCILING"
        assert path.exists() and world.pool.running(coding.RUNTIME) == 1
    assert Path(packet["worktree"]).exists() and len(world.launches) == 1


def test_parallel_resident_dispatches_nineteen_independent_coding_workers(world, monkeypatch):
    from project_orchestrator import iron_god_coding_slots as coding
    install_milestone(world, monkeypatch, 20)
    world.policy["portfolio_rotation"]["parallel_coding"] = True
    capacities = world.pool.snapshot()["capacities"]
    capacities[coding.RUNTIME] = 19
    world.pool = type(world.pool)(capacities, world.pool.state_path)
    for i in range(19):
        turn = world.step()
        assert turn["status"] == "DISPATCHED", turn
        assert turn["workforce"]["coding_reserved"] == i + 1
        assert turn["workforce"]["coding_dispatch_limit"] == 19
        assert turn["parallel_refill_hint"] is (i < 18)
        assert turn["workforce"]["model_generation_limit"] == 1
        assert turn["workforce"]["model_execution_mode"] == "EXCLUSIVE_MODEL_SLOT"
    assert world.product.active() is None
    assert len(world.launches) == len(coding.records(world.product.root)) == world.pool.running(coding.RUNTIME) == 19
    assert len({p["development_slot"]["lease_worker_id"] for p in world.launches}) == 19
    assert len({p["worktree"] for p in world.launches}) == 19
    assert world.step()["status"] == "WAITING_FOR_PRODUCT_SLOT"
    first = world.launches[0]
    row = slots.worker_reservation(world.product.root, first)
    tree = Path(first["worktree"])
    (tree / first["slice"]["build"]["module_path"]).write_text("def add_two(value):\n    return value + 2\n")
    git(tree, "add", ".")
    git(tree, "-c", "user.name=Fixture", "-c", "user.email=f@example.com", "commit", "-qm", "Implementation")
    head = git(tree, "rev-parse", "HEAD")
    slots.mark_verification_ready(world.product.root, first, head, row["worker"]["pid"])
    assert world.step()["status"] == "WAITING_FOR_PRODUCT_SLOT"
    assert len(coding.records(world.product.root)) == 18 and world.pool.running(coding.RUNTIME) == 18
    finish(world, first, row, head)
    turn = world.step()
    assert turn["status"] == "DISPATCHED", turn
    assert len(world.launches) == 20 and world.pool.running(coding.RUNTIME) == 19
    assert world.product.ledger()["packets"][first["packet_id"]]["state"] == "ACCEPTED_LOCAL"
    world.identity["decision"] = DENIED
    world.step()
    assert not coding.records(world.product.root) and world.pool.running(coding.RUNTIME) == 0
    assert len(world.launches) == 20 and all(Path(p["worktree"]).exists() for p in world.launches)


@pytest.mark.parametrize("mode", ["single_capacity", "overlap"])
def test_parallel_resident_respects_capacity_and_scope(world, monkeypatch, mode):
    from project_orchestrator import iron_god_coding_slots as coding
    install_milestone(world, monkeypatch, 2, conflicting=mode == "overlap")
    world.policy["portfolio_rotation"]["parallel_coding"] = True
    if mode == "overlap":
        capacities = world.pool.snapshot()["capacities"]
        capacities[coding.RUNTIME] = 19
        world.pool = type(world.pool)(capacities, world.pool.state_path)
    assert world.step()["status"] == "DISPATCHED"
    assert world.step()["status"] in {"WAITING_FOR_RUNTIME_LEASE", "VERIFYING_PRODUCT_SLOTS", "IMPLEMENTING"}
    assert len(world.launches) == world.pool.running(coding.RUNTIME) == 1


@pytest.mark.parametrize("mode", ["before_ledger", "before_backlog", "before_arm", "after_arm", "release_replay"])
def test_parallel_prespawn_recovery_preserves_ambiguous_launches(world, monkeypatch, mode):
    from project_orchestrator import iron_god_coding_slots as coding
    from project_orchestrator import iron_god_backlog as backlog
    install_milestone(world, monkeypatch, 2)
    world.policy["portfolio_rotation"]["parallel_coding"] = True
    def crash(*a, **kw):
        raise OSError("fixture crash")
    with monkeypatch.context() as patch:
        if mode == "before_ledger":
            patch.setattr(lane.ProductLane, "save", crash)
        elif mode == "before_backlog":
            patch.setattr(backlog, "record_item", crash)
        elif mode in {"before_arm", "release_replay"}:
            patch.setattr(coding, "arm_spawn", crash)
        else:
            arm = coding.arm_spawn
            def crash_after_arm(*args):
                arm(*args)
                crash()
            patch.setattr(coding, "arm_spawn", crash_after_arm)
        with pytest.raises(OSError, match="fixture crash"):
            world.step()
    path, row = coding.records(world.product.root)[0]
    assert not world.launches and world.pool.running(coding.RUNTIME) == 1
    assert row["spawn_intent"] is (mode == "after_arm")
    def recover():
        return lane.reconcile_coding_slots(world.product, world.release, world.pool, permitted=True,
            stop=lambda _: pytest.fail("no known process"), gates=lambda *_: None,
            liveness=lambda _: pytest.fail("no known process"), authority_check=lambda: OWNER)
    if mode == "after_arm":
        assert recover()[0]["status"] == "WORKER_LAUNCH_UNCONFIRMED"
        assert path.exists() and world.pool.running(coding.RUNTIME) == 1
        return
    if mode == "release_replay":
        with monkeypatch.context() as patch:
            patch.setattr(world.pool, "release", crash)
            assert recover()[0]["status"] == "CODING_RECONCILIATION_DEFERRED"
        assert path.exists()
    assert recover()[0]["status"] == "CODING_PRESPAWN_RECOVERED"
    assert not path.exists() and world.pool.running(coding.RUNTIME) == 0
    record = world.product.ledger()["packets"].get(row["packet_id"])
    assert record is None if mode == "before_ledger" else record["state"] == "CANCELLED"
    prior = backlog.load_state(world.product.root)["items"].get(row["task_id"], {})
    assert prior.get("attempts", 0) == 0 and Path(row["worktree"]).exists()
    assert world.step()["status"] == "DISPATCHED"
    assert len(world.launches) == 1 and world.launches[0]["packet_id"] != row["packet_id"]


@pytest.mark.parametrize("mode", ["alive", "dead", "revoked", "unknown", "wrong_lease", "missing", "stale_generation"])
def test_armed_launch_reconciles_exact_child_startup_receipt(world, monkeypatch, mode):
    from project_orchestrator import iron_god_coding_slots as coding
    install_milestone(world, monkeypatch, 1)
    world.policy["portfolio_rotation"]["parallel_coding"] = True
    def lose_confirmation(*args):
        raise OSError("lost parent confirmation")
    with monkeypatch.context() as patch:
        patch.setattr(coding, "confirm", lose_confirmation)
        with pytest.raises(OSError, match="lost parent"):
            world.step()
    packet = world.launches[0]
    path, row = coding.records(world.product.root)[0]
    worker = {"pid": 100, "host": "fixture", "process_start_fingerprint": "fixture:100"}
    assert row["spawn_intent"] is True and row["launch_state"] == "SPAWN_UNCONFIRMED"
    if mode != "missing":
        coding.record_startup(world.product.root, packet, worker)
    if mode == "wrong_lease":
        receipt_path = coding.startup_path(world.product.root, row["packet_id"])
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        atomic_json(receipt_path, {**receipt, "lease_id": "wrong"})
    if mode in {"dead", "unknown"}:
        world.processes[100] = mode.upper()
    if mode == "revoked":
        world.identity["decision"] = DENIED
    elif mode == "stale_generation":
        world.identity["decision"] = SimpleNamespace(permitted=True, generation=32, supervisor_instance_id="different")
    events = lane.reconcile_coding_slots(world.product, world.release, world.pool, permitted=mode != "revoked",
        stop=lambda w: world.processes.update({w["pid"]: "DEAD"}), gates=lambda *_: None,
        liveness=lambda w: world.processes[w["pid"]], authority_check=lambda: world.identity["decision"])
    if mode == "alive":
        assert events[0]["status"] == "IMPLEMENTING" and slots.worker_reservation(world.product.root, packet)["worker"] == worker
        assert world.pool.running(coding.RUNTIME) == 1
    elif mode in {"revoked", "stale_generation", "dead"}:
        assert not path.exists() and world.pool.running(coding.RUNTIME) == 0, events
        assert world.processes[100] == "DEAD"
    else:
        assert path.exists() and world.pool.running(coding.RUNTIME) == 1
        assert slots.worker_reservation(world.product.root, packet)["launch_state"] == "SPAWN_UNCONFIRMED"
    assert len(world.launches) == 1 and Path(row["worktree"]).exists()


@pytest.mark.parametrize("mode", ["no_packet", "packet_only", "wrong_packet", "startup", "handback", "receipt", "issued"])
def test_recover_only_unreserved_unissued_packet_leases(world, monkeypatch, mode):
    from project_orchestrator import iron_god_coding_slots as coding
    from project_orchestrator.iron_god_canon_lane import WORKER_LEASE_ID
    install_milestone(world, monkeypatch, 1)
    pid = "orphan-coding-fixture"
    if mode == "issued":
        assert world.step()["status"] == "DISPATCHED"
        packet = world.launches[0]
        pid = packet["packet_id"]
        active = world.product.active()
        assert world.pool.release(WORKER_LEASE_ID, active["lease_id"])
        world.product.active_path.unlink()
    lease = world.pool.acquire(coding.RUNTIME, coding.worker_id(pid))
    if mode in {"packet_only", "wrong_packet"}:
        atomic_json(world.product.packets / (pid + ".json"), {"packet_id": pid,
            "development_slot": {"lease_worker_id": lease.worker_id, "lease_id": lease.lease_id if mode == "packet_only" else "foreign"}})
    if mode == "startup":
        atomic_json(coding.startup_path(world.product.root, pid), {"fixture": True})
    if mode == "handback":
        atomic_json(world.product.handbacks / (pid + ".json"), {"fixture": True})
    if mode == "receipt":
        atomic_json(world.product.root / "verification-ready" / (pid + ".json"), {"fixture": True})
    events = lane.recover_unreserved_coding_leases(world.product, world.pool)
    if mode in {"no_packet", "packet_only"}:
        assert events == [{"status": "CODING_UNRESERVED_LEASE_RECOVERED", "packet_id": pid}]
        assert world.pool.running(coding.RUNTIME) == 0
    else:
        assert events[0]["status"].endswith("UNVERIFIED")
        assert world.pool.assert_fence(lease.worker_id, lease.lease_id) == lease


@pytest.mark.parametrize("mode", ["approved", "unapproved_unit", "oracle_tamper", "retry_not_approved"])
def test_interrupted_directed_checkpoint_preserves_only_approved_units(world, monkeypatch, mode):
    from tests.test_iron_god_product_lane import direct_item, DIRECT_TEST
    from project_orchestrator import iron_god_resident_checkpoints as cp
    item = direct_item("DIRECT-RECOVERY", REPOS[1], evidence_retry=mode != "retry_not_approved")
    policy = world.policy
    backlog_env(world, [item])
    world.policy = policy
    world.policy["portfolio_rotation"].update(development_level=2, checkpoint_publication=True,
        checkpoint_continuation=True, interrupted_checkpoints=True)
    assert world.step()["status"] == "DISPATCHED"
    packet = world.launches[-1]
    active = world.product.active()
    tree = Path(packet["worktree"])
    module = tree / item["direct"]["module_path"]
    test = tree / item["direct"]["test_path"]
    module.write_text(module.read_text(encoding="utf-8").replace("return 1", "return 3", 1), encoding="utf-8")
    if mode == "unapproved_unit":
        with module.open("a", encoding="utf-8") as f:
            f.write("\ndef unapproved(): return 4\n")
    test.write_text(DIRECT_TEST if mode != "oracle_tamper" else "def test_fake(): pass\n", encoding="utf-8")
    world.processes[active["worker"]["pid"]] = "DEAD"
    world.step(draining=True)
    pid = packet["packet_id"]
    report = world.product.reports / (pid + "-checkpoint.json")
    if mode != "approved":
        assert not report.exists()
        return
    row = json.loads(report.read_text())
    assert row["failure_stage"] == "INTERRUPTED" and not row["completion_verified"]
    monkeypatch.setattr(cp, "protection_ready", lambda _: True)
    monkeypatch.setattr(cp.transport, "publish_checkpoint", lambda clone, row, **kw:
        {"number": 42, "url": f"https://github.com/{row['repository']}/pull/42", "head_sha": row["head_sha"],
         "branch": cp.transport.branch_name(pid), "is_draft": True})
    monkeypatch.setattr(cp.transport, "verify_draft", lambda clone, repo, pid, pr: pr)
    monkeypatch.setattr(cp.transport, "other_pr_paths", lambda *_: [])
    turn = world.step()
    assert turn["status"] == "DISPATCHED", turn
    assert world.launches[-1]["continuation"]["checkpoint_packet_id"] == pid
    assert world.launches[-1]["base_sha"] == row["head_sha"]


@pytest.mark.parametrize("mode", ["approved", "disabled", "not_approved", "repeat", "collection"])
def test_directed_failed_assertion_checkpoint(world, monkeypatch, mode):
    from scripts import iron_god_product_worker as worker
    from tests.test_iron_god_product_lane import direct_item
    from project_orchestrator import iron_god_resident_checkpoints as cp
    item = direct_item("DIRECT-ASSERT", REPOS[1], evidence_retry=mode != "not_approved")
    policy = world.policy
    backlog_env(world, [item])
    world.policy = policy
    world.policy["portfolio_rotation"].update(development_level=2, checkpoint_publication=True,
        checkpoint_continuation=True, early_test_checkpoints=mode != "disabled")
    assert world.step()["status"] == "DISPATCHED"
    packet = world.launches[-1]
    active = world.product.active()
    responses = []
    def generate(prompt, budget, check):
        check()
        responses.append(prompt)
        value = 3 if mode == "repeat" or len(responses) == 1 else 4
        return {"text": f"```python\ndef one():\n    return {value}\n```"}
    def tests(ws, mod, path, check):
        check()
        if mode == "collection":
            return {"ok": False, "returncode": 2, "command": f"python -m pytest -q {path}", "output_tail": "collection error"}
        return worker.quick_test(ws, path)
    original_mark = slots.mark_verification_ready
    monkeypatch.setattr(slots, "mark_verification_ready", lambda root, packet, head, _pid:
                        original_mark(root, packet, head, active["worker"]["pid"]))
    handback = worker.execute_product_packet(packet, authority=lambda: True, generate=generate,
        directed_tests=tests, gates=lambda *_: None, preflight=lambda *_: pytest.fail("native preflight must not run"),
        format_files=lambda *_: "unchanged")
    assert handback["status"] == "FAIL", handback
    pid = packet["packet_id"]
    atomic_json(world.product.handbacks / (pid + ".json"), handback)
    world.processes[active["worker"]["pid"]] = "DEAD"
    world.step(draining=True)
    world.step(draining=True)
    report = world.product.reports / (pid + "-checkpoint.json")
    if mode not in {"approved", "repeat"}:
        assert not report.exists()
        return
    row = json.loads(report.read_text())
    assert row["failure_stage"] == "SLICE_TESTS" and row["completion_verified"] is False
    assert len(responses) == 2  # no additional model call to preserve the candidate
    assert handback["verification"][-1]["head_sha"] == row["head_sha"]
    monkeypatch.setattr(cp, "protection_ready", lambda _: True)
    monkeypatch.setattr(cp.transport, "publish_checkpoint", lambda clone, row, **kw:
        {"number": 42, "url": f"https://github.com/{row['repository']}/pull/42", "head_sha": row["head_sha"],
         "branch": cp.transport.branch_name(pid), "is_draft": True})
    monkeypatch.setattr(cp.transport, "verify_draft", lambda clone, repo, pid, pr: pr)
    monkeypatch.setattr(cp.transport, "other_pr_paths", lambda *_: [])
    assert world.step()["status"] == "DISPATCHED"
    assert world.launches[-1]["continuation"]["checkpoint_packet_id"] == pid
    assert not world.github.merged


def test_scoped_remote_ci_failure_reuses_same_draft_and_remaining_attempt(world, monkeypatch):
    from scripts import iron_god_product_worker as worker
    cp, packet, _, head, creates = checkpoint_commissioning(world, monkeypatch, with_oracle=True, real_git=True)
    pid = packet["packet_id"]
    world.step()
    original = world.product.publications()["items"][pid]["pr"]
    world.policy["portfolio_rotation"].update(checkpoint_continuation=True, checkpoint_ci_repair=True)
    def observe(clone, repo, ident, pr):
        assert cp.transport.remote_head(clone, pr["branch"]) == pr["head_sha"]
        return pr
    monkeypatch.setattr(cp.transport, "verify_draft", observe)
    monkeypatch.setattr(cp.transport, "other_pr_paths", lambda *_: [])
    def update(clone, repo, ident, pr, new_head, **kw):
        assert kw["authorized"]() and kw["current_claim"]()
        assert ident == pid and pr["number"] == original["number"]
        cp.transport.advance_branch(clone, pr["branch"], pr["head_sha"], new_head)
        return {**pr, "head_sha": new_head}
    monkeypatch.setattr(cp.transport, "update_draft", update)
    diagnosed = []
    def failed_ci(repo, ident, pr, *, paths):
        if diagnosed:
            return None
        diagnosed.append(pr["head_sha"])
        return {"head_sha": pr["head_sha"], "pr_number": pr["number"], "findings": [
            {"check": "tests", "run_id": 7, "path": sorted(paths)[0], "line": 2, "message": "remote assertion failed"}]}
    monkeypatch.setattr(cp.transport, "scoped_ci_failure", failed_ci)
    ready = []
    def mark_ready(repo, ident, pr, **kw):
        assert kw["authorized"]() and kw["current_claim"]()
        ready.append(pr["head_sha"])
        world.github.branches[pr["number"]] = pr["branch"]
        world.github.heads[pr["branch"]] = pr["head_sha"]
        world.github.settled = False
        return True
    monkeypatch.setattr(cp.transport, "ready_checkpoint", mark_ready)
    assert world.step()["status"] == "DISPATCHED"
    for attempt in (1, 2):
        resumed = world.launches[-1]
        active = world.product.active()
        assert resumed["base_sha"] == head and resumed["continuation"]["checkpoint_packet_id"] == pid
        if attempt == 2:
            assert "remote assertion failed" in resumed["continuation"]["failure_tail"]
        module = resumed["slice"]["build"]["module_path"]
        def agent(ws, prompt, files, check):
            check()
            assert files == [module]
            with (ws / module).open("a", encoding="utf-8") as f:
                f.write(f"\n# CI attempt {attempt}\n")
        def native(ws, check, timeout):
            check()
            return {"command": "python engineering/preflight.py", "head_sha": git(ws, "rev-parse", "HEAD"),
                    "ok": True, "returncode": 0, "output_tail": "fixture check"}
        original_mark = slots.mark_verification_ready
        with monkeypatch.context() as patch:
            patch.setattr(slots, "mark_verification_ready", lambda root, packet, sha, _pid:
                          original_mark(root, packet, sha, active["worker"]["pid"]))
            result = worker.execute_product_packet(resumed, authority=lambda: True, run_agent=agent,
                gates=lambda *_: None, preflight=native, format_files=lambda *_: "unchanged",
                directed_tests=lambda *_: {"ok": True})
        assert result["status"] == "PASS", result
        atomic_json(world.product.handbacks / (resumed["packet_id"] + ".json"), result)
        world.processes[active["worker"]["pid"]] = "DEAD"
        world.step(draining=True)
        world.step(draining=True)
        head = result["head_sha"]
        world.step()
        assert world.product.publications()["items"][pid]["state"] == "CHECKPOINT_READY_PENDING"
        world.step()
        pub = world.product.publications()["items"][pid]
        if attempt == 1:
            assert pub["state"] == "CHECKPOINT_RESUMING" and pub["completion_verified"] is False
            assert pub["ci_repair_evidence"]["head_sha"] == head and not ready
            assert len(world.launches) == 3
        else:
            assert pub["state"] == "AWAITING_CI" and pub["completion_verified"] is True
    assert len(creates) == 1 and ready == [head] and len(diagnosed) == 1
    assert len(world.launches) == 3 and not world.github.merged
    world.github.settled = True
    world.step()
    assert world.github.merged == [(packet["repository"], original["number"], head)]
