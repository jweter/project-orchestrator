"""The historical benchmark is advisory and rejects incomplete or stale evidence."""
import hashlib
import json

import pytest

from scripts.independent_review_benchmark import CORPUS, score


@pytest.fixture
def example():
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    digest = hashlib.sha256(json.dumps(corpus, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False).encode()).hexdigest()
    batch = {"schema_version": 1, "corpus_sha256": digest,
             "reviewer": "fixture-reviewer", "adjudicator": "fixture-adjudicator",
             "observations": [
                 {"case_id": case["id"], "side": side, "commit_sha": case[side],
                  "target_detected": side == "before", "evidence": "synthetic fixture only"}
                 for case in corpus["cases"] for side in ("before", "after")]}
    return corpus, batch


def test_complete_fixture_never_qualifies(example):
    result = score(*example)
    assert result["observed"] == result["expected"] == 10
    assert result["true_positive"] == result["true_negative"] == 5
    assert result["detection_rate"] == 1
    assert result["target_false_positive_rate"] == 0
    assert not result["qualification_granted"] and not result["merge_authorized"]


def test_missed_and_repeated_targets(example):
    corpus, batch = example
    batch["observations"][0]["target_detected"] = False
    batch["observations"][1]["target_detected"] = True
    result = score(corpus, batch)
    assert result["false_negative"] == result["false_positive_target_only"] == 1
    assert result["detection_rate"] == 0.8
    assert result["target_false_positive_rate"] == 0.2


def test_missing_evidence_does_not_become_a_perfect_score(example):
    corpus, batch = example
    batch["observations"].pop()
    result = score(corpus, batch)
    assert result["status"] == "BENCHMARK_INCOMPLETE"
    assert result["detection_rate"] is None
    assert len(result["missing"]) == 1


@pytest.mark.parametrize("change", [{"commit_sha": "f"*40}, {"case_id": "unknown"},
                                   {"side": "wrong"}, {"target_detected": 1}, {"evidence": ""}])
def test_unusable_observation_rejected(example, change):
    corpus, batch = example
    batch["observations"][0].update(change)
    with pytest.raises(ValueError):
        score(corpus, batch)


def test_duplicate_observation_rejected(example):
    corpus, batch = example
    batch["observations"].append(batch["observations"][0])
    with pytest.raises(ValueError, match="IDENTITY"):
        score(corpus, batch)


def test_self_adjudication_rejected(example):
    corpus, batch = example
    batch["adjudicator"] = " FIXTURE-REVIEWER "
    with pytest.raises(ValueError, match="NOT_DISTINCT"):
        score(corpus, batch)


def test_stale_corpus_rejected(example):
    corpus, batch = example
    batch["corpus_sha256"] = "0"*64
    with pytest.raises(ValueError, match="CORPUS_MISMATCH"):
        score(corpus, batch)
