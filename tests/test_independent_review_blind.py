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
