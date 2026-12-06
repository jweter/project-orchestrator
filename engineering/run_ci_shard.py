"""Deterministic file-level CI sharding with an exact collection/coverage receipt."""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import time

import pytest

if __package__:
    from .ci_experiment_context import capture_context, digest, run_identity, summarize_context
else:
    from ci_experiment_context import capture_context, digest, run_identity, summarize_context


def load_profile(path: Path | None) -> dict[str, dict[str, int]]:
    if path is None:
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("modules"), dict):
        raise ValueError("invalid timing profile schema")
    for name, row in data["modules"].items():
        if (not isinstance(name, str) or not isinstance(row, dict)
                or type(row.get("cases")) is not int or row["cases"] <= 0
                or type(row.get("milliseconds")) is not int or row["milliseconds"] < 0):
            raise ValueError("invalid module timing")
    return data["modules"]


def group_key(nodeid: str, split_modules: frozenset[str]) -> str:
    """Only explicitly reviewed modules may split; keep classes and parameter families together."""
    module, _, test = nodeid.partition("::")
    if module not in split_modules or not test:
        return module
    return module + "::" + test.split("[", 1)[0].split("::", 1)[0]


def partition(nodeids: list[str], count: int,
              profile: dict[str, dict[str, int]] | None = None, *,
              split_modules: frozenset[str] = frozenset()) -> list[list[str]]:
    if count < 1 or len(nodeids) != len(set(nodeids)):
        raise ValueError("invalid shard count or duplicate test IDs")
    groups = defaultdict(list)
    for nodeid in nodeids:
        groups[group_key(nodeid, split_modules)].append(nodeid)
    if len(groups) < count:
        raise ValueError("not enough test files for nonempty shards")
    shards = [[] for _ in range(count)]
    # Use measured module cost when available, scaled for changed case counts.
    # Unmeasured files use the observed mean per case, or count-only fallback.
    profile = profile or {}
    # A previous whole-module measurement is a useful initial estimate for
    # its newly split groups. Count each historical measurement only once.
    matched = {name if name in profile else name.split("::", 1)[0] for name in groups}
    known = [profile[name] for name in sorted(matched) if name in profile]
    cases = sum(row["cases"] for row in known)
    fallback = max(1, (sum(row["milliseconds"] for row in known) + cases - 1) // cases) if cases else 1
    costs = {}
    for name, members in groups.items():
        row = profile.get(name) or profile.get(name.split("::", 1)[0])
        costs[name] = (max(1, (row["milliseconds"] * len(members) + row["cases"] - 1) // row["cases"])
                       if row else len(members) * fallback)
    loads = [0] * count
    for name, members in sorted(groups.items(), key=lambda pair: (-costs[pair[0]], pair[0])):
        target = min(range(count), key=lambda i: (loads[i], len(shards[i]), i))
        shards[target].extend(members)
        loads[target] += costs[name]
    return [sorted(shard) for shard in shards]


class Shard:
    def __init__(self, count: int, index: int, profile=None, *, split_modules: frozenset[str] = frozenset()) -> None:
        if not 0 <= index < count:
            raise ValueError("invalid shard index")
        self.count, self.index = count, index
        self.collected: list[str] = []
        self.selected: list[str] = []
        self.finished: list[str] = []
        self.profile = profile or {}
        self.split_modules = split_modules
        self.started: dict[str, int] = {}
        self.module_ms: dict[str, int] = defaultdict(int)
        self.outcomes: dict[str, list[list]] = defaultdict(list)

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items) -> None:
        self.collected = sorted(item.nodeid for item in items)
        self.selected = partition(self.collected, self.count, self.profile, split_modules=self.split_modules)[self.index]
        wanted = set(self.selected)
        excluded = [item for item in items if item.nodeid not in wanted]
        items[:] = [item for item in items if item.nodeid in wanted]
        config.hook.pytest_deselected(items=excluded)

    def pytest_runtest_logstart(self, nodeid, location) -> None:
        self.started[nodeid] = time.monotonic_ns()

    def pytest_runtest_logreport(self, report) -> None:
        self.outcomes[report.nodeid].append([report.when, report.outcome, hasattr(report, "wasxfail")])

    def pytest_runtest_logfinish(self, nodeid, location) -> None:
        started = self.started.pop(nodeid)
        self.module_ms[group_key(nodeid, self.split_modules)] += max(0, (time.monotonic_ns() - started) // 1_000_000)
        self.finished.append(nodeid)

    def receipt(self) -> dict:
        if not self.selected or sorted(self.finished) != self.selected:
            raise ValueError("selected tests did not all finish")
        return {"count": self.count, "index": self.index, "collected": self.collected,
                "assignment_profile_sha256": digest(self.profile) if self.profile else None,
                "selected": self.selected, "finished": sorted(self.finished),
                "module_ms": dict(sorted(self.module_ms.items()))}


def verify(directory: Path, count: int, profile=None, *, write_profile: Path | None = None,
           split_modules: frozenset[str] = frozenset(),
           expected_collection: list[str] | None = None) -> int:
    paths = sorted(directory.glob("shard-*.json"))
    if len(paths) != count:
        raise ValueError("missing or extra shard receipts")
    common = None
    indices = set()
    timings = {}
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
        if row.get("assignment_profile_sha256") != (digest(profile) if profile else None):
            raise ValueError("assignment profile digest mismatch")
        expected = partition(manifest, count, profile, split_modules=split_modules)[index]
        if row["selected"] != expected or row["finished"] != expected:
            raise ValueError("incomplete or incorrect shard coverage")
        module_cases = defaultdict(int)
        for nodeid in expected:
            module_cases[group_key(nodeid, split_modules)] += 1
        module_ms = row.get("module_ms")
        if (not isinstance(module_ms, dict) or set(module_ms) != set(module_cases)
                or any(type(ms) is not int or ms < 0 for ms in module_ms.values())):
            raise ValueError("invalid or incomplete timing evidence")
        for name, cases in module_cases.items():
            timings[name] = {"cases": cases, "milliseconds": module_ms[name]}
    if common is None:
        raise ValueError("empty collection")
    if expected_collection is not None and common != expected_collection:
        raise ValueError("shard collection differs from independent reference collection")
    if write_profile is not None:
        write_profile.parent.mkdir(parents=True, exist_ok=True)
        write_profile.write_text(json.dumps({"schema": 1, "modules": timings}, sort_keys=True, indent=2),
                                 encoding="utf-8")
    return len(common)


class CollectionReference:
    """Capture the native collection without assigning or running tests."""

    def __init__(self) -> None:
        self.nodeids: list[str] = []

    @pytest.hookimpl(trylast=True)
    def pytest_collection_finish(self, session) -> None:
        self.nodeids = sorted(item.nodeid for item in session.items)


def scope_arguments(parser) -> None:
    # Optional qualification-only inputs; existing CI invocations stay unchanged.
    parser.add_argument("--ignore", action="append", default=[])
    parser.add_argument("--basetemp", type=Path)


def pytest_scope(args) -> list[str]:
    flags = [f"--ignore={path}" for path in args.ignore]
    if args.basetemp is not None:
        flags.extend(["--basetemp", str(args.basetemp)])
    return flags


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--count", type=int, required=True)
    run.add_argument("--index", type=int, required=True)
    run.add_argument("--receipt", type=Path, required=True)
    run.add_argument("--profile", type=Path)
    run.add_argument("--split-module", action="append", default=[])
    run.add_argument("--capture-context", action="store_true")
    run.add_argument("--capture-outcomes", action="store_true")
    scope_arguments(run)
    collect = sub.add_parser("collect-reference")
    collect.add_argument("--output", type=Path, required=True)
    scope_arguments(collect)
    check = sub.add_parser("verify")
    check.add_argument("--count", type=int, required=True)
    check.add_argument("--directory", type=Path, required=True)
    check.add_argument("--profile", type=Path)
    check.add_argument("--split-module", action="append", default=[])
    check.add_argument("--write-profile", type=Path)
    check.add_argument("--write-context", type=Path)
    check.add_argument("--expected-collection", type=Path)
    args = parser.parse_args()
    if args.command == "collect-reference":
        if args.output.exists():
            parser.error("reference output must be a new file")
        reference = CollectionReference()
        result = pytest.main(["-q", "--collect-only", *pytest_scope(args)], plugins=[reference])
        if result != 0:
            return int(result)
        ids = reference.nodeids
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("empty or duplicate reference collection")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(ids, output)
        print(f"Reference collection: {len(ids)} test cases")
        return 0
    if args.command == "verify":
        if args.write_context is not None:
            reserved = [p for p in (args.profile, args.write_profile) if p is not None]
            reserved.extend(args.directory.glob("shard-*.json"))
            if any(p.resolve() == args.write_context.resolve() or (
                p.exists() and args.write_context.exists() and p.samefile(args.write_context)
            ) for p in reserved):
                parser.error("--write-context must identify a distinct file")
            if args.write_context.exists():
                parser.error("--write-context must not overwrite existing evidence")
        if args.profile is not None and args.write_profile is not None:
            source, target = args.profile, args.write_profile
            if source.resolve() == target.resolve() or (
                source.exists() and target.exists() and source.samefile(target)
            ):
                parser.error("--profile and --write-profile must identify distinct files")
        reference = None
        if args.expected_collection is not None:
            source = args.expected_collection
            targets = [path for path in (args.write_profile, args.write_context) if path is not None]
            if any(source.resolve() == path.resolve() or (
                    source.exists() and path.exists() and source.samefile(path)) for path in targets):
                parser.error("reference collection and outputs must identify distinct files")
            reference = json.loads(source.read_text(encoding="utf-8"))
            if (not isinstance(reference, list) or not reference
                    or any(not isinstance(node, str) or not node for node in reference)
                    or reference != sorted(set(reference))):
                parser.error("invalid independent reference collection")
        profile = load_profile(args.profile)
        if args.write_profile is not None:
            args.write_profile.unlink(missing_ok=True)
        total = verify(args.directory, args.count, profile, write_profile=args.write_profile,
                       split_modules=frozenset(args.split_module), expected_collection=reference)
        if args.write_context is not None:
            rows = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(args.directory.glob("shard-*.json"))]
            context = summarize_context(rows, run_identity(os.environ))
            args.write_context.parent.mkdir(parents=True, exist_ok=True)
            with args.write_context.open("x", encoding="utf-8") as output:
                json.dump(context, output, sort_keys=True, indent=2)
        print(f"Verified complete disjoint coverage of {total} collected tests")
        return 0
    args.receipt.unlink(missing_ok=True)
    shard = Shard(args.count, args.index, load_profile(args.profile), split_modules=frozenset(args.split_module))
    context = capture_context(Path.cwd(), os.environ) if args.capture_context else None
    result = pytest.main(["-q", "--durations=25", *pytest_scope(args)], plugins=[shard])
    if result != 0:
        return int(result)
    receipt = shard.receipt()
    if args.capture_outcomes:
        if set(shard.outcomes) != set(shard.selected):
            raise ValueError("missing per-case test outcome evidence")
        receipt["outcomes"] = dict(shard.outcomes)
    if context is not None:
        receipt["native_context"] = context
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(receipt), encoding="utf-8")
    print(f"Shard {args.index}: {len(shard.selected)}/{len(shard.collected)} test cases finished")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
