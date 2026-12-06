"""Native CI context evidence; records observed inputs, not acceptance authority."""
from __future__ import annotations

import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from typing import Any, Mapping


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True).encode("utf-8")).hexdigest()


def run_identity(env: Mapping[str, str]) -> dict[str, str]:
    identity = {key: env.get(key, "") for key in
                ("GITHUB_REPOSITORY", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_SHA")}
    if (not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", identity["GITHUB_REPOSITORY"])
            or not re.fullmatch(r"[1-9][0-9]*", identity["GITHUB_RUN_ID"])
            or not re.fullmatch(r"[1-9][0-9]*", identity["GITHUB_RUN_ATTEMPT"])
            or not re.fullmatch(r"[0-9a-f]{40}", identity["GITHUB_SHA"])):
        raise ValueError("missing or invalid GitHub run identity")
    return identity


def _command(root: Path, *args: str) -> bytes:
    return subprocess.check_output(args, cwd=root, timeout=30, stderr=subprocess.PIPE)


def capture_context(root: Path, env: Mapping[str, str]) -> dict[str, Any]:
    """Capture allowlisted runner metadata and tracked test/config input tree.

    The checked-out PR merge commit is distinct from the PR head SHA reported
    by the GitHub runs API. These receipts must later be linked independently.
    """
    identity = run_identity(env)
    checkout = _command(root, "git", "rev-parse", "HEAD").decode("ascii").strip()
    if checkout != identity["GITHUB_SHA"]:
        raise ValueError("checked out commit does not match GitHub run identity")
    paths = ("tests", "pyproject.toml", "conftest.py", "pytest.ini", "setup.cfg", "tox.ini")
    if _command(root, "git", "status", "--porcelain", "--untracked-files=no", "--", *paths).strip():
        raise ValueError("tracked test inputs are dirty")
    tree = _command(root, "git", "ls-tree", "-r", "-z", "HEAD", "--", *paths)
    if not tree:
        raise ValueError("tracked test input tree missing")
    packages = sorted({(re.sub(r"[-_.]+", "-", dist.metadata["Name"]).lower(), dist.version)
                       for dist in metadata.distributions() if dist.metadata.get("Name")})
    environment = {
        "python": platform.python_version(),
        "implementation": sys.implementation.name,
        "os": platform.system(),
        "os_version": platform.version(),
        "machine": platform.machine(),
        "logical_cpus": os.cpu_count(),
        "runner_image_os": env.get("ImageOS", ""),
        "runner_image_version": env.get("ImageVersion", ""),
        "git_version": _command(root, "git", "--version").decode("utf-8").strip(),
        "node_version": _command(root, "node", "--version").decode("utf-8").strip(),
        "packages": [list(pair) for pair in packages],
    }
    return {"schema_version": 1, "identity": identity,
            "tracked_test_inputs_sha256": hashlib.sha256(tree).hexdigest(),
            "environment": environment, "environment_sha256": digest(environment)}


def summarize_context(rows: list[dict[str, Any]], identity: dict[str, str]) -> dict[str, Any]:
    """Called only after existing full collection/coverage verification."""
    if not rows:
        raise ValueError("missing shard context receipts")
    expected = run_identity(identity)
    manifests = set()
    input_hashes = set()
    environments = []
    complete = True
    for row in rows:
        context = row.get("native_context")
        if (not isinstance(context, dict) or context.get("schema_version") != 1
                or context.get("identity") != expected):
            raise ValueError("missing or mismatched shard run identity")
        source = context.get("tracked_test_inputs_sha256")
        environment = context.get("environment")
        if not isinstance(source, str) or not re.fullmatch(r"[0-9a-f]{64}", source):
            raise ValueError("invalid test input digest")
        if not isinstance(environment, dict) or context.get("environment_sha256") != digest(environment):
            raise ValueError("invalid environment digest")
        manifests.add(digest(row["collected"]))
        input_hashes.add(source)
        environments.append(context["environment_sha256"])
        required = ("python", "implementation", "os", "os_version", "machine",
                    "runner_image_os", "runner_image_version", "git_version", "node_version")
        complete = complete and all(isinstance(environment.get(key), str) and bool(environment[key])
                                    for key in required)
        complete = complete and type(environment.get("logical_cpus")) is int and environment["logical_cpus"] > 0
        complete = complete and isinstance(environment.get("packages"), list) and bool(environment["packages"])
    if len(manifests) != 1 or len(input_hashes) != 1:
        raise ValueError("inconsistent shard test input context")
    return {
        "schema_version": 1, "identity": expected,
        "authority": "OBSERVATION_ONLY", "test_count": len(rows[0]["collected"]),
        "collection_sha256": next(iter(manifests)),
        "tracked_test_inputs_sha256": next(iter(input_hashes)),
        "workload_sha256": digest([next(iter(manifests)), next(iter(input_hashes))]),
        "runner_environment_sha256": sorted(environments),
        "environment_sha256": digest(sorted(environments)) if complete else None,
        "environment_metadata_complete": complete,
        "limitations": [
            "tracked test/config tree and collected IDs are not a proof of identical runtime behavior",
            "runner metadata is not a measurement of hardware performance, load, or free space",
            "run and checkout identity require independent verification against GitHub",
            "no experiment acceptance or authority is conferred",
        ],
    }
