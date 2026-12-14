"""Runner manifest enforcement (roadmap section 4.2: Runner
Authority; Phase 7: Event-Driven Scheduler).

"Runner selection must remain unchanged from planning through
execution... The worker must prove that it executed under that same
authority." Enforces an exact match between the runner requirement
tags a SliceSpec (iron_god_slicespec_generator.py, IG-066) declared
at planning time and what a worker reports it executed under -- not
a superset, not a subset. Any drift (missing or extra tags) is a
VIOLATION, fail-closed, since the roadmap specifically names
"planner selecting Claude while another runner executes" as the
failure this exists to prevent. This module performs no execution or
scheduling itself; it only compares an already-declared manifest
against an already-reported execution fact.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from .iron_god_slicespec_generator import SliceSpec

CONFORMS = "CONFORMS"
VIOLATION = "VIOLATION"


@dataclass(frozen=True)
class RunnerEnforcementDecision:
    status: str
    declared_runner_requirements: tuple[str, ...]
    executed_runner_tags: tuple[str, ...]
    missing_tags: tuple[str, ...]
    unexpected_tags: tuple[str, ...]
    reason: str


def _identity(value: object) -> bool:
    return (isinstance(value, str) and bool(value.strip())
            and value == value.strip()
            and not any(ord(char) < 32 for char in value))


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate execution grant field")
        result[key] = value
    return result


def read_grant_execution_identity(path: Path) -> tuple[str, str] | None:
    """Read the existing v5 grant's exact runner and runtime; never infer them.

    Reject malformed or ambiguous JSON, unsupported schema versions and
    malformed identities before the worker can compare its launch arguments.
    The grant lifecycle and resource lease checks remain separate authority.
    """
    try:
        grant = json.loads(path.read_text(encoding="utf-8"),
                           object_pairs_hook=_unique_object)
        if not isinstance(grant, dict) or type(grant.get("schema_version")) is not int:
            return None
        if grant["schema_version"] != 5:
            return None
        authority = grant["execution_slice"]
        if not isinstance(authority, dict):
            return None
        runner, runtime = authority["runner_id"], authority["execution_runtime"]
        if not _identity(runner) or not _identity(runtime):
            return None
        # If the issuer also records a top-level identity, it cannot
        # disagree with the immutable slice authority.
        for name, expected in (("runner_id", runner), ("execution_runtime", runtime)):
            if name in grant and grant[name] != expected:
                return None
        return runner, runtime
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def enforce_runner_manifest(
    spec: SliceSpec,
    executed_runner_tags: tuple[str, ...],
) -> RunnerEnforcementDecision:
    """Compare `spec.runner_requirements` against what was actually
    executed under. Requires an exact set match; any missing or
    unexpected tag is a VIOLATION."""
    def valid_tags(value):
        return (isinstance(value, tuple) and all(_identity(tag) for tag in value)
                and len(set(value)) == len(value))

    if not valid_tags(spec.runner_requirements) or not valid_tags(executed_runner_tags):
        return RunnerEnforcementDecision(
            status=VIOLATION,
            declared_runner_requirements=spec.runner_requirements,
            executed_runner_tags=executed_runner_tags,
            missing_tags=(), unexpected_tags=(),
            reason="runner manifest tags are malformed or ambiguous",
        )
    declared = set(spec.runner_requirements)
    executed = set(executed_runner_tags)
    missing = tuple(sorted(declared - executed))
    unexpected = tuple(sorted(executed - declared))

    if missing or unexpected:
        return RunnerEnforcementDecision(
            status=VIOLATION,
            declared_runner_requirements=spec.runner_requirements,
            executed_runner_tags=executed_runner_tags,
            missing_tags=missing,
            unexpected_tags=unexpected,
            reason=(
                "executed runner tags do not exactly match the SliceSpec's "
                "declared runner_requirements"
            ),
        )

    return RunnerEnforcementDecision(
        status=CONFORMS,
        declared_runner_requirements=spec.runner_requirements,
        executed_runner_tags=executed_runner_tags,
        missing_tags=(),
        unexpected_tags=(),
        reason="executed runner tags exactly match declared runner_requirements",
    )
