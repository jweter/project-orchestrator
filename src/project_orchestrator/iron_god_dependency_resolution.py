"""Dependency resolution (roadmap section 3.1 / Phase 6: Capability
Compiler).

The existing single-graph dependency/cycle check lives in
scripts/project_capability_graph.py (used by IG-060) and is not
duplicated here. This module instead resolves a capability's declared
dependencies against actual Git ground truth
(iron_god_state_reconstruction.py, IG-056) rather than trusting the
capability graph's self-reported completion state -- mirroring
iron_god_protected_work_audit.py's (IG-058) role as a second,
independent re-verification layer. A dependency is RESOLVED only when
Git ground truth reconstructs it as ACCEPTED; anything else
(NO_CANDIDATE, CANDIDATE_UNACCEPTED, AMBIGUOUS) is UNRESOLVED,
regardless of what the capability graph itself claims. This module
performs no ref or Git mutation -- it only composes IG-056's read-only
reconstruction.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .iron_god_state_reconstruction import ACCEPTED, reconstruct_slice_state

RESOLVED = "RESOLVED"
UNRESOLVED = "UNRESOLVED"


class DependencyResolutionError(RuntimeError):
    """Raised when a dependency has no known milestone mapping."""


@dataclass(frozen=True)
class DependencyResolution:
    capability_id: str
    dependency_id: str
    status: str
    reason: str


def resolve_dependencies(
    repo_root: Path,
    capability_id: str,
    depends_on: tuple[str, ...],
    *,
    milestone_id_by_capability: dict[str, str],
) -> tuple[DependencyResolution, ...]:
    """Resolve each of `depends_on` against Git ground truth.

    Raises DependencyResolutionError if a dependency id has no entry
    in `milestone_id_by_capability` -- an unmapped dependency is never
    silently treated as resolved or unresolved.
    """
    def valid_id(value: object) -> bool:
        return isinstance(value, str) and bool(value.strip()) and value == value.strip()

    if not valid_id(capability_id):
        raise DependencyResolutionError("invalid capability identity")
    if not isinstance(depends_on, tuple) or not all(valid_id(dep) for dep in depends_on):
        raise DependencyResolutionError("invalid dependency identities")
    if capability_id in depends_on or len(set(depends_on)) != len(depends_on):
        raise DependencyResolutionError("self or duplicate dependency")
    if not isinstance(milestone_id_by_capability, dict):
        raise DependencyResolutionError("invalid milestone mapping")
    # Validate the entire supplied mapping, including aliases to capabilities
    # outside this dependency set. A single milestone cannot be assigned to
    # several distinct capabilities by an ambiguous mapping.
    if any(not valid_id(cap) or not valid_id(mid)
           for cap, mid in milestone_id_by_capability.items()):
        raise DependencyResolutionError("invalid milestone identity")
    if len(set(milestone_id_by_capability.values())) != len(milestone_id_by_capability):
        raise DependencyResolutionError("ambiguous milestone mapping")
    if any(dep not in milestone_id_by_capability for dep in depends_on):
        raise DependencyResolutionError("missing dependency milestone mapping")

    results: list[DependencyResolution] = []
    for dependency_id in depends_on:
        milestone_id = milestone_id_by_capability[dependency_id]
        state = reconstruct_slice_state(repo_root, dependency_id, milestone_id)

        if state.status == ACCEPTED:
            results.append(
                DependencyResolution(
                    capability_id=capability_id,
                    dependency_id=dependency_id,
                    status=RESOLVED,
                    reason=f"Git ground truth reconstructs {dependency_id!r} as ACCEPTED",
                )
            )
        else:
            results.append(
                DependencyResolution(
                    capability_id=capability_id,
                    dependency_id=dependency_id,
                    status=UNRESOLVED,
                    reason=(
                        f"Git ground truth reconstructs {dependency_id!r} as "
                        f"{state.status}, not ACCEPTED"
                    ),
                )
            )
    return tuple(results)
