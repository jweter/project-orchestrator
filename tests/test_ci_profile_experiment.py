import base64
import hashlib
import json

import pytest

import engineering.ci_profile_experiment as profile
import engineering.compare_verified_ci as compare
from tests.test_compare_verified_ci import inputs, mock_native, Transport

BASE, BASELINE, CANDIDATE = "a"*40, "b"*40, "c"*40


class DesignTransport:
    def __init__(self):
        self.raw = {}
        self.trees = {}
        for head, modules in ((BASE, {}), (BASELINE, {}), (CANDIDATE, {
                "tests/a.py": {"cases": 2, "milliseconds": 400}})):
            files = {profile.PROFILE: json.dumps({"schema": 1, "modules": modules}).encode(),
                     profile.WORKFLOW: (
                         f"python -m engineering.run_ci_shard run --count 4 --profile {profile.PROFILE} --index 0\n"
                         f"python -m engineering.run_ci_shard verify --count 4 --profile {profile.PROFILE} --directory receipts\n"
                     ).encode(),
                     "tests/a.py": b"def test_a(): pass\n",
                     "src/a.py": b"unchanged"}
            self.trees[head] = {}
            for path, raw in files.items():
                self.put(head, path, raw)

    def put(self, head, path, raw):
        self.raw[head, path] = raw
        sha = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        self.trees[head][path] = {"path": path, "type": "blob", "mode": "100644", "sha": sha}

    def get_json(self, path):
        if "/compare/" in path:
            return {"base_commit": {"sha": BASE}, "merge_base_commit": {"sha": BASE},
                    "status": "ahead", "behind_by": 0}
        name, head = path.split("/contents/")[1].split("?ref=")
        raw = self.raw[head, name]
        return {"path": name, "type": "file", "size": len(raw), "encoding": "base64",
                "sha": self.trees[head][name]["sha"], "content": base64.b64encode(raw).decode()}


@pytest.fixture
def source(monkeypatch):
    source = DesignTransport()
    monkeypatch.setattr(profile, "_tree", lambda transport, head: source.trees[head])
    return source


def test_design_is_deterministic_and_counterbalanced(source):
    design = profile.qualify_design(source, BASE, BASELINE, CANDIDATE, 4)
    assert design["authority"] == "DESIGN_ONLY"
    assert design["assignment_profiles"]["baseline"] is None
    assert len(design["assignment_profiles"]["candidate"]) == 64
    assert design["trial_order"] == [["baseline", "candidate"], ["candidate", "baseline"]] * 2
    assert profile.qualify_design(source, BASE, BASELINE, CANDIDATE, 4) == design
    assert profile.qualify_design(source, BASE, BASELINE, CANDIDATE, 3)["design_id"] != design["design_id"]


@pytest.mark.parametrize("path", ["tests/a.py", "src/a.py", profile.WORKFLOW, "new.txt"])
def test_rejects_any_non_profile_change(source, path):
    source.put(CANDIDATE, path, b"changed")
    with pytest.raises(ValueError, match="other than"):
        profile.qualify_design(source, BASE, BASELINE, CANDIDATE)


def test_rejects_same_effective_weights_and_unsupported_protocol(source):
    source.put(CANDIDATE, profile.PROFILE, b'{"schema":1,"modules":{}}')
    with pytest.raises(ValueError, match="effective"):
        profile.qualify_design(source, BASE, BASELINE, CANDIDATE)
    source.put(BASE, profile.WORKFLOW, b"unweighted")
    with pytest.raises(ValueError, match="supported"):
        profile.qualify_design(source, BASE, BASELINE, CANDIDATE)


def test_rejects_wrong_blob(source):
    source.raw[CANDIDATE, profile.PROFILE] = b'{"schema":1,"modules":{}}'
    with pytest.raises(ValueError, match="Git tree"):
        profile.qualify_design(source, BASE, BASELINE, CANDIDATE)


def test_profile_preview_binds_design_and_assignment(monkeypatch, source, mock_native):
    design = profile.qualify_design(source, BASE, BASELINE, CANDIDATE)
    exp, req = inputs()
    exp["verification_refs"].append(design["design_id"])
    req["design_id"] = design["design_id"]
    def inspect(*args):
        row = mock_native(*args)
        name = "baseline" if args[2] < 10 else "candidate"
        row["assignment_profile_sha256"] = design["assignment_profiles"][name]
        return row
    monkeypatch.setattr(compare, "inspect_run", inspect)
    original_timings = compare.collect_ci_latency_events
    def ordered_timings(*args, **kwargs):
        from datetime import datetime, timedelta, timezone
        result = original_timings(*args, **kwargs)
        order = [1, 11, 12, 2, 3, 13]
        for row in result["observations"]:
            start = datetime(2026, 12, 6, tzinfo=timezone.utc) + timedelta(hours=order.index(row["run_id"]))
            row["run_started_at"] = start.isoformat()
            row["run_completed_at"] = (start + timedelta(minutes=10)).isoformat()
        return result
    monkeypatch.setattr(compare, "collect_ci_latency_events", ordered_timings)
    result = profile.preview_profile_experiment(source, None, exp, req)
    assert result["comparison"]["matching"] == "NATIVE_CONTEXT_EQUAL_ONLY"
    assert result["decision_preview"]["state"] == "INSUFFICIENT_DATA"
    assert result["qualified_design"] == design
    req["design_id"] = "wrong"
    with pytest.raises(ValueError, match="exact qualified"):
        profile.preview_profile_experiment(source, None, exp, req)
    req["design_id"] = design["design_id"]
    def wrong(*args):
        row = inspect(*args)
        if args[2] == 11:
            row["assignment_profile_sha256"] = None
        return row
    monkeypatch.setattr(compare, "inspect_run", wrong)
    result = profile.preview_profile_experiment(source, None, exp, req)
    assert result["comparison"] is None
    assert result["blockers"] == [{"run_id": 11, "reason": "ASSIGNMENT_PROFILE_MISMATCH"}]
    monkeypatch.setattr(compare, "inspect_run", inspect)
    def overlapping(*args, **kwargs):
        result = ordered_timings(*args, **kwargs)
        for row in result["observations"]:
            if row["run_id"] == 11:
                row["run_started_at"] = "2026-12-06T00:05:00+00:00"
        return result
    monkeypatch.setattr(compare, "collect_ci_latency_events", overlapping)
    result = profile.preview_profile_experiment(source, None, exp, req)
    assert result["comparison"] is None
    assert result["blockers"] == [{"run_id": 11, "reason": "TRIAL_ORDER_OR_WINDOW_UNVERIFIED"}]


def test_profile_bound_preview_rejects_legacy_receipts(mock_native):
    exp, req = inputs()
    result = compare.preview_decision(Transport(), None, exp, req,
                                      expected_assignment_profiles={"baseline": None, "candidate": "a"*64})
    assert result["comparison"] is None
    assert len(result["blockers"]) == 6
