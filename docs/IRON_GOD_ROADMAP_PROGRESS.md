# Iron God — Authoritative Roadmap Execution Ledger

Authority: \`Roadmap.txt\` in Project Iron God sources (Phase 0–10;
IG-001 through IG-086; three major milestone demonstrations). This ledger
records verified engineering outputs; it does not replace or redefine that
roadmap.

## Status legend

- \`[x]\`: implementation exists in local candidate, full orchestrator preflight
  has passed on its exact Git commit (does **not** mean production deployed)
- \`[ ]\`: not yet independently accepted or fully verified on exact Git head
- Production cutover: **NOT STARTED**. Seven old Windows worker tasks are
  intentionally disabled for cleanup and controlled transition.
- Major milestones 1/2/3: **NOT DEMONSTRATED**.

## Phase 0 — Authority and safety specification

- [ ] IG-001–009: complete and independently review all authority,
  state-machine, safety, storage, recovery, schema, and metrics contracts.

## Phase 1 — Durable local state

- [x] IG-010: isolated SQLite WAL / FULL durability foundation (candidate).
- [x] IG-011: forward-only schema migrations; transactional ordered migration registry,
  rollback and history validation. PR #983: 46 focused Windows tests passed,
  CI 49189645206 and FULL preflight 49189661713 GREEN on
  `8cf6a1570b87bb54f6e5c945525251f33db54516`; squash merged as
  `00e7dff4b47c01566a6b75396c17fc9d03dbe570`. Production schema remains v1.
- [x] IG-012: transactional append-only journal for milestone/publication state
  in the candidate foundation.
- [x] IG-013: transactional lease manager; real process-loss tests at claim/release
  transaction boundaries and stale lease fencing (7/7 focused). PR #984,
  CI 49189885141 and FULL preflight 49189902990 GREEN at
  `f68803603383ad910c3e80f9c4aab3874779a043`; merged
  `664503b5035eff7fea0ef0f09a1a9a95a4cc83ff`.
- [x] IG-014: lease journal and state health verification; PR #985,
  57/57 focused tests on integrated head `6ecc7c8aa85a26c24efb775f1d3e2b0f5f711c19`.
  CI 49193845396 and FULL preflight 49194122919 GREEN. Externally merged
  `c4fa79e0499f31b5805d4cbaabb8475233b53318` before FULL preflight completed;
  candidate verification is retrospective, not proof of correct merge order.
- [x] IG-015: sealed backup verification. #986 merged prematurely; CI 49195273178 passed but FULL preflight 49195522348 failed on unrelated clean-worktree adjudication fixture. Later #1004 head 0cba815f0f2d19cc18531d342ea0ac8ec92f0f64 contains the #986 merge, with CI 49199502377, FULL preflight 49199556102 and authenticated review passing; merged 0dba0a4ac2a2da8e93eadf5ee74e27ef166ce4d1. Retrospective integrated qualification does not excuse original merge order.
- [x] IG-016: consistent transactional JSON snapshots; 48/48 focused tests.
  PR #987 exact-head CI 49193293502 and FULL preflight 49193286540 GREEN at
  `3d107ce5502136b980ea7e6e661c7972604e279e`; squash merged
  `d603fa33b6b0d5d39c9e490b1af2bcdd7cb1cb82`.

## Phase 2 — Local Git authority

- [x] IG-020–024: candidate immutable refs, milestone/recovery refs, accepted
  baseline compare-and-swap and owner-control veto; verified locally.
- [x] IG-025: worktree lifecycle manager; protected-ref proof, native removal
  safeguards and exact checkout identity (20/20 focused). PR #982,
  CI 49189318357 and FULL preflight 49189333333 GREEN at
  `92cd7ddbd7b89efd89d1c0951bbf06f01b53dcf1`; merged
  `d21f66ffefe8247a7d2f6ef5ddd2c8a652c80bc6`.
- [x] IG-026: orphan worktree scanning; concurrent registration and late owner
  takeover fencing (10/10 focused). PR #981, CI 49188808620 and FULL preflight
  49188886144 GREEN at `a1cc3a5b4392414589e52a83a13194e79d2710ca`;
  merged `f1b37848d3cf4e5c6a3926dd01e02917ca483bbc`. Full preflight completed
  after external merge; this is retrospective candidate verification, not
  evidence that the mandatory merge order was honored.

## Phase 3 — Verification and integration

- [x] IG-030–031: strict exact-head FULL preflight receipt validation,
  candidate-ref matching and fail-closed Product Reality policy verified on
  committed candidate 9ae0c915a304cb5766423ad430e62553d1301224.
- [x] IG-032–033: isolated integration staging and Git conflict detection
  verified locally; focused tests plus repository-native FULL preflight passed.
- [x] IG-034–036: evidence-gated accepted-baseline advancement, repair
  routing, combined regression verification and isolated Phase 3 exit demonstration.
  - ~~IG-034A crash-recovery classification~~ — focused verified: 9/9
    real-Git/SQLite tests pass, including missing accepted-ref and owner-marker
    fail-closed cases.
  - ~~IG-034B evidence-gated prepare/CAS/finalize controller~~ — implemented
    and focused verified: 6/6 tests pass, including crash replay after Git CAS,
    receipt-byte pinning, Product Reality refusal, and owner takeover veto.
  - ~~IG-034C combined Phase 3 focused regression~~ — 70/70 tests pass across
    local state, Git refs, exact-head verification, recovery, and acceptance.
  - ~~IG-034D exact-head FULL repository-native preflight~~ — 26/26 checks
    GREEN on 9ae0c915a304cb5766423ad430e62553d1301224; native pytest gate reports
    1976 passed in 102.08s. The first run exposed 12 legacy owner-marker tests;
    those contracts were repaired to require explicit authorization and then
    the exact-head rerun passed.
  - ~~IG-035 repair routing from failed verification/integration~~ —
    deterministic fail-closed routing implemented; 12/12 focused tests pass.
    Exact-head FULL preflight is GREEN on
    d10b1822dc3300031f6c72cfd893da3f8cbae92b (26/26 checks; 1988 pytest
    tests passed in 103.07s).
  - ~~IG-036A linked integration-worktree acceptance plumbing~~ — acceptance
    now verifies that the integration worktree and protected ref store share the
    same Git common directory rather than requiring the same checkout path.
    8/8 acceptance tests pass, including linked-worktree prepare/CAS/finalize
    and rejection of unrelated repositories.
  - IG-036B candidate exit demonstration — PR #988 uses two independently
    committed candidates, real disposable Git worktrees and SQLite, native
    fixture checks and prepare/CAS/finalize acceptance with no remote.
    18/18 focused; CI 49192539521 and FULL preflight 49192554910 GREEN at
    `309047a359bee039fec6e743775b205fe36426d1`; squash merged
    `798c025c7070937b8e7e01f5d28aa20f9009d5d2`.
    The Phase 3 exit criterion is demonstrated in the candidate fixture;
    production Product Reality qualification remains separate.
  No production accepted-ref advancement or Product Reality adapter proof has
  been claimed; repositories that require Product Reality still fail closed.

## Phases 4-8: reconciled evidence (2026-12-14)

Checked entries are tracked candidate engineering qualification, not live production acceptance. For previously omitted publication and recovery PRs, both exact-head workflows and authenticated review were checked. Historical Phase 1-3 qualifications are carried forward.

| ID | Status | PR | CI | Full preflight |
|---|---|---:|---:|---:|
| IG-040 | [ ] pending: schema v3 compatibility repaired; fresh gates required | #1047 | pending | 49293383463 |
| IG-041 | [x] accepted: durable readiness revocation | #995 | 49195240559 | 49195257732 |
| IG-042 | [x] accepted: candidate publication transport; live wiring pending | #1037 | 49275989953 | 49275985559 |
| IG-043 | [x] accepted: retry policy | #997 | 49199099757 | 49199091758 |
| IG-044 | [x] accepted: durable lane fencing | #995 | 49195240559 | 49195257732 |
| IG-045 | [ ] pending: exact-head review of revised journal fence | #1035 | - | 49281109186 |
| IG-046 | [ ] pending: durable watcher stacked on #1035 | #1048 | - | 49289838906 |
| IG-047 | [x] accepted: canonical preflight | #999 | 49196969934 | 49196986525 |
| IG-048 | [ ] pending: verified release observation; durable synchronization pending | #1046 | - | 49287592630 |
| IG-049 | [x] accepted: transport deferral | #997 | 49199099757 | 49199091758 |
| IG-050 | [x] accepted: validated storage telemetry | #1043 | 49284410403 | 49284405723 |
| IG-051 | [x] accepted: guarded GC evidence | #1002 | 49198043384 | 49198061994 |
| IG-052 | [x] accepted: cache recoverability | #1003 | 49198694299 | 49198710412 |
| IG-053 | [x] accepted: artifact relevance | #1003 | 49198694299 | 49198710412 |
| IG-054 | [x] accepted: checkpoint protection | #1005 | 49200034311 | 49200053477 |
| IG-055 | [x] accepted: off-device adapter candidate | #1007 | 49200765492 | 49200800998 |
| IG-056 | [x] accepted: reconstruction evidence | #1008 | 49201475903 | 49201487332 |
| IG-057 | [x] accepted: recovery inventory coverage | #1044 | 49285497501 | 49285491104 |
| IG-058 | [x] accepted: preserve/reclaim distinction and pressure evidence | #1045 | 49286414830 | 49286410664 |
| IG-060 | [ ] pending: review | #1010 | - | - |
| IG-061 | [ ] pending: review | #1011 | - | - |
| IG-062 | [x] accepted: issue inventory | #1012 | 49204269930 | 49204283538 |
| IG-063 | [x] accepted: decomposition | #1014 | 49204953053 | 49204963135 |
| IG-064 | [ ] pending: draft | #1015 | - | - |
| IG-065 | [ ] pending: stacked draft | #1016 | - | - |
| IG-066 | [ ] pending: stacked draft | #1018 | - | - |
| IG-067 | [ ] pending: stacked draft | #1019 | - | - |
| IG-070 | [x] accepted: capacity model | #1020 | 49263584329 | 49263581285 |
| IG-071 | [x] accepted: runner authority | #1021 | 49264257400 | 49264253160 |
| IG-072 | [x] accepted: fairness | #1022 | 49264689784 | 49264684893 |
| IG-073 | [ ] pending: fresh acceptance | #1023 | - | - |
| IG-074 | [x] accepted: immediate refill | #1024 | 49266100056 | 49266095591 |
| IG-075 | [x] accepted: worker recovery | #1025 | 49266557990 | 49266553713 |
| IG-076 | [ ] pending: repaired mypy failure | #1026 | - | - |
| IG-077 | [ ] pending: stacked draft | #1027 | - | - |
| IG-080 | [x] accepted: Product Reality interface; live integration pending | #1028 | 49270310559 | 49270308086 |
| IG-081 | [ ] pending: Product Reality implementation and acceptance | #1029 | - | - |
| IG-082 | [ ] pending: Product Reality implementation and acceptance | #1030 | - | - |
| IG-083 | [ ] pending: Product Reality implementation and acceptance | #1031 | - | - |
| IG-084 | [ ] pending: Product Reality implementation and acceptance | #1032 | - | - |
| IG-085 | [ ] pending: Product Reality implementation and acceptance | #1033 | - | - |
| IG-086 | [ ] pending: Product Reality implementation and acceptance | #1034 | - | - |

## Reconciled engineering count

44/72 tracked numbered milestones: phases 0-8 respectively 0/9, 7/7, 7/7, 7/7, 6/10, 9/9, 2/8, 5/8, 1/7. The earlier count of 34 omitted five previously qualified publication/recovery entries. This is not a claim that all historical merges satisfied current review policy or that production is ready. Native Product Reality probes cover only subsets of required evidence. Phase 9-10 and major demonstrations remain separate exit gates.

## Phase 9–10 — Stress and controlled migration

- [ ] Outage/crash/reboot/storage/owner-control stress matrix.
- [ ] Shadow mode → candidate mode → local acceptance → publication canary →
  multi-repository rollout → retire legacy → full authority.

### Qualification delta (2026-12-14, 13:17 UTC)

The following five numbered milestones passed the exact-head CI, full
preflight and independent-review merge gate, and were confirmed squash-merged.
The previous historical ledger count was 39/72.

| ID | PR | Qualified head | Main merge |
|---|---:|---|---|
| IG-080 | #1028 | 96d4f6d704ac57beff1fbea0ab60184a02b858f5 | ce1f9d4cf5c02a717c587d88a7993a3c5d897877 |
| IG-042 | #1037 | 7af6acdc1c4324254524ce57a995b82af708dfc8 | 9aa0c85621ffff9208588bc46043441fda75e307 |
| IG-050 | #1043 | 9e3bf36db6e5629baad3ff1b0527259458761831 | 66ef070d90cb0f306cc9641390be7759324a1f30 |
| IG-057 | #1044 | 325088cd79316ade18337998b2125099510d1663 | c1398244e9d546cd5931964064b35cae4158892b |
| IG-058 | #1045 | f68dc424f006d0c4b61c7505ff1c9cb258496b7b | 72cc00fa802779ba81176fc5b6758feb34c13f8b |

Phase 5 is 9/9 candidate engineering deliverables, not a passed live
reboot/state-loss exit demonstration. Phase 9 #1039 (CI 49277884182,
preflight 49277868541, merge f658aee7977588559373846863ee4afd7377c6e7)
qualifies a simulated outage/refill test. Phase 10 #1041 (CI 49280041730,
preflight 49280039180, merge c2161684d7734a5b80ac5c8e15f8b3625ec5c95d)
qualifies migration evidence validation, not actual migration. Neither
increases the 72-ID count.

Remaining publication work: #1035, #1047, #1048 and #1046. Combined
candidate 7ac4dad31763f90d08cb0d1bc57ddf92fb86bb83 passes 238 focused
tests, but needs the #1047 resident schema repair and parent acceptance
before the two integration commits can land. #1049 implements historical
measurement coverage for IG-009; live weekly usable-product throughput
remains unknown. No production activation or live migration claimed.

## Major demonstrations

- [ ] Milestone 1: GitHub outage cannot stop development and two milestones
  publish in order after transport recovers.
- [ ] Milestone 2: accepted slice → PR → CI → safe merge → next slice with no
  user "continue".
- [ ] Milestone 3: all four product families advance autonomously under
  the complete local-first system.

## Safe operating facts

- Main implementation worktree:
  \`C:\Users\jerem\Documents\GitHub\_iron-god-localfirst-20261010\`
- GitHub publishing deliberately deferred until major verified milestones.
- All six product repos retain their own preflight and product requirements.
- Protect owner-control marker and dirty worktrees; retain a local checkpoint
  before any integration, and ensure off-device recovery before depending on
  local-only accepted commits.
- Prevent duplicate \`.venv\` builds and stop heavy work below 25 GiB free.
- Every hourly run should update this ledger with exact commits/evidence and
  identify the next unblocked IG ID. Never cross out unverified claims.
