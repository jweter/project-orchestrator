"""IG-036B: local integration/acceptance qualification using real Git and SQLite.

The disposable repository has no remote. Its native test command actually runs
on the exact integration commit; the receipt is fixture evidence, not production
Product Reality or orchestrator FULL-preflight evidence.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from project_orchestrator.iron_god_integration_worktree import apply_candidate
from project_orchestrator.local_acceptance import (
    commit_or_recover_prepared_acceptance,
    prepare_verified_acceptance,
)
from project_orchestrator.local_first_state import LocalFirstState
from project_orchestrator.local_git_refs import LocalGitRefs
from project_orchestrator.local_verification import VerificationPolicy
from tests.owner_authority import grant_owner_authority


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True,
        check=True, timeout=30,
    ).stdout.strip()


def test_two_independent_candidates_advance_local_baseline_without_remote(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Iron God")
    _git(repo, "config", "user.email", "test@example.invalid")
    (repo / "left.txt").write_text("0", encoding="utf-8")
    (repo / "right.txt").write_text("0", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "baseline")
    base = _git(repo, "rev-parse", "HEAD")
    owner = tmp_path / "flow-state"
    owner.mkdir()
    grant_owner_authority(owner)
    refs = LocalGitRefs(repo, owner_state_root=owner)
    refs.bootstrap_accepted(base)
    state = LocalFirstState(tmp_path / "state.sqlite3")

    candidates = []
    for index, name in enumerate(("left.txt", "right.txt"), start=1):
        worker = tmp_path / f"worker-{index}"
        _git(repo, "worktree", "add", "--detach", str(worker), base)
        (worker / name).write_text("1", encoding="utf-8")
        _git(worker, "add", name)
        _git(worker, "commit", "-qm", f"independent candidate {index}")
        sha = _git(worker, "rev-parse", "HEAD")
        refs.protect("candidate", f"c{index}", sha)
        assert _git(worker, "rev-parse", "HEAD^") == base
        candidates.append(sha)

    assert candidates[0] != candidates[1]
    assert _git(repo, "remote") == ""
    policy = VerificationPolicy(
        repository="fixture/local-only",
        required_checks=("tests",),
        product_reality_required=False,
    )
    accepted = base
    for index, candidate in enumerate(candidates, start=1):
        integration = tmp_path / f"integration-{index}"
        _git(repo, "worktree", "add", "--detach", str(integration), accepted)
        result = apply_candidate(integration, candidate)
        assert result.clean is True
        assert result.applied_sha == candidate
        _git(integration, "commit", "-qm", f"integrate candidate {index}")
        target = _git(integration, "rev-parse", "HEAD")
        expected = ("1", "0" if index == 1 else "1")
        command = (
            "from pathlib import Path; import sys; "
            "assert tuple(Path(p).read_text() for p in ('left.txt','right.txt')) "
            "== tuple(sys.argv[1:])"
        )
        check = subprocess.run(
            [sys.executable, "-c", command, *expected], cwd=integration,
            capture_output=True, text=True, timeout=30, check=False,
        )
        assert check.returncode == 0, check.stderr
        evidence = tmp_path / f"receipt-{index}.json"
        evidence.write_text(json.dumps({
            "schema_version": 3, "repository": policy.repository,
            "head_sha": target, "mode": "FULL", "status": "GREEN",
            "active_check": None, "results": [{
                "name": "tests", "returncode": check.returncode,
                "timed_out": False, "interrupted": False,
            }],
        }), encoding="utf-8")
        assert _git(integration, "status", "--porcelain") == ""
        milestone = f"m{index}"
        prepare_verified_acceptance(
            repo=integration, state=state, refs=refs, milestone_id=milestone,
            accepted_base_sha=accepted, target_sha=target, evidence_path=evidence,
            policy=policy,
        )
        assert refs.accepted() == accepted
        commit_or_recover_prepared_acceptance(
            repo=integration, state=state, refs=refs, milestone_id=milestone,
            evidence_path=evidence, policy=policy,
        )
        assert refs.accepted() == target
        assert refs.get("milestone", milestone) == target
        assert state.acceptance_intent(milestone)["state"] == "COMMITTED"
        assert _git(integration, "rev-parse", "HEAD^") == accepted
        accepted = target

    snapshot = state.snapshot()
    assert state.pending_acceptances() == []
    assert {row["milestone_id"] for row in snapshot["milestones"]} == {"m1", "m2"}
    assert {row["state"] for row in snapshot["publications"]} == {"READY"}
    assert len(snapshot["publications"]) == 2
    assert sum(row["event_type"] == "MILESTONE_ACCEPTED" for row in snapshot["journal"]) == 2
    assert _git(repo, "show", f"{accepted}:left.txt") == "1"
    assert _git(repo, "show", f"{accepted}:right.txt") == "1"
    assert _git(repo, "rev-parse", "HEAD") == base
    assert _git(repo, "remote") == ""
