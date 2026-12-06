"""Matched local benchmark selection remains advisory and fail-closed."""
from copy import deepcopy
import json

import pytest

from engineering import local_preflight_benchmark as bench


def trial(count, pair, seconds, arm):
    return {"trial_id": f"{count}-{pair}-{arm}", "workers": 1 if arm == "baseline" else count,
            "state": "MAIN_SUITE_QUALIFIED", "authority": "BENCHMARK_ONLY_NOT_RELEASE_EVIDENCE",
            "head_sha": "a"*40, "context_sha256": "f"*64, "collection_sha256": "b"*64, "profile_sha256": "c"*64,
            "scope_sha256": "d"*64, "outcomes_sha256": "e"*64, "test_count": 6000,
            "end_to_end_seconds": seconds, "single_worker_seconds": seconds if arm == "baseline" else None,
            "resource_minima": {"available_ram_gib": 3, "free_disk_gib": 8}}


def pairs(count, times):
    return [(trial(count, i, 1000, "baseline"), trial(count, i, seconds, "candidate"))
            for i, seconds in enumerate(times)]


def test_fastest_stable_configuration_not_maximum_workers():
    data = {8: pairs(8, [300, 290, 310]), 19: pairs(19, [210, 205, 215]),
            20: pairs(20, [200, 190, 350])}
    before = deepcopy(data)
    result = bench.select_configuration(data)
    assert result["workers"] == 19
    assert result["state"] == "CONFIGURATION_PROPOSED"
    assert result["authority"] == "BENCHMARK_ONLY_NOT_RELEASE_EVIDENCE"
    assert data == before


def test_each_pair_must_show_gain():
    result = bench.select_configuration({19: pairs(19, [940, 940, 960])})
    assert result["workers"] == 1
    assert result["state"] == "NO_QUALIFIED_CONFIGURATION"


@pytest.mark.parametrize("field,value", [
    ("head_sha", "f"*40), ("collection_sha256", "f"*64), ("outcomes_sha256", "f"*64),
    ("test_count", 5999), ("workers", 20), ("end_to_end_seconds", float("nan")),
    ("resource_minima", {"available_ram_gib": 1, "free_disk_gib": 8}),
    ("authority", "RELEASE"), ("state", "FAILED"),
])
def test_mismatched_or_failed_trial_never_qualifies(field, value):
    data = {19: pairs(19, [210, 205, 215])}
    data[19][2][1][field] = value
    with pytest.raises(ValueError):
        bench.select_configuration(data)


def test_duplicate_trial_or_insufficient_repetitions_rejected():
    data = {19: pairs(19, [210, 205, 215])}
    data[19][2][1]["trial_id"] = data[19][0][1]["trial_id"]
    with pytest.raises(ValueError):
        bench.select_configuration(data)
    with pytest.raises(ValueError):
        bench.select_configuration({19: pairs(19, [210, 205])})


def test_series_counterbalances_and_uses_new_scratch_paths(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(bench.q, "ROOT", tmp_path / "source")
    monkeypatch.setattr(bench.q, "_resources", lambda paths: (16, 40))
    monkeypatch.setattr(bench.os, "cpu_count", lambda: 20)
    def fake(head, count, scratch, timeout_seconds, *, progress):
        calls.append((count, scratch, timeout_seconds))
        i = (len(calls) - 1) // 2
        row = trial(19, i, 1000 if count == 1 else 200, "baseline" if count == 1 else "candidate")
        return row
    monkeypatch.setattr(bench, "run_trial", fake)
    result = bench.run_series("a"*40, [19], tmp_path / "series", 3600,
                              budget_seconds=21600, progress=lambda _: None)
    assert [c[0] for c in calls] == [1, 19, 19, 1, 1, 19]
    assert len({c[1] for c in calls}) == 6
    assert result["workers"] == 19
    assert (tmp_path / "series" / "selection.json").exists()



def test_native_mode_never_activates_without_matching_reviewed_config(tmp_path, monkeypatch):
    from engineering import preflight
    original = dict(preflight.checks)["tests"]
    assert bench.native_command(tmp_path, "a"*40, original, tmp_path / "scratch", 3600, None) == original
    if bench.os.name != "nt":
        return
    monkeypatch.setattr(bench.q, "validate_checkout", lambda *args: tmp_path)
    monkeypatch.setattr(bench, "context_sha256", lambda root: "c"*64)
    monkeypatch.setattr(bench.q, "_resources", lambda paths: (16, 40))
    monkeypatch.setattr(bench.os, "cpu_count", lambda: 20)
    config = {"workers": 19, "context_sha256": "c"*64,
              "outcomes_sha256": "d"*64, "evidence_ref": "reviewed-trial-fixture"}
    command = bench.native_command(tmp_path, "a"*40, original, tmp_path / "scratch", 3600, config)
    assert "--native-trial" in command
    assert command[command.index("--count")+1] == "19"
    assert command[command.index("--timeout")+1] == "3590"
    assert bench.native_command(tmp_path, "a"*40, original + ["--lf"],
                                tmp_path / "scratch", 3600, config) == original + ["--lf"]
    monkeypatch.setattr(bench.q, "_resources", lambda paths: (8, 40))
    assert bench.native_command(tmp_path, "a"*40, original, tmp_path / "scratch", 3600, config) == original
    config["context_sha256"] = "e"*64
    assert bench.native_command(tmp_path, "a"*40, original, tmp_path / "scratch", 3600, config) == original



def test_baseline_provisioning_overhead_cannot_create_false_speedup():
    data = {19: pairs(19, [950, 950, 950])}
    for baseline, _ in data[19]:
        baseline["end_to_end_seconds"] = 1300
        baseline["single_worker_seconds"] = 900
    assert bench.select_configuration(data)["workers"] == 1


def test_series_skips_unadmitted_high_counts_without_spending_baseline_trials(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(bench.q, "ROOT", tmp_path / "source")
    monkeypatch.setattr(bench.q, "_resources", lambda paths: (8, 40))
    monkeypatch.setattr(bench.os, "cpu_count", lambda: 20)

    def fake(head, count, scratch, timeout_seconds, *, progress):
        calls.append(count)
        i = (len(calls) - 1) // 2
        return trial(8, i, 1000 if count == 1 else 200, "baseline" if count == 1 else "candidate")

    monkeypatch.setattr(bench, "run_trial", fake)
    result = bench.run_series("a"*40, [19, 8, 20], tmp_path / "series", 3600,
                              budget_seconds=21600, progress=lambda _: None)
    assert calls == [1, 8, 8, 1, 1, 8]
    assert result["workers"] == 8 and result["measured_counts"] == [8]
    assert [row["workers"] for row in result["skipped_counts"]] == [19, 20]
    assert result["activation_authorized"] is False
    journal = json.loads((tmp_path / "series" / "series-progress.json").read_text())
    assert journal["status"] == "COMPLETE_WITH_SKIPS" and journal["completed_pairs"] == {"8": 3}


def test_series_failure_preserves_completed_pairs_but_never_selects(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(bench.q, "ROOT", tmp_path / "source")
    monkeypatch.setattr(bench.q, "_resources", lambda paths: (16, 40))
    monkeypatch.setattr(bench.os, "cpu_count", lambda: 20)

    def fake(head, count, scratch, timeout_seconds, *, progress):
        calls.append(count)
        if len(calls) == 3:
            raise RuntimeError("QUALIFICATION_RESOURCE_RESERVE_UNAVAILABLE")
        return trial(8, 0, 1000 if count == 1 else 200, "baseline" if count == 1 else "candidate")

    monkeypatch.setattr(bench, "run_trial", fake)
    with pytest.raises(RuntimeError, match="QUALIFICATION_RESOURCE_RESERVE_UNAVAILABLE"):
        bench.run_series("a"*40, [8], tmp_path / "series", 3600,
                         budget_seconds=21600, progress=lambda _: None)
    journal = json.loads((tmp_path / "series" / "series-progress.json").read_text())
    assert journal["status"] == "INCOMPLETE" and journal["completed_pairs"] == {"8": 1}
    assert journal["current_trial"] == {"candidate": 8, "pair": 2, "workers": 8}
    assert journal["activation_authorized"] is False
    assert not (tmp_path / "series" / "selection.json").exists()
