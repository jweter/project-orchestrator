from __future__ import annotations

from pathlib import Path

import pytest

from project_orchestrator.local_storage_pressure import (
    BLOCKED,
    HEALTHY,
    HARD_SAFETY_THRESHOLD_BYTES,
    STORAGE_PRESSURE,
    WARNING_MARGIN_BYTES,
    DiskUsageProbe,
    check_storage_pressure,
)


def _probe(free_bytes: int):
    def fn(path: Path) -> DiskUsageProbe:
        total = 500 * 1024**3
        return DiskUsageProbe(total=total, used=total - free_bytes, free=free_bytes)

    return fn


def test_healthy_well_above_warning_margin(tmp_path):
    report = check_storage_pressure(
        tmp_path, probe=_probe(HARD_SAFETY_THRESHOLD_BYTES + WARNING_MARGIN_BYTES + 1)
    )
    assert report.classification == HEALTHY
    assert report.free_bytes == HARD_SAFETY_THRESHOLD_BYTES + WARNING_MARGIN_BYTES + 1


def test_storage_pressure_exactly_at_hard_threshold(tmp_path):
    report = check_storage_pressure(tmp_path, probe=_probe(HARD_SAFETY_THRESHOLD_BYTES))
    assert report.classification == STORAGE_PRESSURE


def test_storage_pressure_inside_warning_margin(tmp_path):
    report = check_storage_pressure(
        tmp_path, probe=_probe(HARD_SAFETY_THRESHOLD_BYTES + WARNING_MARGIN_BYTES - 1)
    )
    assert report.classification == STORAGE_PRESSURE


def test_blocked_below_hard_threshold(tmp_path):
    report = check_storage_pressure(
        tmp_path, probe=_probe(HARD_SAFETY_THRESHOLD_BYTES - 1)
    )
    assert report.classification == BLOCKED
    assert report.free_bytes == HARD_SAFETY_THRESHOLD_BYTES - 1


def test_blocked_when_free_is_zero(tmp_path):
    report = check_storage_pressure(tmp_path, probe=_probe(0))
    assert report.classification == BLOCKED


def test_missing_path_fails_closed(tmp_path):
    missing = tmp_path / "does-not-exist"
    report = check_storage_pressure(missing, probe=_probe(10**12))
    assert report.classification == BLOCKED
    assert report.free_bytes is None


def test_probe_oserror_fails_closed(tmp_path):
    def raising_probe(path: Path) -> DiskUsageProbe:
        raise OSError("drive unavailable")

    report = check_storage_pressure(tmp_path, probe=raising_probe)
    assert report.classification == BLOCKED
    assert report.free_bytes is None


def test_default_probe_reads_real_disk_usage(tmp_path):
    report = check_storage_pressure(tmp_path)
    assert report.classification in (HEALTHY, STORAGE_PRESSURE, BLOCKED)
    assert report.free_bytes is None or isinstance(report.free_bytes, int)


@pytest.mark.parametrize("usage", [
    DiskUsageProbe(0, 0, 0),
    DiskUsageProbe(100, -1, 100),
    DiskUsageProbe(100, 0, -1),
    DiskUsageProbe(100, 80, 80),
    DiskUsageProbe(100, 0, 10**12),
    DiskUsageProbe(10**12, 0, float("nan")),
    DiskUsageProbe(10**12, 0, float("inf")),
    DiskUsageProbe(10**12, 0, True),
    None,
])
def test_invalid_disk_telemetry_fails_closed(tmp_path, usage):
    report = check_storage_pressure(tmp_path, probe=lambda _: usage)
    assert report.classification == BLOCKED
    assert report.free_bytes is None


@pytest.mark.parametrize("policy", [
    {"hard_threshold_bytes": HARD_SAFETY_THRESHOLD_BYTES - 1},
    {"hard_threshold_bytes": 0},
    {"hard_threshold_bytes": True},
    {"hard_threshold_bytes": float("nan")},
    {"warning_margin_bytes": -1},
    {"warning_margin_bytes": float("inf")},
])
def test_invalid_policy_cannot_lower_safety_floor(tmp_path, policy):
    report = check_storage_pressure(tmp_path, probe=_probe(10**11), **policy)
    assert report.classification == BLOCKED
    assert report.free_bytes is None


def test_reserved_space_is_valid_telemetry(tmp_path):
    free = HARD_SAFETY_THRESHOLD_BYTES + WARNING_MARGIN_BYTES
    usage = DiskUsageProbe(10**12, 10**11, free)
    assert check_storage_pressure(tmp_path, probe=lambda _: usage).classification == HEALTHY

@pytest.mark.parametrize("initial,expected", [
    (HARD_SAFETY_THRESHOLD_BYTES - 1, BLOCKED),
    (HARD_SAFETY_THRESHOLD_BYTES, STORAGE_PRESSURE),
    (HARD_SAFETY_THRESHOLD_BYTES + WARNING_MARGIN_BYTES, HEALTHY),
])
def test_classification_uses_only_the_validated_telemetry_snapshot(tmp_path, initial, expected):
    class ChangingReading:
        total = 100 * 1024**3
        used = 0
        reads = 0

        @property
        def free(self):
            self.reads += 1
            return initial if self.reads == 1 else 10**15

    reading = ChangingReading()
    report = check_storage_pressure(tmp_path, probe=lambda _: reading)
    assert reading.reads == 1
    assert report.classification == expected
    assert report.free_bytes == initial
