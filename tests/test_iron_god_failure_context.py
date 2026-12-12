import json
import sqlite3

import pytest

from project_orchestrator import iron_god_failure_context as context
from project_orchestrator import iron_god_development_memory as memory
from project_orchestrator import iron_god_engineering_evidence as evidence

PID = "PRODUCT-TEST-20261207T110357Z"
REPO = "jweter/VoiceStudio"
SHA = "a"*40


@pytest.fixture
def records(tmp_path):
    root = tmp_path / "iron-god-products"
    for folder in ("packets", "handbacks"):
        (root / folder).mkdir(parents=True)
    packet = {"packet_id": PID, "repository": REPO, "base_sha": SHA,
              "slice": {"id": "RM-test-r1"}}
    handback = {"packet_id": PID, "repository": REPO, "head_sha": SHA,
                "status": "FAIL", "summary": "BACKLOG_SLICE_INVALID: PLAN_EXAMPLES_INSUFFICIENT: 9 usable",
                "changed_paths": [], "transcript_tail": "SECRET_DIAGNOSTIC"}
    row = {"packet_id": PID, "repository": REPO, "base_sha": SHA, "item_id": "RM-test-r1"}
    def run():
        for folder, data in (("packets", packet), ("handbacks", handback)):
            (root / folder / (PID+".json")).write_text(json.dumps(data), encoding="utf-8")
        row["outcome"] = "FAIL: BACKLOG_SLICE_INVALID: PLAN_EXAMPLES_INSUFFICIENT: 9 usable"
        return context.observe(root, row)
    return root, packet, handback, row, run


def test_exact_packet_join_preserves_missing_context_and_no_raw_data(records):
    root, packet, handback, row, run = records
    result = run()
    assert result["status"] == "OBSERVED_FAILURE_CONTEXT"
    assert result["symptom"]["usable_count"] == 9 and result["lineage"] == "RM-test"
    assert result["symptom_fingerprint"] and result["packet_sha256"] and result["handback_sha256"]
    assert result["release_sha"] is None and result["dependency_context_sha256"] is None
    assert not result["context_complete"] and not result["retry_authorized"]
    assert "SECRET" not in json.dumps(result)
    memory.record_attempt(root, packet, handback, row["outcome"])
    with sqlite3.connect(memory.db_path(root)) as db:
        before = db.execute("SELECT * FROM attempts").fetchall()
    joined = evidence.attempt_memory(root.parent, repository=REPO)
    assert joined["attempts"][0]["failure_context"] == result
    with sqlite3.connect(memory.db_path(root)) as db:
        assert db.execute("SELECT * FROM attempts").fetchall() == before


@pytest.mark.parametrize("fault", ["repo", "head", "changed", "slice", "missing", "outcome"])
def test_mismatched_record_never_supplies_recovery_context(records, fault):
    root, packet, handback, row, run = records
    run()
    if fault == "repo":
        handback["repository"] = "jweter/other"
    elif fault == "head":
        handback["head_sha"] = "b"*40
    elif fault == "changed":
        handback["changed_paths"] = ["pkg/x.py"]
    elif fault == "slice":
        packet["slice"]["id"] = "RM-other"
    elif fault == "outcome":
        handback["summary"] = "different"
    else:
        (root / "handbacks" / (PID+".json")).unlink()
        assert context.observe(root, row)["status"] == "UNVERIFIED_FAILURE_CONTEXT"
        return
    assert run()["status"] == "UNVERIFIED_FAILURE_CONTEXT"


@pytest.mark.parametrize("truncated", [False, True])
def test_native_new_failure_set_must_be_complete(records, truncated):
    root, packet, handback, row, run = records
    run()
    handback.update(summary="canonical preflight failed", head_sha="b"*40, changed_paths=["pkg/x.py"],
                    verification=[{"ok": False, "command": "python engineering/preflight.py",
                                   "baseline": {"checks": [{"id": "backend_tests", "ok": False,
                                       "baseline": "NEW_FAILURES", "post_failures": 38 if truncated else 37,
                                       "base_failures": 36, "new_failures": [
                                           "tests/test_structure_doc.py::test_service_count_matches_the_tree"]}]}}])
    (root / "handbacks" / (PID+".json")).write_text(json.dumps(handback), encoding="utf-8")
    row["outcome"] = "FAIL: canonical preflight failed"
    result = context.observe(root, row)
    assert result["stage"] == "NATIVE_PREFLIGHT" and not result["retry_authorized"]
    if truncated:
        assert result["symptom_fingerprint"] is None and result["symptom"] is None
    else:
        assert result["symptom"]["known_structure_service_count_test"]
        assert result["symptom_fingerprint"] and "tests/test_structure_doc" not in json.dumps(result)


@pytest.mark.parametrize("variant", ["match", "wrong_exit", "assertion", "head", "multiple_checks", "repo_mismatch"])
def test_legacy_web_import_failure_context_is_bounded_and_read_only(records, variant):
    root, packet, handback, row, run = records
    run()
    repo = "jweter/knowledge-engine-web"
    packet["repository"] = row["repository"] = repo
    row["outcome"] = "FAIL: SLICE_TESTS_FAILED"
    handback.update(repository=repo, summary="SLICE_TESTS_FAILED", changed_paths=["pkg/x.py"],
                    verification=[{"ok": False, "command": "python -m pytest -q tests/test_x.py",
                                   "returncode": 4,
                                   "output_tail": "ImportError while loading conftest PRIVATE_PATH\\n"
                                   "ModuleNotFoundError: No module named 'playwright'"}])
    check = handback["verification"][0]
    if variant == "wrong_exit":
        check["returncode"] = 1
    elif variant == "assertion":
        check["output_tail"] = "AssertionError"
    elif variant == "head":
        handback["head_sha"] = "b"*40
    elif variant == "multiple_checks":
        handback["verification"].append({"ok": False, "returncode": 1})
    elif variant == "repo_mismatch":
        handback["repository"] = "jweter/other"
    for folder, data in (("packets", packet), ("handbacks", handback)):
        (root / folder / (PID+".json")).write_text(json.dumps(data), encoding="utf-8")
    result = context.observe(root, row)
    assert not result["retry_authorized"]
    if variant != "match":
        assert result["status"] != "OBSERVED_FAILURE_CONTEXT"
        return
    assert result["failure_category"] == "LEGACY_TEST_ENVIRONMENT_UNUSABLE"
    assert result["stage"] == "PYTEST_INITIALIZATION"
    assert result["symptom"] == {"code": "CONFTEST_MISSING_PLAYWRIGHT", "exit_code": 4}
    assert result["packet_sha256"] and result["handback_sha256"]
    assert result["symptom_fingerprint"]
    assert not result["context_complete"]
    assert "PRIVATE_PATH" not in json.dumps(result)
    memory.record_attempt(root, packet, handback, row["outcome"])
    with sqlite3.connect(memory.db_path(root)) as db:
        before = db.execute("SELECT * FROM attempts").fetchall()
    joined = evidence.attempt_memory(root.parent, repository=repo)
    assert joined["attempts"][0]["failure_context"] == result
    assert joined["attempts"][0]["failure_class"] == "SLICE_TESTS_FAILED"
    with sqlite3.connect(memory.db_path(root)) as db:
        assert db.execute("SELECT * FROM attempts").fetchall() == before
