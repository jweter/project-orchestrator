"""Cross-component candidate proof; does not execute a worker."""
from dataclasses import replace
import subprocess

import pytest

from project_orchestrator.iron_god_ambiguity_detector import detect_ambiguity
from project_orchestrator.iron_god_capability_graph_parser import parse_capability_graph
from project_orchestrator.iron_god_dependency_resolution import resolve_dependencies
from project_orchestrator.iron_god_duplicate_suppression import suppress_duplicate_work
from project_orchestrator.iron_god_roadmap_parser import parse_roadmap
from project_orchestrator.iron_god_slice_decomposition import decompose_capability
from project_orchestrator.iron_god_slicespec_generator import (
    SliceSpecGenerationError, SliceSpecInputs, generate_slice_spec,
)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def test_roadmap_and_graph_to_git_checked_slice_contract(tmp_path):
    roadmap = parse_roadmap(
        "Phase 6 \u2014 Capability Compiler\n\nDeliverables\n\n"
        "IG-064 \u2014 dependency resolution\n\n"
        "IG-066 \u2014 SliceSpec generator\n\nExit criteria\n\n"
        "Generate a scoped contract.\n"
    )
    descriptions = dict(roadmap.phases[0].deliverables)
    graph = parse_capability_graph({
        "capabilities": [
            {"id": "IG-064", "capability": descriptions["IG-064"],
             "state": "VERIFIED_COMPLETE", "depends_on": [],
             "completion_evidence": ["dependency test"], "verification": "fixture-receipt"},
            {"id": "IG-066", "capability": descriptions["IG-066"],
             "state": "PLANNED", "depends_on": ["IG-064"],
             "completion_evidence": ["scoped contract test"]},
        ],
        "roadmap": ["IG-066"],
    })
    node = next(node for node in graph.nodes if node.capability_id == "IG-066")
    decomposition = decompose_capability(node)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Compiler fixture")
    git(repo, "config", "user.email", "compiler@example.invalid")
    git(repo, "commit", "--allow-empty", "-qm", "accepted base")
    base = git(repo, "rev-parse", "HEAD")
    inputs = SliceSpecInputs(
        repository="jweter/knowledge-engine-core", exact_baseline_sha=base,
        allowed_paths=("src/thing.py",), forbidden_paths=("src/other.py",),
        runner_requirements=("windows",), runtime_requirements=("python3.12",),
        resource_requirements=("cpu",), product_reality_requirements=("pr-check",),
        expected_artifacts=("src/thing.py",), risk_class="LOW",
        verification_policy="FULL_PREFLIGHT", estimated_conflict_scope=("src/thing.py",),
    )

    def compile_one():
        evidence = resolve_dependencies(
            repo, node.capability_id, node.depends_on,
            milestone_id_by_capability={"IG-064": "M-064"},
        )
        return generate_slice_spec("SLICE-1", decomposition,
                                   detect_ambiguity(decomposition, evidence), inputs)

    # A graph claim of completion alone cannot satisfy the Git gate.
    with pytest.raises(SliceSpecGenerationError):
        compile_one()
    git(repo, "update-ref", "refs/iron-god/milestone/M-064", base)
    before = git(repo, "show-ref")
    first = compile_one()
    assert first.exact_baseline_sha == base
    assert first.dependencies == ("IG-064",)
    assert first.acceptance_criteria == ("scoped contract test",)
    assert first.objective == descriptions["IG-066"]
    duplicate = replace(first, slice_id="SLICE-2")
    other = replace(first, slice_id="SLICE-3", objective="a distinct next increment")
    assert [r.status for r in suppress_duplicate_work((first, duplicate, other))] == [
        "KEPT", "SUPPRESSED", "DEFERRED",
    ]
    assert git(repo, "show-ref") == before
