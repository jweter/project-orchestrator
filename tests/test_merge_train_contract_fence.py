"""Shared contract reservation tests use the actual existing grant ledger."""
import json

import pytest

from project_orchestrator.grant_issuance import conflicting_nonterminal_grant, reserve_execution_grant
from project_orchestrator.planning_dispatch import slice_paths_conflict
from project_orchestrator.iron_god_conflict_detector import shared_contracts_conflict


def task(repo, contracts=None):
    result = {"repository": repo, "exact_head": "a" * 40,
              "slice_id": repo, "capability_id": repo, "allowed_paths": ["src/file.py"]}
    if contracts is not None:
        result["shared_contracts"] = contracts
    return result


def reserve(root, identity, slice_):
    repo = slice_["repository"]
    grant = {"grant_id": identity, "products": {"product": {"repositories": {repo: "a" * 40}}},
             "execution_slice": slice_}
    return reserve_execution_grant(root, grant, repo, "a" * 40, slice_,
                                   "aider-ollama", "native-windows", None,
                                   {}, slice_paths_conflict)


def test_cross_repo_contract_conflict_is_fenced_in_ledger(tmp_path):
    a = task("jweter/knowledge-engine-core", ["api-v1"])
    b = task("jweter/knowledge-engine-web", ["API-V1"])
    reserve(tmp_path, "first", a)
    before = (tmp_path / "hands-off-grant-lifecycle.json").read_bytes()
    assert conflicting_nonterminal_grant(tmp_path, b["repository"], b, slice_paths_conflict)["grant_id"] == "first"
    with pytest.raises(RuntimeError, match="EXECUTION_SLICE_ALREADY_OWNED"):
        reserve(tmp_path, "second", b)
    assert (tmp_path / "hands-off-grant-lifecycle.json").read_bytes() == before
    assert not (tmp_path / "hands-off-execution-grants" / "second.json").exists()


def test_independent_explicit_contracts_can_reserve(tmp_path):
    a = task("jweter/knowledge-engine-core", ["api-v1"])
    b = task("jweter/knowledge-engine-web", ["ui-v1"])
    reserve(tmp_path, "first", a)
    assert conflicting_nonterminal_grant(tmp_path, b["repository"], b, slice_paths_conflict) is None
    assert reserve(tmp_path, "second", b).exists()


def test_unknown_contract_does_not_prove_independence(tmp_path):
    a = task("jweter/knowledge-engine-core", ["api-v1"])
    b = task("jweter/knowledge-engine-web")
    reserve(tmp_path, "first", a)
    with pytest.raises(RuntimeError, match="EXECUTION_SLICE_ALREADY_OWNED"):
        reserve(tmp_path, "second", b)
    assert shared_contracts_conflict(b, a)
    assert not shared_contracts_conflict(b, task("jweter/other"))


def test_terminal_grant_does_not_hold_contract(tmp_path):
    a = task("jweter/knowledge-engine-core", ["api-v1"])
    b = task("jweter/knowledge-engine-web", ["api-v1"])
    reserve(tmp_path, "first", a)
    path = tmp_path / "hands-off-grant-lifecycle.json"
    ledger = json.loads(path.read_text())
    ledger["grants"]["first"]["state"] = "COMPLETED"
    path.write_text(json.dumps(ledger))
    assert reserve(tmp_path, "second", b).exists()


def test_windows_path_case_alias_conflicts():
    assert slice_paths_conflict({"allowed_paths": ["SRC/Physics/"]},
                                {"allowed_paths": ["src/physics/body.cpp"]})


@pytest.mark.parametrize("raw", ["api", [None], [" api"], {}])
def test_malformed_contract_is_not_independence(raw):
    assert shared_contracts_conflict({"shared_contracts": raw}, {"shared_contracts": []})


def test_pending_transport_workspace_is_reserved_at_final_fence(tmp_path):
    a = task("jweter/repo", [])
    b = {**a, "allowed_paths": ["different.py"]}
    reserve(tmp_path, "first", a)
    path = tmp_path / "hands-off-grant-lifecycle.json"
    ledger = json.loads(path.read_text())
    ledger["grants"]["first"].update(state="ABANDONED", recovery_state="PENDING", workspace_path="owned")
    path.write_text(json.dumps(ledger))
    with pytest.raises(RuntimeError, match="EXECUTION_SLICE_ALREADY_OWNED"):
        reserve(tmp_path, "second", b)


def test_invalid_contract_cannot_reserve_empty_ledger(tmp_path):
    with pytest.raises(RuntimeError, match="INVALID_SHARED_CONTRACT_DECLARATION"):
        reserve(tmp_path, "first", task("jweter/repo", "bad"))
    assert not (tmp_path / "hands-off-execution-grants" / "first.json").exists()


def test_running_contract_remains_reserved(tmp_path):
    a = task("jweter/knowledge-engine-core", ["api"])
    b = task("jweter/knowledge-engine-web", ["api"])
    reserve(tmp_path, "first", a)
    path = tmp_path / "hands-off-grant-lifecycle.json"
    ledger = json.loads(path.read_text())
    ledger["grants"]["first"]["state"] = "RUNNING"
    path.write_text(json.dumps(ledger))
    with pytest.raises(RuntimeError, match="EXECUTION_SLICE_ALREADY_OWNED"):
        reserve(tmp_path, "second", b)

@pytest.mark.parametrize("left,right,expected", [
    ("src/**", "src/parser.py", True),
    ("SRC/Physics/*", "src/physics/body.cpp", True),
    ("src/ui/**", "src/parser/**", False),
    ("src/a.py", "src/b.py", False),
    ("src/a", "src/ab", False),
    ("**/*.py", "tests/test_a.py", True),
    ("src/../tests", "tests/a.py", True),
    ("C:/src", "src/a.py", True),
    ("src//a", "other/b.py", True),
    ("src/a.", "src/a", True),
])
def test_scope_overlap_uses_shared_conservative_windows_prefixes(left, right, expected):
    a, b = {"allowed_paths": [left]}, {"allowed_paths": [right]}
    assert slice_paths_conflict(a, b) is expected
    assert slice_paths_conflict(b, a) is expected


def test_glob_scope_conflict_fenced_at_actual_grant_boundary(tmp_path):
    a = {**task("jweter/repo"), "allowed_paths": ["src/**"]}
    b = {**a, "slice_id": "second", "allowed_paths": ["src/parser.py"]}
    c = {**a, "slice_id": "third", "allowed_paths": ["tests/**"]}
    reserve(tmp_path, "first", a)
    with pytest.raises(RuntimeError, match="EXECUTION_SLICE_ALREADY_OWNED"):
        reserve(tmp_path, "second", b)
    assert reserve(tmp_path, "third", c).exists()
