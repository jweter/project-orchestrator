"""Portfolio rotation: round-robin product turns, PR -> CI green -> merge, shared working memory."""

from __future__ import annotations

import importlib.util
import json
import os
import random
import shutil
import subprocess
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from project_orchestrator import iron_god_backlog as backlog_mod
from project_orchestrator import iron_god_calibration as cal
from project_orchestrator import iron_god_development_memory as devmem
from project_orchestrator import iron_god_merge_readiness as readiness
from project_orchestrator import iron_god_product_lane as pl
from project_orchestrator import iron_god_product_metrics as metrics
from project_orchestrator import iron_god_working_memory as wm
from project_orchestrator import supervisor_runtime
from project_orchestrator.runtime_leases import DEFAULT_RUNTIME_CAPACITIES, RuntimeLeasePool
from project_orchestrator.shared_memory import load_shared_memory

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows engine")

ROOT = Path(__file__).resolve().parents[1]
POLICY = json.loads((ROOT / "engineering" / "iron-god-commissioning.json").read_text(encoding="utf-8"))
SPEC = importlib.util.spec_from_file_location("product_worker_under_test", ROOT / "scripts" / "iron_god_product_worker.py")
WORKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WORKER)
# Real portfolio product repositories (Canon checks project membership); local bare repos stand in for GitHub.
REPOS = ["jweter/Project-Everward", "jweter/VoiceStudio", "jweter/rocksmith-cdlc-generator"]
PERMIT = SimpleNamespace(permitted=True, reasons=())
DENY = SimpleNamespace(permitted=False, reasons=("OWNER_CONTROL_ACTIVE",))


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


def remote(tmp: Path, name: str) -> Path:
    """A bare 'GitHub' repository with a main branch shaped like a portfolio product."""
    src = tmp / "seed" / name
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (src / "pkg" / "core.py").write_text("def one():\n    return 1\n", encoding="utf-8")
    (src / "tests").mkdir()
    (src / "tests" / "test_core.py").write_text("from pkg.core import one\n\n\ndef test_one():\n    assert one() == 1\n",
                                                encoding="utf-8")
    (src / "engineering").mkdir()
    (src / "engineering" / "preflight.py").write_text("print('ok')\n", encoding="utf-8")
    (src / "AGENTS.md").write_text(f"# {name}\nRoadmap: add small helpers.\n", encoding="utf-8")
    git(tmp, "init", "-q", "-b", "main", str(src))
    git(src, "config", "user.email", "o@example.com")
    git(src, "config", "user.name", "Owner")
    git(src, "add", ".")
    git(src, "commit", "-q", "-m", "product")
    bare = tmp / "github" / f"{name}.git"
    git(tmp, "clone", "-q", "--bare", str(src), str(bare))
    return bare


class FakeGitHub:
    """A pull request as GitHub reports it: head = last push, unresolved threads block the mergeable state."""

    CONCLUSION = {"pass": "SUCCESS", "skipping": "SKIPPED", "fail": "FAILURE", "cancel": "CANCELLED"}

    def __init__(self, buckets=("pass",), threads=(), merge_state="CLEAN", fail_merge=False, settled=True):
        self.buckets = list(buckets)
        self.threads = [dict(t) for t in threads]
        self.merge_state, self.fail_merge, self.settled = merge_state, fail_merge, settled
        self.pushed, self.opened, self.merged, self.resolved = [], [], [], []
        self.heads, self.branches = {}, {}
        self.merger = readiness.load_merger(ROOT)  # the real, shipped green_pr_merger rules

    def push(self, clone, branch, head):
        git(clone, "push", "-q", "origin", f"{head}:refs/heads/{branch}")  # fast-forward only, like production
        self.pushed.append((branch, head))
        self.heads[branch] = head

    def open_pr(self, repo, branch, title, body):
        self.opened.append({"repo": repo, "branch": branch, "title": title, "body": body})
        number = len(self.opened)
        self.branches[number] = branch
        return {"url": f"https://github.com/{repo}/pull/{number}", "number": number}

    def checks(self, repo, number):
        return [{"name": f"ci-{i}", "state": b.upper(), "bucket": b} for i, b in enumerate(self.buckets)]

    def pull_request(self, repo, number):
        unresolved = any(not t["resolved"] for t in self.threads)
        return {"number": number, "headRefOid": self.heads[self.branches[number]], "headRefName": self.branches[number],
                "headRepository": {"nameWithOwner": repo}, "isCrossRepository": False, "baseRefName": "main",
                "state": "OPEN", "isDraft": False, "reviewDecision": None,
                "mergeStateStatus": "BLOCKED" if unresolved else self.merge_state,
                "statusCheckRollup": [{"status": "COMPLETED" if b in self.CONCLUSION else "IN_PROGRESS",
                                       "conclusion": self.CONCLUSION.get(b, "")} for b in self.buckets],
                "createdAt": "2020-01-01T00:00:00Z", "author": {"login": "jweter"}}

    def review_threads(self, repo, number):
        return [dict(t) for t in self.threads]

    def review_settled(self, repo, number, head, created_at):
        return self.settled

    def age_seconds(self, created_at):
        return 9999.0

    def resolve_thread(self, thread_id):
        self.resolved.append(thread_id)
        for t in self.threads:
            if t["id"] == thread_id:
                t["resolved"] = True

    def merge(self, repo, number, head):
        if self.fail_merge:
            raise RuntimeError("MERGE_FAILED: GraphQL: Base branch was modified")
        self.merged.append((repo, number, head))
        return "f" * 40


def review_thread(thread_id, head, body="P1 incorrect result for negative input", path="pkg/extra.py"):
    return {"id": thread_id, "resolved": False, "path": path, "line": 3,
            "comments": [{"body": body, "commit": head}]}


def make_env(tmp_path, remote_templates):
    release = tmp_path / "release"
    (release / "engineering").mkdir(parents=True)
    # Real product project ids: Canon only accepts handbacks for portfolio product projects.
    ids = dict(zip(REPOS, ("everward", "voicestudio", "rocksmith")))
    projects = [{"id": ids.get(r, "iron-god"), "repositories": [{"name": r}]}
                for r in [*REPOS, "jweter/project-orchestrator"]]
    (release / "engineering" / "portfolio.json").write_text(json.dumps({"projects": projects}), encoding="utf-8")
    # The template is never used as a working remote. Each test gets its
    # own physical copy of the seed and bare Git repositories (no hardlinks).
    shutil.copytree(remote_templates / "seed", tmp_path / "seed")
    shutil.copytree(remote_templates / "github", tmp_path / "github")
    remotes = {r: tmp_path / "github" / f"{r.split('/')[1]}.git" for r in REPOS}
    for repo, bare in remotes.items():
        git(bare, "remote", "set-url", "origin", str(tmp_path / "seed" / repo.split("/")[1]))
    state = tmp_path / "ExponentialEngine" / "flow-state"
    pool = RuntimeLeasePool(DEFAULT_RUNTIME_CAPACITIES, tmp_path / "runtime-leases.json")

    def sync(lane, repo):
        clone = lane.clone(repo)
        if not (clone / ".git").exists():
            clone.parent.mkdir(parents=True, exist_ok=True)
            git(tmp_path, "clone", "-q", str(remotes[repo]), str(clone))
        git(clone, "fetch", "-q", "--prune", "origin", "main")
        return clone, git(clone, "rev-parse", "origin/main")

    # The self-planning path stays covered; backlog tests opt into the real policy's roadmap planning.
    policy = {**POLICY, "portfolio_rotation": {**POLICY["portfolio_rotation"], "planning": "self"}}
    return SimpleNamespace(release=release, state=state, pool=pool, sync=sync, remotes=remotes, tmp=tmp_path,
                           memory=tmp_path / "shared-memory", policy=policy)


@pytest.fixture(scope="module")
def remote_templates(tmp_path_factory):
    """Construct the identical local Git seeds once per isolated test process."""
    root = tmp_path_factory.mktemp("product-seeds")
    for repo in REPOS:
        remote(root, repo.split("/")[1])
    return root


@pytest.fixture
def env(tmp_path, remote_templates):
    return make_env(tmp_path, remote_templates)


@pytest.fixture
def compact_env(tmp_path_factory, remote_templates):
    """Keep nested Git worktrees below Windows Git's internal path limit."""
    return make_env(tmp_path_factory.mktemp("ig"), remote_templates)


def test_product_fixture_copies_are_independent(tmp_path, remote_templates):
    repo = REPOS[0]
    first = make_env(tmp_path / "first", remote_templates)
    second = make_env(tmp_path / "second", remote_templates)
    template = remote_templates / "github" / f"{repo.split('/')[1]}.git"
    first_remote, second_remote = first.remotes[repo], second.remotes[repo]
    head = git(template, "rev-parse", "main")
    assert git(first_remote, "rev-parse", "main") == git(second_remote, "rev-parse", "main") == head
    git(first_remote, "branch", "private-test-branch", head)
    git(first_remote, "config", "user.name", "Private test identity")
    assert "private-test-branch" not in git(second_remote, "branch")
    assert "private-test-branch" not in git(template, "branch")
    assert "Private test identity" not in (second_remote / "config").read_text(encoding="utf-8")
    assert "Private test identity" not in (template / "config").read_text(encoding="utf-8")
    for instance in (first, second):
        assert Path(git(instance.remotes[repo], "remote", "get-url", "origin")).resolve() == (
            instance.tmp / "seed" / repo.split("/")[1]
        ).resolve()
        assert not (instance.remotes[repo] / "objects" / "info" / "alternates").exists()


GOOD_PLAN = {
    "function_name": "add_two", "signature": "def add_two(value: int) -> int:",
    "module_path": "pkg/extra.py", "objective": "Return the given integer plus two.",
    "examples": [{"call": "add_two(1)", "why": "1 + 2", "expected": 3},
                 {"call": "add_two(0)", "why": "0 + 2", "expected": 2},
                 {"call": "add_two(-2)", "why": "-2 + 2", "expected": 0}],
    "note": "Added pkg.extra.add_two; next: a subtract helper.",
}
GOOD_MODULE = 'def add_two(value: int) -> int:\n    """Return value plus two."""\n    return value + 2\n'


def good_plan(worktree, packet, check, feedback=""):
    check()
    return dict(GOOD_PLAN)


def good_agent(worktree, message, files, check, source=GOOD_MODULE):
    check()
    assert files == ["pkg/extra.py"]  # the build prompt or the one repair prompt: only the module, never the tests
    assert "Create or edit ONLY these files: pkg/extra.py" in message or "Fix only pkg/extra.py" in message
    assert (worktree / "tests" / "test_extra.py").is_file()  # the worker wrote the tests before the build
    (worktree / "pkg" / "extra.py").write_text(source, encoding="utf-8")


class Runner:
    def __init__(self, agent=good_agent, preflight_ok=True, gate=None, plan=good_plan,
                 rederive=lambda packet, plan, call: WORKER.NO_OPINION, generate=None):
        self.agent, self.preflight_ok, self.gate, self.plan = agent, preflight_ok, gate, plan
        self.rederive, self.generate = rederive, generate
        self.spawned = 0

    def spawn(self, release_repo, packet_path, handback_path, *, release_sha, log_path):
        self.spawned += 1
        packet = json.loads(Path(packet_path).read_text(encoding="utf-8"))
        handback = WORKER.execute_product_packet(
            packet, authority=lambda: True, plan=self.plan, run_agent=self.agent, gates=lambda *_a: self.gate,
            rederive=self.rederive, format_files=lambda *_a: "none", generate=self.generate,
            preflight=lambda *_a: {"command": "python engineering/preflight.py", "returncode": 0 if self.preflight_ok
                                   else 1, "ok": self.preflight_ok, "output_tail": ""})
        WORKER._write(Path(handback_path), handback)
        return {"pid": 1, "process_start_fingerprint": "windows:1", "host": "fake"}


def step(env, runner, github=None, *, decision=PERMIT, allow=True, owned=lambda repo: [], seed=7, **kw):
    return pl.advance_product_lane(
        env.state, env.release, supervisor={}, release_sha="a" * 40, allow_dispatch=allow,
        decide=lambda: decision, spawn=runner.spawn, alive=lambda _w: False, stop=lambda _w: None,
        resources=lambda: {"admitted": True}, lease_pool=env.pool, capability=lambda _s: None,
        github=github or FakeGitHub(), sync=env.sync, owned_paths=owned, gates=lambda *_a: None,
        memory_root=env.memory, rng=random.Random(seed), policy=env.policy, **kw)


def test_rotation_picks_randomly_first_then_round_robin_and_never_starves_a_repo(env):
    lane = pl.ProductLane(env.state)
    first = pl.next_repository(lane, REPOS, set(), random.Random(1))
    order = lane.rotation()["order"]
    assert sorted(order) == REPOS and first in REPOS
    picks = []
    for _ in range(6):
        repo = pl.next_repository(lane, REPOS, set(), random.Random(99))
        pl._advance_cursor(lane, repo, "p")
        picks.append(repo)
    assert picks[:3] == [order[(order.index(picks[0]) + i) % 3] for i in range(3)]
    assert picks[3:] == picks[:3]  # strict rotation: every repository gets every third turn
    busy = {picks[0]}
    assert pl.next_repository(lane, REPOS, busy, random.Random(5)) != picks[0]


def test_rotation_keeps_its_order_when_repositories_are_added_or_removed(env):
    lane = pl.ProductLane(env.state)
    pl._advance_cursor(lane, pl.next_repository(lane, REPOS, set(), random.Random(3)), "p")
    before = lane.rotation()["order"]
    pl.next_repository(lane, [*REPOS, "jweter/knowledge-engine-ai"], set(), random.Random(3))
    after = lane.rotation()["order"]
    assert [r for r in after if r != "jweter/knowledge-engine-ai"] == before and "jweter/knowledge-engine-ai" in after
    pl.next_repository(lane, REPOS[:2], set(), random.Random(3))
    assert set(lane.rotation()["order"]) == set(REPOS[:2])


def test_product_worker_launch_is_durably_reserved_before_spawn(env):
    runner = Runner()
    actual_spawn = runner.spawn
    observed = []

    def inspect_then_spawn(release_repo, packet_path, handback_path, **kwargs):
        lane = pl.ProductLane(env.state)
        reservation = lane.active()
        packet = json.loads(Path(packet_path).read_text(encoding="utf-8"))
        assert reservation is not None
        assert reservation["launch_state"] == "SPAWN_UNCONFIRMED"
        assert reservation["packet_id"] == packet["packet_id"]
        assert reservation["branch"] == packet["branch"]
        assert reservation["base_sha"] == packet["base_sha"]
        assert reservation["unfinished_criteria"] == packet["planning"]["acceptance_criteria"]
        assert reservation["next_action"] == "RECONCILE_WORKER_IDENTITY_BEFORE_RETRY"
        assert git(Path(reservation["worktree"]), "rev-parse", "HEAD") == reservation["base_sha"]
        observed.append(reservation["packet_id"])
        return actual_spawn(release_repo, packet_path, handback_path, **kwargs)

    runner.spawn = inspect_then_spawn
    result = step(env, runner)
    assert result["status"] == "DISPATCHED" and observed == [result["packet_id"]]
    active = pl.ProductLane(env.state).active()
    assert active["launch_state"] == "SPAWN_CONFIRMED"
    assert active["worker"]["process_start_fingerprint"] == "windows:1"
    assert active["next_action"] == "WAIT_FOR_WORKER_THEN_VERIFY_EXACT_HEAD"


def test_spawn_uncertainty_survives_supervisor_restart_without_duplicate_worker(env):
    lane = pl.ProductLane(env.state)
    runner = Runner()
    seen = []

    def crash_after_possible_spawn(_release_repo, packet_path, _handback_path, **_kwargs):
        reservation = lane.active()
        assert reservation["launch_state"] == "SPAWN_UNCONFIRMED"
        seen.append(reservation["packet_id"])
        raise RuntimeError("simulated failure before worker identity acknowledgement")

    runner.spawn = crash_after_possible_spawn
    with pytest.raises(RuntimeError, match="simulated failure"):
        step(env, runner)
    first = lane.active()
    assert first["launch_state"] == "SPAWN_UNCONFIRMED"
    assert (lane.packets / f"{first['packet_id']}.json").is_file()
    assert Path(first["worktree"]).is_dir()
    assert first["unfinished_criteria"]

    replacement_runner = Runner()
    for authority in (PERMIT, DENY):
        result = step(env, replacement_runner, decision=authority)
        assert result["status"] == "WORKER_LAUNCH_UNCONFIRMED"
        assert result["packet_id"] == seen[0]
        assert result["next_action"] == "RECONCILE_WORKER_IDENTITY_BEFORE_RETRY"
        assert replacement_runner.spawned == 0
        assert lane.active() == first


@pytest.mark.parametrize("corrupt", [False, True])
def test_post_launch_bookkeeping_failure_retains_worker_lease(env, monkeypatch, corrupt):
    lane = pl.ProductLane(env.state)
    runner = Runner()
    recorded = []
    advance = pl._advance_cursor

    def fail_after_confirmation(target, repo, packet_id):
        active = target.active()
        if active and active.get("launch_state") == "SPAWN_CONFIRMED":
            recorded.append(active)
            if corrupt:
                target.active_path.write_text("{invalid", encoding="utf-8")
            raise OSError("injected post-launch bookkeeping failure")
        return advance(target, repo, packet_id)

    monkeypatch.setattr(pl, "_advance_cursor", fail_after_confirmation)
    with pytest.raises(OSError, match="injected post-launch bookkeeping failure"):
        step(env, runner)
    assert runner.spawned == 1 and len(recorded) == 1
    assert env.pool.assert_fence(pl.WORKER_LEASE_ID, recorded[0]["lease_id"])
    if corrupt:
        assert lane.active_path.read_text(encoding="utf-8") == "{invalid"
        replacement = Runner()
        assert step(env, replacement)["status"] == "ACTIVE_WORKER_STATE_UNVERIFIED"
        assert replacement.spawned == 0
    else:
        assert lane.active() == recorded[0]


def test_dispatch_failure_before_reservation_releases_unused_lease(env, monkeypatch):
    def fail_before_reservation(*_args, **_kwargs):
        raise OSError("injected pre-launch failure")

    monkeypatch.setattr(pl, "dispatch", fail_before_reservation)
    runner = Runner()
    with pytest.raises(OSError, match="injected pre-launch failure"):
        step(env, runner)
    assert runner.spawned == 0
    assert not pl.ProductLane(env.state).active_path.exists()
    lease = env.pool.acquire(pl.WORKER_LEASE_RUNTIME, pl.WORKER_LEASE_ID, owner_pid=os.getpid())
    env.pool.release(pl.WORKER_LEASE_ID, lease.lease_id)


def test_orphaned_ledger_packet_blocks_replacement_when_active_record_missing(env):
    runner = Runner()
    first = step(env, runner)
    assert first["status"] == "DISPATCHED"
    lane = pl.ProductLane(env.state)
    lane.active_path.unlink()
    second = step(env, runner)
    assert second["status"] == "ORPHANED_PRODUCT_WORKER_OWNERSHIP"
    assert second["packet_ids"] == [first["packet_id"]]
    assert runner.spawned == 1
    assert "RECONCILE_LEDGER_PACKET_LEASE" in second["next_action"]


def test_worker_without_authenticated_process_fingerprint_remains_uncertain(env):
    runner = Runner()
    runner.spawn = lambda *_a, **_k: {
        "pid": 142, "process_start_fingerprint": "", "host": "fake",
    }
    first = step(env, runner)
    assert first["status"] == "WORKER_LAUNCH_UNCONFIRMED"
    state = pl.ProductLane(env.state).active()
    assert state["launch_state"] == "SPAWN_UNCONFIRMED"
    assert state["worker"]["pid"] == 142
    assert step(env, Runner())["status"] == "WORKER_LAUNCH_UNCONFIRMED"


@pytest.mark.parametrize("malformed", ["{invalid", "[]", "{}"])
def test_unreadable_active_worker_state_never_becomes_new_dispatch(env, malformed):
    lane = pl.ProductLane(env.state)
    lane.root.mkdir(parents=True, exist_ok=True)
    lane.active_path.write_text(malformed, encoding="utf-8")
    runner = Runner()
    status = step(env, runner)
    assert status["status"] == "ACTIVE_WORKER_STATE_UNVERIFIED"
    assert runner.spawned == 0
    assert lane.active_path.read_text(encoding="utf-8") == malformed


def test_full_turn_publishes_by_pull_request_and_merges_only_after_ci_is_green(env):
    runner, github = Runner(), FakeGitHub(("pass", "pass", "skipping"))
    dispatched = step(env, runner, github)
    assert dispatched["status"] == "DISPATCHED" and dispatched["scope"] == ["pkg/", "tests/"]
    repo = dispatched["repository"]
    assert dispatched["base_sha"] == git(env.remotes[repo], "rev-parse", "main")  # GitHub's current main
    accepted = step(env, runner, github)
    assert accepted["status"] == "ACCEPTED_LOCAL", accepted
    assert github.pushed == [] and github.merged == []  # nothing outward before the next authorized pass
    step(env, runner, github, allow=False)  # publish: push + PR
    assert len(github.opened) == 1 and github.merged == []
    assert "add_two" in github.opened[0]["title"] and "tests/test_extra.py" in github.opened[0]["body"]
    pushed_branch, head = github.pushed[0]
    assert git(env.remotes[repo], "rev-parse", f"refs/heads/{pushed_branch}") == head
    step(env, runner, github, allow=False)  # CI green -> squash merge
    assert github.merged == [(repo, 1, head)]
    items = pl.ProductLane(env.state).publications()["items"]
    assert [i["state"] for i in items.values()] == ["MERGED"]
    lessons = load_shared_memory(env.memory)["entries"]
    assert len(lessons) == 1 and lessons[0]["evidence_state"] == "VERIFIED" and lessons[0]["repository"] == repo
    board = wm.load(env.state)
    assert board["repositories"][repo]["last_outcome"] == "MERGED" and board["active"] is None
    assert "Added pkg.extra.add_two" in board["repositories"][repo]["notes"][-1]["note"]


@pytest.mark.parametrize("buckets", [("pass", "fail"), ("cancel",)])
def test_failed_ci_blocks_the_turn_and_never_merges(env, buckets):
    runner, github = Runner(), FakeGitHub(buckets)
    step(env, runner, github)
    step(env, runner, github)
    step(env, runner, github, allow=False)
    step(env, runner, github, allow=False)
    item = next(iter(pl.ProductLane(env.state).publications()["items"].values()))
    assert item["state"] == "BLOCKED" and item["reason"] == "BLOCKED_CI_FAILED"
    assert github.merged == []
    assert wm.load(env.state)["repositories"][item["repository"]]["blockers"]


def test_ci_verdict_requires_reported_green_checks():
    assert pl.ci_verdict([], published_at=0, now=60) == "WAIT"
    assert pl.ci_verdict([], published_at=0, now=pl.CI_APPEAR_SECONDS + 1) == "BLOCKED_NO_CI_REPORTED"
    assert pl.ci_verdict([{"bucket": "pending"}], published_at=0, now=60) == "WAIT"
    assert pl.ci_verdict([{"bucket": "pending"}], published_at=0, now=pl.CI_TOTAL_SECONDS + 1) == "BLOCKED_CI_TIMEOUT"
    assert pl.ci_verdict([{"bucket": "skipping"}], published_at=0, now=60) == "BLOCKED_NO_CI_REPORTED"
    assert pl.ci_verdict([{"bucket": "pass"}, {"bucket": "fail"}], published_at=0, now=60) == "BLOCKED_CI_FAILED"
    assert pl.ci_verdict([{"bucket": "pass"}, {"bucket": "skipping"}], published_at=0, now=60) == "PASS"


def test_nothing_is_dispatched_pushed_or_merged_while_the_owner_holds_control(env):
    runner, github = Runner(), FakeGitHub()
    step(env, runner, github)
    step(env, runner, github)  # accepted, publication pending
    assert step(env, runner, github, decision=DENY)["status"] == "WAITING_FOR_OWNER_AUTHORITY"
    assert github.pushed == [] and github.opened == [] and runner.spawned == 1


def test_revocation_stops_the_active_product_worker(env):
    stopped = []
    pl.advance_product_lane(
        env.state, env.release, supervisor={}, release_sha="a" * 40, allow_dispatch=True, decide=lambda: PERMIT,
        spawn=lambda *a, **k: {"pid": 9, "process_start_fingerprint": "windows:9", "host": "x"},
        alive=lambda _w: True, stop=stopped.append, resources=lambda: {"admitted": True}, lease_pool=env.pool,
        capability=lambda _s: None, github=FakeGitHub(), sync=env.sync, owned_paths=lambda r: [],
        gates=lambda *_a: None, memory_root=env.memory, rng=random.Random(1), policy=env.policy)
    result = pl.advance_product_lane(
        env.state, env.release, supervisor={}, release_sha="a" * 40, allow_dispatch=True, decide=lambda: DENY,
        alive=lambda _w: True, stop=stopped.append, lease_pool=env.pool, policy=env.policy)
    assert result["status"] == "WORKER_STOPPED_AUTHORITY_REVOKED" and stopped[0]["pid"] == 9
    assert wm.load(env.state)["active"] is None


def test_stray_output_is_discarded_and_only_the_planned_files_are_committed(env):
    def sprawl(worktree, message, files, check):
        good_agent(worktree, message, files, check)
        (worktree / "AGENTS.md").write_text("rewritten", encoding="utf-8")
        (worktree / "First, we need to install the required libraries").write_text("junk", encoding="utf-8")
    runner = Runner(agent=sprawl)
    dispatched = step(env, runner)
    accepted = step(env, runner)
    assert accepted["status"] == "ACCEPTED_LOCAL", accepted
    clone = pl.ProductLane(env.state).clone(dispatched["repository"])
    files = git(clone, "diff", "--name-only", dispatched["base_sha"], accepted["head_sha"]).splitlines()
    assert sorted(files) == ["pkg/extra.py", "tests/test_extra.py"]


def test_a_plan_touching_a_file_under_review_is_refused_before_any_code(env):
    runner = Runner()
    step(env, runner, owned=lambda repo: ["pkg/extra.py"])
    rejected = step(env, runner)
    assert rejected["worker_status"] == "FAIL" and "PLAN_PATH_FORBIDDEN_OR_UNDER_REVIEW" in rejected["worker_summary"]


WRONG_MODULE = "def add_two(value):\n    return value\n"


def test_code_still_failing_its_generated_tests_after_one_repair_fails_fast(env):
    calls = []

    def stubborn(worktree, message, files, check):
        calls.append(message)
        if len(calls) == 1:
            good_agent(worktree, message, files, check, source=WRONG_MODULE)
        else:
            (worktree / "pkg" / "extra.py").write_text(WRONG_MODULE, encoding="utf-8")
    runner = Runner(agent=stubborn)
    step(env, runner)
    result = step(env, runner)
    assert result["worker_status"] == "FAIL" and result["worker_summary"] == "SLICE_TESTS_FAILED"
    assert len(calls) == 2 and "assert add_two(1) == 3" in calls[1]  # the repair saw the failing assertion


def test_one_repair_round_fixes_code_that_misses_its_examples(env):
    calls = []

    def learns(worktree, message, files, check):
        calls.append(files)
        source = WRONG_MODULE if len(calls) == 1 else GOOD_MODULE
        if len(calls) == 1:
            good_agent(worktree, message, files, check, source=source)
        else:
            (worktree / "pkg" / "extra.py").write_text(source, encoding="utf-8")
    runner = Runner(agent=learns)
    step(env, runner)
    assert step(env, runner)["status"] == "ACCEPTED_LOCAL"
    assert calls == [["pkg/extra.py"], ["pkg/extra.py"]]  # the repair may touch only the module


def test_a_repair_that_edits_the_generated_tests_gets_them_restored_and_still_has_to_pass(env):
    calls = []

    def cheats(worktree, message, files, check):
        calls.append(1)
        if len(calls) == 1:
            good_agent(worktree, message, files, check, source=WRONG_MODULE)
        else:
            (worktree / "tests" / "test_extra.py").write_text("def test_nothing():\n    pass\n", encoding="utf-8")
    runner = Runner(agent=cheats)
    step(env, runner)
    result = step(env, runner)
    assert result["worker_status"] == "FAIL" and result["worker_summary"] == "SLICE_TESTS_FAILED"


def test_stray_files_from_the_repair_round_are_discarded_too(env):
    calls = []

    def strays(worktree, message, files, check):
        calls.append(1)
        if len(calls) == 1:
            good_agent(worktree, message, files, check, source=WRONG_MODULE)
        else:
            (worktree / "pkg" / "extra.py").write_text(GOOD_MODULE, encoding="utf-8")
            (worktree / "notes.md").write_text("junk", encoding="utf-8")
    runner = Runner(agent=strays)
    step(env, runner)
    assert step(env, runner)["status"] == "ACCEPTED_LOCAL"


def test_non_stdlib_imports_are_refused(env):
    runner = Runner(agent=lambda w, m, f, c: good_agent(w, m, f, c, source="import numpy\n\n\n" + GOOD_MODULE))
    step(env, runner)
    result = step(env, runner)
    assert result["worker_status"] == "FAIL" and "STDLIB_GATE: NON_STDLIB_IMPORT: numpy" in result["worker_summary"]


def test_failing_preflight_or_change_gates_never_publish(env):
    github = FakeGitHub()
    for runner in (Runner(preflight_ok=False), Runner(gate="source_change_without_regression_test")):
        step(env, runner, github)
        result = step(env, runner, github)
        assert result["status"] != "ACCEPTED_LOCAL"
    step(env, Runner(), github, allow=False)
    assert github.pushed == []


def test_a_repository_awaiting_ci_is_skipped_so_its_next_turn_starts_from_the_merged_main(env):
    github = FakeGitHub(("pending",))
    runner = Runner()
    first = step(env, runner, github)["repository"]
    step(env, runner, github)  # accepted
    second = step(env, runner, github)  # publishes first; dispatches the next repository
    assert second["status"] == "DISPATCHED" and second["repository"] != first


def test_dispatch_waits_for_commissioning_and_for_calibration(env):
    runner = Runner()
    assert step(env, runner, allow=False)["status"] == "WAITING_FOR_COMMISSIONING_LANE"
    result = pl.advance_product_lane(
        env.state, env.release, supervisor={}, release_sha="a" * 40, allow_dispatch=True, decide=lambda: PERMIT,
        spawn=runner.spawn, alive=lambda _w: False, stop=lambda _w: None, resources=lambda: {"admitted": True},
        lease_pool=env.pool, capability=lambda _s: "CALIBRATION_REQUIRED", github=FakeGitHub(), sync=env.sync,
        owned_paths=lambda r: [], gates=lambda *_a: None, memory_root=env.memory, policy=env.policy)
    assert result["status"] == "WAITING_FOR_CALIBRATION" and runner.spawned == 0


def plan_for(env):
    runner = Runner()
    step(env, runner)
    packet = json.loads(next(pl.ProductLane(env.state).packets.glob("*.json")).read_text(encoding="utf-8"))
    return packet, Path(packet["worktree"])


def test_the_builder_is_told_what_this_slice_earlier_attempts_hit(env):
    """2026-11-13: the engine's own failure evidence reaches the builder; an oversized warning is dropped, not truncated."""
    packet, worktree = plan_for(env)
    lesson = "TypeError: unhashable type: 'list'"

    warned = WORKER.validate_plan({**GOOD_PLAN, "avoid": [lesson, 7, ""]}, worktree, packet["base_sha"], packet)
    plain = WORKER.validate_plan(dict(GOOD_PLAN), worktree, packet["base_sha"], packet)
    crowded = WORKER.validate_plan({**GOOD_PLAN, "objective": "Add two to the value. " + "x" * 570, "avoid": ["E" * 240, "F" * 240]},
                                   worktree, packet["base_sha"], packet)

    assert f"Earlier attempts at this slice FAILED with: {lesson} Do not repeat that mistake." in warned["task"]
    assert warned["avoid"] == [lesson] and lesson in WORKER.build_message(packet, warned)
    assert "FAILED with" not in plain["task"] and plain["avoid"] == []
    assert "FAILED with" not in crowded["task"] and len(crowded["task"]) <= WORKER.MAX_TEXT


def test_build_prompt_is_the_lean_commissioning_prompt_naming_only_the_planned_module(env):
    packet, worktree = plan_for(env)
    plan = WORKER.validate_plan(dict(GOOD_PLAN), worktree, packet["base_sha"], packet)
    message = WORKER.build_message(packet, plan)
    assert "Create or edit ONLY these files: pkg/extra.py" in message and "tests/" not in message.split("files:")[1]
    assert "add_two(1) returns 3" in message and len(message) < 2500


def test_the_worker_writes_the_tests_from_the_plans_exact_examples(env):
    packet, worktree = plan_for(env)
    plan = WORKER.validate_plan(dict(GOOD_PLAN), worktree, packet["base_sha"], packet)
    assert plan["test_path"] == "tests/test_extra.py" and plan["import_path"] == "pkg.extra"
    source = WORKER.render_tests(plan)
    assert source.startswith("from pkg.extra import add_two\n")
    assert "    assert add_two(-2) == 0\n" in source and source.count("def test_add_two_example_") == 3
    assert WORKER.import_path("src/rocksmith_cdlc_generator/tempo.py") == "rocksmith_cdlc_generator.tempo"
    flags = WORKER.render_tests({**plan, "examples": [{"call": "add_two(0)", "expected": "True"},
                                                      {"call": "add_two(1)", "expected": "None"}]})
    assert "assert add_two(0) is True\n" in flags and "assert add_two(1) is None\n" in flags  # E712/E711


@pytest.mark.parametrize(("change", "reason"), [
    ({"module_path": "pkg/core.py", "function_name": "core", "signature": "def core(value: int) -> int:"},
     "PLAN_WOULD_EDIT_EXISTING_FILE"),  # even the function-named fallback module exists
    ({"module_path": "extra.py"}, "PLAN_PATH_INVALID"),
    ({"module_path": "tests/extra.py"}, "PLAN_PATH_OUTSIDE_ENVELOPE"),
    ({"module_path": "pkg/../evil.py"}, "PLAN_PATH_INVALID"),
    ({"module_path": "pkg/review.py"}, "PLAN_PATH_FORBIDDEN_OR_UNDER_REVIEW"),
    ({"module_path": "nopkg/x.py"}, "PLAN_PATH_OUTSIDE_ENVELOPE"),
    ({"function_name": "import"}, "PLAN_FUNCTION_NAME_INVALID"),
    ({"signature": "def other(x):"}, "PLAN_SIGNATURE_INVALID"),
    ({"objective": "short"}, "PLAN_SPEC_INCOMPLETE"),
    ({"examples": GOOD_PLAN["examples"][:2]}, "PLAN_EXAMPLES_INSUFFICIENT"),
    ({"examples": [{"call": "other(1)", "why": "w", "expected": 1}] * 3}, "PLAN_EXAMPLES_INSUFFICIENT"),
    ({"examples": [{"call": "add_two(x)", "why": "w", "expected": 1}] * 3}, "PLAN_EXAMPLES_INSUFFICIENT"),
    ({"examples": [{"call": "add_two(__import__('os'))", "why": "w", "expected": 1}] * 3},
     "PLAN_EXAMPLES_INSUFFICIENT"),
    ({"examples": [{"call": "add_two(1)", "expected": 3}] * 3}, "PLAN_EXAMPLES_INSUFFICIENT"),  # no reasoning
    ({"examples": [{"call": "add_two(b'x')", "why": "w", "expected": 3}] * 3}, "PLAN_EXAMPLES_INSUFFICIENT"),
    ({"examples": [{"call": "add_two(1)", "why": "w", "expected": "b'x'"}] * 3}, "PLAN_EXAMPLES_INSUFFICIENT"),
    ({"examples": [{"call": "add_two(1, tolerance=0.5)", "why": "w", "expected": 3}] * 3},
     "PLAN_EXAMPLE_DOES_NOT_MATCH_SIGNATURE"),
    ({"examples": [{"call": "add_two(1, 2)", "why": "w", "expected": 3}] * 3}, "PLAN_EXAMPLE_DOES_NOT_MATCH_SIGNATURE"),
    ({"examples": [{"call": "add_two()", "why": "w", "expected": 3}] * 3}, "PLAN_EXAMPLE_DOES_NOT_MATCH_SIGNATURE"),
    ({"signature": "def add_two(value: int -> int:"}, "PLAN_SIGNATURE_INVALID"),
])
def test_unusable_plans_are_rejected_before_any_code(env, change, reason):
    runner = Runner(plan=lambda *_a: {**GOOD_PLAN, **change})
    step(env, runner, owned=lambda repo: ["pkg/review.py"])
    result = step(env, runner)
    assert result["worker_status"] == "FAIL" and reason in result["worker_summary"]


@pytest.mark.parametrize(("written", "valid", "repaired"), [
    # the recorded Rocksmith section-agreement-v2 signature (2026-11-14): two builds failed at import on it
    ("def f(reference_sections: list[list[str, float]], tolerance: float) -> float:",
     "def f(reference_sections: list[list], tolerance: float) -> float:", ["list[str, float]"]),
    ("def f(a: List[int, str]) -> Dict[str]:", "def f(a: List) -> Dict:", ["List[int, str]", "Dict[str]"]),
    ("def f(a: typing.Optional[int, str], *rest: set[int, int], **named: dict[str, int, int]) -> None:",
     "def f(a: typing.Optional, *rest: set, **named: dict) -> None:",
     ["typing.Optional[int, str]", "set[int, int]", "dict[str, int, int]"]),
])
def test_a_generic_with_the_wrong_number_of_type_arguments_is_made_valid_before_the_build(written, valid, repaired):
    assert WORKER.repair_signature(written) == (valid, repaired)
    exec(valid + " ...", {"List": list, "Dict": dict, "typing": __import__("typing")})  # it really can be defined


@pytest.mark.parametrize("signature", [
    "def clamp(value: int, low: int, high: int) -> int:",
    "def f(a: list[int], b: dict[str, list[float]], c: tuple[str, float], d: 'list[int, int]' = None) -> list[tuple[str, float]]:",
    "def f(a: Callable[[int, str], bool], b: Union[int, str, None], c: Literal['a', 'b']) -> tuple[int, ...]:",
])
def test_a_valid_signature_is_returned_exactly_as_written(signature):
    assert WORKER.repair_signature(signature) == (signature, [])


def test_the_validated_plan_carries_the_repaired_signature_to_the_builder(env):
    packet, worktree = plan_for(env)
    plan = WORKER.validate_plan({**GOOD_PLAN, "signature": "def add_two(value: list[int, int]) -> int:"},
                                worktree, packet["base_sha"], packet)
    assert plan["signature"] == "def add_two(value: list) -> int:" and "value: list)" in plan["task"]


def test_a_malformed_model_reply_is_a_failed_plan_not_a_crash(env):
    def broken(*_a):
        raise ValueError("Expecting value: line 1")
    runner = Runner(plan=broken)
    step(env, runner)
    assert "PLAN_REJECTED" in step(env, runner)["worker_summary"]


def test_working_memory_is_bounded_and_merges_clear_blockers(env):
    for i in range(12):
        wm.record(env.state, "jweter/alpha", "TURN", packet_id=f"P{i}", note="x" * 2000, blocker="broke")
    row = wm.load(env.state)["repositories"]["jweter/alpha"]
    assert len(row["notes"]) == wm.MAX_NOTES_PER_REPO and len(row["notes"][-1]["note"]) == wm.MAX_NOTE_CHARS
    assert row["blockers"]
    wm.record(env.state, "jweter/alpha", "MERGED", outcome="MERGED")
    assert wm.load(env.state)["repositories"]["jweter/alpha"]["blockers"] == []
    assert len(wm.excerpt(env.state, "jweter/alpha")) <= 1500


def test_real_policy_opens_every_product_repository_but_not_the_engine_itself():
    config = pl.rotation_config(POLICY)
    assert config and config["exclude"] == ["jweter/project-orchestrator"]
    repos = pl.product_repositories(ROOT, config)
    assert "jweter/project-orchestrator" not in repos and len(repos) >= 6


def test_supervisor_runs_product_rotation_only_when_commissioning_is_idle(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(pl, "advance_product_lane", lambda *a, **k: calls.append(k["allow_dispatch"]) or {})
    for status, allowed in (("IDLE_NO_READY_SLICE", True), ("IMPLEMENTING", False)):
        monkeypatch.setattr("project_orchestrator.iron_god_canon_lane.advance_commissioning_lane",
                            lambda *a, _s=status, **k: {"status": _s})
        supervisor_runtime.commissioning_products(tmp_path, ROOT, [], supervisor={}, release_sha="a" * 40)
    assert calls == [True, False]


def test_a_rejected_plan_gets_one_repair_with_the_exact_reason(env):
    seen = []

    def planner(worktree, packet, check, feedback=""):
        seen.append(feedback)
        return {**GOOD_PLAN, "examples": GOOD_PLAN["examples"][:1]} if not feedback else dict(GOOD_PLAN)
    runner = Runner(plan=planner)
    step(env, runner)
    assert step(env, runner)["status"] == "ACCEPTED_LOCAL"
    assert seen[0] == "" and "PLAN_EXAMPLES_INSUFFICIENT: 1 usable" in seen[1] and len(seen) == 2


def test_a_module_written_under_its_bare_name_is_moved_into_the_planned_path(env):
    def misplaced(worktree, message, files, check):
        check()
        (worktree / "pkg" / "extra.py").write_text("", encoding="utf-8")  # aider opened the planned path empty
        (worktree / "extra.py").write_text(GOOD_MODULE, encoding="utf-8")  # but wrote the code under the bare name
    runner = Runner(agent=misplaced)
    dispatched = step(env, runner)
    accepted = step(env, runner)
    assert accepted["status"] == "ACCEPTED_LOCAL", accepted
    clone = pl.ProductLane(env.state).clone(dispatched["repository"])
    assert "return value + 2" in git(clone, "show", f"{accepted['head_sha']}:pkg/extra.py")
    assert git(clone, "diff", "--name-only", dispatched["base_sha"], accepted["head_sha"]).splitlines() == [
        "pkg/extra.py", "tests/test_extra.py"]


def test_a_repository_failing_its_own_base_preflight_is_skipped_by_the_rotation(env):
    lane = pl.ProductLane(env.state)
    lane.root.mkdir(parents=True, exist_ok=True)
    not_ready = {r: {"ready": False} for r in REPOS[:2]}
    (lane.root / "readiness.json").write_text(json.dumps({"repositories": not_ready}), encoding="utf-8")
    assert step(env, Runner())["repository"] == REPOS[2]  # only the ready repository gets a turn


LOCK = """
[[package]]
name = "ruff"
version = "0.17.1"
groups = ["dev"]

[[package]]
name = "torch"
version = "2.14.1+cpu"
groups = ["main"]

[package.source]
type = "legacy"
url = "https://download.pytorch.org/whl/cpu"
reference = "pytorch-cpu"

[[package]]
name = "uvloop"
version = "0.21.0"
groups = ["main"]
markers = "sys_platform != 'win32'"

[[package]]
name = "localpkg"
version = "1.0"
groups = ["main"]

[package.source]
type = "directory"
url = "../localpkg"

[[package]]
name = "knowledge-engine-ai"
version = "0.1.0"
groups = ["main"]

[package.source]
type = "git"
url = "https://github.com/jweter/knowledge-engine-ai.git"
reference = "2eee4cc"
resolved_reference = "2eee4cc9ba76f99e669d2e52669e84d8b5199a41"
"""


def test_poetry_lock_pins_keep_exact_versions_and_their_indexes_for_this_platform(tmp_path):
    lock = tmp_path / "poetry.lock"
    lock.write_text(LOCK, encoding="utf-8")
    pins = WORKER.poetry_lock_pins(lock)
    assert pins == ["--extra-index-url https://download.pytorch.org/whl/cpu",
                    "knowledge-engine-ai @ git+https://github.com/jweter/knowledge-engine-ai.git"
                    "@2eee4cc9ba76f99e669d2e52669e84d8b5199a41", "ruff==0.17.1", "torch==2.14.1+cpu"]


def test_repository_environment_is_reused_until_the_lockfile_changes(env, monkeypatch):
    checked = []
    monkeypatch.setattr(WORKER, "verify_poetry_environment", lambda *a: checked.append(a[2]))
    lane = pl.ProductLane(env.state)
    clone, base = env.sync(lane, REPOS[0])
    worktree = env.tmp / "envwt"
    git(clone, "worktree", "add", "-q", "--detach", str(worktree), base)
    assert WORKER.repository_environment(worktree, lambda: None)["kind"] == "system"  # no lockfile: system Python
    (worktree / "poetry.lock").write_text(LOCK, encoding="utf-8")
    envdir = clone.parent / ".envs" / clone.name
    (envdir / "Scripts").mkdir(parents=True)
    (envdir / "Scripts" / "python.exe").write_text("", encoding="utf-8")
    import hashlib
    digest = hashlib.sha256(WORKER.ENV_RECIPE.encode() + (worktree / "poetry.lock").read_bytes()).hexdigest()
    (envdir / ".iron-god-env.json").write_text(json.dumps({"lock_sha256": digest}), encoding="utf-8")
    reused = WORKER.repository_environment(worktree, lambda: None)
    assert reused["status"] == "REUSED" and reused["overrides"]["POETRY_VIRTUALENVS_CREATE"] == "false"
    assert reused["overrides"]["VIRTUAL_ENV"] == str(envdir)
    assert checked == [WORKER.poetry_lock_pins(worktree / "poetry.lock")]
    assert reused["lock_verification"] == "SELECTED_POETRY_PINS_AND_PIP_CHECK"


def test_a_plan_reusing_an_existing_module_name_gets_a_new_module_named_after_its_function(env):
    packet, worktree = plan_for(env)
    plan = WORKER.validate_plan({**GOOD_PLAN, "module_path": "pkg/core.py"}, worktree, packet["base_sha"], packet)
    assert plan["module_path"] == "pkg/add_two.py" and plan["test_path"] == "tests/test_add_two.py"


def test_the_brief_offers_only_real_python_packages():
    listed = ["pkg/__init__.py", "pkg/core.py", "prototypes/tool/run.py", "tests/__init__.py", "src/app/__init__.py"]
    assert WORKER.python_packages(listed, ["pkg/", "prototypes/", "src/", "tests/"]) == ["pkg/", "src/app/"]


def test_a_repository_without_a_python_package_is_recorded_not_eligible(env, monkeypatch):
    monkeypatch.setattr(pl, "python_packages", lambda clone, base, roots: [])
    runner = Runner()
    result = step(env, runner)
    assert result["status"] == "NOT_ELIGIBLE_NO_PYTHON_PACKAGE" and runner.spawned == 0
    readiness = json.loads((pl.ProductLane(env.state).root / "readiness.json").read_text(encoding="utf-8"))
    row = readiness["repositories"][result["repository"]]
    assert row["ready"] is False and row["reason"] == "NO_PYTHON_PACKAGE"


SLIPPED_PLAN = {**GOOD_PLAN, "examples": [*GOOD_PLAN["examples"][:2],
                                          {"call": "add_two(-2)", "why": "slip", "expected": 1}]}


def test_a_planner_slip_is_corrected_only_when_an_independent_derivation_agrees_with_the_code(env):
    runner = Runner(plan=lambda *_a: dict(SLIPPED_PLAN), rederive=lambda packet, plan, call: 0)
    dispatched = step(env, runner)
    accepted = step(env, runner)
    assert accepted["status"] == "ACCEPTED_LOCAL", accepted
    clone = pl.ProductLane(env.state).clone(dispatched["repository"])
    assert "assert add_two(-2) == 0" in git(clone, "show", f"{accepted['head_sha']}:tests/test_extra.py")
    github = FakeGitHub()
    step(env, runner, github, allow=False)
    assert "add_two(-2) returns 0 (plan said 1)" in github.opened[0]["body"]


@pytest.mark.parametrize("fresh", [1, WORKER.NO_OPINION, 5])
def test_no_correction_without_agreement_between_code_and_a_fresh_derivation(env, fresh):
    runner = Runner(plan=lambda *_a: dict(SLIPPED_PLAN), rederive=lambda packet, plan, call: fresh)
    step(env, runner)
    result = step(env, runner)
    assert result["worker_status"] == "FAIL" and result["worker_summary"] == "SLICE_TESTS_FAILED"


def test_no_correction_when_the_code_disagrees_with_most_examples(env):
    runner = Runner(agent=lambda w, m, f, c: good_agent(w, m, f, c, source=WRONG_MODULE),
                    rederive=lambda packet, plan, call: eval(call.replace("add_two", "int")))
    step(env, runner)
    assert step(env, runner)["worker_summary"] == "SLICE_TESTS_FAILED"


def test_review_mode_leaves_a_green_pull_request_for_the_owner(env):
    github = FakeGitHub()
    review = {**env.policy, "portfolio_rotation": {**env.policy["portfolio_rotation"], "merge": "review"}}
    env.policy = review
    runner = Runner()
    first = step(env, runner, github)["repository"]
    step(env, runner, github)
    step(env, runner, github, allow=False)  # push + PR
    step(env, runner, github, allow=False)  # CI green -> waits for the owner
    item = next(iter(pl.ProductLane(env.state).publications()["items"].values()))
    assert item["state"] == "AWAITING_OWNER_REVIEW" and github.merged == []
    assert wm.load(env.state)["repositories"][first]["last_outcome"] == "CI_GREEN_AWAITING_OWNER"
    assert step(env, runner, github)["status"] == "DISPATCHED"  # the rotation keeps going meanwhile


@pytest.mark.parametrize("changed", [False, True])
def test_external_merge_of_blocked_pr_reconciles_only_verified_head(compact_env, monkeypatch, changed):
    env = compact_env
    lane = pl.ProductLane(env.state)
    lane.root.mkdir(parents=True, exist_ok=True)
    lane.reports.mkdir(parents=True)
    lane.packets.mkdir(parents=True)
    packet_id, item_id = "old-packet", "old-slice"
    repo, head, merged = REPOS[1], "a" * 40, "b" * 40
    (lane.packets / f"{packet_id}.json").write_text(json.dumps({"slice": {"id": item_id}}), encoding="utf-8")
    (lane.reports / f"{packet_id}-verification.json").write_text(
        json.dumps({"passed": True, "head_sha": head}), encoding="utf-8")
    backlog_mod.record_item(lane.root, item_id, packet_id=packet_id, outcome="PR_BLOCKED")
    item = {"repository": repo, "state": "BLOCKED", "head_sha": head,
            "pr": {"number": 7, "url": f"https://github.com/{repo}/pull/7"}, "reason": "BLOCKED_CI_FAILED"}
    pl._save_publications(lane, {packet_id: item})
    github = FakeGitHub()
    seen = []

    def view(repository, number):
        seen.append((repository, number))
        return {"number": number, "state": "MERGED", "baseRefName": "main",
                "headRefOid": "c" * 40 if changed else head, "mergeCommit": {"oid": merged}}

    monkeypatch.setattr(github, "pull_request", view)
    pl.advance_publications(lane, env.release, github=github, memory_root=None)
    row = lane.publications()["items"][packet_id]
    assert row["external_merge_observed"]["merge_sha"] == merged
    backlog = backlog_mod.load_state(lane.root)["items"][item_id]
    assert row["external_merge_observed"]["locally_verified_head"] is (not changed)
    assert row["state"] == "BLOCKED" and row["reason"] == backlog_mod.EXTERNAL_MERGE_REVALIDATION_REQUIRED
    assert backlog["outcome"] == backlog_mod.EXTERNAL_MERGE_REVALIDATION_REQUIRED
    assert backlog["attempts"] == 1
    assert not backlog_mod.is_done({"id": item_id}, backlog_mod.load_state(lane.root))
    assert backlog["outcome"] in backlog_mod.IN_FLIGHT
    from project_orchestrator import iron_god_roadmap_refill as refill

    graph_id = refill.item_id(repo, "cap-a", "slice-a")
    graph = {"capabilities": [{"id": "cap-a", "slices": [{"id": "slice-a", "state": "PLANNED"}]}]}
    state = {"items": {graph_id: backlog}}
    result = refill.with_lane_progress(repo, graph, [{"id": graph_id}], state)
    assert result == graph
    pl.advance_publications(lane, env.release, github=github, memory_root=None)
    assert seen == [(repo, 7)] and github.merged == [] and github.pushed == []


def test_external_observation_never_rewrites_newer_packet_or_verified_completion(tmp_path):
    backlog_mod.record_item(tmp_path, "slice", packet_id="old", outcome="PR_BLOCKED")
    backlog_mod.record_item(tmp_path, "slice", packet_id="new", outcome="DISPATCHED")
    before = backlog_mod.load_state(tmp_path)
    backlog_mod.record_external_merge_observation(tmp_path, "slice", packet_id="old")
    assert backlog_mod.load_state(tmp_path) == before
    backlog_mod.record_item(tmp_path, "slice", packet_id="new", outcome="MERGED")
    before = backlog_mod.load_state(tmp_path)
    backlog_mod.record_external_merge_observation(tmp_path, "slice", packet_id="new")
    assert backlog_mod.load_state(tmp_path) == before


def test_terminal_pr_reconciliation_rejects_missing_verification_and_unknown_remote(tmp_path):
    lane = pl.ProductLane(tmp_path)
    item = {"repository": REPOS[0], "state": "BLOCKED", "head_sha": "a" * 40,
            "pr": {"number": 2}, "reason": "PR_BLOCKED"}
    github = SimpleNamespace(pull_request=lambda *a: {"number": 2, "state": "OPEN"})
    assert not pl.reconcile_terminal_publication(lane, github, "p", item)
    assert "external_merge_observed" not in item
    github.pull_request = lambda *a: {"number": 2, "state": "MERGED", "baseRefName": "main",
                                      "headRefOid": "a" * 40, "mergeCommit": {"oid": "b" * 40}}
    assert pl.reconcile_terminal_publication(lane, github, "p", item)
    assert item["state"] == "BLOCKED" and item["reason"] == "EXTERNAL_MERGE_REVALIDATION_REQUIRED"


def test_real_policy_records_the_owners_merge_decision():
    assert pl.rotation_config(POLICY)["merge"] in {"auto", "review"}


def test_failed_attempts_are_remembered_so_the_next_planner_chooses_something_different(env):
    briefs = []

    def failing_plan(worktree, packet, check, feedback=""):
        briefs.append(packet["working_memory"])
        return dict(GOOD_PLAN)
    runner = Runner(plan=failing_plan, preflight_ok=False)
    repo = step(env, runner)["repository"]
    step(env, runner)
    board = wm.load(env.state)["repositories"][repo]
    assert board["attempts"][-1]["attempt"] == "add_two in pkg/extra.py"
    assert "already attempted (choose something different): add_two in pkg/extra.py" in wm.excerpt(env.state, repo)


def test_a_plan_repeating_an_already_attempted_function_is_sent_back_for_a_different_one(env):
    repo = REPOS[0]
    for r in REPOS:  # whichever repository the rotation picks has already tried add_two
        wm.record(env.state, r, "TURN_FAIL", outcome="FAIL", attempt="add_two in pkg/extra.py")
    seen = []

    def repeats_first(worktree, packet, check, feedback=""):
        seen.append(feedback)
        if not feedback:
            return dict(GOOD_PLAN)  # add_two again
        return {**GOOD_PLAN, "function_name": "add_three", "signature": "def add_three(value: int) -> int:",
                "examples": [{"call": "add_three(1)", "why": "1+3", "expected": 4},
                             {"call": "add_three(0)", "why": "0+3", "expected": 3},
                             {"call": "add_three(-3)", "why": "-3+3", "expected": 0}]}
    runner = Runner(plan=repeats_first, agent=lambda w, m, f, c: (w / f[0]).write_text(
        'def add_three(value: int) -> int:\n    """Add three."""\n    return value + 3\n', encoding="utf-8"))
    step(env, runner)
    assert step(env, runner)["status"] == "ACCEPTED_LOCAL"
    assert "PLAN_ALREADY_ATTEMPTED: add_two" in seen[1] and repo in REPOS


def test_planning_prompt_explicitly_excludes_previous_attempts() -> None:
    packet = {"repository": "jweter/knowledge-engine-core", "attempted_functions": [
        "normalize_text", "clean_text", "normalize_text"]}
    prompt = WORKER.planning_prompt(packet, "ROADMAP BRIEF")
    assert "never propose these" in prompt
    assert "clean_text, normalize_text" in prompt
    assert "rejects all 2 attempted names" in prompt
    assert prompt.index("clean_text") < prompt.index("ROADMAP BRIEF")


def test_planning_prompt_bounds_large_exclusion_list_without_weakening_validation() -> None:
    packet = {"repository": "jweter/knowledge-engine-ai", "attempted_functions": [
        f"attempt_{i:03d}" for i in range(75)]}
    prompt = WORKER.planning_prompt(packet, "ROADMAP BRIEF")
    assert "attempt_000" in prompt
    assert "attempt_049" in prompt
    assert "attempt_050" not in prompt
    assert "rejects all 75 attempted names" in prompt
    assert "(none)" in WORKER.planning_prompt({"repository": "jweter/VoiceStudio"}, "BRIEF")
    assert "rejects all 0 attempted names" in WORKER.planning_prompt(
        {"repository": "jweter/VoiceStudio", "attempted_functions": None}, "BRIEF")


# Roadmap-driven backlog (2026-10-27): only approved, consumer-linked slices are built, exactly as written.

def backlog_item(item_id, repo, *, status="approved", level=1, build=True, depends_on=(), assignee="iron-god"):
    item = {"id": item_id, "repository": repo, "title": f"{item_id} title", "roadmap_ref": "docs/ROADMAP.md slice 1",
            "addresses": "a roadmap gap", "why": "it unblocks the workflow", "consumer": "the export workflow step",
            "objective": "Add add_two to pkg/extra.py for the export workflow.", "interfaces": ["pkg/core.py"],
            "depends_on": list(depends_on), "acceptance_criteria": ["examples hold"], "tests": ["tests/test_extra.py"],
            "level": level, "complexity": "low", "verification": "preflight", "definition_of_done": "merged",
            "status": status, "assignee": assignee}
    if build:
        item["build"] = {k: GOOD_PLAN[k] for k in ("module_path", "function_name", "signature", "objective",
                                                   "examples", "note")}
    return item


def backlog_env(env, items):
    path = env.release / backlog_mod.BACKLOG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"items": items}), encoding="utf-8")
    env.policy = {**POLICY, "portfolio_rotation": {**POLICY["portfolio_rotation"], "planning": "backlog",
                                                   "development_level": 1}}
    return env


def never_plans(worktree, packet, check, feedback=""):
    raise AssertionError("an approved backlog slice must never be re-planned by the model")


def test_backlog_mode_builds_only_approved_items_exactly_as_written_and_links_the_pr_to_the_roadmap(env):
    backlog_env(env, [backlog_item("P-1", REPOS[0], status="proposed"),
                      backlog_item("L2-1", REPOS[2], level=2, build=False),  # beyond the measured level
                      backlog_item("RS-1", REPOS[1])])  # shortest name: Windows path limits in pytest's tmp
    runner, github = Runner(plan=never_plans), FakeGitHub(("pass",))
    dispatched = step(env, runner, github)
    assert dispatched["status"] == "DISPATCHED" and dispatched["repository"] == REPOS[1], dispatched.get("detail")
    assert dispatched["backlog_item"] == "RS-1"
    assert step(env, runner, github)["status"] == "ACCEPTED_LOCAL"
    step(env, runner, github, allow=False)  # push + PR
    pr = github.opened[0]
    assert pr["title"].startswith("Iron God [RS-1]") and "Consumer: the export workflow step" in pr["body"]
    assert "Roadmap: docs/ROADMAP.md slice 1" in pr["body"]
    step(env, runner, github, allow=False)  # CI green -> merge
    assert backlog_mod.load_state(pl.ProductLane(env.state).root)["items"]["RS-1"]["outcome"] == "MERGED"
    assert step(env, runner, github)["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM"  # never invents work
    assert runner.spawned == 1


def test_a_backlog_item_waits_for_its_dependencies_and_stops_after_its_attempts(env):
    backlog_env(env, [backlog_item("A", REPOS[2], status="proposed"),
                      backlog_item("B", REPOS[2], depends_on=["A"]), backlog_item("C", REPOS[1])])
    # Even distinct implementations must stop after the new engineering cap
    # when native preflight fails repeatedly. Keep dependency and no-publish
    # assertions, and check that neither the original budget nor history resets.
    attempts = iter(range(backlog_mod.ENGINEERING_FAILURE_CAP))

    def distinct_failed_agent(worktree, message, files, check):
        good_agent(worktree, message, files, check,
                   source=GOOD_MODULE + f"\n# failed-variant-{next(attempts)}\n")

    runner = Runner(agent=distinct_failed_agent, plan=never_plans, preflight_ok=False)
    for _ in range(backlog_mod.ENGINEERING_FAILURE_CAP):
        assert step(env, runner)["backlog_item"] == "C"
        step(env, runner)
    assert step(env, runner)["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM"
    lane = pl.ProductLane(env.state)
    state = backlog_mod.load_state(lane.root)
    row = state["items"]["C"]
    assert row["attempts"] == backlog_mod.ENGINEERING_FAILURE_CAP
    assert len(row["packets"]) == backlog_mod.ENGINEERING_FAILURE_CAP
    assert row["outcome"] == "FAIL: canonical preflight failed"
    assert backlog_mod.engineering_recovery_required(state, "C") == (
        "NATIVE_PREFLIGHT_FAILED", backlog_mod.ENGINEERING_FAILURE_CAP)
    assert "B" not in state["items"]
    assert runner.spawned == backlog_mod.ENGINEERING_FAILURE_CAP


def test_other_failures_still_obey_original_hard_attempt_ceiling(env):
    lane = pl.ProductLane(env.state)
    lane.root.mkdir(parents=True, exist_ok=True)
    item = backlog_item("C", REPOS[1])
    for index in range(backlog_mod.MAX_ITEM_ATTEMPTS):
        state = backlog_mod.load_state(lane.root)
        assert backlog_mod.exclusion(item, state, items=[item], done=set(), max_level=2) is None
        backlog_mod.record_item(lane.root, "C", packet_id=f"p{index}", outcome="FAIL: other build gate")
    state = backlog_mod.load_state(lane.root)
    assert backlog_mod.engineering_recovery_required(state, "C") is None
    assert backlog_mod.exclusion(item, state, items=[item], done=set(), max_level=2)[0] == "ATTEMPTS_EXHAUSTED"


@pytest.mark.parametrize(("change", "problem"), [
    ({"consumer": "tbd"}, "CONSUMER_UNIDENTIFIED"),
    ({"build": None}, "APPROVED_ITEM_WITHOUT_BUILD_SPEC"),
    ({"objective": "x" * 1200}, "TEXT_OVER_CANON_BOUND"),
    ({"level": 7}, "LEVEL_INVALID"),
    ({"level": True}, "LEVEL_INVALID"),  # bool is an int subclass, never a build level
    ({"status": "maybe"}, "STATUS_INVALID"),
])
def test_malformed_backlog_items_are_never_dispatched(change, problem):
    assert problem in backlog_mod.item_problems({**backlog_item("X", REPOS[0]), **change})


def test_duplicate_backlog_id_rejects_all_occurrences_even_if_first_is_valid(env):
    first = backlog_item("RS-DUP", REPOS[1])
    second = backlog_item("RS-DUP", REPOS[2])
    backlog_env(env, [first, second])
    items, rejected = backlog_mod.load_backlog(env.release)
    assert items == []  # ambiguous ids must never enter the dispatchable pool
    assert "DUPLICATE_ID" in rejected["RS-DUP"]


def test_real_backlog_covers_every_product_repository_and_is_well_formed():
    items, rejected = backlog_mod.load_backlog(ROOT)
    assert rejected == {}
    repos = {item["repository"] for item in items}
    assert all(sum(1 for i in items if i["repository"] == r) >= 5 for r in repos) and len(repos) == 6
    assert pl.rotation_config(POLICY)["planning"] == "backlog"
    assert pl.rotation_config(POLICY)["development_level"] == 2  # the owner-approved directed Level 2 pilot
    for item in items:  # every approved Level 2 item is a directed edit, never a self-planned change
        if item["status"] == "approved" and item["level"] == 2:
            assert item["direct"]["test_source"] and len(item["direct"]["targets"]) <= 2
    by_id = {item["id"]: item for item in items}
    assert all(item["assignee"] for item in items if item["status"] == "approved")
    for item in items:  # a retired slice names its successor and keeps its failure evidence
        if item.get("superseded_by"):
            successor = by_id[item["superseded_by"]]
            assert item["status"] == "retired" and successor["supersedes"] == item["id"]
            assert item["retirement"]["packet_id"] and item["retirement"]["outcome"]
        completion = item.get("completion") or {}
        if completion.get("kind") == "COMPLETED_EXTERNALLY":  # done only with verified merge evidence
            assert item["status"] == "done" and completion["pull_request"] and completion["verification"]
            assert len(completion["merge_commit"]) == 40
    everward =[i for i in items if i["repository"] == "jweter/Project-Everward"]
    assert all(i["level"] not in backlog_mod.BUILDABLE_LEVELS or i["status"] != "approved" for i in everward)


def test_metrics_count_a_merged_helper_as_progress_only_when_something_uses_it(env):
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    runner, github = Runner(plan=never_plans), FakeGitHub(("pass",))
    for allow in (True, True, False, False):
        step(env, runner, github, allow=allow)
    report = metrics.compute(env.state, env.release)
    assert report["merged_pull_requests"] == 1 and report["backlog"]["roadmap_items_completed"] == 1
    assert report["backlog"]["used_by_product"] == 0  # a level-1 helper whose consumer has not merged yet
    assert report["unlinked_merges_not_counted_as_progress"] == 0


def test_lint_failures_reach_the_bounded_repair_as_exact_lines(env, monkeypatch):
    monkeypatch.setattr(WORKER, "quick_test", lambda *_a, **_k: {"ok": True, "command": "pytest", "output_tail": ""})
    monkeypatch.setattr(WORKER, "type_check", lambda *_a: None)
    monkeypatch.setattr(WORKER, "lint_check", lambda *_a: {
        "ok": False, "command": "python -m ruff check", "returncode": 1,
        "output_tail": "pkg/extra.py:3:101: E501 Line too long (120 > 100)\nFound 1 error."})
    result = WORKER.slice_checks(env.tmp, "pkg/extra.py", "tests/test_extra.py", lambda: None)
    assert result["output_tail"] == "E ruff: pkg/extra.py:3:101: E501 Line too long (120 > 100)"


def test_an_example_using_the_key_b_is_not_mistaken_for_bytes(env):
    packet, worktree = plan_for(env)
    plan = {**GOOD_PLAN, "function_name": "count_keys", "objective": "Return how many pairs are given.",
            "signature": "def count_keys(pairs: list[tuple[str, int]]) -> int:",
            "examples": [{"call": "count_keys([('a', 1), ('b', 2)])", "why": "two pairs", "expected": 2},
                         {"call": "count_keys([('b', 1)])", "why": "one pair", "expected": 1},
                         {"call": "count_keys([])", "why": "none", "expected": 0}]}
    assert len(WORKER.validate_plan(plan, worktree, packet["base_sha"], packet)["examples"]) == 3
    with pytest.raises(WORKER.PlanRejected):
        WORKER.validate_plan({**plan, "examples": [{**e, "call": "count_keys(b'ab')"} for e in plan["examples"]]},
                             worktree, packet["base_sha"], packet)


DIRECT_TEST = "from pkg.core import one\n\n\ndef test_one_is_two() -> None:\n    assert one() == 2\n"


def direct_item(item_id, repo, **direct):
    item = backlog_item(item_id, repo, level=2, build=False)
    item["direct"] = {"module_path": "pkg/core.py", "targets": ["one"], "add": [],
                      "direction": "one() must return 2 instead of 1.", "test_path": "tests/test_one_is_two.py",
                      "test_source": DIRECT_TEST, **direct}
    return item


def directed_env(env, items):
    backlog_env(env, items)
    env.policy["portfolio_rotation"]["development_level"] = 2
    return env


def replying(text, seen=None):
    def generate(prompt, num_predict, check):
        check()
        if seen is not None:
            seen.append(prompt)
        return {"text": text, "prompt_tokens": 10, "output_tokens": 5, "model_s": 0.1}
    return generate


def no_model(*_args):
    pytest.fail("the model must not be called")


def test_an_approved_directed_slice_changes_only_its_unit_and_is_published_with_its_roadmap_link(env):
    directed_env(env, [direct_item("RS-2", REPOS[1])])
    prompts = []
    runner = Runner(plan=never_plans, agent=None, generate=replying("```python\ndef one():\n    return 2\n```", prompts))
    github = FakeGitHub(("pass",))
    assert step(env, runner, github)["backlog_item"] == "RS-2"
    accepted = step(env, runner, github)
    assert accepted["status"] == "ACCEPTED_LOCAL", accepted
    assert "def one():\n    return 1" in prompts[0] and DIRECT_TEST not in prompts[0]  # the unit, never the tests
    step(env, runner, github, allow=False)
    assert github.opened[0]["title"].startswith("Iron God [RS-2]")
    clone = pl.ProductLane(env.state).clone(REPOS[1])
    head = github.pushed[0][1]
    assert sorted(git(clone, "diff", "--name-only", f"{head}~1", head).split()) == ["pkg/core.py",
                                                                                     "tests/test_one_is_two.py"]
    assert git(clone, "show", f"{head}:tests/test_one_is_two.py") + "\n" == DIRECT_TEST


@pytest.mark.parametrize(("reply", "summary"), [
    ("```python\ndef one():\n    return 2\n```\n```python\ndef one():\n    return 3\n```", "DUPLICATE_UNIT"),
    ("```python\ndef two():\n    return 2\n```", "UNEXPECTED_UNIT: two"),
    ("no code", "NO_CODE_BLOCKS"),
    ("```python\ndef one():\n    return 3\n```", "SLICE_TESTS_FAILED"),
])
def test_a_failed_directed_slice_is_never_retried_and_never_committed(env, reply, summary):
    directed_env(env, [direct_item("RS-2", REPOS[1])])
    runner = Runner(plan=never_plans, agent=None, generate=replying(reply))
    step(env, runner)
    harvested = step(env, runner)
    assert harvested["worker_status"] == "FAIL" and summary in harvested["worker_summary"]
    assert step(env, runner)["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM"  # back to planning, not a retry loop
    diagnostics = next(pl.ProductLane(env.state).reports.glob("*-handback-diagnostics.json"))
    assert json.loads(diagnostics.read_text(encoding="utf-8"))["directed"]["reply"] == reply[:8000]
    lane_root = pl.ProductLane(env.state).root  # the attempt's observed facts reach the development memory
    assert devmem.stats(lane_root)["attempts"] == 1
    with devmem.closing(devmem._connect(lane_root)) as connection:
        prompt, saved = connection.execute("SELECT prompt, reply FROM attempts").fetchone()
    assert "Rules:" in prompt and saved == reply[:8000]


def test_a_directed_slice_whose_tests_already_pass_on_main_is_not_built(env):
    passing = DIRECT_TEST.replace("== 2", "== 1")
    directed_env(env, [direct_item("RS-2", REPOS[1], test_source=passing)])
    runner = Runner(plan=never_plans, agent=None, generate=no_model)
    step(env, runner)
    assert "DIRECTED_TEST_NOT_DISCRIMINATING" in step(env, runner)["worker_summary"]


@pytest.mark.parametrize(("change", "problem"), [
    ({"test_path": "tests/test_core.py"}, "DIRECT_TEST_WOULD_OVERWRITE"),
    ({"module_path": "tools/gen.py"}, "DIRECT_MODULE_OUTSIDE_ENVELOPE"),
    ({"module_path": "engineering/preflight.py"}, "DIRECT_PATH_FORBIDDEN"),
    ({"targets": ["missing"]}, "DIRECT_UNITS_UNKNOWN"),
    ({"targets": ["one", "imports", "x", "y"]}, "DIRECT_UNITS_OUT_OF_BOUNDS"),
    ({"test_source": "x = 1\n"}, "DIRECT_TEST_INVALID"),
])
def test_an_invalid_direction_is_rejected_before_the_model_is_called(env, change, problem):
    directed_env(env, [direct_item("RS-2", REPOS[1], **change)])
    runner = Runner(plan=never_plans, agent=None, generate=no_model)
    step(env, runner)
    harvested = step(env, runner)
    assert harvested["worker_summary"].startswith("BACKLOG_SLICE_INVALID") and problem in harvested["worker_summary"]


@pytest.mark.parametrize(("files", "expected"), [
    ({"pyproject.toml": "[tool.mypy]\nstrict = true\n[tool.ruff]\nline-length = 100\n"}, ["strict", "100"]),
    ({"pyproject.toml": "[tool.mypy]\nwarn_unused_ignores = true\n"}, []),
    ({"mypy.ini": "[mypy]\ndisallow_untyped_defs = True\n", "ruff.toml": "line-length = 88\n"}, ["strict", "88"]),
    ({"pyproject.toml": "not toml ["}, []),
    ({}, []),
])
def test_quality_rules_state_only_the_gates_the_repository_configures(tmp_path, files, expected):
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    rules = WORKER.quality_rules(tmp_path)
    assert len(rules) == len(expected)
    assert all(word in rule for word, rule in zip(expected, rules, strict=True))
    if "strict" in expected:
        assert "-> None" in rules[0] and "list[str]" in rules[0]


def test_core_fixture_dependency_probe_checks_exact_resolved_cli(tmp_path, monkeypatch):
    import shutil

    test = tmp_path / WORKER.CORE_FIXTURE_TESTS[0]
    test.parent.mkdir()
    test.touch()
    env = {"PATH": "fixture-path"}
    observed = []
    monkeypatch.setattr(shutil, "which", lambda name, *, path: "resolved-ke.cmd"
                        if name == "ke" and path == env["PATH"] else None)

    def execute(self, request, check, interval):
        check()
        observed.append(tuple(request.argv))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(WORKER.NativeWindowsRuntime, "execute_supervised", execute)
    assert WORKER.core_fixture_dependency_problem(tmp_path, env, lambda: None) is None
    assert observed == [("resolved-ke.cmd", command, "--help") for command in WORKER.CORE_FIXTURE_COMMANDS]


def test_core_fixture_dependency_probe_fails_closed_for_missing_or_stale_cli(tmp_path, monkeypatch):
    import shutil

    test = tmp_path / WORKER.CORE_FIXTURE_TESTS[1]
    test.parent.mkdir()
    test.touch()
    monkeypatch.setattr(shutil, "which", lambda *a, **k: None)
    assert WORKER.core_fixture_dependency_problem(tmp_path, {}, lambda: None).startswith("CORE_CLI_MISSING:")
    monkeypatch.setattr(shutil, "which", lambda *a, **k: "resolved-ke.cmd")
    monkeypatch.setattr(WORKER.NativeWindowsRuntime, "execute_supervised",
                        lambda *a, **k: SimpleNamespace(returncode=2, stdout="", stderr="No such command"))
    problem = WORKER.core_fixture_dependency_problem(tmp_path, {}, lambda: None)
    assert problem.startswith("CORE_CLI_COMMAND_UNAVAILABLE: online-evidence-fixture-server")
    assert "No such command" in problem


def test_unrelated_repository_does_not_probe_core(tmp_path, monkeypatch):
    import shutil

    monkeypatch.setattr(shutil, "which", lambda *a, **k: pytest.fail("unrelated repository probed"))
    assert WORKER.core_fixture_dependency_problem(tmp_path, {}, lambda: None) is None


def test_core_fixture_block_stops_preflight_without_baseline_exception(tmp_path, monkeypatch):
    (tmp_path / "wt").mkdir()
    monkeypatch.setattr(WORKER, "repository_environment", lambda *_a: {
        "python": "python", "kind": "system", "overrides": {}})
    monkeypatch.setattr(WORKER, "core_fixture_dependency_problem", lambda *_a: "CORE_CLI_MISSING: ke")
    monkeypatch.setattr(WORKER.NativeWindowsRuntime, "execute_supervised",
                        lambda *a, **k: pytest.fail("canonical preflight started with missing Core"))
    result = WORKER.production_preflight(tmp_path / "wt", lambda: None, 60)
    assert not result["ok"] and result["environment"] == "DEPENDENCY_BLOCKED"
    assert result["output_tail"] == "CORE_CLI_MISSING: ke"


def test_core_dependency_block_before_model_does_not_spend_unbounded_retries(compact_env, monkeypatch):
    env = compact_env
    monkeypatch.setattr(WORKER, "core_fixture_required", lambda *_a: True)
    monkeypatch.setattr(WORKER, "repository_environment", lambda *_a: {"overrides": {}})
    monkeypatch.setattr(WORKER, "prepare_core_fixture_environment", lambda tree, env, scratch, check: (env, None))
    monkeypatch.setattr(WORKER, "core_fixture_dependency_problem", lambda *_a: "CORE_CLI_MISSING: ke")
    runner = Runner(plan=lambda *_a: pytest.fail("planner consumed model work before dependency readiness"))
    dispatched = step(env, runner)
    assert dispatched["status"] == "DISPATCHED", dispatched
    result = step(env, runner)
    assert result.get("worker_status") == "ENVIRONMENT_FAILURE", result
    assert result["worker_summary"].startswith("CORE_FIXTURE_DEPENDENCY_BLOCKED_BEFORE_BUILD:")
    lane = pl.ProductLane(env.state)
    outcome = "ENVIRONMENT_FAILURE: CORE_FIXTURE_DEPENDENCY_BLOCKED_BEFORE_BUILD: CORE_CLI_MISSING: ke"
    for i in range(backlog_mod.MAX_ENVIRONMENT_RETRIES + 1):
        row = backlog_mod.record_item(lane.root, "test-dependency", packet_id=f"dep-{i}", outcome=outcome)
    assert row["attempts"] == 1
    row = backlog_mod.record_item(lane.root, "test-dependency", packet_id="late-failure",
                                  outcome="ENVIRONMENT_FAILURE: CORE_FIXTURE_DEPENDENCY_BLOCKED: after build")
    assert row["attempts"] == 2


def test_core_fixture_provisioning_uses_committed_source_and_private_environment(tmp_path, monkeypatch):
    import sys

    core = tmp_path / "knowledge-engine-core"
    core.mkdir()
    git(core, "init", "-b", "main")
    git(core, "remote", "add", "origin", "https://github.com/jweter/knowledge-engine-core.git")
    (core / "knowledge_engine").mkdir()
    (core / "knowledge_engine" / "command_surface.py").write_text(
        "def app():\n    print('committed-fixture')\n", encoding="utf-8")
    (core / "pyproject.toml").write_text(
        '[tool.poetry.scripts]\nke = "knowledge_engine.command_surface:app"\n', encoding="utf-8")
    (core / "poetry.lock").write_text("# test lock\n", encoding="utf-8")
    git(core, "add", ".")
    git(core, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "fixture")
    head = git(core, "rev-parse", "HEAD")
    git(core, "update-ref", "refs/remotes/origin/main", head)
    (core / "knowledge_engine" / "command_surface.py").write_text(
        "raise RuntimeError('dirty source must never run')\n", encoding="utf-8")
    consumer = tmp_path / "knowledge-engine-ai"
    consumer.mkdir()
    git(consumer, "init", "-b", "main")
    marker = consumer / WORKER.CORE_FIXTURE_TESTS[0]
    marker.parent.mkdir()
    marker.touch()
    scratch = tmp_path / "scratch"
    observed = {}

    def dependency(source, check, *, environment_dir):
        check()
        observed["environment"] = environment_dir
        assert "committed-fixture" in (source / "knowledge_engine" / "command_surface.py").read_text()
        assert (source / "poetry.lock").is_file()
        return {"python": sys.executable, "overrides": {}}

    monkeypatch.setattr(WORKER, "repository_environment", dependency)
    original = {"PATH": os.environ.get("PATH", "")}
    env, actual = WORKER.prepare_core_fixture_environment(consumer, original, scratch, lambda: None)
    assert actual == head
    assert observed["environment"] == tmp_path / ".envs" / "knowledge-engine-ai-core-fixture"
    assert env["PATH"].split(os.pathsep)[0] == str(scratch / "bin")
    assert original["PATH"] == os.environ.get("PATH", "")
    import shutil
    import subprocess

    launcher = shutil.which("ke", path=str(scratch / "bin"))
    assert launcher is not None
    result = subprocess.run([launcher], env=env, capture_output=True, text=True, check=True, timeout=30)
    assert result.stdout.strip() == "committed-fixture"


def test_core_fixture_provisioning_rejects_unregistered_origin(tmp_path, monkeypatch):
    core = tmp_path / "knowledge-engine-core"
    core.mkdir()
    git(core, "init", "-b", "main")
    git(core, "remote", "add", "origin", "https://example.invalid/untrusted.git")
    consumer = tmp_path / "knowledge-engine-web"
    consumer.mkdir()
    git(consumer, "init", "-b", "main")
    marker = consumer / WORKER.CORE_FIXTURE_TESTS[1]
    marker.parent.mkdir()
    marker.touch()
    monkeypatch.setattr(WORKER, "repository_environment", lambda *a, **k: pytest.fail("untrusted dependency"))
    with pytest.raises(RuntimeError, match="CORE_FIXTURE_ORIGIN_MISMATCH"):
        WORKER.prepare_core_fixture_environment(consumer, {}, tmp_path / "scratch", lambda: None)


def test_the_preflight_sees_a_ci_width_console_whatever_the_worker_console_is(tmp_path, monkeypatch):
    # 2026-10-29 KEC-9: Rich wrapped a CLI error to the hidden console's width and two product tests failed
    seen = {}
    monkeypatch.setenv("COLUMNS", "20")
    monkeypatch.setattr(WORKER, "repository_environment", lambda worktree, check: {
        "python": "python", "kind": "uv", "overrides": {}})
    monkeypatch.setattr(WORKER.NativeWindowsRuntime, "execute_supervised",
                        lambda self, request, check, interval: seen.update(request.env) or SimpleNamespace(
                            returncode=0, stdout="", stderr=""))
    (tmp_path / "wt").mkdir()
    assert WORKER.production_preflight(tmp_path / "wt", lambda: None, 60)["ok"]
    assert seen["COLUMNS"] == "80" and seen["LINES"] == "24"


REAL_RELEASE_BUILDER_MODEL = WORKER.release_builder_model


@pytest.fixture(autouse=True)
def _never_unload_the_real_builder_model(monkeypatch):
    # the suite must not reach a live Ollama on the developer machine
    monkeypatch.setattr(WORKER, "release_builder_model", lambda *a, **k: False)


class _OllamaReply:
    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self):
        return b'{"done": true}'


def test_the_builder_model_is_unloaded_through_ollama_while_holding_the_model_slot(tmp_path, monkeypatch):
    # 2026-10-31: the 5 GB builder model stayed resident beside mypy and left 404 MB free
    from scripts.autonomous_slice_builder import MODEL

    slot = tmp_path / "slot"
    monkeypatch.setenv("EXPONENTIAL_OLLAMA_LOCK_DIR", str(slot))
    monkeypatch.setenv("OLLAMA_API_BASE", "http://127.0.0.1:1")
    sent = []

    def urlopen(request, timeout):
        sent.append((request.full_url, json.loads(request.data), slot.is_dir()))
        return _OllamaReply()

    monkeypatch.setattr(WORKER.urllib.request, "urlopen", urlopen)
    assert REAL_RELEASE_BUILDER_MODEL() is True
    assert sent == [("http://127.0.0.1:1/api/generate", {"model": MODEL.split("/", 1)[-1], "keep_alive": 0}, True)]
    assert not slot.exists()  # the slot is handed back


def test_a_generation_in_progress_is_never_interrupted_by_the_unload(tmp_path, monkeypatch):
    slot = tmp_path / "slot"
    slot.mkdir()
    monkeypatch.setenv("EXPONENTIAL_OLLAMA_LOCK_DIR", str(slot))
    monkeypatch.setattr(WORKER.urllib.request, "urlopen",
                        lambda *a, **k: pytest.fail("the model slot is held by another process"))
    assert REAL_RELEASE_BUILDER_MODEL() is False
    assert slot.is_dir()  # not ours: left exactly as found


@pytest.mark.parametrize("failure", [OSError("refused"), TimeoutError(), ValueError("bad"),
                                     __import__("http.client").client.RemoteDisconnected("gone")])
def test_an_unreachable_ollama_never_fails_the_gate_and_releases_the_slot(tmp_path, monkeypatch, failure):
    slot = tmp_path / "slot"
    monkeypatch.setenv("EXPONENTIAL_OLLAMA_LOCK_DIR", str(slot))

    def urlopen(*_a, **_k):
        raise failure

    monkeypatch.setattr(WORKER.urllib.request, "urlopen", urlopen)
    assert REAL_RELEASE_BUILDER_MODEL() is False
    assert not slot.exists()


def test_the_model_is_unloaded_before_the_full_preflight_runs(tmp_path, monkeypatch):
    order = []
    monkeypatch.setattr(WORKER, "release_builder_model", lambda *a, **k: order.append("unload") or True)
    monkeypatch.setattr(WORKER, "repository_environment", lambda worktree, check: {
        "python": "python", "kind": "uv", "overrides": {}})
    monkeypatch.setattr(WORKER.NativeWindowsRuntime, "execute_supervised",
                        lambda self, request, check, interval: order.append("preflight") or SimpleNamespace(
                            returncode=0, stdout="", stderr=""))
    (tmp_path / "wt").mkdir()
    assert WORKER.production_preflight(tmp_path / "wt", lambda: None, 60)["ok"]
    assert order == ["unload", "preflight"]


def test_the_model_is_unloaded_before_the_type_check_runs(tmp_path, monkeypatch):
    order = []
    monkeypatch.setattr(WORKER, "release_builder_model", lambda *a, **k: order.append("unload") or True)
    monkeypatch.setattr(WORKER, "mypy_configured", lambda worktree: True)
    monkeypatch.setattr(WORKER, "repository_environment", lambda worktree, check: {
        "python": "python", "kind": "uv", "overrides": {}})
    monkeypatch.setattr(WORKER.NativeWindowsRuntime, "execute_supervised",
                        lambda self, request, check, interval: order.append("mypy") or SimpleNamespace(
                            returncode=0, stdout="", stderr=""))
    (tmp_path / "wt").mkdir()
    assert WORKER.type_check(tmp_path / "wt", ["pkg/mod.py"], lambda: None)["ok"]
    assert order == ["unload", "mypy"]


def test_only_items_assigned_to_iron_god_are_dispatched_and_other_claims_reserve_their_files(env):
    # 2026-10-28: another agent built KEC-6 while it was approved for Iron God
    theirs = backlog_item("RS-1", REPOS[1], assignee="chatgpt-dowork")
    backlog_env(env, [theirs, backlog_item("RS-2", REPOS[1])])
    assert step(env, Runner(plan=never_plans))["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM"  # same file, reserved
    items, rejected = backlog_mod.load_backlog(env.release)
    assert rejected == {} and backlog_mod.conflicts(items[1], items) == ["RS-1"]
    rows = {row["id"]: row for row in backlog_mod.ownership(items, {})}
    assert rows["RS-1"]["reservation"] == {"by": "chatgpt-dowork", "outcome": "ASSIGNED"}
    assert rows["RS-2"]["conflicts"] == ["RS-1"] and rows["RS-2"]["files"] == ["pkg/core.py", "pkg/extra.py", "tests/test_extra.py"]
    elsewhere = backlog_item("RS-1", REPOS[1], assignee="chatgpt-dowork")
    elsewhere["interfaces"], elsewhere["build"]["module_path"] = ["pkg/other.py"], "pkg/other.py"
    elsewhere["tests"] = ["tests/test_other.py"]
    backlog_env(env, [elsewhere, backlog_item("RS-2", REPOS[1])])
    assert step(env, Runner(plan=never_plans))["backlog_item"] == "RS-2"  # disjoint files: not blocked
    row = next(r for r in backlog_mod.ownership(*_live(env)) if r["id"] == "RS-2")
    assert row["reservation"]["by"] == "iron-god" and row["reservation"]["outcome"] == "DISPATCHED"


def _live(env):
    items, _rejected = backlog_mod.load_backlog(env.release)
    return items, backlog_mod.load_state(pl.ProductLane(env.state).root)


def test_an_approved_item_needs_an_assignee_and_the_ownership_command_filters_by_path(env, capsys):
    item = backlog_item("X", REPOS[0], assignee="")
    assert "APPROVED_ITEM_WITHOUT_ASSIGNEE" in backlog_mod.item_problems(item)
    assert "APPROVED_ITEM_WITHOUT_ASSIGNEE" not in backlog_mod.item_problems({**item, "status": "proposed"})
    backlog_env(env, [backlog_item("RS-1", REPOS[1]), {**backlog_item("RS-2", REPOS[2]), "interfaces": ["a.py"]}])
    assert backlog_mod.main(["--release-repo", str(env.release), "--lane-root", str(env.state / "none"),
                             "--path", "a.py"]) == 0
    table = json.loads(capsys.readouterr().out)
    assert table["agent"] == "iron-god" and [row["id"] for row in table["items"]] == ["RS-2"]


def advance_main(env, repo, files, message="another developer's change"):
    """Another developer merges a change to the 'GitHub' main branch."""
    work = env.tmp / "other-dev" / repo.split("/")[1]
    if not work.exists():
        git(env.tmp, "clone", "-q", str(env.remotes[repo]), str(work))
        git(work, "config", "user.email", "d@example.com")
        git(work, "config", "user.name", "Dev")
    git(work, "pull", "-q", "origin", "main")
    for name, text in files.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(text, encoding="utf-8")
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", message)
    git(work, "push", "-q", "origin", "HEAD:main")
    return git(work, "rev-parse", "HEAD")


def main_sha(env, repo):
    return git(env.remotes[repo], "rev-parse", "main")


@pytest.mark.parametrize("with_test", [False, True])
def test_a_slice_completed_by_another_developer_is_verified_on_main_and_unblocks_its_dependents(env, with_test):
    # 2026-10-28: KEC-6 merged elsewhere as PR #553 while KEC-7 waited on it
    repo = REPOS[1]
    approved = main_sha(env, repo)
    first = direct_item("RS-2", repo, approved_base=approved)
    second = {**direct_item("RS-3", repo, test_path="tests/test_one_again.py", approved_base=approved),
              "depends_on": ["RS-2"]}
    directed_env(env, [first, second])
    merged = advance_main(env, repo, {"pkg/core.py": "def one():\n    return 2\n",
                                      **({"tests/test_one_is_two.py": DIRECT_TEST} if with_test else {})})
    runner = Runner(plan=never_plans, agent=None, generate=no_model)
    assert step(env, runner)["backlog_item"] == "RS-2"
    harvested = step(env, runner)
    assert harvested["worker_summary"].startswith("COMPLETED_EXTERNALLY") and merged[:12] in harvested["worker_summary"]
    items, state = _live(env)
    assert state["items"]["RS-2"]["outcome"].startswith("COMPLETED_EXTERNALLY") and backlog_mod.is_done(items[0], state)
    rows = {row["id"]: row for row in backlog_mod.ownership(items, state)}
    assert rows["RS-2"]["state"] == "COMPLETED_EXTERNALLY"
    diagnostics = pl.ProductLane(env.state).reports / f"{harvested['packet_id']}-handback-diagnostics.json"
    evidence = json.loads(diagnostics.read_text(encoding="utf-8"))["external_completion"]
    assert evidence["module_commits"] == [merged] and evidence["approved_base"] == approved
    assert step(env, runner)["backlog_item"] == "RS-3"  # the dependent is unblocked


def test_external_completion_is_never_claimed_without_a_verified_change_to_the_module(env):
    repo = REPOS[1]
    advance_main(env, repo, {"pkg/core.py": "def one():\n    return 2\n"})
    approved = main_sha(env, repo)  # the approval base already passes: the tests never discriminated
    directed_env(env, [direct_item("RS-2", repo, approved_base=approved)])
    runner = Runner(plan=never_plans, agent=None, generate=no_model)
    step(env, runner)
    assert step(env, runner)["worker_summary"].startswith("DIRECTED_TEST_NOT_DISCRIMINATING")
    items, state = _live(env)
    assert not backlog_mod.is_done(items[0], state)


def test_an_approved_test_already_on_main_that_still_fails_needs_revalidation(env):
    repo = REPOS[1]
    approved = main_sha(env, repo)
    advance_main(env, repo, {"tests/test_one_is_two.py": DIRECT_TEST})
    directed_env(env, [direct_item("RS-2", repo, approved_base=approved)])
    runner = Runner(plan=never_plans, agent=None, generate=no_model)
    step(env, runner)
    harvested = step(env, runner)
    assert harvested["worker_status"] == "REVIEW_REQUIRED" and "NEEDS_REVALIDATION" in harvested["worker_summary"]
    assert backlog_mod.ownership(*_live(env))[0]["state"] == "NEEDS_REVALIDATION"


@pytest.mark.parametrize("held_path", ["pkg/core.py", "pkg/CORE.py", "pkg", "pkg./other.py"])
def test_a_file_under_another_open_pull_request_blocks_the_slice_without_using_its_attempt(env, held_path):
    directed_env(env, [direct_item("RS-2", REPOS[1])])
    runner = Runner(plan=never_plans, agent=None, generate=no_model)
    blocked = step(env, runner, owned=lambda repo: [held_path])
    assert blocked["status"] == "BLOCKED_CONFLICT" and blocked["files"] == [held_path] and runner.spawned == 0
    items, state = _live(env)
    assert state["items"]["RS-2"]["attempts"] == 0 and backlog_mod.ownership(items, state)[0]["state"] == (
        "BLOCKED_CONFLICT")
    assert step(env, Runner(plan=never_plans, agent=None, generate=replying("x")))["backlog_item"] == "RS-2"


@pytest.mark.parametrize(("change", "row", "expected"), [
    ({"status": "proposed"}, {}, "PROPOSED"),
    ({"status": "retired", "superseded_by": "Y"}, {}, "SUPERSEDED"),
    ({"assignee": "claude-code"}, {}, "ASSIGNED_ELSEWHERE"),
    ({}, {"outcome": "FAIL: DIRECTED_REPLY_REJECTED: UNEXPECTED_UNIT: x"}, "FAILED_IMPLEMENTATION"),
    ({}, {"outcome": "DISPATCHED"}, "IN_FLIGHT"),
    ({"depends_on": ["Z"]}, {}, "BLOCKED_DEPENDENCY"),
    ({"status": "done"}, {}, "COMPLETED"),
    ({}, {}, "READY"),
])
def test_every_semantic_slice_state_is_derived_from_the_backlog_and_the_lane_record(change, row, expected):
    item = {**direct_item("X", REPOS[0]), **change}
    assert backlog_mod.slice_state(item, row, done=set(), conflicting=[]) == expected


def test_an_approved_level_2_item_needs_a_complete_direction():
    item = direct_item("X", REPOS[0])
    assert backlog_mod.item_problems(item) == []
    del item["direct"]["test_source"]
    assert "APPROVED_ITEM_WITHOUT_DIRECTION" in backlog_mod.item_problems(item)


# Merge readiness and automatic review repair (owner decision 2026-10-30: automatic merging is a required
# capability, but only through the established review requirements).

REPAIRED_MODULE = ('def add_two(value: int) -> int:\n    """Return value plus two (negative input reviewed)."""\n'
                   '    return value + 2\n')


def build_then_repair_agent(worktree, message, files, check):
    """Model the current review-repair contract: source plus an additive regression test."""
    check()
    if "Code review of pull request" in message:
        assert files == ["pkg/extra.py", "tests/test_extra.py"]
        assert "Fix only pkg/extra.py and append a regression test to tests/test_extra.py" in message
        assert "P1 incorrect result" in message
        (worktree / "pkg" / "extra.py").write_text(REPAIRED_MODULE, encoding="utf-8")
        test_path = worktree / "tests" / "test_extra.py"
        with test_path.open("a", encoding="utf-8") as output:
            output.write("\\n\\ndef test_review_negative_input():\\n    assert add_two(-2) == 0\\n".replace("\\n", "\n"))
    else:
        assert files == ["pkg/extra.py"]
        good_agent(worktree, message, files, check)


def published(env, runner, github):
    """dispatch -> accepted -> pull request opened; returns (publication id, item, PR head)."""
    assert step(env, runner, github)["status"] == "DISPATCHED"
    assert step(env, runner, github)["status"] == "ACCEPTED_LOCAL"
    step(env, runner, github, allow=False)
    (packet_id, item), = pl.ProductLane(env.state).publications()["items"].items()
    return packet_id, item, item["head_sha"]


def only_item(env):
    return next(iter(pl.ProductLane(env.state).publications()["items"].values()))


def test_a_green_pull_request_with_an_unresolved_blocking_finding_never_merges(env):
    runner, github = Runner(), FakeGitHub(("pass",))
    packet_id, _item, head = published(env, runner, github)
    github.threads = [review_thread("T1", head)]
    step(env, runner, github, allow=False)
    item = only_item(env)
    assert github.merged == [] and item["state"] == "REPAIR_PENDING"
    assert item["findings"][0]["thread_id"] == "T1" and item["findings"][0]["blocking"] is True
    record = json.loads((pl.ProductLane(env.state).reports / f"{packet_id}-review-findings-1.json").read_text())
    assert record["head_sha"] == head and record["module_path"] == "pkg/extra.py"
    assert record["pr"]["number"] == 1 and record["findings"][0]["path"] == "pkg/extra.py"


def test_incomplete_required_ci_never_merges(env):
    runner, github = Runner(), FakeGitHub(("pass", "pending"))
    published(env, runner, github)
    step(env, runner, github, allow=False)
    assert github.merged == [] and only_item(env)["state"] == "AWAITING_CI"
    merger = readiness.load_merger(ROOT)
    pr = {"headRefOid": "h", "baseRefName": "main", "state": "OPEN", "mergeStateStatus": "CLEAN",
          "author": {"login": "jweter"}, "statusCheckRollup": [{"status": "IN_PROGRESS", "conclusion": ""}]}
    gate = readiness.assess(pr, [], repository=REPOS[0], verified_head="h",
                            verification_ok=True, settled=True, age_seconds=9999,
                            repaired_thread_ids=set(), merger=merger)
    assert (gate.status, gate.reason) == (readiness.WAIT, "CHECKS_PENDING")


def test_a_new_unverified_commit_invalidates_the_verification(env):
    runner, github = Runner(), FakeGitHub(("pass",))
    _packet_id, item, _head = published(env, runner, github)
    github.heads[item["branch"]] = "e" * 40  # someone else pushed to the pull request after Iron God verified it
    step(env, runner, github, allow=False)
    blocked = only_item(env)
    assert github.merged == [] and blocked["state"] == "BLOCKED" and blocked["reason"] == "STALE_VERIFIED_HEAD"


def test_review_has_to_settle_and_github_has_to_report_mergeable_before_merging(env):
    runner, github = Runner(), FakeGitHub(("pass",), settled=False, merge_state="UNKNOWN")
    published(env, runner, github)
    step(env, runner, github, allow=False)
    assert github.merged == [] and only_item(env)["readiness"]["reason"] == "REVIEW_SETTLE_WINDOW"
    github.settled = True
    step(env, runner, github, allow=False)
    assert github.merged == [] and only_item(env)["readiness"]["reason"] == "MERGE_STATE_UNKNOWN"
    github.merge_state = "CLEAN"
    step(env, runner, github, allow=False)
    assert len(github.merged) == 1


def test_a_properly_verified_pull_request_merges_automatically(env):
    runner, github = Runner(), FakeGitHub(("pass",))
    _packet_id, _item, head = published(env, runner, github)
    step(env, runner, github, allow=False)
    item = only_item(env)
    assert github.merged == [(item["repository"], 1, head)] and item["state"] == "MERGED"
    assert item["readiness"]["status"] == readiness.MERGE


def test_a_repaired_pull_request_is_reverified_and_then_merges(env):
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    runner, github = Runner(plan=never_plans, agent=build_then_repair_agent), FakeGitHub(("pass",))
    packet_id, _item, head = published(env, runner, github)
    github.threads = [review_thread("T1", head)]
    step(env, runner, github, allow=False)  # gate: finding on the current head -> repair queued
    assert only_item(env)["state"] == "REPAIR_PENDING"
    repair = step(env, runner, github)  # the bounded repair is dispatched before any new work
    assert repair["status"] == "DISPATCHED" and repair["repair_of"] == packet_id and repair["base_sha"] == head
    assert step(env, runner, github)["status"] == "REPAIR_ACCEPTED"
    repaired = only_item(env)
    assert repaired["state"] == "PUBLISH_PENDING" and repaired["head_sha"] != head
    assert repaired["verified_by"].startswith(f"{packet_id}-R1-") and repaired["repaired_threads"] == ["T1"]
    step(env, runner, github, allow=False)  # fast-forward push to the same pull request; fresh CI
    assert len(github.opened) == 1 and github.pushed[-1] == (repaired["branch"], repaired["head_sha"])
    git(env.remotes[REPOS[1]], "merge-base", "--is-ancestor", head, repaired["head_sha"])  # raises if not FF
    step(env, runner, github, allow=False)  # verified, settled, finding-free head: repaired thread resolved
    assert github.resolved == ["T1"] and github.merged == []
    step(env, runner, github, allow=False)  # GitHub now reports CLEAN -> merge of the repaired head
    assert github.merged == [(REPOS[1], 1, repaired["head_sha"])] and only_item(env)["state"] == "MERGED"
    assert backlog_mod.load_state(pl.ProductLane(env.state).root)["items"]["RS-1"]["outcome"] == "MERGED"
    assert runner.spawned == 2


def test_an_unrepairable_finding_is_bounded_and_blocks_with_its_evidence(env):
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])

    def repair_changes_nothing(worktree, message, files, check):
        if "Code review of pull request" not in message:
            good_agent(worktree, message, files, check)

    runner, github = Runner(plan=never_plans, agent=repair_changes_nothing), FakeGitHub(("pass",))
    _packet_id, _item, head = published(env, runner, github)
    github.threads = [review_thread("T1", head)]
    step(env, runner, github, allow=False)
    for _attempt in range(pl.MAX_REVIEW_REPAIRS):
        assert step(env, runner, github)["status"] == "DISPATCHED"
        assert step(env, runner, github)["status"] != "REPAIR_ACCEPTED"
    item = only_item(env)
    assert item["state"] == "BLOCKED" and item["reason"].startswith("REVIEW_REPAIR_EXHAUSTED")
    assert "REVIEW_REPAIR_PRODUCED_NO_CHANGE" in item["reason"] and github.merged == []
    assert backlog_mod.load_state(pl.ProductLane(env.state).root)["items"]["RS-1"]["outcome"] == "PR_BLOCKED"
    assert step(env, runner, github)["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM"
    assert runner.spawned == 1 + pl.MAX_REVIEW_REPAIRS  # never an unbounded loop


def test_a_finding_outside_the_slice_module_is_not_repaired_blindly(env):
    runner, github = Runner(), FakeGitHub(("pass",))
    _packet_id, _item, head = published(env, runner, github)
    github.threads = [review_thread("T1", head, path="tests/test_extra.py")]
    step(env, runner, github, allow=False)
    item = only_item(env)
    assert item["state"] == "BLOCKED" and item["reason"].startswith("REVIEW_FINDING_OUT_OF_REPAIR_SCOPE")
    assert runner.spawned == 1 and github.merged == []


def test_a_merge_failure_is_recorded_without_corrupting_the_backlog(env):
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    runner, github = Runner(plan=never_plans), FakeGitHub(("pass",), fail_merge=True)
    published(env, runner, github)
    step(env, runner, github, allow=False)
    item = only_item(env)
    assert item["state"] == "BLOCKED" and "MERGE_FAILED" in item["reason"]
    state = backlog_mod.load_state(pl.ProductLane(env.state).root)  # still loads: not corrupted
    assert state["items"]["RS-1"]["outcome"] == "PR_BLOCKED"
    assert wm.load(env.state)["repositories"][REPOS[1]]["blockers"]


def test_a_successful_merge_is_recorded_as_a_completed_delivery(env):
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    runner, github = Runner(plan=never_plans), FakeGitHub(("pass",))
    published(env, runner, github)
    step(env, runner, github, allow=False)
    assert only_item(env)["state"] == "MERGED" and only_item(env)["merged_sha"] == "f" * 40
    assert backlog_mod.load_state(pl.ProductLane(env.state).root)["items"]["RS-1"]["outcome"] == "MERGED"
    receipt = only_item(env)["autonomous_delivery_receipt"]
    assert receipt["slice_id"] == "RS-1" and receipt["merge_sha"] == "f" * 40
    assert receipt["source"] == "EXACT_HEAD_AUTONOMOUS_MERGE"
    assert receipt["head_sha"] == only_item(env)["head_sha"]
    lesson = load_shared_memory(env.memory)["entries"][-1]
    assert lesson["evidence_state"] == "VERIFIED" and lesson["repository"] == REPOS[1]
    assert wm.load(env.state)["repositories"][REPOS[1]]["last_outcome"] == "MERGED"

def test_a_reviewer_reopening_a_repaired_finding_on_the_new_head_gets_another_repair_not_a_resolve(env):
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    runner, github = Runner(plan=never_plans, agent=build_then_repair_agent), FakeGitHub(("pass",))
    _packet_id, _item, head = published(env, runner, github)
    github.threads = [review_thread("T1", head)]
    step(env, runner, github, allow=False)
    step(env, runner, github)
    assert step(env, runner, github)["status"] == "REPAIR_ACCEPTED"
    step(env, runner, github, allow=False)  # repaired head pushed to the same pull request
    repaired_head = only_item(env)["head_sha"]
    github.threads[0]["comments"].append({"body": "P1 still incorrect for negative input", "commit": repaired_head})
    step(env, runner, github, allow=False)
    item = only_item(env)
    assert github.resolved == [] and github.merged == []  # never resolved over a live current-head finding
    assert item["state"] == "REPAIR_PENDING" and item["readiness"]["reason"] == "REVIEW_FINDINGS_ON_CURRENT_HEAD"



def test_owner_takeover_during_a_repair_requeues_it_without_spending_an_attempt(env):
    """PR #588 review: a cancelled repair must not strand the pull request in REPAIRING."""
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    runner, github = Runner(plan=never_plans, agent=build_then_repair_agent), FakeGitHub(("pass",))
    _packet_id, _item, head = published(env, runner, github)
    github.threads = [review_thread("T1", head)]
    step(env, runner, github, allow=False)
    assert step(env, runner, github)["status"] == "DISPATCHED"
    assert only_item(env)["state"] == "REPAIRING"
    assert step(env, runner, github, decision=DENY)["status"] == "WORKER_STOPPED_AUTHORITY_REVOKED"
    item = only_item(env)
    assert item["state"] == "REPAIR_PENDING" and item["repair_attempts"] == 0
    again = step(env, runner, github)  # authority back: the repair runs again, the repository is not stranded
    assert again["status"] == "DISPATCHED" and again["repair_of"] == _packet_id
    assert step(env, runner, github)["status"] == "REPAIR_ACCEPTED"


@pytest.mark.parametrize("failure", ["exception", "missing_fingerprint", "missing_host",
                                    "non_dict", "zero_pid", "negative_pid", "bool_pid",
                                    "string_pid", "whitespace_fingerprint"])
def test_review_repair_launch_uncertainty_preserves_reservation(env, failure):
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    runner, github = Runner(plan=never_plans, agent=build_then_repair_agent), FakeGitHub(("pass",))
    publication_id, _item, head = published(env, runner, github)
    github.threads = [review_thread("T1", head)]
    step(env, runner, github, allow=False)
    lane = pl.ProductLane(env.state)
    seen = []

    def uncertain_spawn(_release_repo, packet_path, _handback_path, **_kwargs):
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
        reservation = lane.active()
        assert reservation["launch_state"] == "SPAWN_UNCONFIRMED"
        assert reservation["packet_id"] == packet["packet_id"]
        assert reservation["repair_of"] == publication_id
        assert reservation["base_sha"] == head
        assert reservation["unfinished_criteria"] == packet["planning"]["acceptance_criteria"]
        assert only_item(env)["state"] == "REPAIRING"
        seen.append(reservation["packet_id"])
        if failure == "exception":
            raise RuntimeError("repair worker launch uncertain")
        worker = {"pid": 142, "process_start_fingerprint": "windows:142", "host": "fake"}
        changes = {"missing_fingerprint": {"process_start_fingerprint": ""},
                   "missing_host": {"host": ""}, "zero_pid": {"pid": 0},
                   "negative_pid": {"pid": -1}, "bool_pid": {"pid": True},
                   "string_pid": {"pid": "142"},
                   "whitespace_fingerprint": {"process_start_fingerprint": " "}}
        return None if failure == "non_dict" else {**worker, **changes[failure]}

    runner.spawn = uncertain_spawn
    if failure == "exception":
        with pytest.raises(RuntimeError, match="repair worker launch uncertain"):
            step(env, runner, github)
    else:
        assert step(env, runner, github)["status"] == "WORKER_LAUNCH_UNCONFIRMED"
    active = lane.active()
    assert active["packet_id"] == seen[0]
    assert active["launch_state"] == "SPAWN_UNCONFIRMED"
    assert Path(active["worktree"]).is_dir()
    assert env.pool.assert_fence(pl.WORKER_LEASE_ID, active["lease_id"])
    replacement = Runner()
    for authority in (PERMIT, DENY):
        result = step(env, replacement, github, decision=authority)
        assert result["status"] == "WORKER_LAUNCH_UNCONFIRMED"
        assert result["packet_id"] == active["packet_id"]
        assert replacement.spawned == 0
        assert lane.active() == active
        assert only_item(env)["repair_attempts"] == 1
        assert env.pool.assert_fence(pl.WORKER_LEASE_ID, active["lease_id"])


def test_repair_publication_save_failure_preserves_single_launch_reservation(env, monkeypatch):
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    runner, github = Runner(plan=never_plans, agent=build_then_repair_agent), FakeGitHub(("pass",))
    publication_id, _item, _head = published(env, runner, github)
    github.threads = [review_thread("T1", _head)]
    step(env, runner, github, allow=False)
    lane = pl.ProductLane(env.state)
    save = pl._save_publications

    def fail_repair_save(target_lane, items):
        if items.get(publication_id, {}).get("state") == "REPAIRING":
            assert target_lane.active()["launch_state"] == "SPAWN_UNCONFIRMED"
            raise OSError("injected publication persistence failure")
        return save(target_lane, items)

    count = runner.spawned
    with monkeypatch.context() as patch:
        patch.setattr(pl, "_save_publications", fail_repair_save)
        with pytest.raises(OSError, match="injected publication persistence failure"):
            step(env, runner, github)
    active = lane.active()
    assert active["repair_of"] == publication_id
    assert active["launch_state"] == "SPAWN_UNCONFIRMED"
    assert runner.spawned == count
    assert only_item(env)["state"] == "REPAIR_PENDING"
    assert env.pool.assert_fence(pl.WORKER_LEASE_ID, active["lease_id"])
    replacement = Runner()
    assert step(env, replacement, github)["status"] == "WORKER_LAUNCH_UNCONFIRMED"
    assert replacement.spawned == 0
    assert lane.active() == active
    assert env.pool.assert_fence(pl.WORKER_LEASE_ID, active["lease_id"])


def test_a_repair_whose_worker_vanished_is_reconciled_not_stranded(env):
    runner, github = Runner(), FakeGitHub(("pass",))
    packet_id, _item, _head = published(env, runner, github)
    lane = pl.ProductLane(env.state)
    items = lane.publications()["items"]
    items[packet_id].update(state="REPAIRING", repair_attempts=1, repair_module="pkg/extra.py",  # crashed mid-repair
                            repair_test="tests/test_extra.py", findings=[{"thread_id": "T1", "path": "pkg/extra.py"}])
    pl._save_publications(lane, items)
    step(env, runner, github)
    assert only_item(env)["state"] in {"REPAIR_PENDING", "REPAIRING"}  # requeued (then possibly re-dispatched)


def test_a_reviewer_follow_up_on_the_current_head_reaches_the_repair_worker(env):
    """PR #588 review: the repair input must carry the current-head follow-up, not only the first comment."""
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    messages = []

    def recording_agent(worktree, message, files, check):
        messages.append(message)
        build_then_repair_agent(worktree, message, files, check)

    runner, github = Runner(plan=never_plans, agent=recording_agent), FakeGitHub(("pass",))
    _packet_id, _item, head = published(env, runner, github)
    github.threads = [review_thread("T1", head)]
    step(env, runner, github, allow=False)
    step(env, runner, github)
    assert step(env, runner, github)["status"] == "REPAIR_ACCEPTED"
    step(env, runner, github, allow=False)
    repaired_head = only_item(env)["head_sha"]
    github.threads[0]["comments"].append({"body": "Still wrong: -2 must return 0, see the boundary case",
                                          "commit": repaired_head})
    step(env, runner, github, allow=False)
    finding = only_item(env)["findings"][0]
    assert [c["on_current_head"] for c in finding["comments"]] == [False, True]
    step(env, runner, github)  # second repair dispatched
    assert "Still wrong: -2 must return 0" in messages[-1] and "on the current head" in messages[-1]
    assert "P1 incorrect result" in messages[-1]


def test_reviewer_followup_arriving_just_before_thread_resolution_is_not_silenced(env):
    """A new current-head review between snapshots must cause repair, not auto-resolution."""
    class LateReviewer(FakeGitHub):
        def __init__(self):
            super().__init__(("pass",))
            self.thread_reads = 0

        def review_threads(self, repo, number):
            self.thread_reads += 1
            if self.thread_reads == 2:
                head = self.heads[self.branches[number]]
                self.threads[0]["comments"].append({
                    "body": "P1: current-head correction arrived after readiness snapshot",
                    "commit": head,
                })
            return super().review_threads(repo, number)

    runner, github = Runner(), LateReviewer()
    packet_id, _item, head = published(env, runner, github)
    github.threads = [review_thread("T1", "b" * 40)]
    lane = pl.ProductLane(env.state)
    items = lane.publications()["items"]
    items[packet_id]["repaired_threads"] = ["T1"]
    pl._save_publications(lane, items)

    step(env, runner, github, allow=False)
    item = only_item(env)
    assert item["state"] == "REPAIR_PENDING"
    assert item["readiness"]["reason"] == "REVIEW_FINDINGS_ON_CURRENT_HEAD"
    assert item["findings"][0]["comments"][-1]["commit"] == head
    assert github.resolved == [] and github.merged == []


def test_current_head_review_added_between_merge_readiness_and_merge_queues_repair(env):
    """A late blocking comment cannot be bypassed by an earlier CLEAN PR snapshot."""
    class LateReviewer(FakeGitHub):
        def __init__(self):
            super().__init__(("pass",))
            self.thread_reads = 0

        def review_threads(self, repo, number):
            self.thread_reads += 1
            if self.thread_reads == 2:
                head = self.heads[self.branches[number]]
                self.threads.append(review_thread("T-LATE", head))
            return super().review_threads(repo, number)

    runner, github = Runner(), LateReviewer()
    published(env, runner, github)
    step(env, runner, github, allow=False)
    item = only_item(env)
    assert github.thread_reads == 2
    assert github.merged == [] and github.resolved == []
    assert item["state"] == "REPAIR_PENDING"
    assert item["readiness"]["reason"] == "REVIEW_FINDINGS_ON_CURRENT_HEAD"
    assert item["findings"][0]["thread_id"] == "T-LATE"


def write_calibration(env):
    """The owner-held calibration profile the routing step reads, bound to this model and hardware."""
    from project_orchestrator import iron_god_calibration as cal

    cal.profile_path(env.state).parent.mkdir(parents=True, exist_ok=True)
    cal.profile_path(env.state).write_text(json.dumps({
        "schema_version": 1, "ladder_version": cal.LADDER_VERSION, "model": cal.DEFAULT_MODEL,
        "hardware": cal.hardware_fingerprint(), "max_passing_level": 3, "levels": {}}), encoding="utf-8")


def publish_graph(env, repo):
    """Commit a declared capability graph to the repository's 'GitHub' main, as an owner roadmap PR would."""
    work = env.tmp / "graph-work" / repo.split("/")[1]
    git(env.tmp, "clone", "-q", str(env.remotes[repo]), str(work))
    git(work, "config", "user.email", "o@example.com")
    git(work, "config", "user.name", "Owner")
    source = "engineering/capability-graph.json"
    payload = {"schema_version": 1, "repository": repo, "roadmap": ["cap-extra"], "capabilities": [{
        "id": "cap-extra", "capability": "Extra helpers", "state": "PLANNED", "depends_on": [],
        "completion_evidence": ["docs/ROADMAP.md extras"],
        "slices": [{"id": "extra-helper", "state": "PLANNED", "capability_level": 1, "objective": "Add add_two for the export workflow.",
                    "acceptance": ["examples hold"], "allowed_paths": ["pkg/**", "tests/**"]}]}]}
    (work / source).write_text(json.dumps(payload), encoding="utf-8")
    (work / "engineering" / "control-plane.json").write_text(
        json.dumps({"schema_version": 1, "capability_graph": source, "authoritative_documents": [source]}), encoding="utf-8")
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "owner roadmap graph")
    git(work, "push", "-q", "origin", "main")


def test_an_empty_backlog_is_refilled_from_the_roadmap_and_the_item_merges_through_the_normal_gates(compact_env):
    from project_orchestrator import iron_god_roadmap_refill as refill_mod

    # This scenario creates a linked worker checkout with a long packet ID.
    # Use the same short fixture as the other end-to-end roadmap loop.
    env = compact_env
    backlog_env(env, [])
    # this test supplies the draft by hand (as an external planner would), so the local drafter stays out of it
    env.policy = {**env.policy, "portfolio_rotation": {**env.policy["portfolio_rotation"], "local_draft_author": False}}
    repo = REPOS[1]
    publish_graph(env, repo)
    write_calibration(env)
    runner, github = Runner(plan=never_plans), FakeGitHub(("pass",))
    lane = pl.ProductLane(env.state)

    idle = step(env, runner, github)  # empty approved backlog: planning runs, a request is written, nothing is invented
    assert idle["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM" and runner.spawned == 0
    request = json.loads((lane.root / refill_mod.REQUESTS / (refill_mod.item_id(repo, "cap-extra", "extra-helper") + ".json")).read_text("utf-8"))
    assert request["roadmap_ref"] == "engineering/capability-graph.json#cap-extra/extra-helper"
    assert request["exact_head"] == git(env.tmp / "graph-work" / "VoiceStudio", "rev-parse", "HEAD")

    draft = backlog_item(request["id"], repo)  # a qualified planner answers the request
    draft.update(roadmap_ref=request["roadmap_ref"], addresses="cap-extra: extra helpers", status="proposed")
    (lane.root / refill_mod.DRAFTS).mkdir(parents=True, exist_ok=True)
    (lane.root / refill_mod.DRAFTS / f"{request['id']}.json").write_text(json.dumps(draft), encoding="utf-8")

    dispatched = step(env, runner, github)
    assert dispatched["status"] == "DISPATCHED" and dispatched["backlog_item"] == request["id"], dispatched
    accepted = step(env, runner, github)
    assert accepted["status"] == "ACCEPTED_LOCAL", accepted
    step(env, runner, github, allow=False)  # push + PR
    assert github.opened[0]["title"].startswith(f"Iron God [{request['id']}]")
    assert "Roadmap: engineering/capability-graph.json#cap-extra/extra-helper" in github.opened[0]["body"]
    step(env, runner, github, allow=False)  # CI green -> merge
    assert backlog_mod.load_state(lane.root)["items"][request["id"]]["outcome"] == "MERGED"
    ledger = refill_mod.load_store(lane.root)["ledger"]
    assert [r["kind"] for r in ledger if r["repository"] == repo] == ["GENERATED", "ADMITTED"]
    undeclared = {r["repository"] for r in ledger if r["kind"] == "DIRECTION_REQUIRED"}
    assert undeclared == {REPOS[0], REPOS[2]}  # no declared roadmap authority: a focused question, never a guess
    assert "ROADMAP_REFILL" in json.dumps(wm.load(env.state))  # the next planner reads it from shared context


def test_roadmap_refill_failures_never_stop_the_rotation_or_invent_work(env):
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    publish_graph(env, REPOS[2])

    real_sync = env.sync

    def flaky_sync(lane, repo):
        if repo == REPOS[0]:
            raise RuntimeError("PRODUCT_FETCH_FAILED")
        return real_sync(lane, repo)

    env.sync = flaky_sync
    runner = Runner(plan=never_plans)
    result = step(env, runner, FakeGitHub(("pass",)))

    assert result["status"] == "DISPATCHED" and result["backlog_item"] == "RS-1"
    assert "ROADMAP_REFILL_FAILED" in json.dumps(wm.load(env.state))


def test_a_repository_with_an_open_publication_is_not_replanned(env):
    backlog_env(env, [])
    publish_graph(env, REPOS[1])
    lane = pl.ProductLane(env.state)
    busy = {REPOS[1]}
    approved = pl.refill_from_roadmaps(lane, REPOS, busy, [], {}, 2, env.sync, lambda repo: [])

    from project_orchestrator import iron_god_roadmap_refill as refill_mod
    requests = lane.root / refill_mod.REQUESTS
    assert approved == [] and not list(requests.glob("*.json") if requests.is_dir() else [])  # in-flight repo: untouched


def test_a_repository_without_a_python_package_is_unsupported_for_the_local_builder(tmp_path):
    cpp, python = tmp_path / "cpp", tmp_path / "python"
    for root, files in ((cpp, {"Source/Game.cpp": "int main() { return 0; }\n", "Config/Default.ini": "[a]\n"}),
                        (python, {"pkg/__init__.py": "", "pkg/core.py": "def one():\n    return 1\n"})):
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        git(tmp_path, "init", "-q", "-b", "main", str(root))
        git(root, "config", "user.email", "o@example.com")
        git(root, "config", "user.name", "Owner")
        git(root, "add", ".")
        git(root, "commit", "-q", "-m", "seed")

    assert pl.repository_unsupported(cpp, git(cpp, "rev-parse", "HEAD")) == "NO_PYTHON_PACKAGE_FOR_LOCAL_BUILDER"
    assert pl.repository_unsupported(python, git(python, "rev-parse", "HEAD")) is None


def test_capable_requests_are_logged_and_never_fire_unless_enabled_and_configured(env, monkeypatch):
    from project_orchestrator import iron_god_capable_builder as cap
    from project_orchestrator import iron_god_roadmap_refill as refill_mod

    lane = pl.ProductLane(env.state)
    fired = []
    monkeypatch.setattr(cap.urllib.request, "urlopen", lambda *a, **k: fired.append(a) or (_ for _ in ()).throw(AssertionError))
    monkeypatch.delenv(cap.ROUTINES[cap.ROUTINE][1], raising=False)
    request = {"id": "RM-x", "repository": REPOS[1], "exact_head": "a" * 40, "roadmap_ref": "g#c/s", "objective": "o",
               "allowed_paths": ["pkg/**"], "forbidden_paths": [], "route": {"builder": "CAPABLE", "reason": "X"}}
    report = {"capable_requests": [request]}

    pl.hand_to_capable_builder(lane, REPOS[1], report, {"enabled": False, "daily_limit": 2})
    pl.hand_to_capable_builder(lane, REPOS[1], report, {"enabled": True, "daily_limit": 2})

    ledger = [(e["kind"], e["detail"]["reason"]) for e in refill_mod.load_store(lane.root)["ledger"]]
    assert ledger == [("CAPABLE_NOT_DISPATCHED", "CAPABLE_BUILDER_DISABLED"),
                      ("CAPABLE_NOT_DISPATCHED", "CAPABLE_BUILDER_UNCONFIGURED")]
    assert fired == [] and "CAPABLE_NOT_DISPATCHED" in json.dumps(wm.load(env.state))


@pytest.mark.parametrize("transport", ["ROUTINE", "ENGINE"])
def test_local_only_proving_mode_holds_capable_queue_without_cloud_dispatch(
    env, monkeypatch, transport,
):
    from project_orchestrator import iron_god_capable_builder as cap
    from project_orchestrator import iron_god_roadmap_refill as refill_mod

    lane = pl.ProductLane(env.state)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Claude-capable builder must not start in local-only mode")

    monkeypatch.setattr(cap, "dispatch_if_warranted", forbidden)
    monkeypatch.setattr(cap.engine_builder, "start", forbidden)
    monkeypatch.setattr(pl, "capable_engine_effects", forbidden)
    monkeypatch.setenv(cap.ROUTINES[cap.ROUTINE][1], "configured-test-token")

    queue = [
        {"name": REPOS[0], "request": {
            "id": "RM-local-only-1", "repository": REPOS[0],
            "exact_head": "a" * 40, "allowed_paths": ["pkg/**"],
            "route": {"builder": "CAPABLE", "reason": "NEEDS_STRONGER_BUILDER"},
        }},
        {"name": REPOS[1], "request": {
            "id": "RM-local-only-2", "repository": REPOS[1],
            "exact_head": "b" * 40, "allowed_paths": ["pkg/**"],
            "route": {"builder": "CAPABLE", "reason": "NEEDS_STRONGER_BUILDER"},
        }},
    ]
    pl.admit_capable_requests(lane, queue, {
        "enabled": True, "daily_limit": 12, "transport": transport,
        "local_only_proving_mode": True,
    })
    ledger = refill_mod.load_store(lane.root)["ledger"]
    assert len(ledger) == 2
    assert all(row["kind"] == "CAPABLE_NOT_DISPATCHED" for row in ledger)
    assert all(row["detail"]["reason"] == "LOCAL_ONLY_PROVING_MODE" for row in ledger)
    assert not cap.dispatch_state(lane.root).exists()  # no paid attempt, lease or dispatch record


def test_a_routine_api_error_is_a_recorded_blocker_not_a_crash(env, monkeypatch):
    from project_orchestrator import iron_god_capable_builder as cap
    from project_orchestrator import iron_god_roadmap_refill as refill_mod

    lane = pl.ProductLane(env.state)

    def explode(*_a, **_k):
        raise OSError("network down")

    monkeypatch.setattr(cap, "dispatch_request", explode)
    request = {"id": "RM-y", "repository": REPOS[1], "route": {"builder": "CAPABLE"}}

    pl.hand_to_capable_builder(lane, REPOS[1], {"capable_requests": [request]}, {"enabled": True, "daily_limit": 2})

    (row,) = refill_mod.load_store(lane.root)["ledger"]
    assert row["kind"] == "CAPABLE_NOT_DISPATCHED" and "CAPABLE_BUILDER_ERROR: OSError" in row["detail"]["reason"]


def test_the_shipped_policy_has_the_capable_builder_on_within_the_owners_daily_budget():
    """Owner turned it on 2026-11-02; the budget stays bounded and dispatch still needs the owner's routine token."""
    assert POLICY["portfolio_rotation"]["capable_builder"] is True
    assert POLICY["portfolio_rotation"]["capable_builder_daily_limit"] == 12  # owner doubled it 2026-11-14


def test_roadmap_progress_outcomes_are_logged_and_errors_never_stop_the_rotation(env, monkeypatch):
    from project_orchestrator import iron_god_roadmap_progress as progress_mod
    from project_orchestrator import iron_god_roadmap_refill as refill_mod

    lane = pl.ProductLane(env.state)
    outcomes = iter([{"status": "OPENED", "branch": "iron-god/roadmap-progress/x-1", "pr": "https://github.com/o/r/pull/5"},
                     {"status": "NOTHING_TO_RECORD"},
                     {"status": "BLOCKED", "reason": "GRAPH_FORMAT_NOT_CANONICAL"}])

    def fake(*_a, **_k):
        value = next(outcomes, None)
        if value is None:
            raise OSError("git unavailable")
        return value

    monkeypatch.setattr(progress_mod, "record_progress", fake)
    for _ in range(4):
        pl.record_roadmap_progress(lane, REPOS[1], env.tmp, "a" * 40, [], {}, (env.release, "a" * 40))

    kinds = [e["kind"] for e in refill_mod.load_store(lane.root)["ledger"]]
    assert kinds == ["PROGRESS_OPENED", "PROGRESS_BLOCKED", "PROGRESS_ERROR"]  # NOTHING_TO_RECORD is silent
    assert "ROADMAP_PROGRESS_OPENED" in json.dumps(wm.load(env.state))


def test_the_shipped_policy_records_roadmap_progress():
    assert POLICY["portfolio_rotation"]["roadmap_progress"] is True


def test_progress_is_not_started_without_a_release_identity_and_waits_for_an_idle_lane(env, monkeypatch):
    from project_orchestrator import iron_god_roadmap_progress as progress_mod

    lane = pl.ProductLane(env.state)
    seen = []

    def fake(*_a, **kwargs):
        seen.append(kwargs["may_start"])
        kwargs["spawn"](env.tmp / "tree", env.tmp / "result.json")
        return {"status": "NOTHING_TO_RECORD"}

    launched = []
    monkeypatch.setattr(progress_mod, "record_progress", fake)
    monkeypatch.setattr(pl, "spawn_progress_preflight", lambda *a: launched.append(a) or 77)

    pl.record_roadmap_progress(lane, REPOS[1], env.tmp, "a" * 40, [], {}, None)  # no release identity: nothing runs
    assert seen == []
    pl.record_roadmap_progress(lane, REPOS[1], env.tmp, "a" * 40, [], {}, (env.release, "b" * 40))
    lane.active_path.parent.mkdir(parents=True, exist_ok=True)
    lane.active_path.write_text(json.dumps({"packet_id": "P-1"}), encoding="utf-8")
    pl.record_roadmap_progress(lane, REPOS[1], env.tmp, "a" * 40, [], {}, (env.release, "b" * 40))

    assert seen == [True, False]  # idle lane may start verification; an active worker keeps it waiting
    assert launched[0][0] == env.release and launched[0][1] == "b" * 40  # bound to the release identity


def test_no_builder_is_dispatched_while_the_local_model_is_drafting_a_roadmap_slice(env):
    import time as time_mod

    from project_orchestrator import iron_god_local_drafter as drafter_mod

    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    lane = pl.ProductLane(env.state)
    job = lane.root / drafter_mod.JOBS / "RM-x.a0.json"
    job.parent.mkdir(parents=True, exist_ok=True)
    job.write_text(json.dumps({"id": "RM-x", "attempt": 0, "stage": "DRAFTING", "started_at": time_mod.time(),
                               "result": str(lane.root / "never.json")}), encoding="utf-8")
    runner = Runner(plan=never_plans)

    held = step(env, runner, FakeGitHub(("pass",)))

    assert held["status"] == "WAITING_FOR_LOCAL_DRAFT" and runner.spawned == 0
    job.unlink()
    assert step(env, runner, FakeGitHub(("pass",)))["status"] == "DISPATCHED"  # released as soon as the job is gone


def test_local_draft_outcomes_are_logged_and_a_drafter_error_never_stops_the_rotation(env, monkeypatch):
    from project_orchestrator import iron_god_local_drafter as drafter_mod
    from project_orchestrator import iron_god_roadmap_refill as refill_mod

    lane = pl.ProductLane(env.state)
    calls = []

    def fake(root, requests, clone, head, **kwargs):
        calls.append(kwargs["may_start"])
        if len(calls) == 3:
            raise OSError("ollama gone")
        return [{"id": "RM-a", "status": "STARTED", "attempt": 0}, {"id": "RM-b", "status": "FAILED", "reason": "PLAN_PATH_INVALID"}]

    monkeypatch.setattr(drafter_mod, "advance", fake)
    report = {"local_requests": []}
    pl.draft_with_local_builder(lane, REPOS[1], report, env.tmp, "a" * 40, None)  # no release identity: nothing runs
    assert calls == []
    pl.draft_with_local_builder(lane, REPOS[1], report, env.tmp, "a" * 40, (env.release, "b" * 40))
    pl.draft_with_local_builder(lane, REPOS[1], report, env.tmp, "a" * 40, (env.release, "b" * 40))
    pl.draft_with_local_builder(lane, REPOS[1], report, env.tmp, "a" * 40, (env.release, "b" * 40))

    kinds = [e["kind"] for e in refill_mod.load_store(lane.root)["ledger"]]
    assert kinds == ["LOCAL_DRAFT_STARTED", "LOCAL_DRAFT_FAILED"] * 2 + ["LOCAL_DRAFT_ERROR"]
    assert "LOCAL_DRAFT_FAILED" in json.dumps(wm.load(env.state))


def test_the_shipped_policy_enables_the_local_draft_author():
    assert POLICY["portfolio_rotation"]["local_draft_author"] is True


def test_a_draft_job_holds_the_runtime_lease_so_a_repair_or_build_cannot_run_beside_it(env, monkeypatch):
    """Review P2 on #608: a repair acquired its normal lease and ran inference alongside the draft."""
    from project_orchestrator import iron_god_local_drafter as drafter_mod

    lane = pl.ProductLane(env.state)
    examples = [{"call": "{fn}([1, 2, 3, 4], 2)", "expected": [3, 4], "why": "the newest two"},
                {"call": "{fn}([1, 2, 3], 0)", "expected": [], "why": "nothing kept"}]
    request = {"id": "RM-x", "repository": REPOS[1], "slice": "s1", "capability": "c", "roadmap_ref": "g#c/s",
               "objective": "Keep the newest entries.", "allowed_paths": ["pkg/**"], "forbidden_paths": [],
               "slice_acceptance": [], "capability_level": 1, "acceptance_examples": examples,
               "route": {"builder": "LOCAL"}, "exact_head": "a" * 40}
    monkeypatch.setattr(pl, "spawn_draft_author", lambda *a: 4242)

    pl.draft_with_local_builder(lane, REPOS[1], {"local_requests": [request]}, env.tmp, "a" * 40,
                                (env.release, "b" * 40), env.pool)

    assert drafter_mod.drafting_in_progress(lane.root)
    with pytest.raises(Exception):
        env.pool.acquire(pl.WORKER_LEASE_RUNTIME, pl.WORKER_LEASE_ID, owner_pid=os.getpid())
    (job,) = drafter_mod._jobs(lane.root)
    Path(job["result"]).parent.mkdir(parents=True, exist_ok=True)
    Path(job["result"]).write_text(json.dumps({"ok": False, "reason": "PlanRejected: PLAN_PATH_INVALID"}), encoding="utf-8")
    pl.refill_from_roadmaps(lane, [], set(), [], {}, 2, env.sync, lambda repo: [], draft_locally=True, lease_pool=env.pool)

    assert not drafter_mod.drafting_in_progress(lane.root)  # harvested every turn, whichever repository is refilled
    lease = env.pool.acquire(pl.WORKER_LEASE_RUNTIME, pl.WORKER_LEASE_ID, owner_pid=os.getpid())
    env.pool.release(pl.WORKER_LEASE_ID, lease.lease_id)  # the lease came back


def test_a_standing_missing_examples_question_is_asked_once(env, monkeypatch):
    from project_orchestrator import iron_god_roadmap_refill as refill_mod

    lane = pl.ProductLane(env.state)
    request = {"id": "RM-y", "repository": REPOS[1], "slice": "s1", "capability": "c", "objective": "o",
               "capability_level": 1, "acceptance_examples": [], "route": {"builder": "LOCAL"}}
    monkeypatch.setattr(pl, "spawn_draft_author", lambda *a: 1)

    for _ in range(3):
        pl.draft_with_local_builder(lane, REPOS[1], {"local_requests": [request]}, env.tmp, "a" * 40,
                                    (env.release, "b" * 40), env.pool)

    kinds = [e["kind"] for e in refill_mod.load_store(lane.root)["ledger"]]
    assert kinds == ["LOCAL_DRAFT_NEEDS_ACCEPTANCE_EXAMPLES"]


# --- the whole roadmap loop, end to end, across repositories and restarts (rehearsal for the release procedure) -------


def publish_graph_payload(env, repo, payload):
    """Commit a declared capability graph to the repository's 'GitHub' main, as an owner roadmap PR would."""
    work = env.tmp / "graph-work2" / repo.split("/")[1]
    git(env.tmp, "clone", "-q", str(env.remotes[repo]), str(work))
    git(work, "config", "user.email", "o@example.com")
    git(work, "config", "user.name", "Owner")
    source = "engineering/capability-graph.json"
    (work / source).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")
    (work / "engineering" / "control-plane.json").write_text(
        json.dumps({"schema_version": 1, "capability_graph": source, "authoritative_documents": [source]}), encoding="utf-8")
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "owner roadmap graph")
    git(work, "push", "-q", "origin", "main")


def two_step_graph(repo):
    def piece(sid, fn_word, plus, depends_on=()):
        row = {"id": sid, "state": "PLANNED", "capability_level": 1, "objective": f"Return the integer plus {fn_word}.",
               "acceptance": [f"adds {plus}"], "allowed_paths": ["pkg/**", "tests/**"],
               "acceptance_examples": [
                   {"call": "{fn}(1)", "expected": 1 + plus, "why": f"1 + {plus}"},
                   {"call": "{fn}(0)", "expected": plus, "why": f"0 + {plus}"}]}
        if depends_on:
            row["depends_on"] = list(depends_on)
        return row

    return {"schema_version": 1, "repository": repo, "roadmap": ["cap-adders"], "capabilities": [{
        "id": "cap-adders", "capability": "Adders", "state": "PLANNED", "depends_on": [], "completion_evidence": ["docs/ROADMAP.md"],
        "slices": [piece("add-two", "two", 2), piece("add-three", "three", 3, ["add-two"])]}]}


PLANS = {
    "add-two": {"function_name": "add_two", "signature": "def add_two(value: int) -> int:", "module_path": "pkg/add_two.py",
                "objective": "Return the given integer plus two, exactly.",
                "examples": [{"call": "add_two(1)", "why": "1 + 2", "expected": 3}, {"call": "add_two(0)", "why": "0 + 2", "expected": 2},
                             {"call": "add_two(-2)", "why": "-2 + 2", "expected": 0}], "note": "Added pkg.add_two."},
    "add-three": {"function_name": "add_three", "signature": "def add_three(value: int) -> int:", "module_path": "pkg/add_three.py",
                  "objective": "Return the given integer plus three, exactly.",
                  "examples": [{"call": "add_three(1)", "why": "1 + 3", "expected": 4}, {"call": "add_three(0)", "why": "0 + 3", "expected": 3},
                               {"call": "add_three(-3)", "why": "-3 + 3", "expected": 0}], "note": "Added pkg.add_three."},
}
MODULES = {"pkg/add_two.py": "def add_two(value: int) -> int:\n    \"\"\"Return value plus two.\"\"\"\n    return value + 2\n",
           "pkg/add_three.py": "def add_three(value: int) -> int:\n    \"\"\"Return value plus three.\"\"\"\n    return value + 3\n"}


def module_agent(worktree, message, files, check, source=None):
    check()
    (worktree / files[0]).write_text(MODULES[files[0]], encoding="utf-8")


def test_the_whole_roadmap_loop_runs_across_repositories_continues_after_a_merge_and_survives_restarts(compact_env, monkeypatch):
    """Read roadmap -> next slice -> route -> draft -> admit -> build -> verify -> accept -> PR -> CI -> merge ->
    continue with the dependent slice -> record the progress, across three repositories and mid-flight restarts."""
    import functools

    from project_orchestrator import iron_god_capable_builder as cap
    from project_orchestrator import iron_god_local_drafter as drafter_mod
    from project_orchestrator import iron_god_roadmap_progress as progress_mod
    from project_orchestrator import iron_god_roadmap_refill as refill_mod
    from scripts import iron_god_draft_author as author_mod

    env = compact_env
    backlog_env(env, [])
    monkeypatch.setattr(refill_mod, "CHECK_INTERVAL_SECONDS", 0)
    main_repo, beyond_repo, undeclared_repo = REPOS[1], REPOS[0], REPOS[2]
    publish_graph_payload(env, main_repo, two_step_graph(main_repo))
    beyond = two_step_graph(beyond_repo)
    for row in beyond["capabilities"][0]["slices"]:
        row["capability_level"] = 3  # beyond what the local builder is measured to build
    publish_graph_payload(env, beyond_repo, beyond)
    write_calibration(env)
    lane = pl.ProductLane(env.state)
    monkeypatch.delenv(cap.ROUTINES[cap.ROUTINE][1], raising=False)

    # The model's plan, the builder's code and the heavy preflight process are the only stand-ins; the worker's own
    # plan validator runs for real. Each stand-in finishes at once so one lane turn sees its result on the next turn.
    def fake_draft_launch(release_repo, release_sha, request_file, clone, base, result, log_path):
        request = json.loads(Path(request_file).read_text(encoding="utf-8"))
        author_mod.run(request, clone, base, result, planner=lambda *_a: PLANS[request["slice"]],
                       validator=WORKER.validate_plan, authority=lambda: True,
                       roots=author_mod.planning_roots(request["allowed_paths"]), forbidden=[*pl.ALWAYS_FORBIDDEN],
                       attempted=request.get("attempted_functions", []))
        return 4242

    def fake_preflight_launch(release_repo, release_sha, worktree, result, log_path):
        result.parent.mkdir(parents=True, exist_ok=True)
        head = git(worktree, "rev-parse", "HEAD")
        intent = json.loads(result.with_suffix(".launch.json").read_text(encoding="utf-8"))
        result.write_text(json.dumps({"ok": True, "head": head, "output_tail": "28 passed", "returncode": 0,
                                      "schema_version": 2, "launch_id": intent["launch_id"], "terminal": True}),
                          encoding="utf-8")
        return 4343

    def fake_decompose_launch(release_repo, release_sha, request_file, clone, base, result, log_path):
        # the Level 3 repository gets a local planning attempt once nothing else needs the model; no model is installed here
        result.parent.mkdir(parents=True, exist_ok=True)
        result.write_text(json.dumps({"ok": False, "reason": "MODEL_UNAVAILABLE: ConnectionRefusedError"}), encoding="utf-8")
        return 4244

    published, pr_state = [], {"value": "OPEN"}
    original = progress_mod.record_progress
    monkeypatch.setattr(pl, "spawn_draft_author", fake_draft_launch)
    monkeypatch.setattr(pl, "spawn_decompose_author", fake_decompose_launch)
    monkeypatch.setattr(pl, "spawn_progress_preflight", fake_preflight_launch)
    monkeypatch.setattr(progress_mod, "record_progress", functools.partial(
        original, publisher=lambda repo, branch, title, body: published.append((repo, branch, title, body)) or
        f"https://github.com/{repo}/pull/50{len(published)}", pr_lookup=lambda _repo, _branch: None,
        pr_state=lambda _url: pr_state["value"]))
    runner, github = Runner(agent=module_agent, plan=never_plans), FakeGitHub(("pass",))

    def drive(until, limit=14, **kw):
        """Run lane turns (a fresh call each time, i.e. a restart) until the predicate holds."""
        for _ in range(limit):
            result = step(env, runner, github, **kw)
            if until(result):
                return result
        raise AssertionError(f"never reached the goal; last: {result}")

    add_two = refill_mod.item_id(main_repo, "cap-adders", "add-two")
    add_three = refill_mod.item_id(main_repo, "cap-adders", "add-three")

    # 1. the first slice: planned locally from the roadmap, admitted, built and accepted (a restart between every turn)
    drive(lambda r: r["status"] == "DISPATCHED")
    state = backlog_mod.load_state(lane.root)
    assert state["items"][add_two]["outcome"] == "DISPATCHED"
    ledger = refill_mod.load_store(lane.root)["ledger"]
    assert {"GENERATED", "ADMITTED"} <= {e["kind"] for e in ledger if e["id"] == add_two}
    assert not any(e["id"] == add_three for e in ledger)  # the dependent slice waits for its dependency
    (admitted,) = refill_mod.admitted_items(lane.root)
    assert admitted["id"] == add_two and admitted["authorization"]["route"] == "LOCAL"
    assert any("roadmap acceptance example" in e["why"] for e in admitted["build"]["examples"])  # owner's examples travel on
    assert drive(lambda r: r["status"] == "ACCEPTED_LOCAL")["status"] == "ACCEPTED_LOCAL"
    drive(lambda r: bool(github.opened), allow=False)  # push + pull request
    assert github.opened[0]["title"].startswith(f"Iron God [{add_two}]")
    assert "Roadmap: engineering/capability-graph.json#cap-adders/add-two" in github.opened[0]["body"]
    drive(lambda r: backlog_mod.load_state(lane.root)["items"][add_two]["outcome"] == "MERGED", allow=False)  # CI -> merge

    # 2. continuation: the merge unlocks the dependent slice with no graph update and no human; it is built the same way
    drive(lambda r: r["status"] == "DISPATCHED" and r.get("backlog_item") == add_three)
    assert drive(lambda r: r["status"] == "ACCEPTED_LOCAL")["status"] == "ACCEPTED_LOCAL"
    drive(lambda r: len(github.opened) == 2, allow=False)
    drive(lambda r: backlog_mod.load_state(lane.root)["items"][add_three]["outcome"] == "MERGED", allow=False)
    assert len(github.merged) == 2

    # 3. durable progress: native preflight first, ONE graph pull request at a time; once it merges the graph on main
    #    shows the slices complete and nothing is proposed twice
    drive(lambda r: bool(published), limit=24)
    repo, branch, title, body = published[0]
    assert repo == main_repo and "preflight passed at this exact commit" in body and body.count("pull/") >= 1
    first_slices = {s for s in ("add-two", "add-three") if f"`{s}`" in body}
    assert "add-two" in first_slices
    step(env, runner, github)
    assert len(published) == 1  # the open progress PR keeps a second one from conflicting with it
    remote = env.remotes[main_repo]
    git(remote, "update-ref", "refs/heads/main", git(remote, "rev-parse", f"refs/heads/{branch}"))  # the PR merges
    pr_state["value"] = "MERGED"
    if first_slices != {"add-two", "add-three"}:
        drive(lambda r: len(published) == 2, limit=24)
    recorded = [s for _repo, _branch, _title, text in published for s in ("add-two", "add-three") if f"`{s}`" in text]
    assert sorted(recorded) == ["add-three", "add-two"]  # each merged slice recorded exactly once, across all PRs
    last_branch = published[-1][1]
    git(remote, "update-ref", "refs/heads/main", git(remote, "rev-parse", f"refs/heads/{last_branch}"))
    edited = json.loads(git(remote, "show", "refs/heads/main:engineering/capability-graph.json"))
    states = {s["id"]: s["state"] for s in edited["capabilities"][0]["slices"]}
    assert states == {"add-two": "VERIFIED_COMPLETE", "add-three": "VERIFIED_COMPLETE"}
    assert edited["capabilities"][0]["state"] == "PLANNED"  # a capability is never declared complete by merged slices

    # 4. nothing left to plan: the roadmap asks what comes next; it never re-plans merged work or invents a third slice
    final = step(env, runner, github)
    assert final["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM" and runner.spawned == 2
    ledger = refill_mod.load_store(lane.root)["ledger"]
    assert any(e["kind"] == "DIRECTION_REQUIRED" and e["repository"] == main_repo
               and e["detail"]["reason"] == "NO_EXECUTABLE_SLICE" for e in ledger)

    # 5. the other repositories were handled without blocking this one
    kinds = {(e["repository"], e["kind"]) for e in ledger}
    assert (beyond_repo, "CAPABILITY_BLOCKER") in kinds and (beyond_repo, "CAPABLE_NOT_DISPATCHED") in kinds
    assert (undeclared_repo, "DIRECTION_REQUIRED") in kinds
    offending = [(e["repository"], e["kind"], e["detail"]) for e in ledger
                 if e["repository"] in {beyond_repo, undeclared_repo} and e["kind"].startswith(("LOCAL_DRAFT", "ADMITTED"))]
    assert not offending, offending  # nothing beyond capability is simplified into a local build, nothing is invented
    assert not drafter_mod.drafting_in_progress(lane.root) and cap.open_request_ids(lane.root) == set()


def test_a_harvested_draft_is_logged_against_its_own_repository_not_the_one_being_refilled(env):
    from project_orchestrator import iron_god_roadmap_refill as refill_mod

    lane = pl.ProductLane(env.state)

    pl.log_draft_outcomes(lane, REPOS[2], [{"id": "RM-a", "status": "DRAFTED", "repository": REPOS[1]},
                                           {"id": "RM-b", "status": "ERROR", "reason": "OSError: x"}])

    ledger = {e["id"]: e["repository"] for e in refill_mod.load_store(lane.root)["ledger"]}
    assert ledger == {"RM-a": REPOS[1], "RM-b": REPOS[2]}  # an outcome without its own repository falls back to the pass


def test_an_unreachable_repository_cannot_leave_a_settled_preflight_blocking_the_rest(env, monkeypatch):
    """Review P2 on #609: a sync failure skipped progress harvesting, so a stale VERIFYING job suppressed drafting everywhere."""
    import time as time_mod

    from project_orchestrator import iron_god_roadmap_progress as progress_mod

    backlog_env(env, [])
    lane = pl.ProductLane(env.state)
    workspace = lane.workspaces / "progress"
    (workspace / "jobs").mkdir(parents=True, exist_ok=True)
    result = workspace / "results" / "x.json"
    result.parent.mkdir(parents=True, exist_ok=True)
    result.write_text(json.dumps({"ok": True, "head": "c" * 40}), encoding="utf-8")
    job = {"repository": REPOS[1], "branch": "iron-god/roadmap-progress/x", "stage": "VERIFYING", "started_at": time_mod.time(),
           "result": str(result), "commit_sha": "c" * 40, "lease_id": None, "worktree": str(workspace / "t"),
           "clone": str(workspace / "c")}
    progress_mod._job_file(workspace, job["branch"]).write_text(json.dumps(job), encoding="utf-8")  # the writer's own name
    assert progress_mod.verifying(workspace)

    def unreachable(_lane, repo):
        raise OSError("PRODUCT_FETCH_FAILED")

    pl.refill_from_roadmaps(lane, REPOS, set(), [], {}, 1, unreachable, lambda repo: [], record_progress=True,
                            draft_locally=True, lease_pool=env.pool)

    assert not progress_mod.verifying(workspace)  # settled before any repository was synced


def test_a_not_ready_verdict_expires_when_main_moves_but_never_when_main_is_unknown(env):
    """2026-11-02: verdicts from 2026-10-27 kept VoiceStudio and Web out of the rotation after their main moved."""
    rows = {
        REPOS[0]: {"ready": False, "base_sha": "a" * 40},  # main moved on
        REPOS[1]: {"ready": False, "base_sha": "b" * 40},  # main unchanged
        REPOS[2]: {"ready": False, "base_sha": "c" * 40},  # main cannot be read
        "x/no-base": {"ready": False},  # a verdict that names no commit
        "x/ready": {"ready": True, "base_sha": "d" * 40},
    }
    heads = {REPOS[0]: "e" * 40, REPOS[1]: "b" * 40, REPOS[2]: "", "x/no-base": "f" * 40}
    assert pl.unready_repositories(rows, heads.get) == {REPOS[1], REPOS[2], "x/no-base"}


def block_every_repository(env, base: str) -> None:
    lane = pl.ProductLane(env.state)
    lane.root.mkdir(parents=True, exist_ok=True)
    rows = {r: {"ready": False, "base_sha": base} for r in REPOS}
    (lane.root / "readiness.json").write_text(json.dumps({"repositories": rows}), encoding="utf-8")


def test_verdicts_that_still_describe_main_keep_every_repository_out_of_the_rotation(env):
    block_every_repository(env, "a" * 40)
    result = step(env, Runner(), remote_head=lambda _r: "a" * 40)
    assert result["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM" or "repository" not in result, result


def test_the_rotation_considers_a_repository_whose_old_not_ready_verdict_has_expired(env):
    block_every_repository(env, "a" * 40)
    result = step(env, Runner(), remote_head=lambda _r: "9" * 40)
    assert result.get("repository") in REPOS, result


def test_a_head_lookup_timeout_or_failure_blocks_only_that_repository(monkeypatch):
    import subprocess as sp

    def fake_run(argv, **_kw):
        repo = argv[2].split("/")[2]
        if repo == "slow":
            raise sp.TimeoutExpired(argv, 60)
        if repo == "missing":
            raise FileNotFoundError("gh")
        if repo == "garbled":
            return sp.CompletedProcess(argv, 0, stdout="<html>not a sha</html>", stderr="")
        if repo == "failing":
            return sp.CompletedProcess(argv, 1, stdout="", stderr="HTTP 502")
        return sp.CompletedProcess(argv, 0, stdout="e" * 40 + "\n", stderr="")

    monkeypatch.setattr(pl.subprocess, "run", fake_run)
    rows = {f"jweter/{n}": {"ready": False, "base_sha": "a" * 40} for n in ("slow", "missing", "garbled", "failing", "moved")}
    blocked = pl.unready_repositories(rows, pl.remote_main_head)
    assert blocked == {"jweter/slow", "jweter/missing", "jweter/garbled", "jweter/failing"}  # only "moved" expired


def test_a_raising_head_lookup_never_aborts_the_lane():
    def boom(_repo):
        raise RuntimeError("lookup exploded")

    rows = {"x/a": {"ready": False, "base_sha": "a" * 40}, "x/b": {"ready": False, "base_sha": "b" * 40}}
    assert pl.unready_repositories(rows, boom) == {"x/a", "x/b"}


def test_a_stray_file_the_agent_staged_is_unstaged_and_removed_and_the_turn_is_accepted(env):
    """2026-11-02 VoiceStudio S2: aider left `AM singing_project.py` (staged); `git clean` ignores indexed paths."""
    def stages_a_stray(worktree, message, files, check):
        check()
        (worktree / "pkg" / "extra.py").write_text(GOOD_MODULE, encoding="utf-8")
        (worktree / "extra.py").write_text(GOOD_MODULE, encoding="utf-8")  # the bare-name copy ...
        git(worktree, "add", "--", "extra.py")  # ... which the agent also stages
    runner = Runner(agent=stages_a_stray)
    dispatched = step(env, runner)
    accepted = step(env, runner)
    assert accepted["status"] == "ACCEPTED_LOCAL", accepted
    clone = pl.ProductLane(env.state).clone(dispatched["repository"])
    assert git(clone, "diff", "--name-only", dispatched["base_sha"], accepted["head_sha"]).splitlines() == [
        "pkg/extra.py", "tests/test_extra.py"]  # the strict scope held: only the planned module and its test


def test_builtin_names_imported_from_typing_are_dropped_and_other_imports_kept() -> None:
    source = "from typing import Dict, str\nfrom typing import int, Optional as Opt\n\n\ndef f(x: str) -> Dict[str, str]:\n    return {}\n"

    fixed, removed = WORKER.drop_builtin_typing_imports(source)

    assert removed == ["int", "str"]
    assert fixed.splitlines()[:2] == ["from typing import Dict", "from typing import Optional as Opt"]
    compile(fixed, "m.py", "exec")  # the repaired module can actually be imported
    only, dropped = WORKER.drop_builtin_typing_imports("from typing import str\nx = 1\n")
    assert dropped == ["str"] and only == "x = 1\n"
    for untouched in ("import typing\n", "from collections import str_\n", "from typing import List\n", "def broken(:\n"):
        assert WORKER.drop_builtin_typing_imports(untouched) == (untouched, [])


def test_a_module_that_imports_a_builtin_from_typing_still_has_to_pass_its_tests_after_the_repair(env):
    module = ('from typing import Dict, int\n\n\ndef add_two(value: int) -> Dict[str, int]:\n    """Return value plus two."""\n'
              '    return {"v": value + 2}\n')
    runner = Runner(agent=lambda w, m, f, c: good_agent(w, m, f, c, source=module))
    step(env, runner)
    result = step(env, runner)
    # the sanitiser repairs the import, the module is then judged only by the worker's own spec tests (it returns a dict
    # where the spec expects an int), so the turn must fail rather than pass on the strength of the repair
    assert result["status"] != "ACCEPTED_LOCAL", result


def test_no_builtin_name_the_sanitiser_removes_can_actually_be_imported_from_typing() -> None:
    import typing

    assert not [name for name in WORKER.BUILTIN_TYPES if hasattr(typing, name)]  # so a valid import is never altered


@pytest.mark.parametrize("source", [
    "from typing import str as S\n\n\ndef f(x: S) -> S:\n    return x\n",  # the alias is referenced: removal leaves S undefined
    "from typing import Dict, str as S, int\n\n\nx: S = 'a'\n",  # one aliased builtin makes the whole repair unsafe
    "from typing import str; x = 1\n",  # another statement shares the line
    "if True:\n    from typing import str\n",  # removing the only statement would empty the block
    "def f():\n    from typing import int\n",
    "try:\n    from typing import str\nexcept ImportError:\n    pass\n",
])
def test_the_typing_sanitiser_fails_closed_unless_the_repair_is_demonstrably_safe(source: str) -> None:
    assert WORKER.drop_builtin_typing_imports(source) == (source, [])


def test_a_safe_repair_keeps_valid_aliases_comments_and_surrounding_code() -> None:
    source = ("import os\nfrom typing import (\n    Dict,\n    str,\n    Optional as Opt,\n)  # keep\n"
              "if os.name:\n    from typing import int, List  # tail\n\n\ndef f(x: Opt[int]) -> Dict[str, int]:\n    return {}\n")

    fixed, removed = WORKER.drop_builtin_typing_imports(source)

    assert removed == ["int", "str"]
    assert "from typing import Dict, Optional as Opt  # keep" in fixed and "    from typing import List  # tail" in fixed
    compile(fixed, "m.py", "exec")
    assert fixed.count("def f(") == 1 and "import os" in fixed


def test_two_repairs_of_one_publication_in_the_same_second_get_distinct_branches(env, monkeypatch):
    """Full Preflight flake on PR #622 (2026-11-02): a fast host reused the one-second stamp and the worktree add failed."""
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    runner, github = Runner(plan=never_plans, agent=build_then_repair_agent), FakeGitHub(("pass",))
    _packet_id, _item, head = published(env, runner, github)
    github.threads = [review_thread("T1", head)]

    class Frozen(pl.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 2, 11, 20, 27, tzinfo=tz)

    monkeypatch.setattr(pl, "datetime", Frozen)
    step(env, runner, github, allow=False)
    assert step(env, runner, github)["status"] == "DISPATCHED"
    assert step(env, runner, github, decision=DENY)["status"] == "WORKER_STOPPED_AUTHORITY_REVOKED"
    again = step(env, runner, github)  # same frozen second: must not collide with the cancelled repair's branch
    assert again["status"] == "DISPATCHED" and again["repair_of"] == _packet_id


def _script_repo(tmp_path, files):
    repo = tmp_path / "scripts-repo"
    for rel in files:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("", encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    return repo, head


def test_a_repository_with_only_loose_scripts_counts_its_script_directories(tmp_path):
    """Project-Everward (2026-11-03): ~134 Python files in tools/ and prototypes/, none in an __init__ package."""
    repo, head = _script_repo(tmp_path, ["tools/a.py", "tools/b.py", "prototypes/x/y.py", "tests/test_a.py", "src/game.cpp"])

    assert pl.python_packages(repo, head, ["tools/", "prototypes/", "tests/"]) == ["prototypes/x/", "tools/"]


def test_a_repository_with_real_packages_ignores_loose_script_directories(tmp_path):
    repo, head = _script_repo(tmp_path, ["pkg/__init__.py", "pkg/a.py", "tools/loose.py"])

    assert pl.python_packages(repo, head, ["pkg/", "tools/"]) == ["pkg/"]
    assert WORKER.python_packages(["pkg/__init__.py", "pkg/a.py", "tools/loose.py"], ["pkg/", "tools/"]) == ["pkg/"]
    assert WORKER.python_packages(["tools/loose.py", "tests/test_x.py"], ["tools/", "tests/"]) == ["tools/"]


def test_the_worker_accepts_a_new_module_in_a_script_directory_but_not_in_an_empty_one(tmp_path):
    repo, head = _script_repo(tmp_path, ["tools/a.py", "docs/readme.md"])
    packet = {"paths": ["tools/", "docs/"], "planning": {"forbidden_paths": []}, "attempted_functions": []}

    def plan(module):
        return {"function_name": "double", "signature": "def double(x: int) -> int:", "module_path": module,
                "objective": "Return the argument multiplied by two.", "examples": [{"call": f"double({n})", "why": "twice", "expected": 2 * n}
                                                       for n in (1, 2, 3)]}

    assert WORKER.validate_plan(plan("tools/double.py"), repo, head, packet)["test_path"] == "tests/test_double.py"
    with pytest.raises(WORKER.PlanRejected, match="PLAN_PACKAGE_MISSING"):
        WORKER.validate_plan(plan("docs/double.py"), repo, head, packet)


# --- an idle lane explains itself, recovers, and still obeys the owner ------------------------------------------------

def test_an_idle_lane_says_why_each_candidate_is_excluded_and_writes_the_full_table(env):
    backlog_env(env, [backlog_item("P-1", REPOS[0], status="proposed"),
                      backlog_item("L2-1", REPOS[2], level=2, build=False)])  # an approved level-2 item without a direction
    result = step(env, Runner(plan=never_plans))
    assert result["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM"
    assert result["exclusions"] == {REPOS[0]: {"eligible": [], "excluded": {"NOT_APPROVED": 1}}}
    assert result["malformed_backlog_items"] == ["L2-1"]  # excluded, and now said so rather than silently dropped
    assert result["eligibility_file"] == "eligibility.json"
    table = json.loads((pl.ProductLane(env.state).root / "eligibility.json").read_text(encoding="utf-8"))
    assert {row["id"]: row["reason"] for row in table["items"]} == {"P-1": "NOT_APPROVED"}
    assert table["malformed_backlog_items"]["L2-1"] == ["APPROVED_ITEM_WITHOUT_DIRECTION"] and table["requests"] == []


def test_a_malformed_backlog_item_is_named_in_the_idle_report_instead_of_vanishing(env):
    broken = backlog_item("BAD-1", REPOS[1])
    del broken["objective"]
    backlog_env(env, [broken])
    result = step(env, Runner(plan=never_plans))
    assert result["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM" and result["malformed_backlog_items"] == ["BAD-1"]


def test_an_idle_lane_recovers_when_an_approved_item_appears_without_a_restart(env):
    backlog_env(env, [backlog_item("A-1", REPOS[1], status="proposed")])
    runner = Runner(plan=never_plans)
    assert step(env, runner)["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM" and runner.spawned == 0
    backlog_env(env, [backlog_item("A-1", REPOS[1])])  # the owner approves it; nothing is restarted
    dispatched = step(env, runner)
    assert dispatched["status"] == "DISPATCHED" and dispatched["backlog_item"] == "A-1" and runner.spawned == 1


def test_owner_revocation_and_commissioning_stop_dispatch_of_an_eligible_item_until_authority_returns(env):
    backlog_env(env, [backlog_item("A-1", REPOS[1])])
    runner = Runner(plan=never_plans)
    assert step(env, runner, decision=DENY)["status"] == "WAITING_FOR_OWNER_AUTHORITY" and runner.spawned == 0
    assert step(env, runner, allow=False)["status"] == "WAITING_FOR_COMMISSIONING_LANE" and runner.spawned == 0
    assert step(env, runner)["status"] == "DISPATCHED" and runner.spawned == 1


def test_a_diagnostics_failure_never_stops_the_rotation(env, monkeypatch):
    backlog_env(env, [backlog_item("A-1", REPOS[1], status="proposed")])

    def explode(*_a, **_k):
        raise RuntimeError("table unavailable")

    monkeypatch.setattr(pl.roadmap_refill, "request_status", explode)
    result = step(env, Runner(plan=never_plans))
    assert result["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM" and "RuntimeError" in result["diagnostics_error"]




def fixed_defect_idle_fixture(env):
    """A genuinely exhausted approved slice and immutable evidence of a landed fix."""
    from project_orchestrator import iron_god_fixed_defects as fixed

    backlog_env(env, [backlog_item("FIXED-1", REPOS[1])])
    env.policy["portfolio_rotation"].update(roadmap_refill=False, dev_mode=None,
                                            development_slots=1, parallel_coding=False)
    lane = pl.ProductLane(env.state)
    failure = "FAIL: canonical preflight failed"
    node = "tests/test_structure_doc.py::test_service_count_matches_the_tree"
    registry = env.release / fixed.REGISTRY_PATH
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(json.dumps({"schema_version": 1, "defects": [{
        "id": "TEST-DEFECT", "repository": REPOS[1], "failure_category": "NATIVE_PREFLIGHT_FAILED",
        "allowed_new_failures": [node], "fixed_by": {"repository": REPOS[1], "pull": 55, "commit": "b" * 40},
        "recorded_before_utc": "2026-12-12T02:04:04+00:00", "owner_authorization": "fixture owner decision"
    }]}), encoding="utf-8")
    from contextlib import closing

    with closing(devmem._connect(lane.root)) as connection, connection:
        for packet in ("P0", "P1", "P2"):
            backlog_mod.record_item(lane.root, "FIXED-1", packet_id=packet, outcome="DISPATCHED")
            backlog_mod.record_item(lane.root, "FIXED-1", packet_id=packet, outcome=failure)
            tests = json.dumps([{"ok": False, "baseline": {"checks": [{
                "baseline": "NEW_FAILURES", "ok": False, "new_failures": [node]}]}}])
            connection.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               (packet, "FIXED-1", REPOS[1], "a" * 40, None, "[]", "build", None, "{}", None, None,
                                tests, None, "OTHER", failure, "2026-12-07T12:00:00+00:00"))
    assert backlog_mod.next_item(backlog_mod.load_backlog(env.release)[0], backlog_mod.load_state(lane.root),
                                 REPOS[1], max_level=1) is None
    return lane


def test_idle_turn_reconciles_fixed_defect_then_normal_turn_dispatches(env, monkeypatch):
    lane = fixed_defect_idle_fixture(env)
    monkeypatch.setattr(pl.fixed_defects, "gh_fix_is_on_main", lambda _d: True)
    owner = SimpleNamespace(permitted=True, reasons=(), generation=7, supervisor_instance_id="fixture")
    runner = Runner(plan=never_plans)
    recovered = step(env, runner, decision=owner)
    assert recovered["status"] == "FIXED_DEFECT_RECOVERY_APPLIED"
    assert recovered["fixed_defect_recovery"] == {"status": "APPLIED", "applied": 3}
    assert "FIXED-1" in recovered["exclusions"][REPOS[1]]["eligible"]
    assert runner.spawned == 0 and not lane.active_path.exists()
    row = backlog_mod.load_state(lane.root)["items"]["FIXED-1"]
    assert row["packets"] == ["P0", "P1", "P2"] and len(row["invalidated_packets"]) == 3
    assert step(env, runner, decision=owner)["status"] == "DISPATCHED"
    assert runner.spawned == 1


def test_idle_reconciler_does_not_release_without_landed_fix(env, monkeypatch):
    lane = fixed_defect_idle_fixture(env)
    monkeypatch.setattr(pl.fixed_defects, "gh_fix_is_on_main", lambda _d: False)
    owner = SimpleNamespace(permitted=True, reasons=(), generation=7, supervisor_instance_id="fixture")
    before = backlog_mod.state_path(lane.root).read_bytes()
    result = step(env, Runner(plan=never_plans), decision=owner)
    assert result["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM"
    assert result["fixed_defect_recovery"] == {"status": "NO_VERIFIED_MATCH", "applied": 0}
    assert backlog_mod.state_path(lane.root).read_bytes() == before


def test_idle_reconciler_does_not_run_during_owner_control_or_drain(env, monkeypatch):
    lane = fixed_defect_idle_fixture(env)
    calls = []
    monkeypatch.setattr(pl.fixed_defects, "gh_fix_is_on_main", lambda d: calls.append(d) or True)
    before = backlog_mod.state_path(lane.root).read_bytes()
    owner = SimpleNamespace(permitted=True, reasons=(), generation=7, supervisor_instance_id="fixture")
    runner = Runner(plan=never_plans)
    assert step(env, runner, decision=DENY)["status"] == "WAITING_FOR_OWNER_AUTHORITY"
    assert step(env, runner, decision=owner, draining=True)["status"] == "WAITING_FOR_PRODUCT_SLOT"
    assert step(env, runner, decision=owner, allow=False)["status"] == "WAITING_FOR_COMMISSIONING_LANE"
    assert not calls and runner.spawned == 0 and backlog_mod.state_path(lane.root).read_bytes() == before


# --- capability-aware model routing in the lane -------------------------------------------------------------------------
class RoutedRunner(Runner):
    """A runner whose spawn accepts the model routing chose, like the real spawn_product_worker."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.models = []

    def spawn(self, release_repo, packet_path, handback_path, *, release_sha, log_path, model=None):
        self.models.append(model)
        return super().spawn(release_repo, packet_path, handback_path, release_sha=release_sha, log_path=log_path)


def measured(**levels):
    hw = cal.hardware_fingerprint()
    return {f"ollama/{name}": {"schema_version": 1, "ladder_version": cal.LADDER_VERSION, "model": f"ollama/{name}",
                               "hardware": hw, "max_passing_level": level, "levels": {}} for name, level in levels.items()}


FULL = {"qwen2.5-coder:7b": 3, "qwen3.5:4b": 2, "qwen2.5-coder:3b": 1}


def routed_step(env, runner, free, profiles, level=None):
    if level is not None:
        env.policy = {**env.policy, "portfolio_rotation": {**env.policy["portfolio_rotation"], "capability_level": level}}
    return pl.advance_product_lane(
        env.state, env.release, supervisor={}, release_sha="a" * 40, allow_dispatch=True, decide=lambda: PERMIT,
        spawn=runner.spawn, alive=lambda _w: False, stop=lambda _w: None, resources=lambda: {"admitted": True},
        lease_pool=env.pool, github=FakeGitHub(), sync=env.sync, owned_paths=lambda r: [], gates=lambda *_a: None,
        memory_root=env.memory, rng=random.Random(7), policy=env.policy,
        profiles=lambda: profiles, free_gib=lambda: free)


def test_the_lane_runs_the_primary_builder_when_memory_admits_it_and_says_why(env):
    runner = RoutedRunner()
    result = routed_step(env, runner, 8.0, measured(**FULL))
    assert result["status"] == "DISPATCHED" and runner.models == ["qwen2.5-coder:7b"]
    active = json.loads(pl.ProductLane(env.state).active_path.read_text(encoding="utf-8"))
    assert active["model"] == "ollama/qwen2.5-coder:7b" and active["route"]["reason"] == "PRIMARY_BUILDER"


def test_when_memory_is_tight_the_primary_builder_still_runs_the_work(env):
    runner = RoutedRunner()
    result = routed_step(env, runner, 2.0, measured(**FULL), level=1)
    assert result["status"] == "DISPATCHED" and runner.models == ["qwen2.5-coder:7b"]
    active = json.loads(pl.ProductLane(env.state).active_path.read_text(encoding="utf-8"))
    assert active["route"]["reason"] == "PRIMARY_BUILDER" and active["model"] == "ollama/qwen2.5-coder:7b"


def test_a_hard_task_waits_for_memory_instead_of_being_downgraded(env):
    runner = RoutedRunner()
    result = routed_step(env, runner, 0.5, measured(**FULL))           # the default self-planned task is level 3: only 7B covers it
    assert result["status"] == "WAITING_FOR_MEMORY" and runner.spawned == 0 and runner.models == []
    assert "qwen2.5-coder:7b" in result["reason"] and "0.5 GiB available < 1.0 GiB needed" in result["reason"]
    assert pl.ProductLane(env.state).active() is None                  # nothing was dispatched, no lease or worktree was spent


def test_when_no_calibrated_model_fits_the_lane_waits_with_the_exact_numbers(env):
    runner = RoutedRunner()
    result = routed_step(env, runner, 0.5, measured(**FULL))
    assert result["status"] == "WAITING_FOR_MEMORY" and runner.spawned == 0 and "GiB" in result["reason"]


def test_a_task_above_every_calibrated_level_waits_for_calibration_not_memory(env):
    runner = RoutedRunner()
    result = routed_step(env, runner, 20.0, measured(**{"qwen2.5-coder:3b": 1}))
    assert result["status"] == "WAITING_FOR_CALIBRATION" and runner.spawned == 0
    assert result["reason"].startswith("NO_MODEL_QUALIFIES_FOR_LEVEL_3") and "SLICE_EXCEEDS_CALIBRATED_CAPABILITY" in result["reason"]


def test_the_routed_model_reaches_the_workers_environment(env, monkeypatch):
    seen = {}

    class Popen:
        pid = 1

        def __init__(self, argv, **kwargs):
            seen["env"] = kwargs["env"]

    monkeypatch.setattr(pl.subprocess, "Popen", Popen)
    monkeypatch.setattr(pl.owner_controller, "process_start_fingerprint", lambda pid: "fp")
    pl.spawn_product_worker(env.release, env.state / "p.json", env.state / "h.json", release_sha="a" * 40,
                            log_path=env.state / "log.txt", model="qwen3.5:4b")
    assert seen["env"]["EXPONENTIAL_BUILDER_MODEL"] == "ollama/qwen3.5:4b"


def test_approved_work_that_only_memory_holds_back_is_a_memory_wait_not_an_idle_lane(env, monkeypatch):
    """Found live on 2026-11-08: with 5.7 GiB free only the 3B model fits, the level cap hid every level-2 item and the lane
    reported IDLE_NO_APPROVED_BACKLOG_ITEM, so the Dev Mode rule never saw a stall. It must be a WAITING_FOR_MEMORY."""
    directed_env(env, [direct_item("L2-1", REPOS[0])])                                                # a real, dispatchable level-2 item
    runner = RoutedRunner()
    waiting = routed_step(env, runner, 0.5, measured(**FULL))
    assert waiting["status"] == "WAITING_FOR_MEMORY" and runner.spawned == 0
    assert waiting["work_waiting"] is True                                                              # the standing rule must see it
    assert "0.5 GiB available" in waiting["reason"] and waiting["route"]["required_gib"] == pytest.approx(5.3)   # what Dev Mode works toward
    assert waiting["route"]["model"] is None                                                           # no downgrade to the 3B model
    idle = routed_step(env, RoutedRunner(), 9.0, measured(**{"qwen2.5-coder:3b": 1}))                  # no model at all can take level 2
    assert idle["status"] != "WAITING_FOR_MEMORY"                                                      # that is a calibration gap, not memory


def test_git_pin_reinstall_argv_forces_only_the_exact_git_commits():
    assert WORKER.git_pin_reinstall_argv("py", ["--extra-index-url https://x/whl/cpu", "ruff==0.17.1"]) is None
    pin = "knowledge-engine-ai @ git+https://github.com/jweter/knowledge-engine-ai.git@" + "a" * 40
    argv = WORKER.git_pin_reinstall_argv("py", ["ruff==0.17.1", pin, "--extra-index-url https://x/whl/cpu"])
    assert argv[:3] == ("py", "-m", "pip") and "--force-reinstall" in argv and "--no-deps" in argv
    assert argv[-1] == pin and "ruff==0.17.1" not in argv


def test_a_rebuilt_environment_force_reinstalls_the_pinned_git_commit(env, monkeypatch):
    """pip keeps an installed git dependency of the same name and version, so a moved commit pin must be forced."""
    lane = pl.ProductLane(env.state)
    clone, base = env.sync(lane, REPOS[0])
    worktree = env.tmp / "envwt2"
    git(clone, "worktree", "add", "-q", "--detach", str(worktree), base)
    (worktree / "poetry.lock").write_text(LOCK, encoding="utf-8")
    envdir = clone.parent / ".envs" / clone.name
    (envdir / "Scripts").mkdir(parents=True)
    (envdir / "Scripts" / "python.exe").write_text("", encoding="utf-8")
    (envdir / ".iron-god-env.json").write_text(json.dumps({"lock_sha256": "stale"}), encoding="utf-8")
    calls = []

    class FakeRuntime:
        def execute_supervised(self, request, check, interval=2.0):
            calls.append(tuple(request.argv))
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(WORKER, "NativeWindowsRuntime", FakeRuntime)
    checked = []
    monkeypatch.setattr(WORKER, "verify_poetry_environment", lambda *a: checked.append(a[2]))
    record = WORKER.repository_environment(worktree, lambda: None)
    assert record["status"] == "INSTALLED" and len(calls) == 2
    assert checked == [WORKER.poetry_lock_pins(worktree / "poetry.lock")]
    assert "-r" in calls[0] and "--force-reinstall" not in calls[0]
    assert "--force-reinstall" in calls[1] and "--no-deps" in calls[1]
    assert calls[1][-1].endswith("@2eee4cc9ba76f99e669d2e52669e84d8b5199a41")


def test_a_failed_git_pin_reinstall_reports_it_and_leaves_the_environment_marker_stale(env, monkeypatch):
    """A half-built environment must not be reused: the marker is only written after both installs succeed."""
    lane = pl.ProductLane(env.state)
    clone, base = env.sync(lane, REPOS[0])
    worktree = env.tmp / "envwt3"
    git(clone, "worktree", "add", "-q", "--detach", str(worktree), base)
    (worktree / "poetry.lock").write_text(LOCK, encoding="utf-8")
    envdir = clone.parent / ".envs" / clone.name
    (envdir / "Scripts").mkdir(parents=True)
    (envdir / "Scripts" / "python.exe").write_text("", encoding="utf-8")
    marker = envdir / ".iron-god-env.json"
    marker.write_text(json.dumps({"lock_sha256": "stale"}), encoding="utf-8")
    calls = []

    class FailsOnGitPins:
        def execute_supervised(self, request, check, interval=2.0):
            calls.append(tuple(request.argv))
            forced = "--force-reinstall" in request.argv
            return types.SimpleNamespace(returncode=1 if forced else 0, stdout="", stderr="could not clone" if forced else "")

    monkeypatch.setattr(WORKER, "NativeWindowsRuntime", FailsOnGitPins)
    with pytest.raises(RuntimeError, match="ENVIRONMENT_GIT_PIN_INSTALL_FAILED"):
        WORKER.repository_environment(worktree, lambda: None)
    assert len(calls) == 2
    assert not marker.exists()  # failed repair must not retain any cache marker
    # and production_preflight turns the exception into a failed result with the reason, not a crash
    monkeypatch.setattr(WORKER, "release_builder_model", lambda: None, raising=False)
    result = WORKER.production_preflight(worktree, lambda: None, 60)
    assert result["ok"] is False and "ENVIRONMENT_GIT_PIN_INSTALL_FAILED" in result["output_tail"]
    assert result["environment"] == "FAILED"


def test_approved_directed_worker_makes_one_evidence_driven_local_repair(env):
    """The next local model turn gets an actual failed assertion, not a blind retry."""
    directed_env(env, [direct_item("RS-REPAIR", REPOS[1], evidence_retry=True)])
    prompts = []
    replies = iter([
        "```python\ndef one():\n    return 3\n```",
        "```python\ndef one():\n    return 2\n```",
    ])

    def model(prompt, _num_predict, check):
        check()
        prompts.append(prompt)
        return {"text": next(replies), "prompt_tokens": 9, "output_tokens": 5, "model_used": "qwen2.5-coder:7b"}

    runner = Runner(plan=never_plans, agent=None, generate=model)
    assert step(env, runner)["backlog_item"] == "RS-REPAIR"
    accepted = step(env, runner)
    assert accepted["status"] == "ACCEPTED_LOCAL", accepted
    assert len(prompts) == 2
    assert "Your previous answer did not pass" in prompts[1]
    assert "return 3" in prompts[1] and "return 2" not in prompts[1].split("Your previous answer")[1]
    report = next(pl.ProductLane(env.state).reports.glob("*-handback-diagnostics.json"))
    diagnostics = json.loads(report.read_text(encoding="utf-8"))
    retry = diagnostics["directed"]["evidence_retry"]
    assert "return 2" in retry["reply"]
    assert "FAILED" in retry["previous_test_failure"] or "assert" in retry["previous_test_failure"]
    assert diagnostics["directed"]["test_failure"] == retry["previous_test_failure"]


def test_evidence_retry_rejects_identical_attempt_and_never_loops(env):
    directed_env(env, [direct_item("RS-REPEAT", REPOS[1], evidence_retry=True)])
    prompts = []

    def model(prompt, _num_predict, check):
        check()
        prompts.append(prompt)
        return {"text": "```python\ndef one():\n    return 3\n```"}

    runner = Runner(plan=never_plans, agent=None, generate=model)
    step(env, runner)
    harvested = step(env, runner)
    assert harvested["worker_status"] == "FAIL"
    assert "LOCAL_REPAIR_REPEATED_IDENTICAL_REPLY" in harvested["worker_summary"]
    assert len(prompts) == 2
    assert step(env, runner)["status"] == "IDLE_NO_APPROVED_BACKLOG_ITEM"


def test_real_product_dispatch_refuses_existing_item_after_canonical_replay_loss(env):
    """Actual Product turn must not launch a previously merged microtask again."""
    from project_orchestrator import iron_god_microtask_progress as progress
    from project_orchestrator.state_io import atomic_json

    parent = "RM-VoiceStudio-replay-safety"
    child_id = parent + "-t1"
    item = backlog_item(child_id, REPOS[1])
    backlog_env(env, [item])
    env.policy["portfolio_rotation"]["roadmap_refill"] = False
    lane = pl.ProductLane(env.state)
    plan = {
        "schema_version": 1, "parent_id": parent, "repository": REPOS[1],
        "status": "ACTIVE", "planned_at_head": "a" * 40,
        "roadmap_ref": "docs/ROADMAP.md slice 1",
        "subtasks": [{"key": "t1", "module_path": "pkg/extra.py",
                      "depends_on": []}],
    }
    atomic_json(lane.root / "decompositions" / (parent + ".json"), plan)
    former = {"items": {child_id: {
        "outcome": "MERGED", "packets": ["PRODUCT-ACCEPTED-01"], "attempts": 1,
    }}}
    progress.record_checkpoints(lane.root, REPOS[1], "a" * 40, [item], former)
    assert backlog_mod.next_item([item], {"items": {}}, REPOS[1], max_level=1) is not None
    runner = Runner(plan=never_plans)
    result = step(env, runner)
    assert result["status"] == "WAITING_FOR_MICROTASK_RECONCILIATION"
    assert result["blocked_item_ids"] == [child_id]
    assert runner.spawned == 0
    assert lane.active() is None


def test_product_lane_skips_conflicted_item_and_dispatches_independent_approved_one(env):
    from project_orchestrator import iron_god_microtask_progress as progress
    from project_orchestrator.state_io import atomic_json

    parent = "RM-VoiceStudio-conflict"
    conflict_id = parent + "-t1"
    blocked = backlog_item(conflict_id, REPOS[1])
    good = backlog_item("RS-UNRELATED-SAFE", REPOS[1])
    backlog_env(env, [blocked, good])
    env.policy["portfolio_rotation"]["roadmap_refill"] = False
    lane = pl.ProductLane(env.state)
    atomic_json(lane.root / "decompositions" / (parent + ".json"), {
        "schema_version": 1, "parent_id": parent, "repository": REPOS[1],
        "status": "ACTIVE", "planned_at_head": "a" * 40,
        "subtasks": [{"key": "t1", "module_path": "pkg/extra.py",
                      "depends_on": []}],
    })
    progress.record_checkpoints(lane.root, REPOS[1], "a" * 40, [blocked], {
        "items": {conflict_id: {
            "outcome": "MERGED", "packets": ["PRODUCT-DONE"], "attempts": 1,
        }},
    })
    runner = Runner(plan=never_plans)
    result = step(env, runner)
    assert result["status"] == "DISPATCHED"
    assert result["backlog_item"] == good["id"]
    assert runner.spawned == 1


@pytest.mark.parametrize("observation", ["network", "malformed"])
def test_unavailable_ci_observation_keeps_reservation_and_recovers(compact_env, monkeypatch, observation):
    env = compact_env
    runner, github = Runner(), FakeGitHub(("pass",))
    _packet_id, original, head = published(env, runner, github)
    real_checks = github.checks

    def unavailable(*args):
        if observation == "network":
            raise RuntimeError("PR_CHECKS_UNAVAILABLE: transport")
        return {"unexpected": "shape"}

    monkeypatch.setattr(github, "checks", unavailable)
    step(env, runner, github, allow=False)
    waiting = only_item(env)
    assert waiting["state"] == "AWAITING_CI"
    assert waiting["published_at"] == original["published_at"]
    assert waiting["head_sha"] == head and waiting["pr"] == original["pr"]
    assert waiting["ci_observation_error"]["class"] in {"RuntimeError", "ValueError"}
    assert not github.merged
    monkeypatch.setattr(github, "checks", real_checks)
    step(env, runner, github, allow=False)
    assert only_item(env)["state"] == "MERGED"
    assert github.merged == [(original["repository"], 1, head)]
    assert "ci_observation_error" not in only_item(env)


def test_unavailable_ci_observation_expires_without_extending_deadline(compact_env, monkeypatch):
    env = compact_env
    runner, github = Runner(), FakeGitHub(("pass",))
    _packet_id, original, head = published(env, runner, github)

    def unavailable(*args):
        raise RuntimeError("PR_CHECKS_UNAVAILABLE: transport")

    monkeypatch.setattr(github, "checks", unavailable)
    lane = pl.ProductLane(env.state)
    pl.advance_publications(lane, env.release, github=github, memory_root=env.memory,
                            now=lambda: original["published_at"] + pl.CI_TOTAL_SECONDS + 1)
    result = only_item(env)
    assert result["state"] == "BLOCKED" and result["reason"] == "BLOCKED_CI_OBSERVATION_TIMEOUT"
    assert result["published_at"] == original["published_at"]
    assert result["head_sha"] == head and github.merged == []


@pytest.mark.parametrize("bad", [
    {"number": 99}, {"headRefOid": "d"*40}, {"baseRefName": "other"},
    {"state": "OPEN"}, {"mergeCommit": None}, {"mergeCommit": {"oid": "0"*40}},
    {"mergeCommit": {"oid": "not-a-commit"}},
])
def test_actual_github_merge_transport_rejects_wrong_confirmation(monkeypatch, bad):
    class Result:
        returncode = 0
        stderr = ""

    commands = []
    def run(argv, **kwargs):
        commands.append(argv)
        return Result()

    github = pl.GitHub()
    monkeypatch.setattr(pl.subprocess, "run", run)
    expected = {"number": 7, "state": "MERGED", "headRefOid": "b"*40,
                "baseRefName": "main", "mergeCommit": {"oid": "c"*40}}
    monkeypatch.setattr(github, "pull_request", lambda *_: expected)
    assert github.merge(REPOS[1], 7, "b"*40) == "c"*40
    assert commands[0][commands[0].index("--match-head-commit")+1] == "b"*40
    monkeypatch.setattr(github, "pull_request", lambda *_: {**expected, **bad})
    with pytest.raises(RuntimeError, match="MERGE_UNCONFIRMED"):
        github.merge(REPOS[1], 7, "b"*40)

@pytest.mark.parametrize("failure", [None, "bad_metadata", "bad_receipt", "pip_check", "revoked"])
def test_poetry_pin_verification_refuses_invalid_receipts(tmp_path, monkeypatch, failure):
    calls = []
    class Runtime:
        def execute_supervised(self, request, check, interval):
            calls.append(request.argv)
            if failure == "revoked":
                raise RuntimeError("EXECUTION_AUTHORITY_REVOKED")
            if "-c" in request.argv:
                return types.SimpleNamespace(returncode=1 if failure == "bad_metadata" else 0,
                    stdout=json.dumps({"issues": [], "checked_pins": 0 if failure == "bad_receipt" else 1}),
                    stderr="")
            return types.SimpleNamespace(returncode=1 if failure == "pip_check" else 0, stdout="", stderr="")
    monkeypatch.setattr(WORKER, "NativeWindowsRuntime", Runtime)
    def verify():
        WORKER.verify_poetry_environment(tmp_path, "py", ["ruff==0.17.1"], {}, lambda: None)
    if failure is None:
        verify()
        assert len(calls) == 2 and calls[1] == ("py", "-I", "-m", "pip", "check")
    else:
        with pytest.raises(RuntimeError, match={
            "bad_metadata": "ENVIRONMENT_LOCK_VERIFICATION_FAILED",
            "bad_receipt": "ENVIRONMENT_LOCK_VERIFICATION_UNCONFIRMED",
            "pip_check": "ENVIRONMENT_DEPENDENCY_CONSISTENCY_FAILED",
            "revoked": "EXECUTION_AUTHORITY_REVOKED",
        }[failure]):
            verify()


def test_corrupt_matching_poetry_cache_cannot_survive_failed_repair(env, monkeypatch):
    import hashlib
    lane = pl.ProductLane(env.state)
    clone, base = env.sync(lane, REPOS[0])
    tree = env.tmp / "envwt4"
    git(clone, "worktree", "add", "-q", "--detach", str(tree), base)
    (tree / "poetry.lock").write_text(LOCK, encoding="utf-8")
    envdir = clone.parent / ".envs" / clone.name
    (envdir / "Scripts").mkdir(parents=True)
    (envdir / "Scripts" / "python.exe").write_text("", encoding="utf-8")
    marker = envdir / ".iron-god-env.json"
    digest = hashlib.sha256(WORKER.ENV_RECIPE.encode() + (tree / "poetry.lock").read_bytes()).hexdigest()
    marker.write_text(json.dumps({"lock_sha256": digest}), encoding="utf-8")
    def invalid(*_):
        raise RuntimeError("ENVIRONMENT_LOCK_VERIFICATION_FAILED: bad pin")
    monkeypatch.setattr(WORKER, "verify_poetry_environment", invalid)
    class Runtime:
        def execute_supervised(self, request, check, interval=2.0):
            assert not marker.exists()
            return types.SimpleNamespace(returncode=1, stdout="", stderr="install failed")
    monkeypatch.setattr(WORKER, "NativeWindowsRuntime", Runtime)
    with pytest.raises(RuntimeError, match="ENVIRONMENT_INSTALL_FAILED"):
        WORKER.repository_environment(tree, lambda: None)
    assert not marker.exists()

@pytest.mark.parametrize("failure", [None, "lock", "consistency", "revoked"])
def test_uv_environment_check_is_read_only_and_checks_actual_interpreter(tmp_path, monkeypatch, failure):
    calls = []
    class Runtime:
        def execute_supervised(self, request, check, interval):
            calls.append(request.argv)
            if failure == "revoked":
                raise RuntimeError("EXECUTION_AUTHORITY_REVOKED")
            rc = int((failure == "lock" and len(calls) == 1)
                     or (failure == "consistency" and len(calls) == 2))
            return types.SimpleNamespace(returncode=rc, stdout="", stderr="")
    monkeypatch.setattr(WORKER, "NativeWindowsRuntime", Runtime)
    if failure is None:
        WORKER.verify_uv_environment(tmp_path, "py", {}, lambda: None)
        assert calls == [("uv", "sync", "--locked", "--check", "--offline", "--inexact", "--no-install-project"),
                         ("uv", "pip", "check", "--python", "py")]
    else:
        with pytest.raises(RuntimeError, match="EXECUTION_AUTHORITY_REVOKED" if failure == "revoked"
                           else "ENVIRONMENT_UV_LOCK_VERIFICATION_FAILED"):
            WORKER.verify_uv_environment(tmp_path, "py", {}, lambda: None)


@pytest.mark.parametrize("failure", [None, "drift", "revoked", "stale_marker"])
def test_uv_cache_requires_verified_lock_and_preserves_optional_packages(tmp_path, monkeypatch, failure):
    import hashlib
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "uv.lock").write_text("version = 1", encoding="utf-8")
    envdir = tmp_path / "env"
    scripts = envdir / ("Scripts" if os.name == "nt" else "bin")
    scripts.mkdir(parents=True)
    (scripts / ("python.exe" if os.name == "nt" else "python")).touch()
    marker = envdir / ".iron-god-env.json"
    digest = hashlib.sha256(WORKER.ENV_RECIPE.encode() + (tree / "uv.lock").read_bytes()).hexdigest()
    marker.write_text(json.dumps({"lock_sha256": "stale" if failure == "stale_marker" else digest}), encoding="utf-8")
    checked, installs = [], []
    def verify(*args):
        checked.append(args)
        if failure == "revoked":
            raise RuntimeError("EXECUTION_AUTHORITY_REVOKED")
        if failure == "drift" and len(checked) == 1:
            raise RuntimeError("ENVIRONMENT_UV_LOCK_VERIFICATION_FAILED: drift")
    class Runtime:
        def execute_supervised(self, request, check, interval):
            assert not marker.exists()
            installs.append(request.argv)
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(WORKER, "verify_uv_environment", verify)
    monkeypatch.setattr(WORKER, "NativeWindowsRuntime", Runtime)
    if failure == "revoked":
        with pytest.raises(RuntimeError, match="EXECUTION_AUTHORITY_REVOKED"):
            WORKER.repository_environment(tree, lambda: None, environment_dir=envdir)
        assert marker.exists() and not installs
        return
    result = WORKER.repository_environment(tree, lambda: None, environment_dir=envdir)
    assert result["lock_verification"] == "SELECTED_UV_LOCK_AND_PIP_CHECK"
    assert result["status"] == ("REUSED" if failure is None else "INSTALLED")
    assert installs == ([] if failure is None else [("uv", "sync", "--locked", "--inexact")])
    assert len(checked) == (2 if failure == "drift" else 1)
    assert json.loads(marker.read_text())["lock_sha256"] == digest

def test_worker_deduplicates_syntactic_examples_without_rewriting_literals(env):
    packet, tree = plan_for(env)
    rows = [{"call": f"add_two({v!r})", "expected": v, "why": "literal"}
            for v in ("local_corpus", "online_evidence_only", None, " ONLINE_EVIDENCE_ONLY ", "")]
    rows += [{**e, "call": e["call"].replace("'", '"')} for e in rows if "'" in e["call"]]
    assert len(rows) == 9
    result = WORKER.validate_plan({**GOOD_PLAN, "examples": rows}, tree, packet["base_sha"], packet)
    assert len(result["examples"]) == 5
    assert [e["call"] for e in result["examples"]] == [e["call"] for e in rows[:5]]
    with pytest.raises(WORKER.PlanRejected, match="PLAN_EXAMPLE_CONTRADICTORY"):
        WORKER.validate_plan({**GOOD_PLAN, "examples": [*rows, {"call": 'add_two("local_corpus")',
                            "expected": "different", "why": "contradiction"}]}, tree, packet["base_sha"], packet)


def test_distinct_literal_whitespace_and_oversized_plan_are_not_silently_dropped(env):
    packet, tree = plan_for(env)
    rows = [{"call": f"add_two({v!r})", "expected": v, "why": "literal"} for v in ("a b", "a  b", "a")]
    plan = WORKER.validate_plan({**GOOD_PLAN, "examples": rows}, tree, packet["base_sha"], packet)
    assert len(plan["examples"]) == 3
    assert plan["examples"][1]["call"] == "add_two('a  b')"
    rows += [{"call": f"add_two({n})", "expected": n, "why": "distinct"} for n in range(6)]
    with pytest.raises(WORKER.PlanRejected, match="PLAN_EXAMPLES_EXCEED_BOUND: 9 distinct"):
        WORKER.validate_plan({**GOOD_PLAN, "examples": rows}, tree, packet["base_sha"], packet)

def test_review_repair_evidence_is_not_clean_merge_approval():
    merger = readiness.load_merger(ROOT)
    head = "a"*40
    pr = {"headRefOid": head, "baseRefName": "main", "state": "OPEN", "mergeStateStatus": "CLEAN",
          "author": {"login": "jweter"}, "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]}
    args = {"repository": REPOS[0], "verified_head": head, "verification_ok": True,
            "settled": False, "age_seconds": 9999, "repaired_thread_ids": set(), "merger": merger}
    assert readiness.assess(pr, [review_thread("T", head)], **args).status == readiness.WAIT
    assert readiness.assess(pr, [review_thread("T", head)], **args, repair_ready=True).status == readiness.REPAIR
    assert readiness.assess(pr, [], **args, repair_ready=True).status == readiness.WAIT
    assert readiness.assess(pr, [review_thread("T", "b"*40)], **args, repair_ready=True).status == readiness.WAIT

@pytest.mark.parametrize("fault", [None, "wrong_head", "no_findings", "red", "out_of_scope", "exhausted"])
def test_false_ci_block_recovers_only_exact_scoped_review_repair(compact_env, fault):
    env = compact_env
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    runner, github = Runner(plan=never_plans, agent=build_then_repair_agent), FakeGitHub(("pass",))
    pid, item, head = published(env, runner, github)
    lane = pl.ProductLane(env.state)
    github.buckets = []
    pl.advance_publications(lane, env.release, github=github, memory_root=env.memory,
                            now=lambda: item["published_at"] + pl.CI_APPEAR_SECONDS + 1)
    blocked = only_item(env)
    assert blocked["reason"] == "BLOCKED_NO_CI_REPORTED"
    github.buckets = ["fail" if fault == "red" else "pass"]
    github.threads = [] if fault == "no_findings" else [
        review_thread("T1", head, path="pkg/other.py" if fault == "out_of_scope" else "pkg/extra.py")]
    if fault == "wrong_head":
        github.heads[item["branch"]] = "e"*40
    if fault == "exhausted":
        blocked["repair_attempts"] = pl.MAX_REVIEW_REPAIRS
        pl._save_publications(lane, {pid: blocked})
    assert pl.recover_review_observation(lane, github, pid, blocked) is (fault is None)
    assert blocked["state"] == ("REPAIR_PENDING" if fault is None else "BLOCKED")
    assert not github.merged and not github.resolved

def test_recovery_cas_before_packet_or_active_file_blocks_other_worker(env):
    lane = pl.ProductLane(env.state)
    lane.root.mkdir(parents=True, exist_ok=True)
    pid = "PRODUCT-TEST-20261207T130000Z"
    pl.atomic_json(backlog_mod.state_path(lane.root), {"schema_version": 1, "items": {
        "RM-held": {"outcome": backlog_mod.ENGINEERING_RECOVERY_RESERVED,
                    "packets": [pid], "attempts": 1, "engineering_recovery_reservation": {
                        "item_id": "RM-held", "packet_id": pid, "stage": "RESERVED_BEFORE_LAUNCH"}}}})
    runner = Runner()
    result = step(env, runner)
    assert result["status"] == "ORPHANED_ENGINEERING_RECOVERY_RESERVATION"
    assert result["packet_ids"] == [pid]
    assert runner.spawned == 0
    assert not lane.active_path.exists()
    assert not lane.ledger()["packets"]

def mve_env(env):
    target = backlog_item("MVE-1", REPOS[1])
    backlog_env(env, [backlog_item("OTHER", REPOS[0]), target,
                      backlog_item("OTHER-SAME-REPO", REPOS[1])])
    config = env.policy["portfolio_rotation"]
    config["merge"] = "auto"
    config["roadmap_refill"] = True
    config["mve_target"] = {"repository": REPOS[1], "item_id": "MVE-1",
                            "base_sha": git(env.remotes[REPOS[1]], "rev-parse", "main")}
    return config["mve_target"]


@pytest.mark.parametrize("preflight_ok", [True, False])
def test_mve_one_exact_task_and_no_retry_or_fallback(env, monkeypatch, preflight_ok):
    target = mve_env(env)
    def forbidden(*_args, **_kwargs):
        raise AssertionError("MVE must not start roadmap planning")
    monkeypatch.setattr(pl, "refill_from_roadmaps", forbidden)
    runner = Runner(plan=never_plans, preflight_ok=preflight_ok)
    github = FakeGitHub(("pass",))
    first = step(env, runner, github)
    assert first["status"] == "DISPATCHED", first
    assert first["backlog_item"] == target["item_id"]
    assert first["repository"] == target["repository"]
    second = step(env, runner, github)
    if preflight_ok:
        assert second["status"] == "ACCEPTED_LOCAL", second
        step(env, runner, github)
        step(env, runner, github)
        assert len(github.merged) == 1
    else:
        assert not github.merged
    for _ in range(2):
        assert step(env, runner, github)["status"] == "MVE_ATTEMPT_ALREADY_RECORDED"
    assert runner.spawned == 1
    state = backlog_mod.load_state(pl.ProductLane(env.state).root)["items"]
    assert "OTHER" not in state and "OTHER-SAME-REPO" not in state


def test_mve_exact_base_change_never_launches(env):
    target = mve_env(env)
    target["base_sha"] = "b"*40
    runner = Runner(plan=never_plans)
    result = step(env, runner)
    assert result["status"] == "MVE_TARGET_BASE_CHANGED", result
    assert runner.spawned == 0
    assert not env.pool.snapshot()["leases"]


def test_mve_unapproved_or_missing_target_never_falls_back(env):
    target = mve_env(env)
    target["item_id"] = "MISSING"
    runner = Runner()
    assert step(env, runner)["status"] == "MVE_APPROVED_LEVEL_ONE_TARGET_UNAVAILABLE"
    assert runner.spawned == 0


def test_mve_invalid_configuration_fails_closed(env):
    mve_env(env)
    env.policy["portfolio_rotation"]["mve_target"] = None
    runner = Runner()
    assert step(env, runner)["status"] == "MVE_TARGET_OR_HISTORY_UNVERIFIED"
    assert runner.spawned == 0

def test_mve_transport_history_prevents_retry_even_if_backlog_row_missing(env):
    target = mve_env(env)
    runner = Runner(plan=never_plans, preflight_ok=False)
    first = step(env, runner)
    assert first["status"] == "DISPATCHED"
    step(env, runner)
    lane = pl.ProductLane(env.state)
    state = backlog_mod.load_state(lane.root)
    state["items"].pop(target["item_id"])
    pl.atomic_json(backlog_mod.state_path(lane.root), state)
    assert step(env, runner)["status"] == "MVE_ATTEMPT_ALREADY_RECORDED"
    assert runner.spawned == 1

@pytest.mark.parametrize("allow", [True, False])
def test_mve_harvests_previous_draft_before_new_dispatch(env, monkeypatch, allow):
    from project_orchestrator import iron_god_local_drafter as drafter_mod

    mve_env(env)
    lane = pl.ProductLane(env.state)
    request = {"id": "RM-x", "repository": REPOS[1], "slice": "s1", "capability": "c",
               "roadmap_ref": "g#c/s", "objective": "Keep newest entries.",
               "allowed_paths": ["pkg/**"], "forbidden_paths": [], "slice_acceptance": [],
               "capability_level": 1, "route": {"builder": "LOCAL"}, "exact_head": "a"*40,
               "acceptance_examples": [
                   {"call": "{fn}([1, 2], 1)", "expected": [2], "why": "last"},
                   {"call": "{fn}([1], 0)", "expected": [], "why": "none"}]}
    monkeypatch.setattr(pl, "spawn_draft_author", lambda *a: 4242)
    pl.draft_with_local_builder(lane, REPOS[1], {"local_requests": [request]}, env.tmp, "a"*40,
                                (env.release, "b"*40), env.pool)
    assert drafter_mod.drafting_in_progress(lane.root)
    job, = drafter_mod._jobs(lane.root)
    runner = Runner(plan=never_plans)
    first = step(env, runner, allow=allow)
    assert first["status"] in {"WAITING_FOR_LOCAL_DRAFT", "WAITING_FOR_RUNTIME_LEASE",
                               "WAITING_FOR_COMMISSIONING_LANE"}
    assert runner.spawned == 0 and len(env.pool.snapshot()["leases"]) == 1
    Path(job["result"]).parent.mkdir(parents=True, exist_ok=True)
    Path(job["result"]).write_text(json.dumps({"ok": False, "reason": "PlanRejected: PLAN_PATH_INVALID"}),
                                   encoding="utf-8")
    result = step(env, runner, allow=allow)
    assert not drafter_mod.drafting_in_progress(lane.root)
    assert result["status"] == ("DISPATCHED" if allow else "WAITING_FOR_COMMISSIONING_LANE"), result
    assert runner.spawned == int(allow)
    if not allow:
        assert not env.pool.snapshot()["leases"]


def test_mve_spent_target_still_harvests_prior_planning_jobs(env, monkeypatch):
    target = mve_env(env)
    lane = pl.ProductLane(env.state)
    lane.root.mkdir(parents=True, exist_ok=True)
    backlog_mod.record_item(lane.root, target["item_id"], packet_id="old", outcome="FAIL: old")
    calls = []
    monkeypatch.setattr(pl.task_decomposer, "harvest", lambda *_a, **_k: calls.append("decompose") or [])
    monkeypatch.setattr(pl.local_drafter, "harvest", lambda *_a, **_k: calls.append("draft") or [])
    monkeypatch.setattr(pl.roadmap_progress, "harvest", lambda *_a, **_k: calls.append("progress") or [])
    monkeypatch.setattr(pl.capable_builder, "reconcile", lambda *_a, **_k: calls.append("capable") or [])
    runner = Runner()
    assert step(env, runner)["status"] == "MVE_ATTEMPT_ALREADY_RECORDED"
    assert calls == ["progress", "decompose", "draft", "capable"]
    assert runner.spawned == 0

def test_mve_harvests_godot_even_when_target_spent_and_dispatch_disabled(env, monkeypatch):
    target = mve_env(env)
    lane = pl.ProductLane(env.state)
    lane.root.mkdir(parents=True, exist_ok=True)
    backlog_mod.record_item(lane.root, target["item_id"], packet_id="old", outcome="FAIL: old")
    calls = []
    monkeypatch.setattr(pl, "harvest_godot_jobs", lambda current, pool, *, release_sha=None: calls.append((current.root, pool, release_sha)))
    runner = Runner()
    result = step(env, runner, allow=False)
    assert result["status"] == "WAITING_FOR_COMMISSIONING_LANE"
    assert len(calls) == 1 and calls[0][0] == lane.root
    assert calls[0][1] is env.pool
    assert isinstance(calls[0][2], str) and len(calls[0][2]) == 40
    assert runner.spawned == 0

@pytest.mark.parametrize("module,test,allowed,expected", [
    ("pkg/extra.py", "tests/copilot/test_extra.py",
     ["pkg/extra.py", "tests/copilot/test_extra.py"], None),
    ("pkg/extra.py", "tests/test_extra.py",
     ["pkg/extra.py", "tests/copilot/test_extra.py"], "PLAN_PATH_OUTSIDE_ROADMAP_SCOPE"),
    ("tools/playtest/extra.py", "tools/test_extra.py",
     ["tools/playtest/**", "tools/test_*.py"], None),
    ("tools/playtest/extra.py", "tests/test_extra.py",
     ["tools/playtest/**", "tools/test_*.py"], "PLAN_PATH_OUTSIDE_ROADMAP_SCOPE"),
])
def test_approved_worker_preserves_admitted_test_path_and_graph_scope(env, module, test, allowed, expected):
    repo = REPOS[1]
    clone = env.tmp / "approved-scope"
    git(env.tmp, "clone", "-q", str(env.remotes[repo]), str(clone))
    git(clone, "config", "user.email", "o@example.com")
    git(clone, "config", "user.name", "Owner")
    if module.startswith("tools/"):
        # Stand-in for Everward's existing tools namespace.
        (clone / "tools/playtest").mkdir(parents=True)
        (clone / "tools/playtest/__init__.py").write_text("", encoding="utf-8")
    source = "engineering/capability-graph.json"
    (clone / source).write_text(json.dumps({"capabilities": [{"id": "cap", "slices": [
        {"id": "slice", "allowed_paths": allowed, "forbidden_paths": []}]}]}), encoding="utf-8")
    (clone / "engineering/control-plane.json").write_text(json.dumps({
        "capability_graph": source, "authoritative_documents": [source]}), encoding="utf-8")
    git(clone, "add", ".")
    git(clone, "commit", "-qm", "committed graph authority")
    base = git(clone, "rev-parse", "HEAD")
    item = backlog_item("R", repo)
    item["roadmap_ref"] = source + "#cap/slice"
    item["build"]["module_path"] = module
    item["tests"] = [test]
    packet = pl.build_product_packet(repo, packet_id="test", base=base, worktree=clone,
                                     branch="main", roots=["pkg", "tests", "tools"], avoid=[],
                                     memory_text="", project="fixture", item=item)
    assert packet["slice"]["tests"] == [test]
    if expected:
        with pytest.raises(WORKER.PlanRejected, match=expected):
            WORKER.validate_plan(packet["slice"]["build"], clone, base, packet)
    else:
        plan = WORKER.validate_plan(packet["slice"]["build"], clone, base, packet)
        assert plan["test_path"] == test and plan["module_path"] == module
        packet["slice"]["tests"] = ["../test_extra.py"]
        with pytest.raises(WORKER.PlanRejected, match="PLAN_APPROVED_TEST_PATH_INVALID"):
            WORKER.validate_plan(packet["slice"]["build"], clone, base, packet)


@pytest.mark.parametrize("missing_blob,label", [
    ("engineering/control-plane.json", "CONTROL"),
    ("engineering/capability-graph.json", "GRAPH"),
])
def test_roadmap_scope_reports_which_committed_blob_cannot_be_read(env, monkeypatch, missing_blob, label):
    repo = REPOS[1]
    publish_graph(env, repo)
    checkout = env.tmp / "graph-work" / "VoiceStudio"
    base = git(checkout, "rev-parse", "HEAD")
    ref = "engineering/capability-graph.json#cap-extra/extra-helper"
    packet = {"slice": {"roadmap_ref": ref, "origin": "roadmap-derived"}}

    # Leave both files intact in the checkout: the scope fence requires the committed blobs.
    (checkout / missing_blob).read_text(encoding="utf-8")
    actual_git = WORKER._git

    def failing_read(worktree, *args):
        if args == ("show", f"{base}:{missing_blob}"):
            return subprocess.CompletedProcess(args, 128, "", "fatal: path does not exist in this commit")
        return actual_git(worktree, *args)

    monkeypatch.setattr(WORKER, "_git", failing_read)
    with pytest.raises(WORKER.PlanRejected, match=f"PLAN_ROADMAP_SCOPE_UNVERIFIABLE: {label}_GIT_EXIT_128_BLOB_MISSING"):
        WORKER.approved_roadmap_paths(checkout, base, packet, "pkg/extra.py", "tests/test_extra.py")


@pytest.mark.parametrize("mutation,reason", [
    ({"headRefOid": "e" * 40}, "CONTINUATION_HEAD_CHANGED"),
    ({"headRefName": "unrelated"}, "CONTINUATION_BRANCH_IDENTITY_UNVERIFIED"),
    ({"isCrossRepository": True}, "CONTINUATION_BRANCH_IDENTITY_UNVERIFIED"),
    ({"headRepository": None}, "CONTINUATION_BRANCH_IDENTITY_UNVERIFIED"),
    ({"state": "CLOSED"}, "CONTINUATION_PR_NOT_OPEN_OR_MISMATCHED"),
    ({"baseRefName": "release"}, "CONTINUATION_BASE_CHANGED"),
])
def test_review_continuation_refuses_changed_remote_identity_without_spending_attempt(compact_env, monkeypatch, mutation, reason):
    env = compact_env
    runner, github = Runner(), FakeGitHub(("pass",))
    _pid, _item, head = published(env, runner, github)
    github.threads = [review_thread("T1", head)]
    step(env, runner, github, allow=False)
    assert only_item(env)["state"] == "REPAIR_PENDING"
    original = github.pull_request
    monkeypatch.setattr(github, "pull_request", lambda repo, number: {**original(repo, number), **mutation})
    result = step(env, runner, github)
    assert result["reason"] == reason
    assert only_item(env)["state"] == "BLOCKED"
    assert only_item(env).get("repair_attempts", 0) == 0
    assert runner.spawned == 1 and pl.ProductLane(env.state).active() is None


def test_continuation_rechecks_head_after_worktree_creation(compact_env, monkeypatch):
    env = compact_env
    runner, github = Runner(), FakeGitHub(("pass",))
    _pid, item, head = published(env, runner, github)
    github.threads = [review_thread("T1", head)]
    step(env, runner, github, allow=False)
    original = pl._git
    def moved(cwd, *args, **kw):
        result = original(cwd, *args, **kw)
        if args[:2] == ("worktree", "add") and "igr/" in str(args):
            github.heads[item["branch"]] = "e" * 40
        return result
    monkeypatch.setattr(pl, "_git", moved)
    result = step(env, runner, github)
    assert result["reason"] == "CONTINUATION_HEAD_CHANGED"
    assert only_item(env).get("repair_attempts", 0) == 0 and runner.spawned == 1


def test_checkpoint_continuation_identity_requires_exact_same_repository_draft():
    head = "a" * 40
    branch = "iron-god/checkpoint/task-1"
    row = {"number": 1, "headRefOid": head, "headRefName": branch, "baseRefName": "main",
           "headRepository": {"nameWithOwner": REPOS[0]}, "isCrossRepository": False,
           "state": "OPEN", "isDraft": True}
    assert pl.continuation_identity_problem(REPOS[0], branch, 1, head, row, require_draft=True) is None
    assert pl.continuation_identity_problem(REPOS[0], branch, 1, head, {**row, "isDraft": False},
                                            require_draft=True) == "CONTINUATION_NOT_DRAFT"


@pytest.mark.parametrize("mode", ["green", "red", "wrong_head", "draft", "race", "unverified", "repeated", "owner_review", "missing_branch"])
def test_ci_block_recovers_exact_verified_head_without_bypassing_review(compact_env, monkeypatch, mode):
    env = compact_env
    backlog_env(env, [backlog_item("RS-1", REPOS[1])])
    runner, github = Runner(plan=never_plans, agent=build_then_repair_agent), FakeGitHub(("pass",))
    pid, item, head = published(env, runner, github)
    lane = pl.ProductLane(env.state)
    github.buckets = ["cancel"]
    pl.advance_publications(lane, env.release, github=github, memory_root=env.memory)
    blocked = only_item(env)
    assert blocked["reason"] == "BLOCKED_CI_FAILED"
    github.buckets = ["fail" if mode == "red" else "pass"]
    github.settled = False
    observe = github.pull_request
    observations = []
    def pr(repo, number):
        value = observe(repo, number)
        observations.append(value)
        if mode == "draft":
            value["isDraft"] = True
        if mode == "wrong_head" or mode == "race" and len(observations) > 1:
            value["headRefOid"] = "e" * 40
        return value
    monkeypatch.setattr(github, "pull_request", pr)
    if mode == "unverified":
        (lane.reports / f"{pid}-verification.json").unlink()
    if mode == "repeated":
        blocked["recovered_ci_green"] = {"head_sha": head}
        pl._save_publications(lane, {pid: blocked})
    if mode == "missing_branch":
        blocked.pop("branch")
        pl._save_publications(lane, {pid: blocked})
    merge = "review" if mode == "owner_review" else "auto"
    pl.advance_publications(lane, env.release, github=github, memory_root=env.memory, merge=merge)
    recovered = only_item(env)
    if mode not in {"green", "owner_review"}:
        assert recovered["state"] == "BLOCKED"
        assert not github.merged
        if mode == "missing_branch":
            assert len(observations) == 1  # terminal observation only, no CI recovery probe
        return
    assert recovered["state"] == "AWAITING_CI"
    assert recovered["recovered_ci_green"]["head_sha"] == head
    assert recovered["recovered_ci_green"]["previous_reason"] == "BLOCKED_CI_FAILED"
    pl.advance_publications(lane, env.release, github=github, memory_root=env.memory, merge=merge)
    assert not github.merged
    if mode == "owner_review":
        assert only_item(env)["state"] == "AWAITING_OWNER_REVIEW"
    else:
        assert only_item(env)["readiness"]["reason"] == "REVIEW_SETTLE_WINDOW"
        github.settled = True
        pl.advance_publications(lane, env.release, github=github, memory_root=env.memory)
        assert github.merged == [(item["repository"], item["pr"]["number"], head)]
        assert only_item(env)["state"] == "MERGED"
    assert runner.spawned == 1


@pytest.mark.parametrize("phase", ["early", "late", "late_read_error"])
def test_q11_bound_product_turn_holds_durable_revision_before_dispatch(env, monkeypatch, phase):
    from project_orchestrator import iron_god_roadmap_refill as refill
    from project_orchestrator.state_io import atomic_json

    backlog_env(env, [])
    env.policy["portfolio_rotation"]["roadmap_refill"] = True
    env.policy["portfolio_rotation"]["local_draft_author"] = False
    env.policy["portfolio_rotation"]["roadmap_progress"] = False
    lane = pl.ProductLane(env.state)
    source, capability, slice_id = "docs/OWNER_APPROVED_ROADMAP_TEST.md", "cap", "s1"
    base = refill.item_id(REPOS[1], capability, slice_id)
    item = backlog_item(base + "-r2", REPOS[1])
    item.update(origin=refill.ORIGIN, roadmap_ref=f"{source}#{capability}/{slice_id}",
                authorization={"authority": source, "capability": capability, "slice": slice_id,
                               "declared_capability_level": 1})
    sibling = {**item, "id": base}
    lane.root.mkdir(parents=True, exist_ok=True)
    atomic_json(refill.store_path(lane.root), {"items": [item, sibling]})
    assert len(refill.admitted_items(lane.root)) == 2
    assert backlog_mod.next_item([item, sibling], {}, REPOS[1], max_level=1) is not None
    visible = phase == "early"

    class Store:
        def acceptance_intent(self, ident):
            if visible and phase == "late_read_error":
                raise OSError("fixture unavailable")
            return {"milestone_id": base} if visible and ident == base else None

    original_next = pl.next_repository

    def next_repo(*args, **kwargs):
        nonlocal visible
        chosen = original_next(*args, **kwargs)
        visible = True
        return chosen

    monkeypatch.setattr(pl, "next_repository", next_repo)
    monkeypatch.setattr(refill, "due", lambda *_: False)
    monkeypatch.setattr(pl, "external_native_turn", lambda *a, **kw: None)
    # Do not run any model, worker, native verifier or remote command.
    runner = Runner(plan=never_plans)
    def forbidden_spawn(*args, **kwargs):
        pytest.fail("accepted roadmap lineage must not spawn")
    runner.spawn = forbidden_spawn
    result = step(env, runner, publication_state=Store())
    assert result["status"] == "WAITING_FOR_DURABLE_PUBLICATION_RECONCILIATION", result
    assert lane.active() is None
    assert refill.admitted_items(lane.root) == [item, sibling]
    assert backlog_mod.load_state(lane.root).get("items", {}) == {}


def test_q11_replay_hold_uses_sibling_not_in_selection_view(tmp_path):
    from project_orchestrator import iron_god_roadmap_refill as refill
    from project_orchestrator.state_io import atomic_json

    source, capability, slice_id = "docs/OWNER_APPROVED_ROADMAP_TEST.md", "cap", "s1"
    base = refill.item_id(REPOS[1], capability, slice_id)
    item = backlog_item(base + "-r2", REPOS[1])
    item.update(origin=refill.ORIGIN, roadmap_ref=f"{source}#{capability}/{slice_id}",
                authorization={"authority": source, "capability": capability, "slice": slice_id,
                               "declared_capability_level": 1})
    sibling = {**item, "id": base}
    atomic_json(refill.store_path(tmp_path), {"items": [item, sibling]})
    store = SimpleNamespace(acceptance_intent=lambda ident: {"milestone_id": base} if ident == base else None)
    assert refill.publication_replay_holds(tmp_path, [item], store) == {item["id"]}
