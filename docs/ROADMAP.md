# Roadmap

## Product-first verified v1.0 delivery (2026-11-08)

The active owner-directed outcome is **usable v1.0 releases** of the portfolio products,
not PR volume or unmeasured infrastructure activity. The staged, evidence-gated
delivery route is in [Product v1.0 delivery execution plan](PRODUCT_V1_DELIVERY_EXECUTION_PLAN.md).
Each bounded slice must remove a measured blocker or advance a genuine user
journey toward its repository-authoritative v1.0 acceptance. The advisory-only
[MCP coordination contract](IRON_GOD_MCP_COORDINATION.md) defines how ChatGPT,
Claude Code and the local engine may exchange messages without replacing the
existing owner controller, claims, verification or publication gates.

## IRON CONTINUUM ? S2 then S3 (owner direction 2026-11-24)

Finish S2 interoperability within its existing scope before S3 expansion.
The next architecture priority is **S3.1: eligibility consolidation and
productive recovery**: one canonical selection path, bounded alternatives
for recoverable exclusions, tagged work selection within the existing scheduler,
and measured simplification of redundant orchestration. See the owner-approved
[delivery vision, ordered work and acceptance criteria](IRON_GOD_INTEGRATED_DELIVERY_PLAN.md#owner-approved-direction--2026-11-24-simplify-before-expanding)
and [program issue #747](https://github.com/jweter/project-orchestrator/issues/747).
Simplification before expansion; verified product throughput before infrastructure
volume. Preserve independent authorization and publication gates.

## Owner-approved portfolio direction (2026-10-25)

Iron God is a first-class hourly development workstream alongside product repositories. Isolated manual development while the supervisor is paused is permitted only through independently authorized interfaces and nonconflicting workspaces; it does not grant autonomous execution. Investigate all recorded Canon S2 failures without weakening safety tests. Product objectives and bounded slices are recorded in `docs/OWNER_APPROVED_ROADMAP_2026-10-25.md`. Reconcile newer authoritative local work before accepting or merging.


## v1 — Portfolio brain

- [x] Canonical three-project / five-repository inventory
- [x] DoWork operating contract
- [x] Machine-readable control plane
- [x] Deterministic P0-P6 decision kernel
- [x] Fail-closed PR classification
- [x] One-new-slice-per-project fairness guard
- [x] Exact-head preflight
- [x] Branch/PR CI workflows
- [x] Live GitHub evidence collector
- [x] Required-check discovery adapter
- [x] Cross-repository compatibility planner for Knowledge Engine
- [x] Persistent sanitized regression/learning memory
- [x] Version-controlled n8n event-router/dispatch layer with fail-closed policy
- [x] n8n layer operationally activated (verified HTTPS ingress, credentials, and a real webhook route — see below)
- [x] Portfolio compounding time-series store
- [x] Reinvestment controller consuming measured evidence (recommendation-only; see below)
- [x] Automatic portfolio evidence collector correctness remediation
- [x] Anti-stall blocker rotation + throughput floor
- [x] Deterministic repair engine
- [x] Parallel specialist execution lanes
- [x] Predictive work decomposition
- [x] Automatic regression prevention from repair memory
- [x] Portfolio throughput optimizer using measured evidence
- [x] Scheduler-facing executive run report artifact
- [x] Portfolio KPI scorecard + per-project/per-repository progress and bottleneck tracking
- [x] Durable append-only KPI transition telemetry + per-run snapshots + 24h/7d/30d flow reports
- [x] Deterministic autonomous-loop structural audit adapted from ECC loop-design concepts
- [x] ECC selective-adoption gap analysis with product-specific guardrails
- [x] Read-only harness inventory/audit + repository context-budget observability
- [x] Deterministic agent-evaluation + AI-regression measurement harness using the canonical KPI ledger
- [x] Disposable exact-baseline agent-evaluation matrix runner for like-for-like local agent/config experiments
- [x] Verified repository-history skill extraction + explicit task/path-triggered advisory selector
- [x] Autonomous branch reconciliation and modernization
- [x] Exact-head executable preflight coverage across every product repository
- [x] Area-specific learning retrieval before edits
- [x] Evidence-based pre-change risk predictor
- [x] Branch lifecycle manager with stale-value recovery and safe merged-branch cleanup
- [x] Measured self-improvement proposals from recurring orchestration friction
- [x] Success-pattern memory + verified learning-effectiveness measurement
- [x] Iron Memory shared local cross-agent engineering memory materialization + deterministic retrieval
- [ ] Re-collect corrected current portfolio evidence — operational measurement task
- [ ] Exercise the full learning loop on product work and measure outcomes — primary operational gate
  - [x] Bind claimed advancement to concrete product execution + verification evidence
  - [ ] Execute the contract against live Knowledge Engine, Rocksmith, and Everward work
- [x] Product Reality debt aggregation without payload leakage

## v1 completion criterion

The orchestrator can consume live evidence for all six product repositories, deterministically select the next action under DoWork, preserve ownership and dependency boundaries, produce machine-readable evidence, and prove its own changes through preflight + fresh PR CI.

The n8n layer is considered **repository-integrated** when its versioned workflows and policy validators pass preflight, and **operationally activated** once the user-approved HTTPS ingress, least-privilege runtime credential, security audit, and a real webhook route have been verified. Both are now true for **both** canonical workflows: PR #12 verified `ciFailureRouter` (outbound GitHub API TLS validates normally, all five product repositories have a registered `check_suite` webhook returning HTTP 200, each GitHub Trigger node's webhook secret persists and survives a full container restart). A later fix verified `keImpactRouter` the same way, plus a real (non-ping) `push` to `main` on `knowledge-engine-core` was observed flowing through the classifier and dispatch node into a successful `orchestrator-observe.yml` run — the first fully end-to-end verification of either router against a real event rather than a ping.

The Reinvestment Controller (`project_orchestrator.reinvestment`) is a recommendation layer only: it scores deterministic candidates from `timeseries.build_reinvestment_snapshot` and always sets requires_jeremy_approval=true. The first Automatic Portfolio Evidence Collector backfill exposed correctness defects after merge: exact-head CI timing was not used consistently, pending checks could be treated as green, manually seeded PR evidence could be double-counted, and a dependency-recheck routing candidate was incorrectly equated with an actual cross-repository incident. Those automatically derived windows have been invalidated while the manually verified seed windows remain. No reinvestment recommendation from the invalid backfill is authoritative. Corrected collection passed exact-head preflight and fresh PR CI in PR #17 and merged. Before trend or reinvestment claims resume, corrected history must be re-collected. The scheduler additionally enforces anti-stall blocker rotation and a throughput floor so one blocked lane cannot consume repeated hourly runs while independent executable product work exists.

The scheduler executive report now carries a KPI scorecard defined in `docs/KPI_SCORECARD.md`. It reuses the canonical compounding time-series, explicit rework evidence, and measured throughput optimizer; it shows portfolio, project, and repository delivery metrics, evidence gaps, and advisory bottleneck ranking while keeping `UNKNOWN`/`INSUFFICIENT_DATA` explicit. It never invents percent complete, ROI, capacity, or Product Reality.

Durable flow telemetry is defined in `docs/KPI_TELEMETRY.md`. PR, CI, branch, and issue transitions can be recorded once into the append-only `engineering/kpi-events.jsonl` ledger and projected into append-only per-run snapshots plus 24-hour, 7-day, and 30-day flow reports. The telemetry layer preserves existing KPI definitions/targets as authority, excludes control-plane activity from product-flow health, and leaves incomplete evidence `UNKNOWN` instead of reconstructing or guessing missing history.

Selective ECC adoption is governed by `docs/ECC_GAP_ANALYSIS.md`. The first adopted technique is a deterministic structural audit of the DoWork autonomous regulator: machine-decidable acceptance, independent verification, bounded repair, anti-Goodhart invariants, fresh fail-closed evidence, explicit automated-vs-human authority, and safe no-op semantics are now versioned and preflight-gated. Phase B adds `engineering/harness-audit.json` plus `project_orchestrator.harness_audit`: a read-only inventory/scanner that measures repository-resident instruction/skill/agent/MCP/hook surfaces, reports context bytes and approximate tokens, detects duplicate context and unsafe MCP literals, and leaves unmounted repositories explicitly UNVERIFIED. Phase C adds `engineering/agent-eval-suite.json` plus `project_orchestrator.agent_eval`: pinned fault-injection tasks, deterministic acceptance, first-pass/repair/intervention/elapsed-time reporting, and like-for-like agent configuration comparisons. Evaluation outcomes are written into the existing KPI ledger rather than a competing store, and Product Reality cannot be scored by this harness. The operational runner in `project_orchestrator.agent_eval_runner` now creates detached exact-baseline worktrees, proves the injected fault makes the deterministic contract RED before agent execution, runs direct argv-based local agent configurations, re-runs repository-native verification, records Phase C attempts, and removes the worktree. Comparative claims remain blocked until real matrix runs supply evidence. Phase D adds `engineering/repository-skills.json` plus `project_orchestrator.skill_extraction`: only VERIFIED learning-memory lessons and exact git-history commit refs may back a repository skill; selection requires an explicit path-pattern or literal task-trigger match; every skill remains advisory and starts with effectiveness `UNMEASURED`. The first bounded pilot preserves the verified risk-similarity false-positive prevention rule in project-orchestrator. Product-repository skills remain blocked until verified product history/lessons support them.

## Autonomous completion mandate

- [x] Five-repository production Laptop Actor routing and exact-head execution proof
- [x] Portfolio readiness gate: missing/failed/stale repo evidence fails closed
- [x] Scheduler -> local pending -> production runner acquisition path
- [x] Persistent self-driving control-loop primitive with durable P1 failure state
- [ ] Supervise the self-driving loop as a durable Azathoth process with startup/restart and crash recovery
- [ ] Replace global stall accounting with per-product two-cycle liveness enforcement
- [ ] Add bounded persistent history/state compaction
- [ ] Wire live production lane and result providers into the persistent loop
- [ ] Prove unattended product advancement -> verification -> feedback -> next advancement on all four products
- [ ] Drive Knowledge Engine, Rocksmith, and Everward roadmaps continuously until their authoritative completion criteria are met

The full durable execution contract is docs/AUTONOMOUS_COMPLETION_PATH.md. Zero open PRs is explicitly a build trigger. Product work outranks governance expansion except when a P0/P1 control-plane defect prevents safe product execution. The existing execution schedule/processes continue this plan; do not create duplicate schedules.


## Project Hands-Off Evolution — portfolio north star

**Goal:** move Jeremy out of the necessary routine engineering loop. Establish product intent, guiding documents, roadmaps, acceptance criteria, and guardrails first; then enable the Evolution Engine to execute ordinary roadmap development continuously. Jeremy observes repository progress and realigns product authority when needed rather than manually driving each slice.

Authoritative design: [HANDS_OFF_EVOLUTION.md](HANDS_OFF_EVOLUTION.md).

- [ ] Phase 1 — deterministic authority/readiness audit for every product
- [ ] Phase 2 — explicit reversible per-product Evolution activation
- [ ] Phase 3 — durable supervised Evolution runtime with per-product liveness
- [ ] Phase 4 — automatic merge/verification -> next-work continuation without a manual prompt
- [ ] Phase 5 — closed-loop deterministic repair, regression prevention, and capability reuse
- [ ] Phase 6 — repeated unattended roadmap advancement proof across Knowledge Engine, Rocksmith, and Everward
- [ ] Phase 7 — retire remaining routine Jeremy touches; preserve only reserved decisions and genuine Product Reality

**Completion test:** Jeremy can set/realign authoritative direction, leave the routine loop, and later inspect evidence of continuous verified product advancement. A recurring need to say "continue" is P1 liveness debt, not normal operation.

## Verified multi-agent engineering offload — local-first MCP/SQLite roadmap (owner direction 2026-11-22)

**End-to-end master delivery contract:** [Iron God integrated development, shared MCP/SQLite and remote-cost reduction](IRON_GOD_INTEGRATED_DELIVERY_PLAN.md). It defines one unified DoWork source-code builder -> immutable GitHub patch -> Azathoth native verification -> governed PR -> verified learning chain, plus subsequent Claude integration, authenticated bidirectional MCP roles and BLACKICE/reduced Desktop Commander cost transition. Its M0–M6 gates are dependencies, not declarations of deployment; implementation, merge, installed release and real scheduled canary are separate evidence states.

**Owner-approved direction:** Continue building the existing Iron God / portfolio roadmap and the guarded ChatGPT offload pilot while progressing toward a fully unattended, evidence-driven, multiple-implementer development loop. This is a *delivery roadmap*, not a runtime grant, new scheduler authorization, paid-spend approval, or evidence that the loop already works. Reuse the existing SQLite advisory mailbox, local stdio MCP server, canonical backlog, Foreman/Helix execution records, current worker leases, authenticated owner controller, local builder, and GitHub publication lane; do not introduce a competing supervisor or third authority store. Product advancement remains the measure of success.

Related work: [guarded offload architecture](IRON_GOD_MCP_COORDINATION.md), [offload pilot #766](https://github.com/jweter/project-orchestrator/pull/766), [verified eligibility selector #768](https://github.com/jweter/project-orchestrator/pull/768), [Iron Continuum #747](https://github.com/jweter/project-orchestrator/issues/747), [storage receipts #764](https://github.com/jweter/project-orchestrator/pull/764), and [orphan recovery #762](https://github.com/jweter/project-orchestrator/pull/762). Their actual merge and release states must be checked independently; a link to a PR is not proof of deployment.

### Zero-recurring-cost remote execution requirement (owner clarification 2026-11-22)

The paid remote-desktop transport is **not** a viable long-term dependency: its complimentary tool-call allowance was exhausted by actual Iron God usage in approximately three days, and the owner prefers zero recurring remote-access charges over a roughly $20/month subscription. Implement and validate a **$0 recurring-fee remote execution path** before proposing paid scaling; no new subscriptions, metered network services, paid model calls, or hidden costs are authorized by this roadmap. **BLACKICE** ([MoonlightClarity/BLACKICE](https://github.com/MoonlightClarity/BLACKICE)) is the first open-source replacement candidate, not yet approved as an execution authority or proven for the unattended scheduler.

- [ ] Verify its license, signed/pinned Windows release provenance, permissions, authentication, remote exposure, security update posture, and locally observable installation behavior before adoption; reject a free but insecure replacement.
- [ ] Compare with other local-first/free approaches if BLACKICE cannot support the real workload without a payment, API quota, persistent public exposure, or loss of required operations.
- [ ] Demonstrate command execution, bounded file transfer, error propagation, independent logs/receipts, reconnect after Windows restart, owner revocation, and a safe end-to-end test through **the actual ChatGPT connection**, then test scheduled Chat-mode connector access separately.
- [ ] Preserve independent owner Take the Wheel / Give Me Control authentication, exclusive worker leases, exact Git SHA and branch review gates. A successful BLACKICE tool call or message is **not** an Iron God development grant.
- [ ] Retain the currently working remote channel during parallel testing; cut over only after a successful production-equivalent canary. Do not cancel any existing subscription or install a new service as a consequence of roadmap text alone.

The no-subscription target concerns the **remote-access layer**; optional paid coding-model/cloud capacity is separately prohibited until the owner explicitly authorizes its cost. A future Claude worker must run within a proven no-new-charge entitlement or remain disabled. Count actual service fees and quotas, not marketing claims.

### Zero-subscription ChatGPT eligibility and GitHub fallback (verified 2026-11-22)

The candidate comparison and staged implementation/acceptance gates are maintained in [Iron God MCP integration stack — free, verified, local-first](IRON_GOD_MCP_STACK_EVALUATION.md). **Select the smallest capability-complete stack**; no new service or paid tier merely because an MCP server exists.

**Do not assume a functional BLACKICE endpoint can attach to this ChatGPT account.** OpenAI's current [custom MCP support matrix](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) documents full custom MCP write/command access for **Business and Enterprise/Edu workspaces**; Pro custom MCP is limited to read/fetch, and **Plus is not listed** for custom full MCP. The account's actual Plugins creation controls must be inspected before any assertion of eligibility. Neither a working public endpoint nor a successful OAuth unit test proves that the user's ordinary Plus ChatGPT session can execute BLACKICE tools. Do **not** propose a new paid ChatGPT tier or model subscription as the no-cost remote-access replacement.

**Fallback with existing, already-connected GitHub:** ChatGPT authors bounded implementation PRs and verifiable test changes through GitHub. The locally running Iron God engine independently fetches reviewed, owner-authorized PR evidence through its existing GitHub lane, runs native verification with canonical owner grants/worker leases and exact-head checks, then promotes approved results using the existing release controls. GitHub comments/PRs and SQLite mailbox messages are **advisory transport, never execution authority**. Preserve idempotency, SHA/patch provenance, repo/path checks, explicit owner permissions, and offline-safe retry; reject arbitrary command payloads and ambiguous grants. This could eliminate extra remote-access subscription costs for **code-delivery work**, but does not yet replicate arbitrary desktop interaction or prove scheduled Chat-mode integration. Keep the old connector until the specific required workflows are proven.

**Installer gate:** The v2.40.73 Windows setup is unsigned despite matching the release's published hash; launch returned **Access is denied**. Norton 360 is active, but Windows logs examined do not establish it as the cause. Check Norton Security History for actual evidence and investigate Windows software policy before installing. Never disable protection, bypass an installer rejection, change existing HTTPS 443/8443 routes, or expose a new Funnel endpoint solely to pass an unverified setup.

### Immediate parallel delivery tracks

- [ ] **A. Unblock normal production throughput.** Complete open cleanup/storage, review, offload, and portfolio PRs only after their current exact-head CI/review gates. Repair new findings instead of repeatedly reporting the same blocked state. Refresh branch/PR/lease ownership before changes; never use the resident dirty worktree as disposable staging.
- [ ] **B. Verified slice eligibility.** Derive at most one ChatGPT offload proposal from the *same* canonical approved backlog item, immutable worker packet, exact base SHA, and independently recorded failed local capability. Fail closed for stale/corrupt evidence, active owners, current PR path conflicts, non-discriminating tests, environment failures and revised specifications. Selector output remains `ADVISORY_ONLY`, not authority.
- [ ] **C. Immutable offload transport.** Reuse the existing coordination.sqlite advisory proposal/claim/receipt tables and local MCP read-only projections; move actual bounded Git patch/test bytes through a protected, digest-verified staging channel accessible to **both** the ChatGPT scheduled runtime and Azathoth. Prove the scheduled task really has the required connector/staging access; never assume an interactive ChatGPT session proves that.
- [ ] **D. Authenticated import and native acceptance.** Real owner-control state, lease and current repo/head/path checks must be consulted immediately before a fresh isolated worktree import. Only independently verified native tests, full canonical preflight, exact-head GitHub PR CI/reviews and accepted Product Reality can progress a candidate to merge/learning. Detect revocation and concurrent edits; replay must not generate duplicate work, merged claims or releases.
- [ ] **E. Full cross-run canary.** Exercise actual approved slice -> genuine ChatGPT code/tests -> immutable staged patch -> Azathoth import -> native preflight -> GitHub PR -> exact-head checks/review -> authorized merge -> verified SQLite learning -> power-loss recovery. Test both success and adversarial cases (wrong SHA, tampering, stale owner, existing worker, failed acceptance, interrupted transfer). Keep owner release controls in force.
- [ ] **F. Existing DoWork production activation, not a replacement task.** The existing hourly Chat-mode DoWork *prompt has already been extended* with a guarded stronger-builder role; task ID, hourly schedule and enabled state were independently rechecked on 2026-11-22. **This is configuration, not a real handoff canary.** Do not enable routine code offload until an actual scheduled code/test artifact is independently admitted and accepted by Azathoth. Measure code/accepted milestones per hour; the latest observed hourly run still produced zero code without a validated offer. Do not count status messages or speculative memory writes as delivery.
- [ ] **G. Optional separate Claude Code scheduled worker.** Following the same proven canary and explicit capacity/cost/credentials decisions, design a distinct non-overlapping Claude worker sharing advisory evidence and authenticated ownership through existing gates. Define bounded model invocation, actual API/subscription eligibility, hard spend ceilings, resource admission, idempotency and fallback. Do not create or enable the schedule as part of this roadmap change; do not presume zero cost.
- [ ] **H. Resilient learning and portfolio compounding.** Reconcile real merge/test/product acceptance outcomes to the existing development-memory/Helix records. Learn only verified failure and repair fingerprints, distinguish test-plan defects from model implementation failures, prevent repetitive exhausted retries and resume other eligible products. Measure throughput, intervention, recovery, failed-dispatch repetition, merge time and disk/RAM cost before claiming gains.

**Order and definition of done:** Finish A/B and the guarded offload primitives first; enable C/D only with real authority integration; prove E before any scheduled-worker change in F/G; then evaluate H with repeated genuine product advancements and crash/restart replay. Iron Foreman and Helix prerequisites are unchanged. Acceptance is multiple verified unattended development cycles advancing the authoritative product roadmaps, **not** merely working MCP messages, a passing synthetic test, or increased PR volume.

## Iron God target architecture — workers pull, coordinator protects state (2026-12-13)

**Goal:** Azathoth keeps turning approved roadmap slices into useful, independently accepted changes. Workers own their work through implementation, tests, commit, and bounded repair. A different verifier checks the exact candidate. The existing resident supervisor becomes a small deterministic coordinator: it enforces owner control, task ownership, resource limits, and acceptance. Planning and diagnosis can use qualified workers; the coordinator does not need a model or a permanent development slot. This is a future design and migration plan. Installed behavior and existing execution authority are established separately.

### Operating contract

| Role | Owns | Evidence |
| --- | --- | --- |
| Builder | Pull one eligible slice into an isolated Git worktree; implement, run focused tests, commit, and handle bounded repair | Slice revision, exact base and candidate SHA, scope, attempt, lease generation, and logs |
| Independent verifier | Pull the committed candidate, verify its identity and scope, run the repository's required native gates, and collect Product Reality evidence where required | Separate verifier identity, tested SHA, required gate and product receipts, actionable failure evidence |
| Coordinator | Check owner and release authority; atomically award claims and resources; reconcile uncertain launches; advance the protected local baseline | Fenced claims, durable transitions, and an acceptance receipt bound to the exact verified candidate and baseline |
| Publisher | Deliver accepted commits in dependency order through the existing GitHub path where policy permits | Durable publication state, exact-head CI and independent review, and the released SHA |

A worker keeps task ownership across repair and verification waits, but releases expensive resources when its stage ends. Use the existing canonical backlog, resident owner controls, local state and Git refs, and publication machinery. SQLite/MCP coordination remains advisory; a message, notification, or status projection never grants execution. Use up to 19 logical development slots as ready work and measured admission allow. Reserve inference, native verification, compilation, and disk-heavy work independently. A pending CI job need not hold an inference slot. Rank ready work by product value, how much it unblocks, waiting age, and measured cost; age work across repositories so a busy milestone cannot starve the other products.

### Continuous repository-directed worker loop (owner, 2026-12-13)

A qualified worker assigned to a repository reconciles its authoritative roadmap with the actual merged source and existing PRs. Prefer an eligible unfinished draft of the current milestone over creating duplicate work. Claim the slice, branch and exact head using existing fenced ownership; continue the same branch only after the previous claim is released or confirmed dead. Otherwise choose the next dependency-ready slice. No fixed three-slice experiment or completed-work quota limits this loop; keep measured resources, approved budgets, scope, owner control and independent acceptance gates. Repeat while work is eligible and rotate to other independent work during CI/review waits. A repeated identical failure is still a real blocker requiring changed evidence, not unlimited blind retries.

An incomplete but scope-safe checkpoint is pushed on the existing branch as a draft with completed and remaining criteria, exact commit and base, tests run, and blockers. A new worker reads the checkpoint and review findings, revalidates live branch identity and ownership, and continues the same PR. Draft status means implementation is not yet ready for promotion: partial green checks alone must not authorize promotion. A complete candidate is marked ready after its applicable implementation and native verification criteria pass; the existing independent exact-head review, CI and central merger decide publication. No live ownership is stolen and no second queue or merge authority is introduced. Reconcile crashes and external branch updates before mutation.

Acceptance: worker A leaves a safe incomplete draft, worker B resumes its exact branch/head after release, finishes and obtains independent acceptance, worker C claims the next slice. Verify more than three useful slices without artificial stopping; reject active-owner theft, stale heads, duplicate claims, incomplete green drafts and missing receipts. The follow-on planning cap removal (#966) is a first increment, not proof of the full loop.

### Delivery slices and exit gates

| Slice | Build | Done when |
| --- | --- | --- |
| FLOW-01 — Measure the installed path | Finish reviewing [#962](https://github.com/jweter/project-orchestrator/pull/962) and [#963](https://github.com/jweter/project-orchestrator/pull/963) through the normal release process. On an authorized installation, record ready, claimed, committed, verification started, accepted, and next claimed times for two useful slices. Identify a repository-specific Product Reality check before choosing the canary. | Exact installed release and known-good rollback are recorded. A real Windows run reports counts and time spent by stage. A simulated run is labeled separately. |
| FLOW-02 — Wake on durable completion | Connect the existing worker handback and accepted-event paths to the resident wait loop. Persist the transition before signaling. Treat the signal as a hint; on wake, startup, and periodic fallback, read the durable state. Reuse existing dispatch claims and reservations. | A committed or accepted slice wakes the next eligible stage without waiting for the normal poll. Duplicate or lost signals, a crash between write and wake, and owner revocation are covered. Target p95 wake-to-selection at most 2 seconds while the coordinator is idle and the next stage is eligible; measure other waits separately. |
| FLOW-03 — Let workers pull existing ready slices | Give a qualified worker a bounded pull operation over the existing approved backlog. In one durable claim, fence task revision, repository, base, scope and resources; validate again before invocation. Keep the current dispatch path as the sole authority until cutover; during migration compare decisions without running both paths. | Two contenders yield one owner and one invocation. Disjoint eligible siblings can proceed on isolated worktrees; overlapping paths and dependent tasks wait. A stale generation cannot edit, finish, or release a newer claim. |
| FLOW-04 — Hand candidates to independent verification | Make the exact committed candidate available to a different verifier. Give failures back to the original task and its repair budget. Run required native and product checks on the appropriate candidate. If the accepted baseline moved, revalidate the resulting integrated commit before acceptance. | Self-approval, a receipt for another SHA, stale baseline, and missing Product Reality evidence are rejected. Concurrent accepts cannot overwrite each other. A genuine task fails, is repaired, is independently accepted, and frees capacity for another. |
| FLOW-05 — Prove restart and offline delivery | Reuse [#597](https://github.com/jweter/project-orchestrator/issues/597) for protected local acceptance and durable publication. Reconcile uncertain reservations and preserve worktrees. Resume incomplete publication after connectivity returns. | A restart between reservation and confirmed launch does not duplicate execution. An outage permits independent local acceptance wherever policy allows; publication resumes in order without bypassing CI/review. Give Me Control stops new work and leaves recoverable evidence. |
| FLOW-06 — Tune capacity and prove sustained use | Run matched trials on Azathoth under [#817](https://github.com/jweter/project-orchestrator/issues/817). Separate model admissions from test and compile admissions; remove bottlenecks shown by receipts. Validate portfolio rotation and operator status on real workloads. | The candidate improves median independently accepted useful slices per hour over the baseline, with per-stage p50/p95, trial spread and peak resource usage reported. No duplicate work, scope violations, missing gates, or unexplained eligible idle time. Revert a regression through the existing updater and retain the evidence. |

**Build order:** FLOW-01 establishes the baseline while the disposable FLOW-02 regression is built. FLOW-03 depends on durable identity and replay behavior from FLOW-02; FLOW-04 uses that claim identity. Develop FLOW-05 recovery tests alongside each slice. Run FLOW-06 only against the integrated path. Resolve production blockers under the existing Iron Foreman and Helix plans; do not introduce a second scheduler, queue, or state authority.

**Definition of done:** The installed release on Azathoth independently accepts a useful slice, immediately claims the next eligible slice, then repeats across eligible repositories without a ChatGPT prompt. Demonstrate owner pause/resume, a crash and restart, an offline publication backlog, and verification of the actual product behavior. Report local acceptance, GitHub merge, deployment, and product acceptance separately. Judge the system by useful accepted changes per hour, time in each stage, and correct recovery. Peak slot occupancy and green fixtures are supporting evidence.

## Current control-plane sequence — Iron Foreman -> Helix

The immediate P1 reliability project is **Project Iron Foreman** (`engineering/IRON_FOREMAN_PLAN.md`). It removes the supervisor single point of failure through progress-based health, exact-generation fencing, an independent Guardian, state reconstruction, and live recovery proving.

Iron Foreman must reach its production Definition of DONE before the next major control-plane expansion begins.

Its explicit successor is **Project Helix — Durable Execution, Evidence, and Learning** (`engineering/PROJECT_HELIX_ROADMAP.md`). Helix consumes Iron Foreman's reconstructed execution truth and extends it into:

- a durable execution ledger and resumable checkpoints;
- typed, evidence-backed agent contracts;
- unified end-to-end execution tracing;
- quantitative trajectory/outcome evaluation;
- Capability Compiler v2 with governed promote/demote rules;
- measured planner/dispatcher intelligence;
- temporal knowledge only if evidence shows it is needed.

The handoff artifact is Iron Foreman's final controlled recovery evidence bundle, which becomes Helix Phase 0's reference reconstruction fixture. This keeps reliability before intelligence: **recover correctly first, then remember, measure, learn, and improve.**

### Multi-surface evidence and memory — extension roadmap

Detailed plan: [IRON_GOD_MULTISURFACE_MEMORY_ROADMAP.md](IRON_GOD_MULTISURFACE_MEMORY_ROADMAP.md).

- [ ] Establish a truthful deployment and productive-worker baseline before activating new memory infrastructure.
- [ ] Inventory and reuse existing Iron Memory, SQLite ledgers, capability graphs, repository skills, and knowledge retrieval.
- [ ] Extend typed evidence, read-only KB/DB/Graph/Skills/Memory retrieval, and source-linked event projections in accordance with Helix.
- [ ] Prove failure diagnosis and bounded retry prevention on a real historical VoiceStudio episode; measure improvement against baseline.
- [ ] Expand to all owner-authorized repositories after controlled validation, respecting repository authority, verified evidence and recovery gates.

This is an **advisory architecture roadmap**, not a change to runtime execution or owner-control permissions. Iron Foreman and Helix prerequisites remain in force; productive product engineering continues to take priority.

## After v1

Freeze governance-layer expansion unless measured evidence identifies a bottleneck. Direct most engineering capacity into product roadmap work and use the orchestrator to measure, learn, and improve the loop.

## Daedalus Engineering Gym — deliberate-practice path

The Gym is an explicit post-v1 capability path. It uses otherwise-idle Laptop Actor capacity and disposable exact-baseline worktrees; it never displaces higher-priority eligible product work.

### Phase 0 — prerequisite trust
- [ ] Bind canonical verification to the requested exact repository/worktree/head and fail closed on stale-source execution.
- [ ] Complete Evolution capability compilation from measured EVOLUTION_VERIFIED outcomes into scheduler-consumable retained capabilities.
- [ ] Prove degrading capabilities can be demoted or quarantined.

### Phase 1 — real-history replay
- [ ] Mine verified failures, repairs, CI failures, review findings, and regression fixes from all six product repositories.
- [ ] Build sanitized challenge episodes with pre-fix state, acceptance contract, authoritative verification, and hidden verified outcome.
- [ ] Replay challenges in disposable worktrees without exposing the historical fix.
- [ ] Measure first-pass success, repair iterations, elapsed cycle time, unnecessary churn, regression escapes, and Jeremy intervention.

### Phase 2 — mutation gym
- [ ] Generate bounded reversible defects only from repository-authorized failure classes.
- [ ] Prove each mutation RED before Actor execution and canonical verification GREEN afterward.
- [ ] Exercise environment, dependency, typing, boundary, state, provenance, deterministic-validation, worker-recovery, and regression classes where policy permits.
- [ ] Never use restricted/private Rocksmith content or fabricate Product Reality.

### Phase 3 — adversarial engineering tournament
- [ ] Run multiple isolated strategies against the same exact-baseline challenge.
- [ ] Add adversarial review for counterexamples, hidden regressions, security/privacy/provenance violations, architecture drift, and unnecessary complexity.
- [ ] Compare strategies only with deterministic measured evidence; code volume is never a success metric.
- [ ] Retain candidates only when they outperform baseline without weakening gates.

### Phase 4 — skill/capability compilation
- [ ] Extract reusable procedures from repeatedly verified winning episodes.
- [ ] Keep repository-specific product knowledge separate from portfolio-safe engineering-process capabilities.
- [ ] Compile only measured gate-cleared capabilities into retained scheduler advice and inject applicable capabilities before planning.
- [ ] Automatically demote or quarantine capabilities that worsen cycle time, repeat failures, regressions, or human intervention.

### Phase 5 — idle deliberate practice
- [ ] Let the persistent Laptop Actor consume Gym work only when no higher-priority eligible production lane is waiting.
- [ ] Enforce CPU/memory/disk budgets and avoid overlapping memory-heavy workloads.
- [ ] Feed sanitized verified novel production failures back into future curriculum.
- [ ] Report which trained capabilities successfully transferred to real product work.

### Phase 6 — self-improving engineering loop
- [ ] Measure real effects on Product Advancement Rate, failure-to-repair time, merge cycle time, repeat-failure rate, and Jeremy-required intervention.
- [ ] Select future curriculum from measured production bottlenecks rather than generic coding puzzles.
- [ ] Graduate portfolio capabilities only after cross-context evidence proves transfer safe and beneficial.

### Gym north star

Each verified production or practice episode gets a governed path to make future engineering cheaper: recognize -> retrieve -> prevent/repair -> verify -> measure -> retain/demote. Idle compute becomes deliberate practice; deliberate practice creates candidate skills; production evidence decides whether those skills survive.

## Active P1 production roadblock � Iron Foreman / Iron Gate

Current incident, exact evidence, stale Git-lock recovery requirements, promotion separation, and runtime acceptance criteria are authoritative in [Iron Foreman Production Roadblock Handoff](../engineering/IRON_FOREMAN_PRODUCTION_ROADBLOCK_2026-10-03.md). Treat it as active development input until its acceptance criteria are satisfied.
