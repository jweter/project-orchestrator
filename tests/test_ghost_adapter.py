import io
from pathlib import Path
import pytest
from project_orchestrator.ghost_adapter import build_argv, validate_result
from project_orchestrator.runner_registry import default_runner_registry

def test_command_is_local_and_never_auto_approves(tmp_path):
    exe = tmp_path / "ghost.exe"
    assert build_argv(exe, "qwen3:8b", "fix test") == [
        str(exe), "--mode", "auto", "--json", "--model", "ollama:qwen3:8b", "fix test"]
    for model in ("anthropic:claude", "", "--yes", "qwen3;bad"):
        with pytest.raises(ValueError):
            build_argv(exe, model, "fix test")
    with pytest.raises(ValueError):
        build_argv(exe, "qwen3:8b", "--yes")

def test_terminal_event_required():
    good = b'{"session":"s","kind":"started"}\n{"session":"s","kind":"ended","ok":true}\n'
    assert validate_result(io.BytesIO(good), 0) == "s"
    for data, rc in [(good,1),(good.splitlines()[0],0),(good.replace(b"true",b"false"),0),
                     (good.replace(b'"session":"s","kind":"ended"',b'"session":"x","kind":"ended"'),0),
                     (b"x"*65537,0),(good+b"{}\n",0)]:
        with pytest.raises(ValueError):
            validate_result(io.BytesIO(data),rc)

def test_ghost_not_selectable():
    with pytest.raises(RuntimeError,match="NO_ELIGIBLE_RUNNER"):
        default_runner_registry(probe_external=False).select({"ghost"})

def test_direct_dispatch_is_blocked(tmp_path):
    from scripts.autonomous_slice_builder import run_builder
    with pytest.raises(RuntimeError,match="GHOST_ACTIVATION_GATES_UNVERIFIED"):
        run_builder(tmp_path,"fix test","ghost-ollama")

def test_permission_request_is_not_success():
    data = b'{"session":"s","kind":"started"}\n{"session":"s","kind":"ask"}\n{"session":"s","kind":"ended","ok":true}\n'
    with pytest.raises(ValueError,match="permission"):
        validate_result(io.BytesIO(data),0)

def test_supervised_fixture_uses_exact_environment(tmp_path, monkeypatch):
    import sys
    from project_orchestrator.execution_runtime import NativeWindowsRuntime, RuntimeRequest
    monkeypatch.setenv("IRON_GOD_TEST_SECRET", "not-for-child")
    request = RuntimeRequest((sys.executable, "-c",
        "import os; print(os.getenv('IRON_GOD_TEST_SECRET','absent'))"),
        tmp_path, {"SystemRoot": __import__("os").environ.get("SystemRoot","")}, 10,
        inherit_env=False, max_output_bytes=4096)
    result = NativeWindowsRuntime().execute_supervised(request, lambda: None, interval=.05)
    assert result.stdout.strip() == "absent"

def test_supervised_fixture_rejects_excess_output(tmp_path):
    import sys
    from project_orchestrator.execution_runtime import NativeWindowsRuntime, RuntimeRequest
    request = RuntimeRequest((sys.executable, "-c", "print('x'*10000)"),
        tmp_path, timeout_seconds=10, max_output_bytes=4096)
    with pytest.raises(RuntimeError, match="EXECUTION_OUTPUT_LIMIT"):
        NativeWindowsRuntime().execute_supervised(request, lambda: None, interval=.05)

def test_simulated_ghost_supervised_completion(tmp_path):
    import sys
    from project_orchestrator.execution_runtime import NativeWindowsRuntime, RuntimeRequest
    script = "import json; print(json.dumps(dict(session='fixture',kind='started'))); print(json.dumps(dict(session='fixture',kind='ended',ok=True)))"
    request = RuntimeRequest((sys.executable,"-c",script),tmp_path,
        {"SystemRoot": __import__("os").environ.get("SystemRoot","")},10,
        inherit_env=False,max_output_bytes=4096)
    result = NativeWindowsRuntime().execute_supervised(request,lambda: None,interval=.05)
    assert validate_result(io.BytesIO(result.stdout.encode()),result.returncode) == "fixture"

def test_supervised_revocation_prevents_launch(tmp_path):
    import sys
    from project_orchestrator.execution_runtime import NativeWindowsRuntime, RuntimeRequest
    marker = tmp_path / "started"
    request = RuntimeRequest((sys.executable,"-c",f"open({str(marker)!r},'w').close()"),tmp_path,timeout_seconds=10)
    def denied():
        raise RuntimeError("owner revoked")
    with pytest.raises(RuntimeError,match="owner revoked"):
        NativeWindowsRuntime().execute_supervised(request,denied,interval=.05)
    assert not marker.exists()

def test_ollama_lease_rechecks_authority_and_releases(tmp_path, monkeypatch):
    from scripts import autonomous_slice_builder as builder
    lock = tmp_path / "ollama"
    monkeypatch.setenv("EXPONENTIAL_OLLAMA_LOCK_DIR", str(lock))
    with pytest.raises(RuntimeError, match="revoked"):
        with builder.ollama_builder_lease(lambda: None):
            assert lock.is_dir()
            raise RuntimeError("revoked")
    assert not lock.exists()

def test_ollama_lease_denied_before_acquisition(tmp_path, monkeypatch):
    from scripts import autonomous_slice_builder as builder
    lock = tmp_path / "ollama"
    monkeypatch.setenv("EXPONENTIAL_OLLAMA_LOCK_DIR", str(lock))
    def denied():
        raise RuntimeError("revoked")
    with pytest.raises(RuntimeError, match="revoked"):
        with builder.ollama_builder_lease(denied):
            pytest.fail("unauthorized lease")
    assert not lock.exists()

def test_ollama_lease_revocation_after_acquisition(tmp_path, monkeypatch):
    from scripts import autonomous_slice_builder as builder
    lock = tmp_path / "ollama"
    monkeypatch.setenv("EXPONENTIAL_OLLAMA_LOCK_DIR", str(lock))
    def check():
        if lock.exists():
            raise RuntimeError("revoked")
    with pytest.raises(RuntimeError, match="revoked"):
        with builder.ollama_builder_lease(check):
            pytest.fail("revoked lease")
    assert not lock.exists()

def test_ghost_claim_binding_rejects_drift(tmp_path):
    import json
    from scripts import autonomous_slice_builder as builder
    grant = tmp_path / "grant.json"
    authority = dict(repository="owner/repo",exact_head="a"*40,capability_id="c",
        slice_id="s",objective="fix",acceptance=["test"],runner_id="ghost-ollama",
        execution_runtime="native-windows")
    grant.write_text(json.dumps(dict(schema_version=5,grant_id="g",execution_slice=authority)))
    worker = builder.worker_incarnation()
    assert builder.claim_execution_grant(grant,"owner/repo","a"*40,worker=worker)
    builder.require_ghost_claim(grant,"owner/repo","a"*40,worker)
    for repo, head, identity in [("other/repo","a"*40,worker),
        ("owner/repo","b"*40,worker),("owner/repo","a"*40,{**worker,"lease_token":"other"})]:
        with pytest.raises(RuntimeError,match="GHOST_GRANT"):
            builder.require_ghost_claim(grant,repo,head,identity)
    lifecycle = builder.lifecycle_path_for_grant(grant)
    data = json.loads(lifecycle.read_text())
    data["grants"]["g"]["state"]="REVOKED"
    lifecycle.write_text(json.dumps(data))
    with pytest.raises(RuntimeError,match="GHOST_GRANT"):
        builder.require_ghost_claim(grant,"owner/repo","a"*40,worker)

def test_provenance_rejects_binary_model_and_workspace_drift(tmp_path):
    import hashlib
    import subprocess
    from project_orchestrator.ghost_adapter import verify_provenance
    exe = tmp_path / "ghost.exe"
    exe.write_bytes(b"fixture")
    digest = hashlib.sha256(b"fixture").hexdigest()
    ws = tmp_path / "workspace"
    ws.mkdir()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(ws), *args], text=True).strip()
    git("init")
    git("-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","--allow-empty","-m","base")
    head = git("rev-parse","HEAD")
    def verify(**changes):
        args = dict(executable=exe, approved_executable=exe, approved_sha256=digest,
                    model="qwen3:8b", approved_model="qwen3:8b", workspace=ws,
                    approved_workspace=ws, expected_head=head)
        verify_provenance(**(args | changes))
    verify()
    for changes in (dict(model="other"),dict(expected_head="0"*40),
                    dict(workspace=tmp_path),dict(approved_sha256="0"*64)):
        with pytest.raises(ValueError):
            verify(**changes)
    exe.write_bytes(b"changed")
    with pytest.raises(ValueError):
        verify()

@pytest.mark.parametrize("outcome",["success","failure","revoked"])
def test_integrated_fixture(tmp_path,monkeypatch,outcome):
    import sys,json,os,hashlib,subprocess
    from scripts import autonomous_slice_builder as b
    from project_orchestrator.ghost_adapter import verify_provenance
    ws=tmp_path/"repo"; ws.mkdir()
    subprocess.run(["git","init",str(ws)],check=True)
    subprocess.run(["git","-C",str(ws),"-c","user.name=Fixture","-c","user.email=f@example.invalid","commit","--allow-empty","-m","base"],check=True)
    head=subprocess.check_output(["git","-C",str(ws),"rev-parse","HEAD"],text=True).strip()
    grant=tmp_path/"grant.json"
    grant.write_text(json.dumps(dict(schema_version=5,grant_id="g",execution_slice=dict(repository="owner/repo",exact_head=head,capability_id="c",slice_id="s",objective="fix",acceptance=["test"],runner_id="ghost-ollama",execution_runtime="native-windows"))))
    worker=b.worker_incarnation()
    assert b.claim_execution_grant(grant,"owner/repo",head,worker=worker)
    lock=tmp_path/"lock"; monkeypatch.setenv("EXPONENTIAL_OLLAMA_LOCK_DIR",str(lock))
    exe=tmp_path/"ghost.exe"; exe.write_bytes(b"fixture")
    def provenance():
        verify_provenance(executable=exe,approved_executable=exe,approved_sha256=hashlib.sha256(b"fixture").hexdigest(),model="qwen3:8b",approved_model="qwen3:8b",workspace=ws,approved_workspace=ws,expected_head=head)
    def owner():
        if outcome=="revoked" and (ws/"edit.txt").exists():
            raise RuntimeError("revoked")
    script="import pathlib,time; pathlib.Path('edit.txt').write_text('fixture'); "+("time.sleep(10); " if outcome=="revoked" else "")+"print('{\"session\":\"s\",\"kind\":\"started\"}'); print('{\"session\":\"s\",\"kind\":\"ended\",\"ok\":"+("false" if outcome=="failure" else "true")+"}')"
    from project_orchestrator.execution_runtime import RuntimeRequest
    req=RuntimeRequest((sys.executable,"-c",script),ws,{"SystemRoot":os.environ.get("SystemRoot","")},15,inherit_env=False,max_output_bytes=4096)
    args=(grant,"owner/repo",head,worker,req,owner,provenance)
    if outcome=="success":
        assert b._run_ghost_fixture_pipeline(*args).returncode==0
    else:
        with pytest.raises((ValueError,RuntimeError)):
            b._run_ghost_fixture_pipeline(*args)
    assert not lock.exists()
    assert (ws/"edit.txt").read_text()=="fixture"

def test_candidate_scope_includes_staged_and_renamed_paths(tmp_path):
    import subprocess
    from scripts.autonomous_slice_builder import changed_paths
    def git(*args):
        return subprocess.check_output(["git","-C",str(tmp_path),*args],text=True).strip()
    git("init")
    (tmp_path/"original.txt").write_text("original")
    git("add","original.txt")
    git("-c","user.name=Fixture","-c","user.email=f@example.invalid","commit","-m","base")
    head=git("rev-parse","HEAD")
    git("mv","original.txt","renamed.txt")
    (tmp_path/"staged.txt").write_text("new")
    git("add","staged.txt")
    assert set(changed_paths(tmp_path,head))=={"original.txt","renamed.txt","staged.txt"}

def test_ghost_candidate_screen_rejects_noop_and_outside_scope(tmp_path):
    import subprocess
    from scripts.autonomous_slice_builder import screen_ghost_candidate
    def git(*args):
        return subprocess.check_output(["git","-C",str(tmp_path),*args],text=True).strip()
    git("init")
    (tmp_path/"allowed.txt").write_text("base")
    git("add",".")
    git("-c","user.name=Fixture","-c","user.email=f@example.invalid","commit","-m","base")
    head=git("rev-parse","HEAD")
    authority={"allowed_paths":["allowed.txt"],"forbidden_paths":[]}
    with pytest.raises(ValueError,match="NO_OP"):
        screen_ghost_candidate(tmp_path,head,authority)
    (tmp_path/"outside.txt").write_text("outside")
    with pytest.raises(ValueError,match="slice_path_outside_authority"):
        screen_ghost_candidate(tmp_path,head,authority)
    assert (tmp_path/"outside.txt").exists()

def test_ghost_candidate_screen_requires_explicit_scope(tmp_path):
    from scripts.autonomous_slice_builder import screen_ghost_candidate
    with pytest.raises(ValueError,match="GHOST_SCOPE_REQUIRED"):
        screen_ghost_candidate(tmp_path,"a"*40,{})
