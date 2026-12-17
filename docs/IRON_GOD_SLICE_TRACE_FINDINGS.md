# Q1 slice trace findings

Candidate-only hermetic trace: real roadmap derivation (including SliceSpec generation), measured-level route, draft validation, backlog eligibility, conflict scheduling, local Git acceptance, publication state transitions, and next-slice derivation. No runtime authority, live model, external repository, or GitHub operation is used.

Edges: planner and worker output, measured calibration profile, lint gate result, and GitHub events are synthetic inputs. The test does not prove a live scheduler invokes these primitives or that publication evidence reaches refill automatically.

The local acceptance ref API uses the repository slug; roadmap/backlog APIs use the owner-qualified identifier. The harness adapts them explicitly. The publication-to-refill bridge is supplied as the existing external_done evidence boundary only after the fixture's job reaches MERGED. This is not a claim that the production bridge exists.

The approved fixture test is run as a real subprocess against the baseline (expected red) and candidate (green). Its return code feeds the local acceptance receipt.

Green and red publication outcomes are separate cases. Red must never produce a merged state or unlock the dependent slice. Any observed defect must receive a stable Q1 defect ID and a narrowly scoped strict xfail before qualification.

Q1 candidate engineering coverage only; no numbered milestone or live demonstration is ticked.

## Q1-TRACE-001 - durable publication does not advance legacy roadmap refill

Reproduced with a real disposable Git repository, exact-head fixture verification receipt,
guarded local acceptance (test-only authority), SQLite acceptance intent and immutable
publication contract. This second fixture supplies a synthetic FULL verification
receipt at the verification boundary; unlike the first two cases, it does not
execute the product regression itself. Synthetic remote events advance the real durable publication row to
MERGED; reopening the SQLite store proves the state survived. The actual refill_repository
path still skips s1 as PENDING and returns no request for dependent s2 unless a separate
legacy backlog completion or external_done input is supplied. No actual remote, provider,
or live owner state is touched.

Expected: durable, exact-identity verified publication evidence is reconciled into the
roadmap continuation path without inventing completion. Actual: separate evidence lanes
do not communicate in this fixture. A narrowly scoped strict xfail raises only for the
observed missing request with s1 still PENDING; other failures remain ordinary failures
and a fixed bridge becomes an XPASS requiring removal of the marker. The two existing
green/red transport scenarios remain normal passing tests. This is a candidate integration
gap, not a claim that all production dispatch paths are broken.

Fixture stability: baseline and candidate source have equal byte lengths; writing them
within the same filesystem timestamp interval can make a subprocess reuse stale Python
bytecode. Run both fixture subprocesses with -B to avoid generating that cache. No
production verification gates changed.

### Scope of the missing bridge

The legacy product lane calls `iron_god_roadmap_refill.refill_repository`.
That function supplies `external_done` from the capable builder, task
decomposer and Godot lane, not from the durable publication store.
The separate local-first `local_acceptance_refill.select_next_after_acceptance`
consumes committed acceptance intents, journal evidence and protected Git refs;
`iron_god_orchestration_caller.run_continuous_development_cycle` calls it.
The reproduction therefore identifies missing reconciliation in the legacy
roadmap path, not failure of every continuation path. Do not introduce a
publication dependency into local-first acceptance or relax its authority,
exact-base or lease checks when implementing the bridge.

### Q1.1a — authenticated publication evidence boundary (candidate)

The new `confirmed_roadmap_publications` adapter takes an explicitly supplied
existing durable store, an admitted roadmap-ID set, PR-number lookup hints and
the exact released head. It does not discover or initialize a database. A
bare MERGED row is insufficient: it requires a bound publication contract,
committed matching acceptance intent, protected local milestone ref and the
existing authenticated release observer's exact squash-parent, head, tree
and stable default-branch proof. It re-reads durable identity after I/O.
The result is read-only completion evidence for the existing compiler,
not permission to dispatch or a dependency for local-first acceptance.

This is a deliberately bounded first slice, not closure of Q1-TRACE-001.
The legacy product-lane caller still has no canonical durable-store binding
or verified PR-number source. Later heads and RELEASE_SYNCED jobs require
historical release reconciliation, rather than guessing from the latest
tree. The original strict xfail remains. A regression uses real SQLite and
Git objects with synthetic authenticated GitHub reads, including a distinct
squash SHA, wrong remote identities and missing durable/ref evidence.

### Q1.1b — exact closed-PR discovery (candidate)

The read-only release observer can now resolve a PR number from the existing
immutable publication contract without caller-supplied lookup hints. It
requires a unique, matching closed, merged, non-draft PR across all returned
pages and checks repository IDs, canonical publication branch and accepted
head. The inherited release observer still establishes the exact squash
parent, protected local tree and stable remote main; discovery is repeated
after observation and changed/ambiguous listings are rejected. Explicit
lookup maps retain their previous behavior. No new database or write path.
This removes one missing input for the legacy caller, not the caller binding
itself; historical releases, RELEASE_SYNCED and Q1-TRACE-001 remain open.

### Q1.1d ? historical and synchronized release evidence (candidate)

The exact-current-tip evidence boundary otherwise loses previously delivered
IDs as main advances. The roadmap-specific observation now accepts MERGED
and RELEASE_SYNCED contracts only after independently verifying the protected
accepted ref, the authenticated same-repository merged PR, the original
squash parent and complete tree, and exact current default-branch identity.
For historical delivery, both local Git and authenticated GitHub comparison
must establish ancestry; repeated release and ancestry observations must agree.
Missing objects, diverged histories, stale or moving heads, wrong trees and
changing comparison evidence fail closed. No new database, state mutation,
Git fetch or release authority is introduced. The separate queue-sync
observer retains its MERGED and exact-current-tip restriction.

Q1-TRACE-001 remains open pending the actual production caller binding
and prevention of legacy redispatch across planning passes. Historical
delivery does not attest to the functionality of later code.

### Q1.1c ? explicit existing-store binding in refill_repository (candidate)

The existing refill entrypoint accepts an optional caller-owned
`LocalFirstState` instance and a read-only observer. It never guesses a
database path or opens a new database. The bridge intersects the current
items with validated runtime admissions and checks the authority path,
capability/slice reference and canonical revision ID. It supplies only the
authenticated completion IDs to both primary derivation and local lookahead,
with distinct verification provenance. The refill report exposes these IDs
without writing acceptance or backlog completion state.

The real Git/SQLite trace now has a passing bound-store case with a distinct
squash commit and synthetic authenticated remote reads, and rejects incorrect
remote trees/tips, missing admission and missing provenance. The original
unbound case remains strict xfail Q1-TRACE-001: the existing legacy product
lane does not yet supply a canonical durable store. Q1.1d supplies the
historical evidence boundary; preventing legacy redispatch of already
delivered items across passes and production caller composition remain open. This is not a live runtime proof.

### Q1.1i - production binding now exists (2026-12-16)

`supervisor_runtime.commissioning_products` now calls
`iron_god_local_first_binding.bind_for_lane`, which passes the durable store and
release observer to `advance_product_lane` when, and only when, the canonical
store `<state_root>/local-first/acceptance-state.sqlite` exists and passes the
dispatcher's read-only schema and integrity admission. Absent, unreadable,
corrupt, symlinked, old-schema or locked stores leave the lane unbound, exactly
as before. The binding never creates or migrates a database and carries no
owner control or dispatch right; its status is published to
`iron-god-products/local-first-binding.json`.

This closes the missing production caller for the refill-level bridge. The
`unbound` xfail above still describes calling the refill without a store and is
kept deliberately. It does not make the local-first cycle run live: nothing in
production calls `run_continuous_development_cycle` yet (see Q12 in the build
queue), and the bootstrap that creates the first ledger remains owner-gated.


### Q1.1j - canonical supervisor binding to real refill projection (candidate)

Two additional trace cases put the fixture's already committed acceptance and
MERGED publication at the canonical supervisor ledger location. The real
commissioning_products function discovers and binds that store, and a
dispatch-free product-lane test boundary forwards its actual arguments into
the real refill_from_roadmaps projection. GitHub reads are synthetic and
all Git, SQLite and lane state is disposable. Correct authenticated evidence
projects the delivered request as done and releases its successor; an
incorrect observed main head releases nothing. Both retain the replay hold
on the original and repair revision without changing legacy or durable
completion state. The existing unbound strict xfail is retained with a
description of the direct unbound call, not the now-implemented supervisor
binding. The test does not exercise the full dispatch-capable product-lane
turn, live activation, or production input composition (Q12).
