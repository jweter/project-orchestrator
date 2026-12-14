"""Recovery reconstruction report (roadmap section 32: Definition of
Done -- "Reboot Azathoth. The engine reconstructs: accepted baseline,
queued publication, candidates, active work, leases -- without
duplicate execution.").

Closes the composition gap found in the 2026-10-16 Definition-of-Done
gap analysis: the individual reconstruction primitives all exist and
are tested in isolation -- local_orphan_worktree_scan.py's read-only
worktree inventory (IG-026), iron_god_state_reconstruction.py's
per-slice Git-ground-truth reconstruction (IG-056),
iron_god_crash_bootstrap.py's KNOWN/ORPHANED worktree classification
against the known-slice registry (IG-057) -- but nothing had
composed them into one consolidated report answering the whole
Definition-of-Done sentence in a single call. This module is that
composition.

It performs no reboot, no Git mutation, and no deletion -- it is a
pure, read-only, dry-run proof: run it any time (not only after an
actual reboot) to answer whether reconstruction would be correct
right now. Ambiguous or orphaned state is always surfaced, never
silently resolved, per the roadmap's own quarantine principle.

2026-10-16 fail-closed fix: `clean` previously returned True for a
report built from zero evidence (no slices requested, no worktrees
scanned) -- checking nothing was being conflated with checking
everything and finding it clean. `clean` now also requires
`has_coverage`. Note: this report's current coverage is limited to
worktrees and per-slice candidate/milestone refs; it does not yet
independently cover queued publications, active work, leases, or
event-journal state -- broadening that is a larger, separate
composition slice, not folded into this fix.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .iron_god_crash_bootstrap import ORPHANED, QUARANTINED, BootstrapEntry, bootstrap_classify
from .iron_god_state_reconstruction import (
    AMBIGUOUS,
    ReconstructionEvidenceError,
    _git_read,
    ReconstructedSliceState,
    reconstruct_slice_state,
)
from .local_orphan_worktree_scan import WorktreeClassification, scan_worktrees


@dataclass(frozen=True)
class SliceReconstructionRequest:
    slice_id: str
    milestone_id: str


@dataclass(frozen=True)
class RecoveryReconstructionReport:
    slice_states: tuple[ReconstructedSliceState, ...]
    worktree_bootstrap: tuple[BootstrapEntry, ...]
    worktree_classifications: tuple[WorktreeClassification, ...]
    inventory_issues: tuple[str, ...] = ()

    @property
    def has_ambiguous_slice(self) -> bool:
        return any(state.status == AMBIGUOUS for state in self.slice_states)

    @property
    def has_orphaned_worktree(self) -> bool:
        return any(
            entry.classification == ORPHANED for entry in self.worktree_bootstrap
        )

    @property
    def has_quarantined_worktree(self) -> bool:
        return any(entry.classification == QUARANTINED for entry in self.worktree_bootstrap)

    @property
    def has_coverage(self) -> bool:
        """True only when at least one slice was reconstructed and at
        least one worktree was scanned. Checking nothing must never
        be reported as clean -- a report built from zero evidence
        answers nothing about recovery correctness."""
        return len(self.slice_states) > 0 and len(self.worktree_classifications) > 0

    @property
    def clean(self) -> bool:
        """True only when there is coverage AND nothing ambiguous or
        orphaned was found within it -- the proof that reconstruction
        would be unambiguous right now. A report with no coverage
        (nothing was actually checked) is never clean, regardless of
        the absence of findings."""
        return (
            self.has_coverage
            and not self.has_ambiguous_slice
            and not self.has_orphaned_worktree
            and not self.has_quarantined_worktree
            and not self.inventory_issues
        )


def _inventory(repo: Path) -> tuple[str, ...]:
    # Include the full candidate and milestone namespaces, not only the
    # caller's selected requests. Preserve unclassified refs for review.
    raw = _git_read(repo, "for-each-ref", "--format=%(refname)%09%(objectname)%09%(symref)",
                    "refs/iron-god/candidate", "refs/iron-god/milestone")
    return tuple(sorted(raw.splitlines()))


def _inventory_identities(rows: tuple[str, ...]) -> dict[str, str]:
    """Parse direct, exact protected ref identities; never accept symbolic pins."""
    identities: dict[str, str] = {}
    for line in rows:
        fields = line.split("\t")
        if len(fields) not in (2, 3):
            raise ReconstructionEvidenceError("REF_INVENTORY_INVALID")
        name, sha = fields[:2]
        if (not name.startswith(("refs/iron-god/candidate/", "refs/iron-god/milestone/"))
                or name in identities or (len(fields) == 3 and fields[2])
                or not re.fullmatch(r"[0-9a-f]{40}", sha) or sha == "0"*40):
            raise ReconstructionEvidenceError("REF_INVENTORY_INVALID")
        identities[name] = sha
    return identities


def build_recovery_reconstruction_report(
    repo_root: Path,
    state_root: Path,
    slice_requests: tuple[SliceReconstructionRequest, ...],
    known_worktree_names: frozenset[str],
) -> RecoveryReconstructionReport:
    """Compose a full recovery-reconstruction report.

    Reconstructs every slice in `slice_requests` purely from Git
    ground truth (IG-056), scans all registered worktrees (IG-026),
    and classifies each discovered worktree against
    `known_worktree_names` (IG-057). Nothing here mutates anything --
    this is always safe to run as a dry-run proof, with or without an
    actual reboot having occurred. Propagates scan_worktrees' own
    OwnerControlActive unchanged if owner control is active or
    unverified for `state_root`.
    """
    issues: list[str] = []
    expected = {f"refs/iron-god/candidate/{item.slice_id}" for item in slice_requests}
    expected.update(f"refs/iron-god/milestone/{item.milestone_id}" for item in slice_requests)
    if len({item.slice_id.casefold() for item in slice_requests}) != len(slice_requests):
        issues.append("DUPLICATE_SLICE_REQUEST")
    if len({item.milestone_id.casefold() for item in slice_requests}) != len(slice_requests):
        issues.append("DUPLICATE_MILESTONE_REQUEST")
    try:
        before = _inventory(repo_root)
    except (ReconstructionEvidenceError, OSError, subprocess.TimeoutExpired):
        before = None
        issues.append("REF_INVENTORY_UNAVAILABLE")
    slice_states = tuple(
        reconstruct_slice_state(repo_root, request.slice_id, request.milestone_id)
        for request in slice_requests
    )
    worktree_classifications = tuple(scan_worktrees(repo_root, state_root))
    worktree_bootstrap = bootstrap_classify(
        worktree_classifications, known_worktree_names
    )

    observed_names = {row.entry.path.name for row in worktree_classifications}
    for name in sorted(known_worktree_names - observed_names):
        issues.append(f"REGISTERED_WORKTREE_NOT_OBSERVED:{name}")
    try:
        after = _inventory(repo_root)
        if before != after:
            issues.append("REF_INVENTORY_CHANGED")
        identities = _inventory_identities(after)
        for name in identities:
            if name not in expected:
                issues.append(f"UNCLASSIFIED_PROTECTED_REF:{name}")
        # A ref may change and return to its old value during the scan.
        # Equal outer inventories alone cannot certify the intervening
        # per-slice observation. Bind every reported identity to them.
        for request, observed in zip(slice_requests, slice_states, strict=True):
            if (observed.slice_id != request.slice_id
                    or observed.candidate_sha != identities.get(
                        f"refs/iron-god/candidate/{request.slice_id}")
                    or observed.milestone_sha != identities.get(
                        f"refs/iron-god/milestone/{request.milestone_id}")):
                issues.append(f"SLICE_INVENTORY_MISMATCH:{request.slice_id}")
    except (ReconstructionEvidenceError, OSError, subprocess.TimeoutExpired):
        issues.append("REF_INVENTORY_UNAVAILABLE")
    return RecoveryReconstructionReport(
        slice_states=slice_states,
        worktree_bootstrap=worktree_bootstrap,
        worktree_classifications=worktree_classifications,
        inventory_issues=tuple(dict.fromkeys(issues)),
    )
