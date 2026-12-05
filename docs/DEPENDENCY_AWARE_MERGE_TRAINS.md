# Dependency-aware merge trains

Owner-approved direction (2026-12-04): stacked draft slices are the Everward
development standard. Keep independent work moving while earlier slices wait
for CI, review or integration. This first implementation is a read-only
dependency frontier and a conservative guard in the legacy merger; it does not
grant new execution or merge authority.

## Observe the frontier

From an installed orchestrator checkout:

```powershell
python -m project_orchestrator.merge_train jweter/Project-Everward
```

The planner reads all pages of open pull requests and the actual default
branch. Each row names an exact observed head, its direct parent and root
when established. CHECK_EXISTING_GATES is not a readiness decision: the
existing merge controller must independently check ownership, native
preflight, fresh CI, review, security and exact-head identity. WAIT_FOR_PARENT
is a dependency wait, not a failed test. A missing parent, fork, malformed
identity, ambiguous branch or cycle is blocked rather than guessed.

## Reconciliation after a parent merges

Squash merges do not preserve ancestry. Never infer that a child is safe
merely from its parent's MERGED status, never merge a child into the parent
feature branch, and never force-push shared work. Preserve the old base and
child head before changing a target. Verify the merged parent and its actual
merge commit on main, compare the intended child-only diff with the candidate
diff against the live main, and preserve all unique child changes. If the
comparison fails, route a bounded reconciliation task rather than auto-retarget.
Revalidate native preflight, CI and independent review after any head/base
change. Re-observe on every transition.

## Next integration milestones

- Add guarded reconciliation planning with exact parent/base/merge SHA and
  patch equivalence evidence; automate mutation only through the existing
  authorized controller and never bypass review or CI.
- Detect path and shared-contract overlaps before assigning independent roots
  to workers; branch topology alone does not prove conflict-free work.
- Add deterministic integration/playtest evidence keyed to candidate head and
  measure verified delivered capabilities, elapsed time and repair churn.
- Reuse existing build cache and worker allocator; no new scheduling service,
  paid workload, branch protection changes or runtime authority is implied.

The active portfolio merger retains its existing BASE_NOT_MAIN rule. The
legacy green-PR merger now also refuses missing or non-main base identities.
