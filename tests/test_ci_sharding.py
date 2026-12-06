"""Exercise CI partition integrity and the real pytest subprocess driver."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from engineering.run_ci_shard import partition, verify

DRIVER = Path(__file__).resolve().parents[1] / "engineering" / "run_ci_shard.py"


def test_partition_keeps_modules_together_and_balances_deterministically():
    ids = [f"tests/test_{name}.py::test_{i}" for name, size in
           [("a", 9), ("b", 5), ("c", 3), ("d", 2), ("e", 1)] for i in range(size)]
    shards = partition(ids, 3)
    assert sorted(nodeid for shard in shards for nodeid in shard) == sorted(ids)
    assert shards == partition(list(reversed(ids)), 3)
    assert all(shards)
    for file in {nodeid.split("::")[0] for nodeid in ids}:
        assert sum(any(nodeid.startswith(file + "::") for nodeid in shard) for shard in shards) == 1
    with pytest.raises(ValueError):
        partition(ids + ids[:1], 3)
    with pytest.raises(ValueError):
        partition(ids, 6)


def test_real_pytest_shards_cover_every_case_and_reject_tampered_receipts(tmp_path):
    (tmp_path / "test_a.py").write_text(
        "import pytest\n@pytest.mark.parametrize('n', [1,2,3])\ndef test_a(n): assert n > 0\n",
        encoding="utf-8")
    (tmp_path / "test_b.py").write_text(
        "import pytest\n@pytest.mark.skip(reason='fixture skip')\ndef test_b(): pass\n",
        encoding="utf-8")
    receipts = tmp_path / "receipts"
    for index in range(2):
        result = subprocess.run([sys.executable, str(DRIVER), "run", "--count", "2",
                                 "--index", str(index), "--receipt", str(receipts / f"shard-{index}.json")],
                                cwd=tmp_path, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
    assert verify(receipts, 2) == 4
    path = receipts / "shard-0.json"
    original = path.read_text(encoding="utf-8")
    row = json.loads(original)
    row["finished"] = []
    path.write_text(json.dumps(row), encoding="utf-8")
    with pytest.raises(ValueError, match="coverage"):
        verify(receipts, 2)
    row = json.loads(original)
    row["collected"] = sorted(row["collected"] + ["test_z.py::test_extra"])
    path.write_text(json.dumps(row), encoding="utf-8")
    with pytest.raises(ValueError):
        verify(receipts, 2)
    path.unlink()
    with pytest.raises(ValueError, match="missing"):
        verify(receipts, 2)


def test_failed_test_never_writes_success_receipt(tmp_path):
    (tmp_path / "test_fail.py").write_text("def test_fail(): assert False\n", encoding="utf-8")
    receipt = tmp_path / "shard-0.json"
    receipt.write_text("stale", encoding="utf-8")
    result = subprocess.run([sys.executable, str(DRIVER), "run", "--count", "1",
                             "--index", "0", "--receipt", str(receipt)],
                            cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert result.returncode == 1, result.stdout + result.stderr
    assert not receipt.exists()
