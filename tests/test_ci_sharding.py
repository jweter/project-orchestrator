"""Exercise CI partition integrity and the real pytest subprocess driver."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from engineering.run_ci_shard import load_profile, partition, verify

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
    profile_path = tmp_path / "timings.json"
    assert verify(receipts, 2, write_profile=profile_path) == 4
    profile = load_profile(profile_path)
    assert profile["test_a.py"]["cases"] == 3
    assert profile["test_b.py"]["cases"] == 1
    assert all(row["milliseconds"] >= 0 for row in profile.values())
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


def test_measured_cost_balances_unequal_modules_without_losing_tests(tmp_path):
    ids = [f"tests/test_{name}.py::test_{i}" for name in "abcd" for i in range(5)]
    weights = {f"tests/test_{name}.py": {"cases": 5, "milliseconds": cost}
               for name, cost in zip("abcd", [10000, 1000, 10000, 1000])}
    def max_load(shards):
        return max(sum(weights[name]["milliseconds"] for name in {x.split("::")[0] for x in shard})
                   for shard in shards)
    # Equal case counts place a and c together; duration weights separate them.
    assert max_load(partition(ids, 2)) == 20000
    balanced = partition(ids, 2, weights)
    assert max_load(balanced) == 11000
    assert sorted(x for shard in balanced for x in shard) == sorted(ids)
    assert balanced == partition(list(reversed(ids)), 2, weights)
    assert sorted(x for shard in partition(ids, 2, {"tests/test_a.py": weights["tests/test_a.py"]}) for x in shard) == sorted(ids)
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps({"schema": 1, "modules": {"bad.py": {"cases": 0, "milliseconds": 1}}}),
                    encoding="utf-8")
    with pytest.raises(ValueError, match="invalid module timing"):
        load_profile(path)


def test_explicit_split_preserves_parameter_families_and_class_groups():
    heavy = "tests/test_heavy.py"
    ordinary = "tests/test_ordinary.py"
    ids = [f"{heavy}::test_{i}[{j}]" for i in range(8) for j in range(3)]
    ids += [f"{heavy}::TestState::test_{i}" for i in range(3)]
    ids += [f"{ordinary}::test_{i}" for i in range(4)]
    split = frozenset({heavy})
    profile = {heavy: {"cases": 27, "milliseconds": 27000},
               ordinary: {"cases": 4, "milliseconds": 400}}
    shards = partition(ids, 4, profile, split_modules=split)
    assert sorted(x for shard in shards for x in shard) == sorted(ids)
    assert shards == partition(list(reversed(ids)), 4, profile, split_modules=split)
    assert all(any(x.startswith(heavy + "::") for x in shard) for shard in shards)
    for family in [f"{heavy}::test_{i}[" for i in range(8)] + [heavy + "::TestState::", ordinary + "::"]:
        assert sum(any(x.startswith(family) for x in shard) for shard in shards) == 1


def test_real_split_run_exports_each_group_and_rejects_wrong_assignment(tmp_path):
    heavy = "test_heavy.py"
    (tmp_path / heavy).write_text(
        "import pytest\n@pytest.mark.parametrize('n', [1,2,3])\ndef test_a(n): assert n > 0\n"
        "def test_b(): assert True\ndef test_c(): assert True\ndef test_d(): assert True\n",
        encoding="utf-8")
    receipts = tmp_path / "receipts"
    for index in range(2):
        result = subprocess.run([sys.executable, str(DRIVER), "run", "--count", "2",
                                 "--index", str(index), "--split-module", heavy,
                                 "--receipt", str(receipts / f"shard-{index}.json")],
                                cwd=tmp_path, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
    profile_path = tmp_path / "profile.json"
    assert verify(receipts, 2, split_modules=frozenset({heavy}), write_profile=profile_path) == 6
    profile = load_profile(profile_path)
    assert set(profile) == {heavy + "::test_" + letter for letter in "abcd"}
    assert profile[heavy + "::test_a"]["cases"] == 3
    with pytest.raises(ValueError):
        verify(receipts, 2)


@pytest.mark.parametrize("alias", ["same", "relative", "hardlink"])
def test_verify_rejects_overlapping_profiles_without_destroying_input(tmp_path, alias):
    source = tmp_path / "profile.json"
    original = json.dumps({"schema": 1, "modules": {"test_a.py": {"cases": 1, "milliseconds": 123}}})
    source.write_text(original, encoding="utf-8")
    target = source
    if alias == "relative":
        target = Path("profile.json")
    elif alias == "hardlink":
        target = tmp_path / "alias.json"
        target.hardlink_to(source)
    result = subprocess.run([sys.executable, str(DRIVER), "verify", "--count", "1",
                             "--directory", str(tmp_path), "--profile", str(source),
                             "--write-profile", str(target)],
                            cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert result.returncode == 2
    assert "distinct files" in result.stderr
    assert source.read_text(encoding="utf-8") == original
    if alias == "hardlink":
        assert target.read_text(encoding="utf-8") == original


def test_weighted_run_and_aggregate_bind_profile(tmp_path):
    from engineering.ci_experiment_context import digest

    for name in "abcd":
        (tmp_path / f"test_{name}.py").write_text("def test_x(): pass\n", encoding="utf-8")
    profile = {"schema": 1, "modules": {
        f"test_{name}.py": {"cases": 1, "milliseconds": ms}
        for name, ms in zip("abcd", [100, 200, 300, 500])
    }}
    profile_path = tmp_path / "assignment.json"
    profile_path.write_text(json.dumps(profile), encoding="utf-8")
    receipts = tmp_path / "receipts"
    for index in range(2):
        result = subprocess.run([sys.executable, str(DRIVER), "run", "--count", "2",
                                 "--index", str(index), "--profile", str(profile_path),
                                 "--receipt", str(receipts / f"shard-{index}.json")],
                                cwd=tmp_path, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
    assert verify(receipts, 2, profile["modules"]) == 4
    row = json.loads((receipts / "shard-0.json").read_text(encoding="utf-8"))
    assert row["assignment_profile_sha256"] == digest(profile["modules"])
    with pytest.raises(ValueError, match="assignment profile digest"):
        verify(receipts, 2)
    profile["modules"]["test_a.py"]["milliseconds"] += 1
    with pytest.raises(ValueError, match="assignment profile digest"):
        verify(receipts, 2, profile["modules"])


def test_local_qualification_requires_independent_native_collection(tmp_path):
    for name in "abcd":
        (tmp_path / f"test_{name}.py").write_text("def test_x(): pass\n", encoding="utf-8")
    reference = tmp_path / "reference.json"
    def invoke(*args):
        return subprocess.run([sys.executable, str(DRIVER), *args], cwd=tmp_path,
                              capture_output=True, text=True, timeout=60)
    result = invoke("collect-reference", "--output", str(reference), "--ignore", "test_d.py",
                    "--basetemp", str(tmp_path / "reference-temp"))
    assert result.returncode == 0, result.stdout + result.stderr
    expected = json.loads(reference.read_text(encoding="utf-8"))
    assert expected == [f"test_{name}.py::test_x" for name in "abc"]
    original = reference.read_bytes()
    assert invoke("collect-reference", "--output", str(reference)).returncode != 0
    assert reference.read_bytes() == original
    receipts = tmp_path / "receipts"
    for index in range(2):
        result = invoke("run", "--count", "2", "--index", str(index),
                        "--receipt", str(receipts / f"shard-{index}.json"),
                        "--ignore", "test_d.py", "--basetemp", str(tmp_path / f"temp-{index}"))
        assert result.returncode == 0, result.stdout + result.stderr
    assert verify(receipts, 2, expected_collection=expected) == 3
    result = invoke("verify", "--count", "2", "--directory", str(receipts),
                    "--expected-collection", str(reference))
    assert result.returncode == 0, result.stdout + result.stderr
    # A consistent but incomplete set of receipts cannot qualify.
    reference.write_text(json.dumps(expected + ["test_d.py::test_x"]), encoding="utf-8")
    result = invoke("verify", "--count", "2", "--directory", str(receipts),
                    "--expected-collection", str(reference))
    assert result.returncode != 0
    assert "independent reference collection" in result.stderr
    before = reference.read_bytes()
    result = invoke("verify", "--count", "2", "--directory", str(receipts),
                    "--expected-collection", str(reference), "--write-profile", str(reference))
    assert result.returncode != 0
    assert reference.read_bytes() == before
