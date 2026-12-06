"""Deterministic file-level CI sharding with an exact collection/coverage receipt."""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path

import pytest


def partition(nodeids: list[str], count: int) -> list[list[str]]:
    if count < 1 or len(nodeids) != len(set(nodeids)):
        raise ValueError("invalid shard count or duplicate test IDs")
    groups = defaultdict(list)
    for nodeid in nodeids:
        groups[nodeid.split("::", 1)[0]].append(nodeid)
    if len(groups) < count:
        raise ValueError("not enough test files for nonempty shards")
    shards = [[] for _ in range(count)]
    # Keep a module's fixtures and ordering together; balance by collected cases.
    for _, members in sorted(groups.items(), key=lambda pair: (-len(pair[1]), pair[0])):
        target = min(range(count), key=lambda i: (len(shards[i]), i))
        shards[target].extend(members)
    return [sorted(shard) for shard in shards]


class Shard:
    def __init__(self, count: int, index: int) -> None:
        if not 0 <= index < count:
            raise ValueError("invalid shard index")
        self.count, self.index = count, index
        self.collected: list[str] = []
        self.selected: list[str] = []
        self.finished: list[str] = []

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items) -> None:
        self.collected = sorted(item.nodeid for item in items)
        self.selected = partition(self.collected, self.count)[self.index]
        wanted = set(self.selected)
        excluded = [item for item in items if item.nodeid not in wanted]
        items[:] = [item for item in items if item.nodeid in wanted]
        config.hook.pytest_deselected(items=excluded)

    def pytest_runtest_logfinish(self, nodeid, location) -> None:
        self.finished.append(nodeid)

    def receipt(self) -> dict:
        if not self.selected or sorted(self.finished) != self.selected:
            raise ValueError("selected tests did not all finish")
        return {"count": self.count, "index": self.index, "collected": self.collected,
                "selected": self.selected, "finished": sorted(self.finished)}


def verify(directory: Path, count: int) -> int:
    paths = sorted(directory.glob("shard-*.json"))
    if len(paths) != count:
        raise ValueError("missing or extra shard receipts")
    common = None
    indices = set()
    for path in paths:
        row = json.loads(path.read_text(encoding="utf-8"))
        index = row["index"]
        if (type(index) is not int or not 0 <= index < count or index in indices
                or row["count"] != count or path.name != f"shard-{index}.json"):
            raise ValueError("invalid or duplicate shard receipt")
        indices.add(index)
        manifest = row["collected"]
        if common is None:
            common = manifest
        if manifest != common or manifest != sorted(manifest):
            raise ValueError("test collection differs between runners")
        expected = partition(manifest, count)[index]
        if row["selected"] != expected or row["finished"] != expected:
            raise ValueError("incomplete or incorrect shard coverage")
    if common is None:
        raise ValueError("empty collection")
    return len(common)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--count", type=int, required=True)
    run.add_argument("--index", type=int, required=True)
    run.add_argument("--receipt", type=Path, required=True)
    check = sub.add_parser("verify")
    check.add_argument("--count", type=int, required=True)
    check.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "verify":
        total = verify(args.directory, args.count)
        print(f"Verified complete disjoint coverage of {total} collected tests")
        return 0
    args.receipt.unlink(missing_ok=True)
    shard = Shard(args.count, args.index)
    result = pytest.main(["-q", "--durations=25"], plugins=[shard])
    if result != 0:
        return int(result)
    receipt = shard.receipt()
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(receipt), encoding="utf-8")
    print(f"Shard {args.index}: {len(shard.selected)}/{len(shard.collected)} test cases finished")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
