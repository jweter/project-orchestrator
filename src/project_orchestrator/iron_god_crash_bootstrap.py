"""Crash/reboot bootstrap (roadmap section 16: State Reconstruction).

Cross-references the orphan-worktree scan (local_orphan_worktree_scan.py,
IG-026) against the set of worktree directory names the current
known-slice registry expects. A worktree whose name is not in that
registry is reported ORPHANED; a known name with unresolved evidence is
QUARANTINED. Their recommended action is
ANCHOR_AND_REVIEW: anchor the work with a recovery ref (IG-023) and
queue it for human/future review. This module never recommends
deletion, regardless of a worktree's own missing/dirty/ambiguous
state, per the roadmap: "Ambiguous work is quarantined. It is never
silently deleted." It performs no Git or ref mutation itself -- it
only classifies already-observed worktree state.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from .local_orphan_worktree_scan import WorktreeClassification

KNOWN = "KNOWN"
QUARANTINED = "QUARANTINED"
ORPHANED = "ORPHANED"

NO_ACTION = "NO_ACTION"
ANCHOR_AND_REVIEW = "ANCHOR_AND_REVIEW"


@dataclass(frozen=True)
class BootstrapEntry:
    worktree_name: str
    classification: str
    recovery_action: str
    reason: str


def bootstrap_classify(
    worktree_classifications: tuple[WorktreeClassification, ...],
    known_worktree_names: frozenset[str],
) -> tuple[BootstrapEntry, ...]:
    """Classify each discovered worktree as KNOWN or ORPHANED.

    `known_worktree_names` is the set of worktree directory names the
    current known-slice registry expects. A name present there is KNOWN with NO_ACTION only if its evidence is
    unambiguous and clean. Unresolved known entries are QUARANTINED. A name absent is ORPHANED with
    ANCHOR_AND_REVIEW -- always, regardless of the worktree's own
    missing/dirty/ambiguous classification. This function never
    produces a delete/discard recommendation.
    """
    entries: list[BootstrapEntry] = []
    names = Counter(item.entry.path.name.casefold() for item in worktree_classifications)
    for classification in worktree_classifications:
        name = classification.entry.path.name
        if name in known_worktree_names and (
            names[name.casefold()] != 1
            or classification.missing or classification.dirty or classification.ambiguous
            or classification.entry.locked or classification.entry.prunable
            or classification.entry.bare or classification.entry.detached
            or not isinstance(classification.entry.head, str)
            or not re.fullmatch(r"[0-9a-f]{40}", classification.entry.head)
            or classification.entry.head == "0"*40
            or not isinstance(classification.entry.branch, str)
            or not classification.entry.branch.startswith("refs/heads/")
            or classification.ignored_untracked_paths
            or classification.assume_unchanged_paths or classification.skip_worktree_paths
        ):
            entries.append(BootstrapEntry(
                worktree_name=name, classification=QUARANTINED,
                recovery_action=ANCHOR_AND_REVIEW,
                reason="registered name is insufficient: unresolved worktree evidence; preserve and review",
            ))
        elif name in known_worktree_names:
            entries.append(
                BootstrapEntry(
                    worktree_name=name,
                    classification=KNOWN,
                    recovery_action=NO_ACTION,
                    reason="worktree directory name matches the known-slice registry",
                )
            )
        else:
            entries.append(
                BootstrapEntry(
                    worktree_name=name,
                    classification=ORPHANED,
                    recovery_action=ANCHOR_AND_REVIEW,
                    reason=(
                        "worktree directory name is not in the known-slice "
                        "registry; anchor with a recovery ref and queue for "
                        "human/future review, never delete"
                    ),
                )
            )
    return tuple(entries)
