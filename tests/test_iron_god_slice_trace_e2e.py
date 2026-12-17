"""Q1: exercise real candidate primitives with fakes only at external edges."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from project_orchestrator import iron_god_backlog as backlog
from project_orchestrator import iron_god_calibration as calibration
from project_orchestrator import iron_god_roadmap_refill as refill
from project_orchestrator.iron_god_acceptance import accept_candidate
from project_orchestrator.iron_god_conflict_aware_scheduling import (
    SELECTED,
    schedule_conflict_aware,
)
from project_orchestrator.iron_god_conflict_detector import footprint
from project_orchestrator.iron_god_publication_job import validate_publication_job
from project_orchestrator.iron_god_publication_state_machine import (
    IllegalTransitionError,
    transition,
)
from project_orchestrator.iron_god_refs import get_accepted_baseline
from project_orchestrator.iron_god_verification_receipt import GateResult, build_receipt

REPOSITORY = "jweter/knowledge-engine-core"
LOCAL_ID = REPOSITORY.split("/")[-1]
SOURCE = "engineering/capability-graph.json"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def graph() -> dict:
    return {
        "schema_version": 1, "repository": REPOSITORY, "roadmap": ["cap-cache"],
        "capabilities": [{
            "id": "cap-cache", "capability": "Bound cache", "state": "PLANNED",
            "depends_on": [], "completion_evidence": ["cache regression passes"],
            "slices": [
                {"id": "s1", "state": "PLANNED", "capability_level": 2,
                 "objective": "Bound cache by entry count", "acceptance": ["limit is enforced"],
                 "allowed_paths": ["pkg/**", "tests/**"], "forbidden_paths": ["pkg/secret/**"]},
                {"id": "s2", "state": "PLANNED", "capability_level": 2,
                 "objective": "Report the number of evictions", "acceptance": ["count is reported"],
                 "depends_on": ["s1"], "allowed_paths": ["pkg/**", "tests/**"]},
            ],
        }],
    }


@pytest.mark.parametrize("green", [True, False], ids=["green", "red"])
def test_roadmap_candidate_trace(tmp_path: Path, green: bool) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / "pkg").mkdir()
    (repo / "pkg/core.py").write_text("def one():\n    return 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "baseline")
    base = git(repo, "rev-parse", "HEAD")
    payload = graph()
    derived = refill.derive(REPOSITORY, base, payload, SOURCE, items=[], state={})
    (request,) = derived["requests"]
    assert request["slice"] == "s1" and request["exact_head"] == base
    assert request["allowed_paths"] == ["pkg/**", "tests/**"]
    # Fake only measured hardware evidence; route uses the production policy.
    profile = {"schema_version": 1, "ladder_version": calibration.LADDER_VERSION,
               "model": calibration.DEFAULT_MODEL, "hardware": calibration.hardware_fingerprint(),
               "max_passing_level": 2, "levels": {}}
    request["route"] = refill.route(request, profile=profile, max_level=2)
    assert request["route"]["builder"] == refill.LOCAL
    # Simulated planner output, admitted through the real validation contract.
    test_source = "from pkg.core import one\n\ndef test_empty():\n    assert one() == 0\n"
    draft = {
        "id": request["id"], "repository": REPOSITORY, "title": "Bound the cache",
        "roadmap_ref": request["roadmap_ref"], "addresses": "cap-cache entry-count bound",
        "why": "unbounded cache grows without limit", "consumer": "retrieval loop calls one()",
        "objective": "Make one return a bounded entry count", "interfaces": ["pkg/core.py"],
        "depends_on": [], "acceptance_criteria": ["limit is enforced"],
        "tests": ["tests/test_core.py"], "level": 2, "complexity": "low",
        "verification": "preflight", "definition_of_done": "merged with green CI",
        "approved_base": base,
        "direct": {"module_path": "pkg/core.py", "targets": ["one"],
                   "direction": "return zero for an empty cache", "test_path": "tests/test_core.py",
                   "test_source": test_source},
    }
    assert refill.draft_problems(
        draft, request, items=[], reserved=set(), head=base,
        changed_since=lambda _a, _b: set(), max_level=2,
    ) == []
    item = refill.stamp(draft, request, SOURCE)
    assert backlog.next_item([item], {}, REPOSITORY, max_level=2) == item
    (decision,) = schedule_conflict_aware(
        [footprint(item["id"], backlog.edit_files(item))], available_slots=1,
    )
    assert decision.status == SELECTED and decision.slice_id == request["id"]

    # Simulated builder writes only the allowed files, in a disposable Git repo.
    (repo / "tests").mkdir()
    (repo / "tests/test_core.py").write_text(test_source, encoding="utf-8")

    def run_fixture_test():
        return subprocess.run(
            [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_core.py"],
            cwd=repo, capture_output=True, text=True, timeout=60,
        )

    red = run_fixture_test()
    assert red.returncode == 1 and "assert 1 == 0" in red.stdout, red.stdout + red.stderr
    (repo / "pkg/core.py").write_text("def one():\n    return 0\n", encoding="utf-8")
    passed = run_fixture_test()
    assert passed.returncode == 0, passed.stdout + passed.stderr
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "candidate")
    head = git(repo, "rev-parse", "HEAD")
    receipt = build_receipt(head, LOCAL_ID, (
        GateResult("lint", 0, False, False), GateResult("tests", passed.returncode, False, False),
    ))
    accepted = accept_candidate(repo, LOCAL_ID, receipt, expected_parent_sha=None,
                                milestone_id=item["id"])
    assert accepted.accepted_sha == head == get_accepted_baseline(repo, LOCAL_ID)
    job = validate_publication_job({
        "publication_id": item["id"], "repository": LOCAL_ID, "milestone_id": accepted.milestone_id,
        "accepted_sha": accepted.accepted_sha, "parent_accepted_sha": None, "github_base_sha": base,
        "verification_receipt_ref": "fixture-receipt", "product_reality_receipt_ref": None,
        "required_ci": ["test"], "required_review_policy": "one-approval",
        "publication_branch": "iron-god/q1-fixture", "current_state": "READY_TO_PUBLISH",
    })
    for state in ("PUSHING", "BRANCH_PUBLISHED", "PR_OPEN", "CI_PENDING"):
        job = transition(job, state)
    # Simulated GitHub events; no actual network, PR, execution grant or provider.
    job = transition(job, "REVIEW_PENDING" if green else "CI_FAILED")
    if green:
        job = transition(transition(job, "MERGE_READY"), "MERGED")
    else:
        with pytest.raises(IllegalTransitionError):
            transition(job, "MERGED")
    delivered = frozenset({request["id"]}) if job.current_state == "MERGED" else frozenset()
    next_result = refill.derive(REPOSITORY, head, payload, SOURCE, items=[item], state={},
                                external_done=delivered)
    if green:
        (next_request,) = next_result["requests"]
        assert next_request["slice"] == "s2" and next_request["exact_head"] == head
        assert next_request["id"] != request["id"]
    else:
        assert not next_result["requests"]


class DurablePublicationRefillGap(AssertionError):
    """Only the observed missing durable-to-backlog bridge."""


@pytest.mark.parametrize("binding", [
    pytest.param("unbound", marks=pytest.mark.xfail(
        strict=True, raises=DurablePublicationRefillGap,
        reason="Q1-TRACE-001: direct refill without durable store remains unbound")),
    "verified", "wrong_tree", "wrong_head", "unadmitted", "missing_authorization",
    "caller_verified", "caller_wrong_head", "supervisor_verified", "supervisor_wrong_head",
])
def test_durable_publication_reaches_roadmap_refill(tmp_path: Path, binding: str, monkeypatch) -> None:
    """Probe the durable publication-to-legacy-refill boundary, not a fake done set."""
    import json

    from project_orchestrator.local_acceptance import (
        commit_or_recover_prepared_acceptance,
        prepare_verified_acceptance,
    )
    from project_orchestrator.local_first_state import LocalFirstState
    from project_orchestrator.local_git_refs import LocalGitRefs
    from project_orchestrator.local_verification import VerificationPolicy
    from test_iron_god_roadmap_refill import good_draft, product, run_refill
    from tests.owner_authority import grant_owner_authority

    payload = graph()
    clone, base = product(tmp_path, REPOSITORY, payload)
    git(clone, "config", "core.autocrlf", "false")
    git(clone, "remote", "add", "origin", f"https://github.com/{REPOSITORY}.git")
    lane = tmp_path / "lane"
    (ident,) = run_refill(tmp_path, REPOSITORY, clone, base)["requests"]
    request = json.loads((lane / refill.REQUESTS / f"{ident}.json").read_text("utf-8"))
    drafts = lane / refill.DRAFTS
    drafts.mkdir()
    (drafts / f"{ident}.json").write_text(json.dumps(good_draft(request, base=base)), encoding="utf-8")
    assert run_refill(tmp_path, REPOSITORY, clone, base)["admitted"] == [ident]
    (item,) = refill.admitted_items(lane)

    owner = tmp_path / "fixture-owner"
    owner.mkdir()
    grant_owner_authority(owner)
    refs = LocalGitRefs(clone, owner_state_root=owner)
    refs.bootstrap_accepted(base)
    (clone / "pkg/core.py").write_text("def one():\n    return 0\n", encoding="utf-8")
    git(clone, "add", "pkg/core.py")
    git(clone, "commit", "-qm", "candidate")
    head = git(clone, "rev-parse", "HEAD")
    evidence = tmp_path / "preflight.json"
    evidence.write_text(json.dumps({
        "schema_version": 3, "repository": REPOSITORY, "head_sha": head,
        "mode": "FULL", "status": "GREEN", "active_check": None,
        "results": [{"name": name, "returncode": 0, "timed_out": False, "interrupted": False}
                    for name in ("format", "tests")],
    }), encoding="utf-8")
    from project_orchestrator import iron_god_local_first_binding as canonical_binding

    state_root = tmp_path / "flow-state"
    store = LocalFirstState(canonical_binding.canonical_state_db(state_root)
                            if binding.startswith("supervisor_") else tmp_path / "trace.sqlite")
    policy = VerificationPolicy(repository=REPOSITORY, required_checks=("format", "tests"),
                                product_reality_required=False)
    prepare_verified_acceptance(repo=clone, state=store, refs=refs, milestone_id=ident,
                                accepted_base_sha=base, target_sha=head, evidence_path=evidence, policy=policy)
    commit_or_recover_prepared_acceptance(repo=clone, state=store, refs=refs, milestone_id=ident,
                                         evidence_path=evidence, policy=policy)
    milestone = store.snapshot()["milestones"][0]
    assert milestone["milestone_id"] == ident and milestone["accepted_sha"] == head
    job = validate_publication_job({
        "publication_id": ident, "repository": REPOSITORY, "milestone_id": ident,
        "accepted_sha": head, "parent_accepted_sha": base, "github_base_sha": base,
        "verification_receipt_ref": milestone["verification_sha256"], "product_reality_receipt_ref": None,
        "required_ci": ["test", "full-preflight"], "required_review_policy": "one-approval",
        "publication_branch": "iron-god/publication/" + ident, "current_state": "READY_TO_PUBLISH",
    })
    assert store.bind_publication_contract(job)
    # Simulate external GitHub events at the durable transition API.
    stages = ("READY", "PUSHING", "PR_OPEN", "CI_PENDING", "REVIEW_PENDING", "MERGE_READY", "MERGED")
    for previous, target in zip(stages, stages[1:]):
        store.transition_publication(milestone_id=ident, expected_state=previous, next_state=target)
    assert LocalFirstState(store.path).publication_job(ident).current_state == "MERGED"
    # Synthetic authenticated remote reads, real squash object and protected ref.
    from project_orchestrator.iron_god_roadmap_publication_evidence import RoadmapReleaseObserver

    tree = git(clone, "rev-parse", head + "^{tree}")
    released = git(clone, "commit-tree", tree, "-p", base, "-m", "squash")
    assert released != head
    root = f"repos/{REPOSITORY}"
    row = {"number": 12, "state": "closed", "draft": False, "merged": True,
           "merged_at": "2026-12-14T00:00:00Z", "merge_commit_sha": released,
           "head": {"repo": {"id": 42}, "ref": job.publication_branch, "sha": head},
           "base": {"repo": {"id": 42}, "ref": "main"}}
    calls = []

    def api(argv):
        assert argv[:3] == ["api", "--method", "GET"]
        endpoint = argv[-1]
        calls.append(endpoint)
        if endpoint == root:
            return {"full_name": REPOSITORY, "id": 42, "default_branch": "main"}
        if endpoint.startswith(root + "/pulls?"):
            assert argv[3:5] == ["--paginate", "--slurp"]
            return [[row]]
        if endpoint == root + "/pulls/12":
            return row
        if endpoint == root + "/commits/" + released:
            return {"sha": released, "parents": [{"sha": base}],
                    "commit": {"tree": {"sha": "f" * 40 if binding == "wrong_tree" else tree}}}
        if endpoint == root + "/git/ref/heads/main":
            return {"ref": "refs/heads/main", "object": {"type": "commit",
                    "sha": base if binding in {"wrong_head", "caller_wrong_head", "supervisor_wrong_head"} else released}}
        raise AssertionError(endpoint)

    before = store.snapshot()
    kw = {} if binding == "unbound" else {
        "publication_state": LocalFirstState(store.path),
        "publication_observer": RoadmapReleaseObserver(api),
    }
    # No fabricated backlog MERGED record or external_done.
    if binding == "missing_authorization":
        # The existing backlog validator accepts a missing optional provenance
        # field; it must not turn into publication completion or crash refill.
        saved = refill.load_store(lane)
        del saved["items"][0]["authorization"]["capability"]
        refill.store_path(lane).write_text(json.dumps(saved), encoding="utf-8")
        item = saved["items"][0]
    if binding.startswith(("caller_", "supervisor_")):
        from types import SimpleNamespace
        from project_orchestrator import iron_god_product_lane as pl

        fixture_lane = SimpleNamespace(root=lane, state_root=state_root)
        for name in ("clean_finished_worktrees", "harvest_existing_planning_jobs",
                     "hand_to_capable_builder", "build_native_requests", "build_godot_requests",
                     "admit_capable_requests"):
            monkeypatch.setattr(pl, name, lambda *args, **kwargs: None)
        monkeypatch.setattr(pl.working_memory, "record", lambda *args, **kwargs: None)
        monkeypatch.setattr(refill, "due", lambda *args, **kwargs: True)
        # A later admitted repair is the same roadmap slice, not another
        # independent task or a second publication grant.
        import copy
        saved = refill.load_store(lane)
        repair = copy.deepcopy(item)
        repair["id"] += "-r2"
        saved["items"].append(repair)
        refill.store_path(lane).write_text(json.dumps(saved), encoding="utf-8")
        original_items = refill.admitted_items(lane)
        assert len(original_items) == 2
        assert refill.publication_replay_holds(lane, original_items, kw["publication_state"]) == {
            ident, repair["id"]}
        legacy = backlog.load_state(lane)
        assert backlog.next_item(original_items, legacy, REPOSITORY, max_level=2) == item
        def project(**binding_kwargs):
            return pl.refill_from_roadmaps(
                fixture_lane, [REPOSITORY], set(), [], legacy, 2,
                lambda *_: (clone, released), lambda *_: [], **binding_kwargs)

        if binding.startswith("supervisor_"):
            from project_orchestrator import iron_god_canon_lane, supervisor_runtime

            # Keep the real supervisor binding and refill projection. Substitute
            # only the transport and the dispatch-capable portion of the lane.
            monkeypatch.setattr(canonical_binding, "RoadmapReleaseObserver",
                                lambda: RoadmapReleaseObserver(api))
            monkeypatch.setattr(iron_god_canon_lane, "load_policy", lambda _: {})
            monkeypatch.setattr(iron_god_canon_lane, "advance_commissioning_lane",
                                lambda *a, **k: {"status": "IDLE_NO_READY_SLICE"})
            projections = []

            def product_boundary(root, repo_root, **kwargs):
                assert root == state_root and repo_root == clone
                assert kwargs["publication_state"].path == store.path
                projections.append(project(publication_state=kwargs["publication_state"],
                                           publication_observer=kwargs["publication_observer"]))
                return {}

            monkeypatch.setattr(pl, "advance_product_lane", product_boundary)
            supervisor_runtime.commissioning_products(
                state_root, clone, [], supervisor={}, release_sha=released)
            projected, = projections
            status = json.loads((state_root / canonical_binding.STATUS_FILE).read_text("utf-8"))
            assert status["status"] == canonical_binding.BOUND
            assert status["authority"] == "READ_ONLY_EVIDENCE_NO_EXECUTION_RIGHT"
        else:
            projected = project(**kw)
        assert calls
        assert backlog.next_item(projected, legacy, REPOSITORY, max_level=2) is None
        expected = refill.item_id(REPOSITORY, "cap-cache", "s2")
        verified = binding in {"caller_verified", "supervisor_verified"}
        assert (lane / refill.REQUESTS / (expected + ".json")).exists() == verified
        assert [x["id"] for x in projected if x["status"] == "done"] == (
            [ident] if verified else [])
        assert refill.admitted_items(lane) == original_items
        assert backlog.load_state(lane) == legacy
        assert store.snapshot() == before
        return
    result = run_refill(tmp_path, REPOSITORY, clone, released,
                        items=[] if binding == "unadmitted" else [item],
                        state=backlog.load_state(lane), **kw)
    assert store.snapshot() == before
    expected = refill.item_id(REPOSITORY, "cap-cache", "s2")
    if binding in {"wrong_tree", "wrong_head"}:
        assert calls and result["durable_publication_done"] == []
        assert expected not in result["requests"]
        return
    if binding in {"unadmitted", "missing_authorization"}:
        assert not calls and result["durable_publication_done"] == []
        assert expected not in result["requests"]
        return
    if binding == "verified":
        assert calls and result["durable_publication_done"] == [ident]
        assert result["requests"] == [expected]
        return
    if not result["requests"] and any(
        row.get("id") == ident and row.get("reason") == "PENDING"
        for row in result["skipped"]
    ):
        raise DurablePublicationRefillGap(f"Q1-TRACE-001: {ident} still PENDING after durable merge")
    assert expected in result["requests"], result
