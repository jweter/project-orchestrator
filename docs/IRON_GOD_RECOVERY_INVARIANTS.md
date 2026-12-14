# IG-008 - Recovery invariants

Scope: roadmap sections 12-16 and 32. This contract describes recovery
requirements; it does not authorize recovery writes, launch the engine,
or establish a successful physical reboot or state-loss demonstration.

## Evidence and authority

- Git retains code independently of the SQLite projection. Preserve
  candidate, accepted, recovery and release anchors and unresolved worktrees.
  Never infer a protected ref from a symbolic alias or missing object.
- Reconstruct from full worktree/ref inventory, commits, exact receipts,
  publication identities, event history and active process/lease identity.
  A clean partial inventory is not a complete bootstrap.
- Ref inventories must agree before and after observation, and individual
  slice observations must agree with the inventory. This detects observed
  inconsistencies, not every possible intervening concurrent mutation.
- Registered names alone are insufficient authority. Missing, dirty,
  hidden-index, detached, malformed, locked, prunable or ambiguous work
  is preserved for review. Never delete or force-reset to resolve doubt.
- A stale heartbeat is not proof of process death. Confirm identity,
  termination and fencing, preserve the work, then reconcile ownership.
  Uncertain liveness or competing ownership holds the affected slice.
- Pending integration: compare protected milestone, prior accepted base,
  accepted ref and receipt. Reverify native evidence and authority before
  advancing Git CAS or finalizing SQLite. A mismatch is a recovery hold.
- Publication recovery is independent: re-observe exact remote identity
  and journal before retrying. Never revoke local acceptance merely for
  a GitHub outage or failed publication. Preserve successor jobs.
- No recovery action overrides Give Me Control. Mutations require current
  authenticated owner authority, exact identity and applicable controller
  fences. No autonomous startup from an advisory report.

## Existing proof and remaining coverage

The repository has worktree classification, candidate/milestone ref
reconstruction, acceptance prepare/finalize recovery, lease recovery,
consistent backup/export and off-device checkpoint primitives. The
reconstruction report checks only worktree names and candidate/milestone
refs; even a clean report cannot authenticate active lease/process
identity, accepted baseline, publication queue, receipts or journal.
Exact registered worktree path/commit binding, integrated inventory,
reboot, destroyed-state reconstruction and recovery-exposure demonstration
remain required before declaring the live recovery exit criterion met.
