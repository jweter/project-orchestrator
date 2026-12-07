from __future__ import annotations

import hashlib
import json
import subprocess

import pytest

from scripts import independent_review_blind as blind

REPO = "jweter/project-orchestrator"


@pytest.fixture
def history(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()
    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("remote", "add", "origin", "https://github.com/" + REPO + ".git")
    def commit(text):
        (root / "source.py").write_text(text, encoding="utf-8")
        git("add", "source.py")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")
    base, before, after, end = [commit(t) for t in ("x=0\n", "x=1\n", "x=2\n", "x=3\n")]
    cases = [{"id": cid, "repository": REPO, "before": a, "after": b, "path": "source.py",
              "target": "PRIVATE_TARGET_" + cid, "source": "PRIVATE_SOURCE_" + cid, "severity": "P2"}
             for cid, a, b in (("first", before, after), ("second", after, end))]
    corpus = {"schema_version": 1, "cases": cases}
    baselines = {"schema_version": 1, "cases": {c["id"]: {"observed_pr_base": base, "merge_base": base}
                                                for c in cases}}
    return corpus, baselines, {REPO: root}, tmp_path / "result"


def test_deduplicated_opaque_packets_are_exact_and_separate(history):
    corpus, baselines, roots, destination = history
    result = blind.prepare(*history)
    assert result == {"status": "PACKETS_PREPARED_NOT_REVIEWED", "packets": 3, "target_observations": 4,
                      "qualification_granted": False, "merge_authorized": False}
    answer = json.loads((destination / "evaluator/answer-key.json").read_text())
    manifest = json.loads((destination / "reviewer/manifest.json").read_text())
    assert answer["reviewer_manifest_sha256"] == blind._digest(manifest)
    assert len([p for p in answer["packets"] if len(p["observations"]) == 2]) == 1
    assert {p["packet_id"] for p in answer["packets"]} == {p["packet_id"] for p in manifest["packets"]}
    for packet in manifest["packets"]:
        raw = (destination / "reviewer" / (packet["packet_id"] + ".json")).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == packet["packet_sha256"]
        assert b"PRIVATE_TARGET" not in raw and b"PRIVATE_SOURCE" not in raw
        assert all(c[side].encode() not in raw for c in corpus["cases"] for side in ("before", "after"))
        body = json.loads(raw)
        assert body["context"][0]["base_text"] == "x=0\n"
        assert body["context"][0]["candidate_text"] in {"x=1\n", "x=2\n", "x=3\n"}
    with pytest.raises(ValueError, match="DESTINATION_EXISTS"):
        blind.prepare(*history)


@pytest.mark.parametrize("fault", ["base", "parent", "origin", "limit", "target", "binary"])
def test_invalid_history_or_context_never_publishes_partial_batch(history, monkeypatch, fault):
    corpus, baselines, roots, destination = history
    root = roots[REPO]
    if fault == "base":
        baselines["cases"]["first"]["merge_base"] = "0"*40
    elif fault == "parent":
        corpus["cases"][0]["after"] = corpus["cases"][1]["after"]
    elif fault == "origin":
        subprocess.run(["git", "-C", str(root), "remote", "set-url", "origin", "https://example.invalid/repo"], check=True)
    elif fault == "limit":
        monkeypatch.setattr(blind, "MAX_CONTEXT", 1)
    elif fault == "target":
        corpus["cases"][0]["path"] = "other.py"
    else:
        original = blind._git
        def bad_blob(root, *args):
            result = original(root, *args)
            if args[:2] == ("cat-file", "blob"):
                return b"\0" + result[1:]
            return result
        monkeypatch.setattr(blind, "_git", bad_blob)
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        blind.prepare(corpus, baselines, roots, destination)
    assert not destination.exists()


@pytest.fixture
def calibration(history):
    from scripts.independent_review_calibration import calibrate
    corpus, baselines, roots, destination = history
    blind.prepare(*history)
    key = json.loads((destination / "evaluator/answer-key.json").read_bytes())
    digest = blind._digest(key)
    submissions = destination.parent / "submissions"
    submissions.mkdir()
    rows = []
    for item in key["packets"]:
        pid = item["packet_id"]
        packet = json.loads((destination / "reviewer" / f"{pid}.json").read_bytes())
        result = {"schema_version": 1, "packet_id": pid, "packet_sha256": item["packet_sha256"],
                  "reviewer": "fixture-reviewer", "completed": True, "summary": "synthetic only",
                  "reviewed_paths": [x["path"] for x in packet["context"]],
                  "findings": [{"finding_id": "a"*32, "severity": "P2", "path": "source.py",
                                "description": "fixture finding", "evidence": "fixture evidence"}]}
        raw = blind._canonical(result)
        (submissions / f"{pid}.json").write_bytes(raw)
        for obs in item["observations"]:
            detected = obs["side"] == "before"
            rows.append({"case_id": obs["case_id"], "side": obs["side"], "packet_id": pid,
                         "review_output_sha256": hashlib.sha256(raw).hexdigest(),
                         "target_detected": detected, "finding_ids": ["a"*32] if detected else [],
                         "evidence": "synthetic adjudication"})
    adjudication = {"schema_version": 1, "answer_key_sha256": digest, "reviewer": "fixture-reviewer",
                    "adjudicator": "fixture-adjudicator", "observations": rows}
    path = destination.parent / "adjudication.json"
    def run():
        path.write_bytes(blind._canonical(adjudication))
        return calibrate(corpus, baselines, destination, submissions, path, expected_key_sha256=digest)
    return run, adjudication, submissions, destination


def test_complete_calibration_binds_all_outputs_but_never_qualifies(calibration):
    run, _, _, _ = calibration
    result = run()
    assert result["review_packets_expected"] == result["review_packets_complete"] == 3
    assert result["observed"] == 4 and result["detection_rate"] == 1
    assert len(result["review_output_sha256"]) == 3
    assert not result["reviewer_authenticated"] and not result["qualification_granted"]
    assert not result["merge_authorized"]


def test_absent_review_is_not_a_negative_observation(calibration):
    run, adjudication, submissions, _ = calibration
    pid = adjudication["observations"][0]["packet_id"]
    (submissions / f"{pid}.json").unlink()
    adjudication["observations"] = [r for r in adjudication["observations"] if r["packet_id"] != pid]
    result = run()
    assert result["status"] == "BENCHMARK_INCOMPLETE"
    assert result["detection_rate"] is None and result["review_packets_received"] == 2


@pytest.mark.parametrize("fault", ["altered_output", "altered_key", "wrong_packet", "wrong_finding",
                                    "same_identity", "missing_output", "false_absence", "partial_coverage",
                                    "duplicate_key"])
def test_unbound_adjudication_is_rejected(calibration, fault):
    run, adjudication, submissions, destination = calibration
    row = adjudication["observations"][0]
    path = submissions / (row["packet_id"] + ".json")
    if fault == "altered_output":
        path.write_bytes(path.read_bytes() + b" ")
    elif fault == "altered_key":
        key_path = destination / "evaluator/answer-key.json"
        key = json.loads(key_path.read_bytes())
        key["packets"][0]["head"] = "0"*40
        key_path.write_bytes(blind._canonical(key))
    elif fault == "wrong_packet":
        row["packet_id"] = "0"*32
    elif fault == "wrong_finding":
        row["target_detected"] = True
        row["finding_ids"] = ["b"*32]
    elif fault == "same_identity":
        adjudication["adjudicator"] = " FIXTURE-REVIEWER "
    elif fault == "missing_output":
        path.unlink()
    elif fault == "false_absence":
        row["target_detected"] = False
        row["finding_ids"] = ["a"*32]
    elif fault == "duplicate_key":
        path.write_bytes(path.read_bytes().replace(b'"schema_version":1', b'"schema_version":1,"schema_version":1'))
    else:
        result = json.loads(path.read_bytes())
        result["reviewed_paths"] = []
        raw = blind._canonical(result)
        path.write_bytes(raw)
        for obs in adjudication["observations"]:
            if obs["packet_id"] == row["packet_id"]:
                obs["review_output_sha256"] = hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError):
        run()
