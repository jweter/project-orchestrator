"""Q1.1: real durable state and protected Git refs, synthetic GitHub reads."""
from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path

import pytest

from project_orchestrator import iron_god_roadmap_refill as refill
from project_orchestrator.iron_god_post_merge_sync import ReleaseSyncObserver
from project_orchestrator.iron_god_publication_job import PublicationJob
from project_orchestrator.iron_god_roadmap_publication_evidence import (
    confirmed_roadmap_publications,
)
from project_orchestrator.local_first_state import LocalFirstState

REPO = "jweter/knowledge-engine-core"
IDENT = refill.item_id(REPO, "cap-cache", "s1")
RECEIPT = "c" * 64


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def world(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.com")
    git(repo, "remote", "add", "origin", f"https://github.com/{REPO}.git")
    (repo / "code.txt").write_text("old", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "code.txt").write_text("new", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "accepted candidate")
    accepted = git(repo, "rev-parse", "HEAD")
    tree = git(repo, "rev-parse", accepted + "^{tree}")
    released = git(repo, "commit-tree", tree, "-p", base, "-m", "squash")
    assert released != accepted
    git(repo, "update-ref", f"refs/iron-god/milestone/{IDENT}", accepted)
    state = LocalFirstState(tmp_path / "fixture.sqlite")
    state.prepare_acceptance(repository=REPO, milestone_id=IDENT,
        accepted_base_sha=base, accepted_sha=accepted,
        verification_sha256=RECEIPT, product_reality="NOT_REQUIRED", context_json="{}")
    state.finish_prepared_acceptance(milestone_id=IDENT, expected_sha=accepted,
                                    expected_verification_sha256=RECEIPT)
    state.bind_publication_contract(PublicationJob(
        publication_id=IDENT, repository=REPO, milestone_id=IDENT,
        accepted_sha=accepted, parent_accepted_sha=base, github_base_sha=base,
        verification_receipt_ref=RECEIPT, product_reality_receipt_ref=None,
        required_ci=("test",), required_review_policy="one-approval",
        publication_branch=f"iron-god/publication/{IDENT}", current_state="READY_TO_PUBLISH",
    ))
    stages = ("READY", "PUSHING", "PR_OPEN", "CI_PENDING", "REVIEW_PENDING", "MERGE_READY", "MERGED")
    for previous, target in zip(stages, stages[1:]):
        state.transition_publication(milestone_id=IDENT, expected_state=previous, next_state=target)
    remote = {"tip": released, "tree": tree, "merged": True, "head": accepted}
    calls = []

    def api(args):
        assert args[:3] == ["api", "--method", "GET"]
        endpoint = args[-1]
        calls.append(endpoint)
        root = f"repos/{REPO}"
        if endpoint == root:
            return {"full_name": REPO, "id": 42, "default_branch": "main"}
        if endpoint == f"{root}/pulls/12":
            return {"number": 12, "merged": remote["merged"], "state": "closed",
                    "draft": False, "merge_commit_sha": released,
                    "head": {"repo": {"id": 42}, "ref": f"iron-god/publication/{IDENT}",
                             "sha": remote["head"]},
                    "base": {"repo": {"id": 42}, "ref": "main"}}
        if endpoint == f"{root}/commits/{released}":
            return {"sha": released, "parents": [{"sha": base}],
                    "commit": {"tree": {"sha": remote["tree"]}}}
        if endpoint == f"{root}/git/ref/heads/main":
            return {"ref": "refs/heads/main", "object": {"type": "commit", "sha": remote["tip"]}}
        raise AssertionError(endpoint)

    args = dict(state=LocalFirstState(state.path), observer=ReleaseSyncObserver(api),
                repository=REPO, clone=repo, released_head=released,
                roadmap_ids=frozenset({IDENT}), pr_numbers={IDENT: 12})
    return args, remote, calls


def test_exact_squash_evidence_projects_without_state_mutation(world):
    args, _, calls = world
    before = args["state"].snapshot()
    assert confirmed_roadmap_publications(**args) == frozenset({IDENT})
    assert confirmed_roadmap_publications(**args) == frozenset({IDENT})
    assert args["state"].snapshot() == before
    assert calls.count(f"repos/{REPO}/pulls/12") == 4


@pytest.mark.parametrize("field,value", [
    ("tip", "f" * 40), ("tree", "f" * 40), ("head", "f" * 40), ("merged", False),
])
def test_remote_disagreement_never_advances_roadmap(world, field, value):
    args, remote, _ = world
    remote[field] = value
    assert not confirmed_roadmap_publications(**args)


@pytest.mark.parametrize("overrides", [
    {"repository": "jweter/VoiceStudio"},
    {"roadmap_ids": frozenset({"unrelated"})},
    {"pr_numbers": {}},
    {"pr_numbers": {IDENT: True}},
])
def test_unbound_identity_does_not_query_remote(world, overrides):
    args, _, calls = world
    assert not confirmed_roadmap_publications(**(args | overrides))
    assert not calls


def test_stale_planning_head_is_not_completion(world):
    args, _, _ = world
    assert not confirmed_roadmap_publications(**(args | {"released_head": "e" * 40}))


def test_missing_protected_ref_never_completes(world):
    args, _, _ = world
    git(args["clone"], "update-ref", "-d", f"refs/iron-god/milestone/{IDENT}")
    assert not confirmed_roadmap_publications(**args)


@pytest.mark.parametrize("sql", [
    "DELETE FROM publication_contracts",
    "DELETE FROM acceptance_intents",
    "UPDATE publications SET state='CI_FAILED'",
])
def test_incomplete_durable_evidence_never_queries_remote(world, sql):
    args, _, calls = world
    with sqlite3.connect(args["state"].path) as db:
        db.execute(sql)
    assert not confirmed_roadmap_publications(**args)
    assert not calls

def test_observed_evidence_unlocks_only_the_dependent_slice(world):
    args, _, _ = world
    payload = {
        "schema_version": 1, "repository": REPO, "roadmap": ["cap-cache"],
        "capabilities": [{
            "id": "cap-cache", "capability": "Bound cache", "state": "PLANNED",
            "depends_on": [], "completion_evidence": ["cache regression passes"],
            "slices": [
                {"id": "s1", "state": "PLANNED", "capability_level": 2,
                 "objective": "Bound cache", "acceptance": ["limit enforced"],
                 "allowed_paths": ["pkg/**"]},
                {"id": "s2", "state": "PLANNED", "capability_level": 2,
                 "objective": "Report evictions", "acceptance": ["count reported"],
                 "depends_on": ["s1"], "allowed_paths": ["pkg/**"]},
            ],
        }],
    }
    result = refill.derive(REPO, args["released_head"], payload,
                           "engineering/capability-graph.json", items=[], state={},
                           external_done=confirmed_roadmap_publications(**args))
    assert [row["slice"] for row in result["requests"]] == ["s2"]


@pytest.mark.parametrize("head", [None, "", "z" * 40, "0" * 40])
def test_invalid_planning_head_is_not_completion(world, head):
    args, _, calls = world
    assert not confirmed_roadmap_publications(**(args | {"released_head": head}))
    assert not calls

@pytest.mark.parametrize("durable_state", ["MERGED", "RELEASE_SYNCED"])
def test_no_pr_hint_can_be_resolved_from_exact_closed_publication(world, durable_state):
    args, remote, calls = world
    if durable_state == "RELEASE_SYNCED":
        args["state"].transition_publication(
            milestone_id=IDENT, expected_state="MERGED", next_state="RELEASE_SYNCED")
    from project_orchestrator.iron_god_roadmap_publication_evidence import RoadmapReleaseObserver

    exact = {
        "number": 12, "state": "closed", "draft": False,
        "merged_at": "2026-12-14T00:00:00Z",
        "head": {"repo": {"id": 42}, "ref": f"iron-god/publication/{IDENT}",
                 "sha": remote["head"]},
        "base": {"repo": {"id": 42}, "ref": "main"},
    }
    original_api = args["observer"]._api

    def api(argv):
        if argv[0:5] == ["api", "--method", "GET", "--paginate", "--slurp"]:
            calls.append(argv[-1])
            return [[exact]]
        return original_api(argv)

    args.update(observer=RoadmapReleaseObserver(api), pr_numbers=None)
    assert confirmed_roadmap_publications(**args) == frozenset({IDENT})
    assert any("state=closed" in call for call in calls)
    assert calls.count(f"repos/{REPO}/pulls/12") == 4


@pytest.mark.parametrize("defect", [
    "duplicate", "other_head", "fork", "unmerged", "draft",
    "other_base", "missing_pages", "malformed_page", "wrong_repo",
    "bool_number", "changed_listing",
])
def test_closed_lookup_never_guesses_pr_identity(world, defect):
    args, remote, calls = world
    from copy import deepcopy
    from project_orchestrator.iron_god_roadmap_publication_evidence import RoadmapReleaseObserver

    exact = {
        "number": 12, "state": "closed", "draft": False,
        "merged_at": "2026-12-14T00:00:00Z",
        "head": {"repo": {"id": 42}, "ref": f"iron-god/publication/{IDENT}",
                 "sha": remote["head"]},
        "base": {"repo": {"id": 42}, "ref": "main"},
    }
    pages = [[exact]]
    if defect == "duplicate":
        pages.append([deepcopy(exact)])
    elif defect == "other_head":
        exact["head"]["sha"] = "e" * 40
    elif defect == "fork":
        exact["head"]["repo"]["id"] = 43
    elif defect == "unmerged":
        exact["merged_at"] = None
    elif defect == "draft":
        exact["draft"] = True
    elif defect == "other_base":
        exact["base"]["ref"] = "dev"
    elif defect == "missing_pages":
        pages = []
    elif defect == "malformed_page":
        pages.append({"unexpected": "object"})
    elif defect == "bool_number":
        exact["number"] = True
    original_api = args["observer"]._api
    listings = 0

    def api(argv):
        nonlocal listings
        if argv[0:5] == ["api", "--method", "GET", "--paginate", "--slurp"]:
            listings += 1
            if defect == "changed_listing" and listings > 1:
                return [[]]
            return pages
        if defect == "wrong_repo" and argv[-1] == f"repos/{REPO}":
            return {"full_name": "jweter/Other", "id": 42, "default_branch": "main"}
        return original_api(argv)

    before = args["state"].snapshot()
    args.update(observer=RoadmapReleaseObserver(api), pr_numbers=None)
    assert not confirmed_roadmap_publications(**args)
    assert args["state"].snapshot() == before
    if defect != "changed_listing":
        assert f"repos/{REPO}/pulls/12" not in calls

@pytest.mark.parametrize("durable_state", ["MERGED", "RELEASE_SYNCED"])
@pytest.mark.parametrize("history", ["tip", "descendant", "unrelated", "missing", "wrong_tree",
                                      "stale_head", "moving_tip", "missing_ref", "wrong_compare", "moving_compare"])
def test_historical_roadmap_publication_proof(world, durable_state, history):
    """An earlier exact squash stays delivered only in the observed release lineage."""
    from project_orchestrator.iron_god_roadmap_publication_evidence import RoadmapReleaseObserver

    args, remote, _ = world
    repo, state = args["clone"], args["state"]
    released = args["released_head"]
    tree = git(repo, "rev-parse", released + "^{tree}")
    base = git(repo, "rev-parse", released + "^")
    descendant = git(repo, "commit-tree", tree, "-p", released, "-m", "later release")
    unrelated = git(repo, "commit-tree", tree, "-p", base, "-m", "unrelated squash")
    if durable_state == "RELEASE_SYNCED":
        state.transition_publication(milestone_id=IDENT, expected_state="MERGED", next_state="RELEASE_SYNCED")
    if history == "missing_ref":
        git(repo, "update-ref", "-d", f"refs/iron-god/milestone/{IDENT}")
    if history == "wrong_tree":
        remote["tree"] = "f" * 40
    remote["tip"] = {
        "tip": released, "unrelated": unrelated, "missing": "a" * 40,
    }.get(history, descendant)
    args["released_head"] = released if history == "stale_head" else remote["tip"]
    original_api = args["observer"]._api
    reads = 0
    comparisons = 0

    def api(argv):
        nonlocal reads, comparisons
        if argv[-1] == f"repos/{REPO}/compare/{released}...{descendant}":
            comparisons += 1
            bad = history == "wrong_compare" or (history == "moving_compare" and comparisons > 1)
            return {"status": "diverged" if bad else "ahead", "ahead_by": 1,
                    "behind_by": 1 if bad else 0, "base_commit": {"sha": released},
                    "merge_base_commit": {"sha": base if bad else released}}
        if argv[-1].endswith("/git/ref/heads/main"):
            reads += 1
            if history == "moving_tip" and reads > 1:
                remote["tip"] = unrelated
        return original_api(argv)

    args["observer"] = RoadmapReleaseObserver(api)
    before = state.snapshot()
    expected = frozenset({IDENT}) if history in {"tip", "descendant"} else frozenset()
    assert confirmed_roadmap_publications(**args) == expected
    assert state.snapshot() == before


def test_release_sync_observer_still_rejects_historical_tip(world):
    """Historical recognition must not loosen the current-tip queue-rebase contract."""
    from project_orchestrator.iron_god_post_merge_sync import PostMergeSyncError

    args, remote, _ = world
    repo = args["clone"]
    released = args["released_head"]
    tree = git(repo, "rev-parse", released + "^{tree}")
    remote["tip"] = git(repo, "commit-tree", tree, "-p", released, "-m", "later release")
    with pytest.raises(PostMergeSyncError, match="REMOTE_DEFAULT_BRANCH_MOVED"):
        args["observer"].observe(repo, args["state"].publication_job(IDENT), 12, ())


@pytest.mark.parametrize("durable_state", ["MERGED", "RELEASE_SYNCED"])
def test_final_discovery_cannot_hide_moving_release_tip(world, durable_state):
    from project_orchestrator.iron_god_roadmap_publication_evidence import RoadmapReleaseObserver

    args, remote, _ = world
    if durable_state == "RELEASE_SYNCED":
        args["state"].transition_publication(
            milestone_id=IDENT, expected_state="MERGED", next_state="RELEASE_SYNCED")
    exact = {
        "number": 12, "state": "closed", "draft": False,
        "merged_at": "2026-12-14T00:00:00Z",
        "head": {"repo": {"id": 42}, "ref": f"iron-god/publication/{IDENT}",
                 "sha": remote["head"]},
        "base": {"repo": {"id": 42}, "ref": "main"},
    }
    original_api = args["observer"]._api
    listings = 0

    def api(argv):
        nonlocal listings
        if argv[:5] == ["api", "--method", "GET", "--paginate", "--slurp"]:
            listings += 1
            if listings == 2:
                remote["tip"] = "f" * 40
            return [[exact]]
        return original_api(argv)

    args.update(observer=RoadmapReleaseObserver(api), pr_numbers=None)
    before = args["state"].snapshot()
    assert not confirmed_roadmap_publications(**args)
    assert listings == 2
    assert args["state"].snapshot() == before
