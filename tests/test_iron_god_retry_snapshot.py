"""Git object identity and complete-scope checks."""

import hashlib

from project_orchestrator.iron_god_retry_snapshot import verified_snapshot


def test_verified_snapshot() -> None:
    empty = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    inputs = {"a": b""}
    assert verified_snapshot({"a": empty}, inputs) == inputs
    oid = hashlib.sha256(b"blob 2\0\xff\0").hexdigest()
    data = {"b": b"\xff\0"}
    result = verified_snapshot({"b": oid}, data)
    data.clear()
    assert result == {"b": b"\xff\0"}
    assert verified_snapshot({"a": empty}, {"a": b"x"}) is None
    assert verified_snapshot({"a": empty}, {}) is None
    assert verified_snapshot({"b": empty}, inputs) is None
    assert verified_snapshot({"a": empty[:12]}, inputs) is None
    assert verified_snapshot({}, {}) is None


def test_reject_mixed_tree_formats() -> None:
    inputs = {"a": b"", "b": b""}
    short = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    long = hashlib.sha256(b"blob 0\0").hexdigest()
    assert verified_snapshot({"a": short, "b": long}, inputs) is None
    assert verified_snapshot({"a": long, "b": long}, inputs) == inputs


def test_tree_snapshot() -> None:
    from project_orchestrator.iron_god_retry_snapshot import snapshot_from_tree

    row = b"100644 blob e69de29bb2d1d6434b8b29ae775ad8c2e48c5391\td/a b\0"
    inputs = {"d/a b": b""}
    assert snapshot_from_tree(row, inputs) == inputs
    assert snapshot_from_tree(row, {"d/a b": b"changed"}) is None
    for bad in (row[:-1], row + row, row.replace(b"100644", b"120000"), b"\0"):
        assert snapshot_from_tree(bad, inputs) is None


def test_snapshot_rejects_untrusted_equal_key() -> None:
    class Alias(str):
        pass

    oid = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    assert verified_snapshot({"a": oid}, {Alias("a"): b""}) is None
