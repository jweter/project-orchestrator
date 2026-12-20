# Iron God build queue (2026-12-14)

Ordered, buildable work for the ChatGPT development loop. It exists because the numbered IG ledger (59/72) is almost exhausted: 12 of the 13 open rows are PRs that merged but were never ticked, and IG-001/IG-006 are owner-only. The real remaining work is in the three major milestones, the Phase 9-10 gates and the S3.1 eligibility consolidation.

## Rules for every queue item

- One small PR per item (split further if it grows). Hermetic only: fakes and fixtures at every boundary. Do not start the live engine, Take the Wheel, paid routines or anything that touches the owner's desktop.
- Do not edit owner-control files or the IG-001/IG-006 contracts. Evidence-only ledger edits for those are fine.
- Before each push, run ruff, the PR's own tests and every test importing a changed module plus one reverse level. Do not run the full suite locally (owner decision 2026-12-15): GitHub's four-shard CI and the exact-head full preflight are the full-suite gate. Skip local tests below 25 GiB free on C:. Put the commands and pass counts in the PR body.
- Merge only on exact-head green `test` plus exact-head full preflight plus no open review threads. Otherwise leave the PR ready and say what is missing.
- Every behaviour change ships with a regression test. Partial fixes use "Address #N".
- Update `docs/IRON_GOD_ROADMAP_PROGRESS.md` in the same PR with the head SHA and run IDs. Never tick an item without exact-head evidence.
- Work the queue top to bottom. Skip an item only if it is owner-only or blocked, mark it so, and take the next one.

## P0 production backlog recovery — Q5/Q4 continuation (2026-12-20 Central)

Owner-directed priority: recover useful autonomous delivery before expanding worker concurrency. This refines existing Q5, Q4, Q1/Q9 and Q12; it introduces no new queue, dispatcher, approval, or schedule.

Evidence: owner-supplied active product-lane snapshot at 2026-12-20 06:55 UTC, matching the 2026-12-15 ledger baseline: 146 backlog rows, 0 eligible, 0/19 occupied logical development slots, exclusive model coding limit 1, 200 historical requests. Exclusions: 32 ENGINEERING_RECOVERY_REQUIRED, 30 NEEDS_DIFFERENT_CAPABILITY, 25 NOT_APPROVED, 20 IMPLEMENTATION_ALREADY_ON_MAIN, 16 LEVEL_ABOVE_MEASURED_CAPABILITY, 11 ALREADY_COMPLETE, 4 ATTEMPTS_EXHAUSTED, 4 IN_FLIGHT (EXTERNAL_MERGE_REVALIDATION_REQUIRED), 3 DIRECTED_ATTEMPT_SPENT, 1 ENVIRONMENT_ATTEMPTS_EXHAUSTED. This is a dated snapshot, not a current live read. The earlier 37 idle passes and reboot gap are separate continuity evidence. Do not claim that the engine is delivering based on health, requests, or idle iterations.

- [ ] PR0 — Harden the existing fixed-defect registry reconciler: verify exact current failure category under the lifecycle lock, reject unexplained failed commands, and expose a bounded owner-fenced callable. Preserve immutable packet history. Demonstrate stale-category, mixed evidence, owner-revocation, batch limit, idempotence and positive release; require exact-head CI/preflight and review. Initial candidate in development.
- [ ] PR1 — Wire that callable into the canonical active product-lane idle/recovery path, using release-pinned registry, existing live owner control and proof of fix on current remote main. Recompute eligibility after a successful bounded batch; report denied, unchanged, evidence missing, and recovered. No live launch or new gate. Candidate: one bounded batch (8 packets maximum) only on an otherwise idle authorized turn; fresh eligibility report, then ordinary dispatch on the next turn. Pending dependent PR, exact-head gates and review.
- [ ] PR2 — Use a redacted real-state fixture to prove known VoiceStudio #55 pre-fix evidence permits only covered packets to stop counting; report remaining blockers by category and show one independently validated eligible slice and exclusive reservation; do not reset attempts or infer coverage for unregistered failures. Candidate: exact backlog-item/SQLite attempt identity binding, shipped VoiceStudio #55 registry and reconstructed redacted historical failure-shape replay; actual owner records and live qualification remain unavailable.
- [ ] PR3 — Q4/Q5 measured-capability decomposition and directed-attempt recovery: qualify genuinely changed scoped children against current main with parent traceability, rejection reasons, bounded retries and deduplication.
- [ ] PR4 — Resolve main-presence and external-merge revalidation using exact-head native proof and matching reservation identity; distinguish missing owner approval from already standing scope. Never manufacture approval.
- [ ] PR5 — Refill eligible product roadmap work from current main and approved priorities across all six product repositories; ensure no stale completion, duplicate scope or circular dependency.
- [ ] PR6 — Q1/Q9/Q12 delivery proof: one full native accepted PR/merge and next slice, then three consecutive deliveries; exact-head review/CI/native gates, owner-held install and activation. No paid model work.
- [ ] PR7 — Continuity and verified overnight canary: resume from checkpoint after restart; explain every idle interval; report eligible work, occupied slots, independently accepted changes and merged PRs, not just requests. Scale 19+1 logical slots using measured resource admission only after real useful throughput. Owner-only live/reboot demonstrations remain owner-gated.

Every slice requires focused tests and exact-head gates before merge/ledger tick. Never edit owner control, change schedules or bypass budgets. GitHub source changes and installed runtime proof remain distinct.

## Q0. Reconcile the ledger (no new code)

Twelve rows are still `[ ]` although their PRs merged today: IG-001 #1038, IG-004 #1047, IG-006 #1042, IG-040 #1047, IG-045 #1035, IG-060 #1010, IG-061 #1011, IG-064 #1015, IG-065 #1016, IG-066 #1018, IG-073 #1023, IG-076 #1026. IG-002 overlaps IG-066 and needs its own roadmap contract shown.
Done when: each row is ticked with the exact merged head SHA, CI run ID and preflight run ID, or carries a one-line reason it cannot be ticked yet (for example no preflight run on that exact head: dispatch one). IG-001 and IG-006 stay marked owner-only for contract changes. Count recomputed from the table.

## Q1. End-to-end slice trace (hermetic)

Drive one roadmap item through derive, SliceSpec generation, eligibility, scheduling, candidate acceptance, publication and the next slice, with fakes at the GitHub, model and filesystem edges. Record each hand-off.
Files: new `tests/test_iron_god_slice_trace_e2e.py`; use `iron_god_slicespec_generator`, `iron_god_backlog`, `iron_god_offload_eligibility`, `iron_god_candidate_local_acceptance` and the existing refill and scheduler modules. No new dispatcher.
Done when: the trace test passes, or every break is an `xfail` carrying a defect ID that is also written to `docs/IRON_GOD_SLICE_TRACE_FINDINGS.md` with the failing hand-off, the evidence and the module that owns the fix. Each defect becomes its own queue item below the line (Q1.x).

## Status (2026-12-15)

Q0 merged (#1062), Q1 merged (#1063), Q2 merged (#1064), Q3 published (#1065). Next: Q1.1, the defect Q1-TRACE-001 (durable publication does not advance the legacy roadmap refill; keep the local-first acceptance path independent), then Q4 onward. IG-002/061/065/066 historical preflights are owner-gated, so leave them unticked.

## Q2. Eligibility baseline (S3.1 step 1)

Trace the active eligibility and recovery call graph over `iron_god_backlog`, `iron_god_failure_strategy`, `iron_god_task_decomposer`, `iron_god_slice_decomposition`, `iron_god_stall_recovery`, `iron_god_stalled_worker_recovery`, `iron_god_offload_eligibility` and `iron_god_capable_builder` and their real callers. Measure wall time, CPU and repeated decisions on fixtures.
Done when: a findings doc lists duplicated decisions with file and line, and no behaviour changes.

## Q3. Consolidate eligibility decisions (S3.1 step 2)

One authoritative decision per input generation, in the existing canonical selection path. Revalidate owner, lease, base and resource facts immediately before execution. Do not cache away safety boundaries.
Done when: the duplicated decisions found in Q2 are removed, characterisation tests from before the change still pass, and a test shows a changed owner or lease fact is re-checked at execution time.

## Q4. Decompose LEVEL_ABOVE_MEASURED_CAPABILITY rows

Rows classified `LEVEL_ABOVE_MEASURED_CAPABILITY` (see `iron_god_backlog.py` and `iron_god_offload_eligibility.py`; 16 in the dated 2026-11-24 baseline, refresh the count first) become smaller qualified slices at or below the measured capability level.
Rules: preserve parent traceability, bounded budgets, deduplication, and failure evidence. A smaller slice never silently drops a parent requirement.
Done when: fixture rows above the level produce child slices at or below it, children reference the parent, re-running produces no duplicates, and a parent requirement with no child is reported, not hidden.

## Q5. Recoverable exclusions become alternate work (S3.1 step 3)

NEEDS_DIFFERENT_CAPABILITY becomes a smaller qualified slice or different strategy. ATTEMPTS_EXHAUSTED becomes evidence-driven decomposition. REPEATED_FAILED_SOURCE becomes an investigation with a changed approach. DIRECTED_ATTEMPT_SPENT becomes a genuinely different method. NOT_APPROVED: check whether standing roadmap scope covers it; if authority is genuinely missing, defer it and continue other work. Never manufacture approval or reclaim a live lease.
Done when: each category has a test showing it yields bounded alternate work with parent traceability and no duplicate.

## Q6. Work-type tags (S3.1 step 4)

Tag canonical work items BUILD, FIX, TEST, REVIEW, DECOMPOSE, RECOVER, RESEARCH or SIMPLIFY as prioritisation metadata only. Use the existing scheduler and resource budget with fair rotation across ready repositories. No competing queue; backward-compatible migration.
Done when: tags exist on items, scheduling rotates across repos and types in a test, and old state without tags still loads.

## Q7. Make every IG item buildable by engine workers

Owner direction: everything should be developable by the engine workers. For each remaining roadmap item, generate a valid SliceSpec with `generate_slice_spec` and run `scripts/iron_god_validate_local_slice.py` over them.
Done when: every item either validates as a SliceSpec or is listed with the specific reason it cannot be sliced (missing evidence, owner-only, or above capability and routed to Q4). No all-zero or placeholder baselines.

## Q8. Milestone 1 harness: GitHub outage

Hermetic test: GitHub transport is down, development continues locally, two milestones publish in order after the transport recovers. Extend the existing publication and outage tests (#1039, #1058).
Done when: the test proves ordering, no duplicate publication and no lost local commit across the outage.

## Q9. Milestone 2 harness: no "continue"

Hermetic test: accepted slice, PR, CI result, safe merge, next slice selected, with no human prompt anywhere. Fakes for GitHub and CI.
Done when: the loop runs for at least three slices in a row in the test and stops correctly on a red check and on an owner takeover.

## Q10. Phase 9 stress matrix (hermetic)

Fault injection for outage, crash, reboot (simulated process loss), storage below the 25 GiB heavy-work stop, and owner-control takeover. Extend #1058 across every durable acceptance boundary.
Done when: each fault at each boundary either recovers to a consistent state or fails closed, shown by tests. Physical reboot and state-loss demonstrations stay owner-only and are listed, not run.

## Q11. Budget behaviour items F3/F5/F6/F7

The repo does not define these clearly. Do not guess. Post the question to the mailbox asking the owner or Claude for the written spec, and skip this item until it is answered.

## Owner-only (never build, never work around)

IG-001 and IG-006 contract changes, production cutover and retiring the seven disabled Windows worker tasks, live activation or Take the Wheel, physical reboot and state-loss demonstrations, paid runs (Aura, paid routines), and Major milestone 3 (all four product families advancing live).

## Q12. Local-first cycle runner for the supervisor (owner-gated activation)

Q1.1i bound the durable ledger to the legacy lane as read-only evidence. Nothing in production yet calls `run_continuous_development_cycle`, so the ledger is never populated. Build the dormant runner: a supervisor-side adapter that discovers every input itself (canonical state DB, owner state root, repository clone, claims/lease/worktree roots under the engine state root, controller payload) and invokes the cycle for each authorized repository.
Rules: the runner must be inert unless the EXISTING owner gates already hold (`owner_control_status` AUTHORIZED, controller `mode == "candidate_mode"` and `candidate_execution_authorized is True`, a verified bootstrap baseline in the ledger). It must never set or default `orchestration_authorized`, flip a controller flag, bootstrap the first baseline, or create the ledger. Stage transitions A->G stay owner-performed (`iron_god_migration_readiness`). Report `DORMANT_<reason>` to a status file so the engine explains itself.
Done when: hermetic tests show dormant for each missing gate, one bounded cycle when all gates hold using fakes, stop on red/takeover, and no write outside the engine state root. Do not run it live.

Status 2026-12-16: dormant runner and supervisor status report implemented (Q12 PR). Remaining owner-gated step: approve the first accepted baseline, then add the production inputs factory.
