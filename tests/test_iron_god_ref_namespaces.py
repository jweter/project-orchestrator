"""Protected-ref namespaces must not collide: Git cannot hold a ref and a ref directory of the same name (#597).

The product lane anchors each verified packet at ``refs/iron-god/accepted/<packet-id>``; ``LocalGitRefs`` keeps one
cumulative baseline at ``refs/iron-god/accepted``. They never share a repository today, which is the only reason
nothing breaks. See docs/IRON_GOD_597_INTEGRATION_PROPOSAL_2026-11-01.md section 2.1.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from project_orchestrator import iron_god_candidate_refs, iron_god_milestone_refs, local_git_refs

SRC = Path(local_git_refs.__file__).parent
ZERO = "0" * 40


def lane_anchor_template() -> str:
    """The lane's per-packet ref prefix, read from its source so a rename there is noticed."""
    text = (SRC / "iron_god_product_lane.py").read_text(encoding="utf-8")
    match = re.search(r'ref = f"(refs/iron-god/[a-z_/-]+)/\{', text)
    assert match, "the lane's accepted-ref pattern was not found; update this test with the lane"
    return match.group(1)


def cumulative_baseline_ref() -> str:
    return local_git_refs.BASELINE_REF


def all_ref_names() -> dict[str, str]:
    text = (SRC / "iron_god_product_lane.py").read_text(encoding="utf-8")
    checkpoint = re.search(r'"ref": f"(refs/iron-god/[a-z_/-]+)/\{', text)
    assert checkpoint and checkpoint.group(1) == "refs/iron-god/checkpoints"
    names = {f"{lane_anchor_template()}/<packet-id>": "product lane anchor",
             f"{checkpoint.group(1)}/<packet-id>": "incomplete checkpoint anchor",
             cumulative_baseline_ref(): "LocalGitRefs cumulative baseline",
             f"{iron_god_candidate_refs.REF_PREFIX}/<slice-id>": "candidate anchor",
             f"{iron_god_milestone_refs.REF_PREFIX}/<milestone-id>": "milestone anchor"}
    for kind in sorted(local_git_refs._KINDS):
        names.setdefault(f"refs/iron-god/{kind}/<id>", f"LocalGitRefs {kind} anchor")
    return names


def directory_of(name: str) -> str:
    return name.rsplit("/", 1)[0] if name.endswith(">") else name


def test_the_scan_finds_the_names_it_is_meant_to_compare() -> None:
    assert lane_anchor_template() == "refs/iron-god/accepted"
    assert cumulative_baseline_ref() == "refs/iron-god/baseline/accepted"


def test_no_ref_name_is_a_directory_of_another() -> None:
    names = all_ref_names()
    ref_files = [name for name in names if not name.endswith(">")]  # concrete single refs
    ref_dirs = {directory_of(name) for name in names if name.endswith(">")}
    collisions = sorted(f"{names[f]} ({f}) is also the directory of {d}/<id>" for f in ref_files for d in ref_dirs if f == d)

    assert collisions == []


def run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)


@pytest.mark.parametrize("first,second", [
    ("refs/iron-god/accepted/product-x-1", "refs/iron-god/accepted"),
    ("refs/iron-god/accepted", "refs/iron-god/accepted/product-x-1"),
])
def test_git_refuses_the_two_accepted_conventions_in_one_repository(tmp_path: Path, first: str, second: str) -> None:
    repo = tmp_path / "r"
    run_git(tmp_path, "init", "-q", "-b", "main", str(repo))
    commit = run_git(repo, "-c", "user.email=a@b", "-c", "user.name=x", "commit", "-q", "--allow-empty", "-m", "c")
    assert commit.returncode == 0
    sha = run_git(repo, "rev-parse", "HEAD").stdout.strip()
    assert run_git(repo, "update-ref", first, sha).returncode == 0

    refused = run_git(repo, "update-ref", second, sha)

    assert refused.returncode != 0 and "exists; cannot create" in refused.stderr


def test_nothing_writes_the_legacy_baseline_name() -> None:
    """The legacy name is read-only history; a write to it would bring the collision back."""
    import ast

    tree = ast.parse((SRC / "local_git_refs.py").read_text(encoding="utf-8"))
    targets = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "_run"
                and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "update-ref"):
            targets.append(" ".join(ast.unparse(arg) for arg in node.args[1:]))
    assert targets, "no update-ref calls found; this check must keep looking at the real writes"
    assert not any("LEGACY_BASELINE_REF" in call or "refs/iron-god/accepted" in call for call in targets), targets
    assert any("BASELINE_REF" in call for call in targets)  # the new name is the one written
