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

## Isolated reconciliation proof (second slice)

```powershell
python -m project_orchestrator.merge_train_reconciliation jweter/Project-Everward C:\IronGod\TestTemp\everward-proof 621 622
```

Use a complete, isolated HTTPS clone with the exact parent, child, squash and
main commits available locally. Both GitHub snapshots must agree and identify
a merged parent into the default branch and its direct open draft child.
The proof verifies squash ancestry and exact parent net delta, then applies the
binary child-only patch to a temporary index rooted at current main. It compares
full raw blob IDs, modes and paths; no approximate patch-ID matching is used.
The candidate tree preserves unrelated main changes. Overlapping upstream
changes, moved/deleted refs, missing objects, empty changes or ambiguous evidence
fail closed. This intentionally rejects some safely resolvable cases rather
than guessing. The temporary index is removed; the unreferenced tree object
is written to the isolated clone, not to a branch. No PR is retargeted, no
commit is published and no current-head verification is transferred.
A later controller slice must handle authorization, publication using a fresh
non-rewritten branch, descendant handoff, and new full CI/review evidence.

## Guarded local staging (third slice)

The existing portfolio merger CLI can stage an exact candidate in a dedicated
bare clone (not a mirror or an installed runtime checkout):

```powershell
python scripts/iron_god_portfolio_merger.py --state-root PATH_TO_EXISTING_FLOW_STATE --stage-stack-candidate jweter/Project-Everward PATH_TO_ISOLATED_BARE_CLONE 621 622
```

This is a local-only execution step. It rechecks existing owner authority,
re-observes the live parent and child, proves the tree again, and constructs a
commit with both the original child and the current default head as parents.
Thus both histories survive and a future normal fast-forward update of the
child would retain its existing PR and unique commits. The staged ref is in
`refs/merge-train/candidates/`, not `refs/heads/`; creation is an atomic
compare-and-set, and repeated identical runs are idempotent. A collision,
authority loss, changed snapshot or non-bare clone blocks staging. No refs on
GitHub are changed. Do not push staging refs or mirror this clone.

Remote publication and PR retargeting are deliberately separate from this
step. They must enforce the existing controller's scope, leases, exact-head
and branch rules, preserve the existing PR, and require fresh verification.
A staged candidate is not preflight, CI, review or merge evidence.

## Repeated reconciliation (fourth slice)

A child may still descend from the original head of a parent that was itself
reconciled and squash-merged. The proof accepts that historical base only when
it is the unique merge base, the first parent of the merged parent's two-parent
commit, and the second parent is already present on pre-squash main. A child
that independently incorporates that upstream is rejected. Other historical
base topologies fail closed rather than inferring a slice boundary.

The full raw child-only delta is still checked against the candidate on current
main. This protects against overlapping upstream edits or accidentally
replaying older work. The proof includes the historical base SHA; staging
recomputes the proof and records that identity in the candidate commit.
A local ten-slice Git-history regression exercises nine repeated reconciliation
transitions and ten single-parent squash commits. This is not evidence of live
GitHub publication or permission to bypass native verification.

## Publication transaction and interruption recovery (fifth slice)

The one-step publication contract is an extension point for the existing
controller, not a new scheduler or queue. It re-observes live branch and PR
identities separately, re-proves the locally staged candidate, and checks the
existing authority both before verification and immediately before a write.
Each call attempts at most one write: normal fast-forward or PR retarget.
After a write it reads again, including after an interrupted response on the
next call. A remote branch at the candidate SHA with lagging PR metadata is
WAIT_PR_METADATA; never repeat the push on that evidence. Completed head and
base alignment is PUBLISHED_REQUIRES_FRESH_GATES, not merge-ready.

The port must provide expected-identity mutation and bind the existing owner,
execution grant, repository and lane/lease authority. A transport unable to
ensure these conditions must refuse. In particular, an unconditional GitHub
PR base edit must not be treated as an atomic compare-and-set. No live adapter
is enabled by this slice; the tests exercise an injected port. No force-push,
branch deletion, promotion, merge, auto-merge or protection change is permitted.

The controller integration must supply its real observation and mutation
adapter, prove its concurrency behavior, and exercise recovery using an
isolated authorized test PR before any production use. Fresh exact-head native
preflight, CI and independent review remain mandatory after publication.

## Live GitHub observation (sixth slice)

```powershell
python scripts/iron_god_portfolio_merger.py --observe-stack-publication jweter/Project-Everward 621 622
```

The existing merger CLI reads two complete snapshots, including actual Git
refs separately from PR metadata, repository IDs, exact parent merge identity,
current default branch and explicit absence of child auto-merge. Divergence
between a child branch and PR metadata is retained, not silently repaired.
Incomplete, unstable or cross-repository evidence blocks the observation.

This implements the read side of the publication port. Both mutation methods
still refuse. A normal Git push protects against non-fast-forward updates but
cannot alone guarantee the entire expected-state transaction; an unconditional
PR retarget is not compare-and-set. Do not enable a check-then-write adapter
as though it were atomic. Integrate existing scoped publication authority and
an explicitly proven transport or route the remaining mutation to a guarded
human/controller action. Fresh native preflight, CI and review remain required.

## Dependency-aware worker admission (seventh slice)

`merge_train_allocation.allocate` composes exact-head frontier observations
with the existing capacity model and conflict detector. Only independently
observed roots qualify for existing admission. Descendants wait for parents;
missing or stale heads and incomplete footprints fail closed. Paths are
repository-scoped, case-folded and checked for file/directory overlap;
explicit shared contracts are portfolio-wide. Capacity is supplied by the
existing runtime and checked separately for logical, inference, compile and
test resources. Ranked choices respect active work and earlier selected work.
Every active logical worker must have a complete footprint and its aggregate
resource demand must match the occupancy snapshot. Missing scope blocks new
admission rather than assuming independence.

This is an advisory planning function. It does not claim a worker, dispatch
work, reserve resources, modify GitHub, change limits or bypass normal
execution authority. The caller must bind real scope declarations and exact
frontier observations to the existing fenced admission path, recheck current
occupancy and atomically acquire authority before execution. It cannot infer
shared contracts from file names. A root selection is not merge readiness.


## Atomic runtime admission (slice 8)

The existing parallel dispatcher now acquires a worker's runtime lease and
all required scarce-resource leases in one transaction under the existing
durable lease lock. Capacity denial does not retain a partial reservation;
other eligible work can proceed. Existing release/heartbeat fences remain
the authority. This change does not raise any capacity or authorize a new
task; stack-aware admission remains advisory until bound to the runtime's
canonical scope and dependency evidence.

Further throughput work should measure verified deliveries per elapsed hour,
queue wait by gate, cache hit rate and rework, rather than worker count or
opened PRs. Reuse existing cache and verification infrastructure; cache keys
must bind source inputs, toolchain, platform and build configuration, and
must not substitute cached results for required exact-head CI/review.


## Shared-contract execution grant fence (slice 9)

The existing planner and locked grant reservation now enforce explicit
`shared_contracts` declarations on execution slices across repositories.
Names are case-insensitive; a nonempty declaration conflicts with an unknown
one, while two undeclared legacy slices retain their existing path policy.
Malformed declarations cannot reserve a grant even on an empty ledger.
The reservation also preserves pending transport-workspace ownership, and
Windows path comparison handles case aliases. The authoritative check is
under the existing grant lifecycle lock, not just the earlier advisory
selection. No new queue, lease store or execution authority is created.

The planner does not invent declarations, dependencies, or PR identity for
legacy tasks. Binding stack frontier observations to canonical task creation
and supplying reviewed contract footprints remains necessary; this slice
adds an enforceable boundary for those declarations, not a complete
automatic stack dispatch implementation.

## Dependency impact and failure propagation (slice 10)

`merge_train_priority.rank` counts downstream PRs and maximum dependency depth from the existing validated frontier. Deterministic CODE/TEST/QUALITY failures must match the current PR head. Failed ancestors block their descendants, not independent roots. Stale, environmental and unclassified failures are not repair authority.

Run `python scripts/iron_god_portfolio_merger.py --stack-priority jweter/Project-Everward` for read-only live topology ranking. Wiring classified CI evidence into the repair lane remains future work. Downstream count and depth are structural indicators, not measured duration-weighted critical path. No automatic claim, merge, publication or execution occurs here.
