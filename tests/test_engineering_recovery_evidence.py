import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import iron_god_engineering_recovery_evidence as evidence

PID = "PRODUCT-TEST-20261207T110357Z"
BASE = "a"*40


@pytest.fixture
def records(tmp_path, monkeypatch):
    tree = tmp_path / "product"
    tree.mkdir()
    packet = tmp_path / "packets" / (PID+".json")
    handback = tmp_path / "handbacks" / (PID+".json")
    packet.parent.mkdir()
    handback.parent.mkdir()
    rows = [{"call": f'f("{i}")', "expected": i, "why": "owner"} for i in range(5)]
    rows += [{**r, "call": r["call"].replace('"', "'")} for r in rows[:4]]
    data = {"packet_id": PID, "repository": "jweter/test", "base_sha": BASE,
            "slice": {"id": "RM-x", "status": "approved", "assignee": "iron-god",
                      "level": 1, "origin": "roadmap-derived", "authorization": {"exact_head": BASE},
                      "build": {"module_path": "pkg/f.py", "examples": rows}}}
    result = {"packet_id": PID, "repository": "jweter/test", "head_sha": BASE,
              "status": "FAIL", "changed_paths": [], "summary": "BACKLOG_SLICE_INVALID: PLAN_EXAMPLES_INSUFFICIENT: 9 usable"}
    def git(root, *args):
        if args[:2] == ("rev-parse", "HEAD"):
            return BASE
        if args[:2] == ("remote", "get-url"):
            return "https://github.com/jweter/test.git"
        if args[0] == "status":
            return ""
        raise AssertionError(args)
    monkeypatch.setattr(evidence, "_git", git)
    def validate(plan, *_args):
        return {"module_path": plan["module_path"], "examples": [{"call": r["call"], "expected": repr(r["expected"])}
                                                                 for r in plan["examples"][:5]]}
    monkeypatch.setattr(evidence.worker, "validate_plan", validate)
    def run():
        packet.write_text(json.dumps(data), encoding="utf-8")
        handback.write_text(json.dumps(result), encoding="utf-8")
        return evidence.audit(packet, handback, tree)
    return data, result, run


def test_exact_original_pairs_survive_without_grant(records):
    _, _, run = records
    r = run()
    assert r["original_examples"] == 9 and r["distinct_examples"] == 5
    assert not r["dispatch_authorized"] and not r["attempt_budget_reset"]
    assert not r["full_native_preflight_passed"] and not r["current_remote_head_verified"]


@pytest.mark.parametrize("fault", ["changed", "head", "contradiction", "authorization", "lost_case", "target"])
def test_refuse_changed_or_incomplete_evidence(records, monkeypatch, fault):
    packet, handback, run = records
    if fault == "changed":
        handback["changed_paths"] = ["pkg/f.py"]
    elif fault == "head":
        handback["head_sha"] = "b"*40
    elif fault == "contradiction":
        packet["slice"]["build"]["examples"][-1]["expected"] = 42
    elif fault == "authorization":
        packet["slice"]["authorization"]["exact_head"] = "b"*40
    else:
        original = evidence.worker.validate_plan
        def bad(*args):
            r = original(*args)
            if fault == "target":
                r["module_path"] = "pkg/other.py"
            else:
                r["examples"].pop()
            return r
        monkeypatch.setattr(evidence.worker, "validate_plan", bad)
    with pytest.raises(ValueError):
        run()


def test_git_reads_real_local_commit(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert evidence._git(Path(tmp_path), "rev-parse", "--is-inside-work-tree") == "true"

def test_direct_cli_bootstraps_imports_without_pythonpath(tmp_path):
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    script = Path(evidence.__file__).resolve()
    result = subprocess.run([sys.executable, "-I", str(script), "--help"],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "packet" in result.stdout and "handback" in result.stdout and "tree" in result.stdout
