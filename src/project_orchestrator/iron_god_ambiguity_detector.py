"""Ambiguity detector (roadmap section 3.1 / section 23: "Knowledge
Engine Capability Compiler").

Composes IG-063's decomposition decision
(iron_god_slice_decomposition.py) and IG-064's Git-ground-truth
dependency resolution (iron_god_dependency_resolution.py) for the
same capability to detect a contradiction neither module alone can
see: a decomposition says DECOMPOSED (ready to build, no product
direction needed) while Git ground truth says at least one of its
dependencies is still UNRESOLVED. That contradiction is reported
AMBIGUOUS, reusing the roadmap's own quarantine principle
("Ambiguous work is quarantined. It is never silently deleted") as
quarantine-not-dispatch: the capability is never silently treated as
ready. A non-DECOMPOSED decomposition (DIRECTION_REQUIRED or
AWAITING_VERIFICATION) passes through as NOT_APPLICABLE, since IG-063
already resolved its own status and this module never re-decides it.
This module performs no mutation -- it is a pure cross-check.
"""

from __future__ import annotations

from dataclasses import dataclass

from .iron_god_dependency_resolution import RESOLVED, UNRESOLVED, DependencyResolution
from .iron_god_slice_decomposition import DECOMPOSED, SliceDecomposition

CLEAR = "CLEAR"
AMBIGUOUS = "AMBIGUOUS"
NOT_APPLICABLE = "NOT_APPLICABLE"


class AmbiguityDetectorError(RuntimeError):
    """Raised when a dependency resolution's capability_id does not
    match the decomposition it is being checked against."""


@dataclass(frozen=True)
class AmbiguityCheck:
    capability_id: str
    status: str
    reason: str
    unresolved_dependencies: tuple[str, ...]


def detect_ambiguity(
    decomposition: SliceDecomposition,
    dependency_resolutions: tuple[DependencyResolution, ...] | None,
) -> AmbiguityCheck:
    """Cross-check `decomposition` against `dependency_resolutions`.

    None explicitly selects graph-only planning. Otherwise every declared
    dependency needs one matching, recognized resolution; missing evidence
    is ambiguous and malformed or contradictory evidence raises.
    """
    # None is an explicit graph-only planning mode, not Git evidence.
    expected = decomposition.depends_on
    if (not isinstance(expected, tuple)
            or any(not isinstance(dep, str) or not dep.strip() or dep != dep.strip()
                   for dep in expected)
            or len(set(expected)) != len(expected)
            or decomposition.capability_id in expected):
        raise AmbiguityDetectorError("invalid declared dependency identities")
    observed: dict[str, str] = {}
    if dependency_resolutions is not None:
        for resolution in dependency_resolutions:
            if resolution.capability_id != decomposition.capability_id:
                raise AmbiguityDetectorError(
                    f"dependency resolution for {resolution.capability_id!r} does "
                    f"not match decomposition capability_id "
                    f"{decomposition.capability_id!r}"
                )
            dep = resolution.dependency_id
            if (not isinstance(dep, str) or dep not in expected or dep in observed):
                raise AmbiguityDetectorError("unexpected or duplicate dependency evidence")
            if resolution.status not in (RESOLVED, UNRESOLVED):
                raise AmbiguityDetectorError("unknown dependency evidence status")
            observed[dep] = resolution.status

    if decomposition.status != DECOMPOSED:
        return AmbiguityCheck(
            capability_id=decomposition.capability_id,
            status=NOT_APPLICABLE,
            reason=(
                f"decomposition status is {decomposition.status}, not "
                "DECOMPOSED; IG-063 already resolved its own status"
            ),
            unresolved_dependencies=(),
        )

    if dependency_resolutions is None:
        return AmbiguityCheck(
            capability_id=decomposition.capability_id,
            status=CLEAR,
            reason="graph-only planning; no local Git dependency evidence requested",
            unresolved_dependencies=(),
        )

    unresolved = tuple(dep for dep in expected if observed.get(dep) != RESOLVED)
    if unresolved:
        return AmbiguityCheck(
            capability_id=decomposition.capability_id,
            status=AMBIGUOUS,
            reason=(
                "decomposition says DECOMPOSED but Git ground truth has "
                "missing or unresolved dependencies; never silently dispatched"
            ),
            unresolved_dependencies=unresolved,
        )

    return AmbiguityCheck(
        capability_id=decomposition.capability_id,
        status=CLEAR,
        reason=(
            "decomposition is DECOMPOSED and Git ground truth confirms all "
            "dependencies resolved"
        ),
        unresolved_dependencies=(),
    )
