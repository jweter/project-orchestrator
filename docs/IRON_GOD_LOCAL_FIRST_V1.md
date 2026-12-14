# Iron God local-first v1 — authority contract and staged migration

Status: Phase 0 design contract; Phase 1 transactional foundation in shadow mode.
This document accompanies the first bounded implementation slice, IG-010–IG-013.
It **does not** claim the production engine has migrated.

## Scope and source authority (IG-001)

1. Owner **Give Me Control** is the absolute autonomous execution veto.
   Take the Wheel requests authorization through the authenticated owner
   controller; an absent, malformed, expired or unverified authorization
   fails closed. A button press alone is not proof of a running supervisor.
2. Product repositories control product architecture, native tests, Product Reality,
   provenance, licensing and actual functionality.
3. GitHub main is the released and independent-CI authority; the local accepted
   baseline is development authority **only after its integration controller is
   implemented, verified and enabled by a controlled migration**.
4. Candidates are worker-owned immutable commits in isolated worktrees.
5. Integration alone may advance the local accepted baseline, after exact-head
   verification and Product Reality where required.
6. Publication transport is separate and has no authority to revoke locally
   accepted code or block unrelated safe slices.

Existing production schedulers, publication controllers, owner gate, and GitHub
checks retain their present authority during this implementation.

## SliceSpec v1 contract (IG-002)

Required fields: `slice_id`, `repository`, `objective`, `capability_id`,
`baseline_sha`, `dependencies`, `acceptance_criteria`,
`allowed_paths`, `forbidden_paths`, `runner_id`, `runtime`,
`resources`, `product_reality_policy`, `expected_artifacts`,
`risk_class`, `verification_policy`, `estimated_conflict_scope`.

An omitted or conflicting field blocks claims; no worker may create authority
from an inferred field or from an expired/stale ownership assertion.

## Milestone and verification contract (IG-003)

A locally accepted milestone will require: `milestone_id`, `repository`,
`candidate_sha`, `parent_accepted_sha`, `accepted_sha`,
`slice_ids`, `verification_receipt`, `product_reality_receipt_or_exemption`,
`accepted_at` and a protected Git milestone ref.

Verification receipts must identify exact head and tiers actually executed.
Unavailable or human-only Product Reality is never synthesized as a PASS.

## Publication contract (IG-004)

Each job will retain: `publication_id`, `repository`, `milestone_id`,
`accepted_sha`, `parent_accepted_sha`, `github_base_sha`,
`verification_receipt`, `product_reality_receipt`, `required_ci`,
`required_review`, `publication_branch`, `attempts`, `state`,
`last_error`, `next_retry_at`.

At most one active publication PR per repository in v1. Later accepted
milestones remain queued and unrelated development continues.

## State transitions (IG-005)

Worker: READY -> CLAIMED -> IMPLEMENTING -> LOCAL_COMMIT -> VERIFYING ->
CANDIDATE -> ACCEPTED or REPAIR_REQUIRED.

Publication: READY_TO_PUBLISH -> PUSHING -> BRANCH_PUBLISHED -> PR_OPEN ->
CI_PENDING -> REVIEW_PENDING -> MERGE_READY -> MERGED -> RELEASE_SYNCED.

Publication deferrals include PUBLICATION_DEFERRED, CI_FAILED,
REVIEW_CHANGES_REQUIRED, BASE_DIVERGED, TRANSPORT_BLOCKED and
MANUAL_POLICY_GATE. Deferral **does not** roll back a local milestone.
Uncertain transitions block mutation, retain evidence and generate CAPA.

## Owner control and crash invariant (IG-006, IG-008)

Every autonomous mutating operation in new local-first services must verify
the authoritative controller through `human_ownership.owner_control_status`.
Only AUTHORIZED permits the existing scoped grant/lease checks to proceed;
OWNER_CONTROL_ACTIVE and OWNER_CONTROL_UNVERIFIED veto autonomous mutation.
The legacy human-mode.json marker is not authority. Do not recreate it as a
fallback or toggle owner state programmatically. Direct owner-authorized
engineering in isolated worktrees is separate from autonomous runtime control.
Neither form of authority bypasses native preflight, review or protected refs.

A resource lease is never stolen just because its heartbeat is old; a
separate recovery controller must prove prior owner process identity is
dead, preserve relevant commits, and record a reconciliation transition.
SQLite state is reconstructable from Git refs, commits, receipts and the
append-only event journal; the database itself does not prove product work.

## Storage safety (IG-007)

The storage governor must reserve operating headroom and throttle expensive
new work under pressure. The existing local_storage_pressure hard floor is 25 GiB;
unknown free-space evidence never grants extra capacity. Only recognized, unowned, regenerable generated
data may be collected after durable-checkpoint checks. Never remove
Documents, Pictures, Rocksmith data, user workspaces, unresolved worktrees,
unknown files, or sole copies of candidate/accepted commits.

SQLite: local file, WAL journaling, FULL synchronization for critical writes,
short transaction scopes, explicit versioned migrations, integrity checks,
and independent periodic backup. The journal must resist UPDATE and DELETE.
Every lease claim/release and later acceptance/publication transition must
emit an event **in the same transaction** as its state mutation.

## Metrics baseline (IG-009)

Measure (do not infer) accepted usable product milestones/week, roadmap
capabilities/week, accepted-to-PR and accepted-to-merge latency,
productive worker utilization, idle eligible slots, failed transitions,
stale lease incidents, checkpoint exposure, storage free-space,
repeat failures, and human-required interventions. UNKNOWN stays UNKNOWN.
An orchestrator PR or test count is not a product milestone.

## Controlled migration and build gate

This slice introduces a **shadow-only** `LocalStateStore` with database
migration v1, immutable events, strict owner-control checks and
single-resource lease claims. It is not attached to the existing worker,
integration, release, or GitHub publication controllers.

Before canary activation, review live owner-control deployment and current
worker launch paths, runner manifests/capacity, repository-specific native
preflight gates, Product Reality adapters, storage/recovery boundaries,
and current GitHub publication behavior. The present branch documents their
required interfaces; it does not certify those later deployment gates.

Gate for this slice: isolated worktree based on live GitHub main; deterministic
tests (idempotency, concurrent claims, strict owner veto, immutable journal,
reopen recovery and rollback); exact-head full repository preflight; review,
CI and merge on unchanged GitHub main policy. Never merge on a test-only pass.

## Shadow recovery API (IG-014–016, subsequent local slice)

`project_orchestrator.local_state_recovery` provides a **read-only** health
assessment (SQLite integrity/schema/WAL mode/append-only triggers and lease
claim evidence), online consistent SQLite backup, and deterministic JSON export.
Neither health inspection nor backup turns a local commit into an accepted
milestone. The current shadow backup/export API uses
`LocalStateStore._require_owner_release()` to check the authenticated
owner-controller status at the explicit state root. The supplied legacy JSON
marker is a separate veto: it must contain boolean `enabled: false`, but
cannot grant authority. Both APIs recheck the controller before publishing
the staged output and remove their temporary file when authorization fails.
These checks are not an atomic fence across the final filesystem operation;
live cutover and supervisor-bound generation fencing remain unqualified.
Both APIs refuse to overwrite existing targets, verify source integrity, stage into a
unique same-directory temporary file, fsync data, and publish using
Windows write-through no-replace rename or POSIX hardlink plus directory fsync.
The health check verifies complete lease-claim evidence and canonical immutable
trigger definitions. Quiescent inspection uses a sidecar-free immutable SQLite
reader so read-only inspection cannot create WAL files during Give Me Control. A backup is sealed as a standalone SQLite file
without a WAL sidecar. Callers are responsible for choosing an approved,
access-controlled destination; exports may include sanitized evidence and
must never be uploaded with private payloads or secrets.

## Next slices

IG-020–026: protected local Git candidate/accepted/milestone/recovery refs
and orphan-worktree reconciliation; IG-030–036: exact-head integration
verification and atomic local accepted-baseline promotion; IG-040–049:
durable publication jobs/transport and independent retry controller.


## Pinned laptop actor revision invariant (October 2026 repair)

A clean staged release may contain a locally accepted commit that has not yet
been published to GitHub main. The laptop actor is launched with both
IRON_GOD_ACCEPTED_REPO (absolute pinned source) and IRON_GOD_ACCEPTED_SHA
(exact 40-character lowercase Git SHA). In this mode, the actor must **never**
run a remote fetch or a hard reset, even if origin/main is older or newer.
Instead, validate that the source and the separate actor runtime checkout are
clean Git roots, both are at the accepted exact commit, and the versioned actor
checkout directory agrees with the pin. Recheck before each bridge dispatch.

Missing, partial, dirty, stale or mismatched pinned release evidence stops the
actor without fallback to GitHub main. Unversioned legacy actor checkouts
without a pin retain their existing remote-update behavior for backward
compatibility; they must not be selected for a pinned local release cutover.
This validation does **not** authorize development, bypass owner control, alter
scheduled tasks, or replace a running actor/supervisor. Promotion requires the
existing separately authorized release and generation-handoff procedure with
rollback, lease checks and observed runtime identity.


## Phase 0 reconciliation and acceptance matrix (2026-12-14)

This addendum reconciles the design contract with repository-native candidate
implementations. It does not change the roadmap, activate a controller, or
grant approval. Existing EXECUTION_AUTHORITY.md remains the canonical policy
precedence document; the roadmap is the target architecture, not a new
source of runtime authority.

| ID | Design contract | Implementation/evidence anchor | Qualification still required |
|---|---|---|---|
| IG-001 | Released main, accepted baseline, worker candidate, publication queue are distinct | EXECUTION_AUTHORITY.md; local_git_refs.py | Independent review of authority boundaries |
| IG-002 | Complete SliceSpec, exact baseline and explicit scope | iron_god_slicespec_generator.py; pending #1018 | Exact schema and dependency acceptance, no inferred authority |
| IG-003 | Immutable milestone identity, integrated SHA, evidence and provenance | local_acceptance.py; local_first_state.py; local_git_refs.py | Reconcile target schema with actual persisted fields; no fabricated parent/slice evidence |
| IG-004 | PublicationJob independent of milestone acceptance | iron_god_publication_job.py; local_first_state.py | Reconcile full job schema with current narrower SQLite projection |
| IG-005 | Explicit legal lifecycle transitions and readiness revocation | iron_god_publication_state_machine.py; local_first_state.py | Map durable states to full lifecycle; document remaining controller edges |
| IG-006 | Authenticated owner-controller veto and scope/lease fencing | human_ownership.py; iron_god_owner_control.py | Live controller wiring and generation/acknowledgment qualification |
| IG-007 | Storage hard floor, preservation, evidence-based GC | local_storage_pressure.py; protected-work audit and retention modules | Actual storage-pressure/recovery stress matrix |
| IG-008 | Immutable evidence, no lease theft, fail-closed recovery | local_state_recovery.py; local_acceptance_recovery.py; recovery_manager.py | Reboot, lost-state and off-device reconstruction proof |
| IG-009 | Usable accepted milestones/week, real utilization and intervention | iron_god_product_metrics.py; IRON_GOD_OBSERVABILITY.md | Baseline measurement from verified evidence; not inferred from PR/test counts |

### Explicit state projections

The current durable SQLite publication projection uses READY, PUSHING,
PR_OPEN, CI_PENDING, REVIEW_PENDING, MERGE_READY, MERGED, RELEASE_SYNCED,
CI_FAILED and DEFERRED. The richer PublicationJob state machine separately
describes BRANCH_PUBLISHED, TRANSPORT_BLOCKED, BASE_DIVERGED,
REVIEW_CHANGES_REQUIRED, MANUAL_POLICY_GATE and PUBLICATION_DEFERRED.
These are not interchangeable strings. Until a verified projection and
controller exist, a row alone cannot imply branch/PR creation, review,
release synchronization or a successfully recovered remote operation.
Deferral may release the publication lane but cannot revoke the accepted
milestone. Re-observe exact remote identity after an interrupted write.

### Baseline measurement rules

The primary measure remains verified usable product milestones per seven-day
UTC interval, with zero owner interventions. Count unique accepted
repository/milestone/commit identities only when product evidence and the
required human debt disposition support that classification. Report local
acceptance, released milestones, and human interventions separately.
For each interval report its boundaries, evidence coverage, missing
observations and source revision. No evidence is UNKNOWN, not zero.
Supporting signals are elapsed acceptance-to-PR/merge time, observed
productive slot-time / eligible slot-time, queue age, repeat failure
classes, stale-lease incidents, free-space samples and protected checkpoint
exposure. Do not divide by missing or zero observed denominators.

No numerical baseline is established by this document. Candidate regression
counts and the 19+1 logical capacity model are not production throughput.
Phase 0 remains pending independent review and the unresolved schema and
lifecycle reconciliation; the Phase 9/10 exit gates remain unchanged.
