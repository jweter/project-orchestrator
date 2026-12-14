"""Duplicate-work suppression (roadmap section 3.1 / Phase 6:
Capability Compiler, final deliverable).

Given a batch of SliceSpecs (iron_god_slicespec_generator.py, IG-066)
that may have been independently generated from different compiler
inputs for the same underlying capability, suppresses the duplicates:
a capability is scoped per repository. Preserve the existing one-active-slice
policy for each (repository, capability_id) pair, but distinguish an exact
duplicate from a different increment that must remain pending. Only identical
contracts (excluding slice_id) are duplicates; other contracts are explicitly
DEFERRED, never reported as completed or redundant.

A distinct slice_id collision (two different specs claiming the same
slice_id) is a more severe ambiguity than an ordinary duplicate and
raises rather than being processed. This module performs no file or
state mutation.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .iron_god_slicespec_generator import SliceSpec

KEPT = "KEPT"
SUPPRESSED = "SUPPRESSED"
DEFERRED = "DEFERRED"


class DuplicateSuppressionError(RuntimeError):
    """Raised when two distinct SliceSpecs share the same slice_id."""


@dataclass(frozen=True)
class DuplicateSuppressionResult:
    slice_id: str
    status: str
    duplicate_of_slice_id: str | None
    reason: str
    deferred_by_slice_id: str | None = None


def suppress_duplicate_work(
    specs: tuple[SliceSpec, ...],
) -> tuple[DuplicateSuppressionResult, ...]:
    """Decide KEPT, SUPPRESSED or DEFERRED for each spec in `specs`, in order.

    The first spec seen for a repository/capability pair is KEPT.
    Equivalent contracts are SUPPRESSED; distinct contracts are DEFERRED
    behind that first slice, preserving the serial-per-capability policy.
    Repeated slice identities remain ambiguous and raise.
    """
    first_seen: dict[tuple[str, str], SliceSpec] = {}
    seen_slice_ids: set[str] = set()
    results: list[DuplicateSuppressionResult] = []

    for spec in specs:
        if not isinstance(spec, SliceSpec) or any(
            not isinstance(value, str) or not value.strip() or value != value.strip()
            for value in (spec.slice_id, spec.repository, spec.capability_id)
        ):
            raise DuplicateSuppressionError("invalid SliceSpec identity")
        if spec.slice_id in seen_slice_ids:
            raise DuplicateSuppressionError(
                f"slice_id {spec.slice_id!r} appears on more than one SliceSpec"
            )
        seen_slice_ids.add(spec.slice_id)

        key = (spec.repository, spec.capability_id)
        if key not in first_seen:
            first_seen[key] = spec
            results.append(
                DuplicateSuppressionResult(
                    slice_id=spec.slice_id,
                    status=KEPT,
                    duplicate_of_slice_id=None,
                    reason=(
                        f"first SliceSpec seen for capability "
                        f"{spec.capability_id!r} in repository "
                        f"{spec.repository!r}"
                    ),
                )
            )
        else:
            first = first_seen[key]
            if replace(spec, slice_id=first.slice_id) == first:
                results.append(DuplicateSuppressionResult(
                    slice_id=spec.slice_id, status=SUPPRESSED,
                    duplicate_of_slice_id=first.slice_id,
                    reason=f"duplicates {first.slice_id!r}: identical slice contract",
                ))
            else:
                results.append(DuplicateSuppressionResult(
                    slice_id=spec.slice_id, status=DEFERRED,
                    duplicate_of_slice_id=None,
                    reason=f"distinct work deferred behind {first.slice_id!r}",
                    deferred_by_slice_id=first.slice_id,
                ))
    return tuple(results)
