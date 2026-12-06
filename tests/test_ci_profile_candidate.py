from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from engineering.ci_profile_candidate import score_candidate, _fit
from engineering.verify_ci_experiment import REPOSITORY

NOW = datetime(2026, 12, 6, 14, tzinfo=timezone.utc)


def sample(index, weights=None):
    weights = weights or [100, 1, 1, 1, 100, 1, 1, 1]
    names = [f"tests/test_{chr(97+i)}.py" for i in range(8)]
    start = NOW - timedelta(hours=5-index)
    return {"state": "REPLAY_VERIFIED", "repository": REPOSITORY,
            "run_id": index, "attempt": 1, "head_sha": "a"*40,
            "base_sha": "b"*40, "checkout_sha": "c"*40, "artifact_receipts": [],
            "context": {"environment_sha256": "d"*64, "environment_metadata_complete": True},
            "measurements": {"collected": [name+"::test_a" for name in names],
                             "modules": {name: {"cases": 1, "milliseconds": weight}
                                         for name, weight in zip(names, weights)},
                             "run_started_at": start.isoformat(),
                             "run_completed_at": (start+timedelta(minutes=10)).isoformat()}}


def test_candidate_requires_out_of_sample_gain_and_preserves_provenance():
    runs = [sample(i) for i in (1, 2, 3)]
    original = deepcopy(runs)
    result = score_candidate(runs, {}, now=NOW)
    assert result["state"] == "CANDIDATE_READY"
    assert result["holdout_proxy_improvement_percent"] == 50
    assert result["classification"] == "OFFLINE_HOLDOUT_PROXY_NOT_WALL_TIME"
    assert result["candidate"]["source"]["holdout"]["run_id"] == 3
    assert runs == original


def test_no_candidate_if_holdout_disagrees_with_training():
    runs = [sample(1), sample(2), sample(3, [1]*8)]
    result = score_candidate(runs, {}, now=NOW)
    assert result["state"] == "NO_CANDIDATE"
    assert result["candidate"] is None


def test_profile_fit_normalizes_case_counts_and_excludes_unreplicated_groups():
    result = _fit([{"x": {"cases": 2, "milliseconds": 9}, "y": {"cases": 1, "milliseconds": 100}},
                   {"x": {"cases": 4, "milliseconds": 22}}])
    assert result == {"x": {"cases": 4, "milliseconds": 20}}


@pytest.mark.parametrize("kind", ["duplicate", "coverage", "unverified", "overlap", "stale", "order"])
def test_invalid_measurements_fail_closed(kind):
    runs = [sample(i) for i in (1, 2, 3)]
    if kind == "duplicate":
        runs[2]["run_id"] = 1
    elif kind == "coverage":
        runs[2]["measurements"]["collected"].pop()
    elif kind == "unverified":
        runs[0]["state"] = "UNKNOWN"
    elif kind == "overlap":
        runs[1]["measurements"]["run_started_at"] = runs[0]["measurements"]["run_started_at"]
    elif kind == "stale":
        runs[0]["measurements"]["run_started_at"] = (NOW - timedelta(days=9)).isoformat()
        runs[0]["measurements"]["run_completed_at"] = (NOW - timedelta(days=8)).isoformat()
    else:
        runs.reverse()
    with pytest.raises(ValueError):
        score_candidate(runs, {}, now=NOW)


def test_incomplete_or_changed_environment_blocks_candidate():
    runs = [sample(i) for i in (1, 2, 3)]
    runs[2]["context"]["environment_sha256"] = "e"*64
    assert score_candidate(runs, {}, now=NOW)["state"] == "INSUFFICIENT_COMPARABLE_ENVIRONMENT"
    runs[2]["context"] = {"environment_sha256": "d"*64, "environment_metadata_complete": False}
    assert score_candidate(runs, {}, now=NOW)["candidate"] is None
