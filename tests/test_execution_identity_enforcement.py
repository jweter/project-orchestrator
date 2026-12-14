import json
import pytest
from pathlib import Path
import scripts.autonomous_slice_builder as builder

def write_grant(tmp_path,runner="aider-ollama",runtime="laptop-actor"):
    p=tmp_path/"g.json"
    p.write_text(json.dumps({"schema_version":5,"grant_id":"g","execution_slice":{
      "runner_id":runner,"execution_runtime":runtime}}))
    return p

def test_v5_grant_execution_identity_is_read_exactly(tmp_path):
    p=write_grant(tmp_path)
    assert builder.grant_execution_identity(p)==("aider-ollama","laptop-actor")
    assert builder.execution_identity_matches(p,"aider-ollama","laptop-actor")
    assert not builder.execution_identity_matches(p,"aider-ollama","native-windows")

def test_pre_v5_or_missing_identity_fails_closed(tmp_path):
    p=tmp_path/"old.json"; p.write_text(json.dumps({"schema_version":4,"execution_slice":{}}))
    assert builder.grant_execution_identity(p) is None
    assert not builder.execution_identity_matches(p,"aider-ollama","native-windows")



def test_initial_lease_binding_rejects_substitution_and_omission(tmp_path):
    p = write_grant(tmp_path)
    grant = json.loads(p.read_text())
    grant["worker_id"] = "w"
    grant["execution_slice"].update({
        "runtime_lease_id": "parent", "resource_lease_ids": {"resource:ollama": "resource"}
    })
    p.write_text(json.dumps(grant))
    matches = builder.initial_lease_authority_matches
    assert matches(p, "w", "laptop-actor", "parent", {"resource:ollama": "resource"})
    assert not matches(p, "w", "laptop-actor", None, {})
    assert not matches(p, "w", "laptop-actor", "other", {"resource:ollama": "resource"})
    assert not matches(p, "w", "laptop-actor", "parent", {})
    assert not matches(p, "w", "laptop-actor", "parent", {"resource:ollama": "replacement"})
    assert not matches(p, "other", "laptop-actor", "parent", {"resource:ollama": "resource"})
    assert not matches(p, "w", "native-windows", "parent", {"resource:ollama": "resource"})


def test_builder_rejects_unbound_grant_before_execution(tmp_path, monkeypatch):
    import sys

    p = write_grant(tmp_path)
    state = tmp_path / "builder.json"
    monkeypatch.setattr(builder, "build_once", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("unbound grant reached execution")))
    monkeypatch.setattr(sys, "argv", ["builder", "--workspace-root", str(tmp_path),
        "--state", str(state), "--execution-grant", str(p),
        "--runner-id", "aider-ollama", "--runtime-id", "laptop-actor"])
    assert builder.main() == 1
    assert json.loads(state.read_text())["status"] == "EXECUTION_LEASE_AUTHORITY_MISMATCH"

@pytest.mark.parametrize("version", [True, 5.0, "5", None, 4, 6, [], {}])
def test_unrecognized_or_malformed_schema_is_not_authority(tmp_path, version):
    p = write_grant(tmp_path)
    grant = json.loads(p.read_text())
    grant["schema_version"] = version
    p.write_text(json.dumps(grant))
    assert builder.grant_execution_identity(p) is None
    assert not builder.execution_identity_matches(p, "aider-ollama", "laptop-actor")


@pytest.mark.parametrize("runner,runtime", [
    (" ", "laptop-actor"), ("aider-ollama", " "), (" aider-ollama", "laptop-actor"),
    ("aider-ollama", "laptop-actor\x00"), (None, "laptop-actor"), ([], "laptop-actor"),
])
def test_malformed_identity_never_matches_even_identical_arguments(tmp_path, runner, runtime):
    p = write_grant(tmp_path, runner, runtime)
    assert builder.grant_execution_identity(p) is None
    assert not builder.execution_identity_matches(p, runner, runtime)


def test_duplicate_runner_fields_are_not_resolved_by_json_order(tmp_path):
    p = tmp_path / "ambiguous.json"
    p.write_text('{"schema_version":5,"execution_slice":{"runner_id":"claude-code",'
                 '"runner_id":"aider-ollama","execution_runtime":"laptop-actor"}}')
    assert builder.grant_execution_identity(p) is None


def test_top_level_runner_runtime_cannot_disagree_with_slice_authority(tmp_path):
    p = write_grant(tmp_path)
    grant = json.loads(p.read_text())
    grant["runner_id"] = "claude-code"
    p.write_text(json.dumps(grant))
    assert builder.grant_execution_identity(p) is None
    grant["runner_id"] = "aider-ollama"
    grant["execution_runtime"] = "native-windows"
    p.write_text(json.dumps(grant))
    assert builder.grant_execution_identity(p) is None
    grant["execution_runtime"] = "laptop-actor"
    p.write_text(json.dumps(grant))
    assert builder.execution_identity_matches(p, "aider-ollama", "laptop-actor")
