# Iron God — Authoritative Roadmap Execution Ledger

Authority: \`Roadmap.txt\` in Project Iron God sources (Phase 0–10;
IG-001 through IG-086; three major milestone demonstrations). This ledger
records verified engineering outputs; it does not replace or redefine that
roadmap.

## Q7a qualification and Q9a local continuation candidate (2026-12-15)

Q7a #1088 exact head 296a986733624af411b08f12c22fba674e7b2417:
aggregate CI 49627543551 and full preflight 49627538921 passed before
squash 480c25fd386823214de19b52612f4ad976438823 at 20:00:56 UTC.
Current-main compatibility: 68 passed; merged tree
4980a45c2daf8db279ba4efc2244b318262a8706 matched the tested tree.
Q7 remains partial; the two actual graph slices lack measured levels.

Q9a extends the existing hermetic orchestration-caller proof from two
to three consecutive local acceptances and exercises owner takeover and
native verification failure before the third acceptance. It retains the
two-slice case and uses disposable Git, SQLite and fixture-only owner
state. This does not establish three PR publications or safe merges:
Q1.1 production composition and Q8 successor reconciliation remain open.
No numbered tick, live activation or authority change.

## Q7a - real-baseline local slice validation (candidate, 2026-12-15)

The local-slice validator now optionally accepts a caller-verified commit
SHA and passes it to both compiler calls. Explicit placeholder SHAs are
rejected; legacy dry runs are labelled non-evidence. A supplied SHA alone
does not prove repository identity, capability, or authority.

Read-only validation of the unchanged main capability graph at verified
checkout 1c0bc521b783841b669b0bc3fb1306b0348da7c9:
- iron-god-exclusive-activation-proof: rejected for missing capability_level;
  production activation remains owner-only.
- fix-it-ci-profile-candidate: rejected for missing capability_level; it
  also waits on the cutover dependency. Do not invent a measured level.

Both CLI runs used --baseline-sha with that actual main commit, not a
placeholder. Routing was explicitly skipped because no measured profile
was supplied. Neither graph row qualifies for local execution. Q7 remains
open: the full numbered roadmap inventory, valid SliceSpecs and measured
routing evidence have not been established. Q6 metadata is qualifying in
#1087; Q1.1/Q4/Q5 remain blocked or in qualification. No numbered tick.

## Additional exact-head qualification receipts (2026-12-16 UTC)

GitHub aggregate `test` and `full-preflight` jobs were independently
checked on these exact merged PR heads. Both workflow completion
observations preceded the respective merge timestamps.

| PR / slice | Exact head | CI | Full preflight | Squash |
|---|---|---:|---:|---|
| #1105 Q4e | 9cd03fb23a78daa9a40b49f9eb1e50806958868c | 49737047859 | 49737093083 | cd6773b64e65a50e129fddf10e604b5d0f0c02fd |
| #1106 evidence | f35f0b8510e45e1b46658e235bd87c0816a040da | 49732923122 | 49732919147 | 498d9e9cf649cba267d1b78456b606165ea26e61 |
| #1108 Q5d | 9275924047409826cf41c07855c85ac17304d7e3 | 49737223702 | 49737218269 | 75920d5c7d861e08b12a5442969cec92195137e0 |
| #1107 Q10c | 68c80581eda63acc56ad52131dcf1541016bc24f | 49765831746 | 49765820304 | 2e3e613442ae5063406c8bd5407cd91e5c534237 |
| #1109 Q1.1i | 197c27a43d1830586b3aba34f318fdd75c133123 | 49789594322 | 49789580827 | 079dd82128f51ab64f979c7e355b5ec22a2c7280 |

These qualify the named engineering slices only. Current-main combined
local-test evidence at each historical merge was not independently
established in this audit. Q1.1i binds the read-only durable ledger but
does not populate it or close Q1-TRACE-001; Q4/Q5/Q10 remain partial.
No numbered milestone is newly ticked; 68/72 remains the ledger count.
Q12 #1110 is not a qualified merge; its independent orchestration grant
and exact-head checks must remain mandatory. Production activation,
bootstrap authority, historical IG-002/061/065/066 preflights, physical
reboot and live/paid demonstrations remain owner-gated.

## Status legend

- \`[x]\`: implementation exists in local candidate, full orchestrator preflight
  has passed on its exact Git commit (does **not** mean production deployed)
- \`[ ]\`: not yet independently accepted or fully verified on exact Git head
- Production cutover: **NOT STARTED**. Seven old Windows worker tasks are
  intentionally disabled for cleanup and controlled transition.
- Major milestones 1/2/3: **NOT DEMONSTRATED**.

## Queue qualification receipts (2026-12-15)

The following merged engineering slices have independently checked, exact-head
successful aggregate CI and full-preflight runs, both completed before their
recorded merges. These qualify the specific slices, not the entire queue items.

| Slice / PR | Exact PR head | CI | Full preflight | Merge commit |
|---|---|---:|---:|---|
| Q1.1e #1074 | d428b08e80519a187f41c86cd41eed466eb01a9c | 49551384376 | 49551381954 | c5c6e7ce0ceffad663764595c9c6c3259870144d |
| Q5a #1075 | 74659ec866add367e87802bfabee38aa7cb1ce01 | 49535131558 | 49535132553 | 58b156cbe401fcd4da12b627e50fb2d2a13bb1f1 |
| Q4 crosswalk #1078 | 61662f709e2d13698d2e8724ced0e05de990f2c5 | 49541376130 | 49541371450 | 80f80afdcc017ceca817683c36b7bf6e55b9d7f5 |

Q1.1 still requires production composition and the strict trace closure;
Q5 still requires alternate-work integration; Q4 still requires exact
legacy identity binding and measured child qualification. The Q4 crosswalk
is evidence only. No numbered milestone changes or live readiness claims.

At this observation, Q1.1f #1077 (head 5ecc3ec68382bf665ef610ac10808325cd1ebc36)
has CI 49570868891 success but no exact-head full-preflight located.
Q1.1g #1079 (head 25282fed3484b5fed990d7d2eea09618c24f5fd2)
has CI 49608228534 success; full-preflight 49610692077 was in progress
at its 18:15:05 UTC merge. The run subsequently failed (2400.047s test timeout, no failed test nodes); this head remains unqualified.
Historical owner-gated IG-002/061/065/066 remain unticked.

## Additional merged-head receipts (2026-12-16 UTC)

These exact PR heads passed aggregate CI and full preflight before the
observed merge sweep. This records candidate qualification, not independent
proof of current-main compatibility at every merge.

| PR | Exact head | CI | Full preflight | Squash |
|---|---|---|---|---|
| #1102 Q4d | 06227419e8f32d47060887b9e74535054f37a834 | 49656966840 | 49656986448 | d57aa97eeda45c1a2957213f45c0c273a3a4a18f |
| #1081 Q1.1h | 6b3c61a0ebdd9a4816e6eb143f190f9291b19fb8 | 49655931270 | 49655975493 | 2f5dc74a2c5b6a1e34c63c0ec61111eb60272a9f |
| #1096 Q10b | fd110233c4c8384d6bcd9939e7517b96a3f431d4 | 49655524035 | 49655575646 | 1b5789aef66c855a6890318f10ce59c975d39e0b |
| #1097 Q7c | 6188d7dc28e6a43e54fd8455fe71c3f137b6484b | 49648929679 | 49648991467 | 2ad15695e349bebf1d7b5fc55b12219544e5adac |
| #1098 evidence | 666390978da845c059f54c35b9d713d42a25490c | 49652429540 | 49652423907 | 14c0d24efe11c42ab359f25e1fc4903c710cc954 |
| #1099 evidence | 99e3926c2c50af95d910bfb7d42398ddde0d755e | 49654297446 | 49654322125 | 2db6f22bce0265bd3f656a723d48e9fa500f80f8 |

Q1.1 production composition and Q4 legacy requirement binding remain
unresolved. Q10 fault matrix and Q7 real-slice coverage remain partial.
No numbered milestone newly qualified. Earlier candidate headings are
historical descriptions; these receipts supersede their pending labels.

## Ledger reconciliation receipts (2026-12-16 UTC)

- #1103: exact head `222574e52ad1d98863f7c29a9c9b022e1bc46a52`,
  aggregate CI 49698920601 attempt 3 passed at 02:50:57 UTC;
  full-preflight 49698958194 passed at 02:51:08 UTC. Squash
  `c4b4b1ae7d51d0e5feac35890c40fd39d49e42f9` occurred at 02:51:01 UTC.
  Preflight therefore completed seven seconds AFTER merge; retrospective
  exact-head qualification only, not a compliant pre-merge receipt.
- #1104: exact head `84ac5ea0b6eb0ad6070a0d519da7f7f85a35cd19`,
  aggregate CI 49703271616 passed at 02:54:14 UTC and full-preflight
  49703289191 passed at 03:13:22 UTC, before squash
  `3fd831294ad33e6b884eabca4877344177be3213` at 05:46:17 UTC.
  Integration ledger regression passed; tested and merged tree
  `8b73dd1992fa307f768de6bb7b08af39284d2e01` matched. Zero unresolved
  review threads at merge. Both PRs are evidence-only, no new milestone tick.

Rechecked #1077 and #1079: #1077 still has no exact-head preflight;
#1079's only exact-head preflight remains failed. Do not count either as
qualified. Historical IG-002/061/065/066 remain owner-gated.

## Phase 0 — Authority and safety specification

| ID | Status | PR | CI | Full preflight |
|---|---|---:|---:|---:|
| IG-001 | [x] retrospectively qualified: authority hierarchy documentation; further owner-only contract changes reserved | #1038 | 49281988711 | 49281974522 |
| IG-002 | [ ] merged; exact-head full preflight not established | #1018 | 49356047193 | not found |
| IG-003 | [x] milestone metadata schema; writer/ref authentication pending | #1051 | 49298955767 | 49298952676 |
| IG-004 | [x] retrospectively qualified: publication schema engineering qualification | #1047 | 49293393845 | 49293383463 |
| IG-005 | [x] durable/detailed state transition mapping; runtime integration pending | #1052 | 49299921377 | 49299915566 |
| IG-006 | [x] retrospectively qualified: authenticated shadow owner-control invariant; further changes owner-only | #1042 | 49283247615 | 49283237884 |
| IG-007 | [x] storage policy and worktree containment; atomic reservations pending | #1053 | 49301318662 | 49301356464 |
| IG-008 | [x] recovery invariants and direct ref inventory; live reboot pending | #1054 | 49302588638 | 49302579286 |
| IG-009 | [x] historical metrics coverage; continuous production coverage unknown | #1049 | 49292000287 | 49291983060 |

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
| IG-040 | [x] retrospectively qualified: publication database model and schema compatibility | #1047 | 49293393845 | 49293383463 |
| IG-041 | [x] accepted: durable readiness revocation | #995 | 49195240559 | 49195257732 |
| IG-042 | [x] accepted: candidate publication transport; live wiring pending | #1037 | 49275989953 | 49275985559 |
| IG-043 | [x] accepted: retry policy | #997 | 49199099757 | 49199091758 |
| IG-044 | [x] accepted: durable lane fencing | #995 | 49195240559 | 49195257732 |
| IG-045 | [x] retrospectively qualified: CI watcher engineering qualification | #1035 | 49281116370 | 49281109186 |
| IG-046 | [x] qualified engineering candidate; live operation not established | #1048 | 49353466043 | 49365885949 |
| IG-047 | [x] accepted: canonical preflight | #999 | 49196969934 | 49196986525 |
| IG-048 | [x] accepted: exact release observation; durable synchronization integration pending | #1046 | 49287597653 | 49287592630 |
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
| IG-060 | [x] retrospectively qualified: capability graph validation | #1010 | 49309950679 | 49311338648 |
| IG-061 | [ ] merged; exact-head full preflight not established | #1011 | 49317230093 | not found |
| IG-062 | [x] accepted: issue inventory | #1012 | 49204269930 | 49204283538 |
| IG-063 | [x] accepted: decomposition | #1014 | 49204953053 | 49204963135 |
| IG-064 | [x] retrospectively qualified: dependency evidence | #1015 | 49256544050 | 49256694011 |
| IG-065 | [ ] merged; exact-head full preflight not established | #1016 | 49350261514 | not found |
| IG-066 | [ ] merged; exact-head full preflight not established | #1018 | 49356047193 | not found |
| IG-067 | [x] qualified engineering candidate; live operation not established | #1019 | 49363552737 | 49365894271 |
| IG-070 | [x] accepted: capacity model | #1020 | 49263584329 | 49263581285 |
| IG-071 | [x] accepted: runner authority | #1021 | 49264257400 | 49264253160 |
| IG-072 | [x] accepted: fairness | #1022 | 49264689784 | 49264684893 |
| IG-073 | [x] retrospectively qualified: conflict-aware scheduling | #1023 | 49271923384 | 49271913756 |
| IG-074 | [x] accepted: immediate refill | #1024 | 49266100056 | 49266095591 |
| IG-075 | [x] accepted: worker recovery | #1025 | 49266557990 | 49266553713 |
| IG-076 | [x] retrospectively qualified: resource lease management | #1026 | 49272860985 | 49272851326 |
| IG-077 | [x] qualified engineering candidate; live operation not established | #1027 | 49352805270 | 49365875472 |
| IG-080 | [x] accepted: Product Reality interface; live integration pending | #1028 | 49270310559 | 49270308086 |
| IG-081 | [x] qualified engineering candidate; live operation not established | #1029 | 49369627382 | 49372142818 |
| IG-082 | [x] qualified engineering candidate; live operation not established | #1030 | 49370935572 | 49372152467 |
| IG-083 | [x] qualified engineering candidate; live operation not established | #1031 | 49355006194 | 49365923643 |
| IG-084 | [x] qualified engineering candidate; live operation not established | #1032 | 49361118281 | 49365905780 |
| IG-085 | [x] qualified engineering candidate; live operation not established | #1033 | 49375809196 | 49377048590 |
| IG-086 | [x] qualified evidence receipt candidate; live operation not established | #1034 | 49372130042 | 49372161815 |

## Reconciled engineering count

68/72 tracked numbered milestones (94.4%): phases 0-8 respectively 8/9, 7/7, 7/7, 7/7, 10/10, 9/9, 5/8, 8/8, 7/7. The earlier count of 34 omitted five previously qualified publication/recovery entries. This is not a claim that all historical merges satisfied current review policy or that production is ready. Native Product Reality probes cover only subsets of required evidence. Phase 9-10 and major demonstrations remain separate exit gates.


### Q0 exact-head evidence (2026-12-14)

Run IDs above refer to the following exact PR heads. Nine additional numbered milestones have green aggregate test and full-preflight jobs; four remain unticked because full-preflight was not found. This is retrospective engineering evidence, not proof of historical merge ordering or live readiness. Further IG-001/006 contract changes, live activation, cutover, physical reboot, paid runs and Milestone 3 remain owner-only.

| IG ID | PR | Exact head SHA |
|---|---:|---|
| 001 | #1038 | `4f085e6d8d855cbe8787489ccb21483580317e52` |
| 004/040 | #1047 | `189fc4f267796d250fb45eecaed6acf52234ae18` |
| 006 | #1042 | `6ab4c1f0d13c19ee392234fb08a3412d9e44dcde` |
| 045 | #1035 | `adbf18701e82fcdd202fce461946595cec45b814` |
| 060 | #1010 | `489e83d639e10de3fbc9cf5b07ee60b8903110e7` |
| 064 | #1015 | `61999167006062ea33595e5c43cd191a8e36514f` |
| 073 | #1023 | `f6857ef918d22cba33de9c853d84e8298be8d48d` |
| 076 | #1026 | `646181416f6908ae696804a9f6e426f702803590` |
| 002/066 | #1018 | `c518b760028606002ebc2fe12346c97af546c3a8` |
| 061 | #1011 | `ab0e9a43d38893f75bce38a44d2f9f71f1333af6` |
| 065 | #1016 | `4f0bdceca0db7348e49cf8260c6292545727bed8` |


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

### Qualification delta (2026-12-14, 14:37 UTC)

Six further tracked engineering deliverables passed exact-head CI, full
preflight and the independent-review gate, and were confirmed squash-merged.
The previous 44/72 ledger is superseded by 50/72.

| ID | PR | Qualified head | Main merge |
|---|---:|---|---|
| IG-048 | #1046 | a953c72190e7f22f0806b3337e351ea4cc2a2c0b | 21345c720fa2a1953fc7e1f6ba6b24593c56e273 |
| IG-009 | #1049 | ab88cc78d77fc67a53e14d452a85fa8a20c49745 | af737068f883cce893adb0459dc06de666437e59 |
| IG-003 | #1051 | 0b4fe677dbe4d2059216e2550e2c5f7e3c2e823a | a6a73b9393b4f24879723b910f03f6a814978730 |
| IG-005 | #1052 | a136ec5f6b7a3a050a088f0e7928ed3db263a004 | 9144b4e612f39f7b3877e0b077ad60f8cd7a62c6 |
| IG-007 | #1053 | 4eae1c34a758c7f3e913c618538a03025c3a7e47 | fa12ba2c5f812060d572cddbab020c89417523c2 |
| IG-008 | #1054 | 6c0f0adb93a814fcc4761cfbd1e23fd21bd463e6 | 016c4d30460ecfcbb300fd56c48265039e4e0275 |

Phase 0's remaining contracts and live integration are not accepted.
IG-004 overlaps IG-040; IG-002 overlaps IG-066; each needs its own roadmap
contract demonstrated, not merely a shared PR number.

Combined candidates (focused local tests; not additional accepted IDs):

| Scope | Candidate commit | Focused tests |
|---|---|---:|
| Publication | 0c3405f5ea5fc09510d4818961a5399aaa245f1f | 144 |
| Capability compiler | a860acab1cb45e59bd912d0875f262aa28d933ce | 201 |
| Scheduler | 366678cc866e05bbf7bd0820f4ba30ad9d15e9a2 | 229 |
| Product Reality | ab7a90d843853e217d55ea4998b4ce4f01508f4b | 154 |
| Phase 9 process loss | c4405bf442c3238a1d98e1809e2931d5c44bd28b | 70 |

These combine outstanding parents at historical exact heads. Replay
integration changes after parent qualification and reverify against current
main. #1010 has since advanced; its earlier combined test cannot qualify
its new head. #1055 corrects acceptance crash ordering; #1056 is an
advisory migration canary comparison. Neither is an additional numbered ID.

No continuous production metrics, physical reboot/state-loss demonstration,
live publication outage recovery or native end-to-end portfolio qualification
has been established by these tests. No activation or migration claimed.

### Qualified follow-up receipts (2026-12-15, 19:43 UTC)

- Q4b #1082: exact head a58e2c314717f5ab21b8a34544228a5b12566d11,
  aggregate CI 49620971139 and full preflight 49621053028 passed before
  squash 146aaf352690a043d0a3f57590887a2a2a0ebb67 at 19:30:37 UTC.
  Current-main compatibility e9a1570b: 359 passed, 1 existing strict xfail; merged tree
  fa8dc73dba6366ddf54fda2b536b474112a58d03 matched the tested tree.
  Q4 remains partial.
- IG-062 follow-up #1085: exact head 61409375fbcfc58847c8b994378760de514dedbf,
  aggregate CI 49622269958 and full preflight 49622261498 passed before
  squash c673b4d680d2c2705caa0eaaed0fdf2af272ab98. Current-main
  compatibility: 43 passed; merged tree 29be2037c0196b7be8c7ca25bc0889e6fa037842
  matched the tested tree. Twelve additional issue-importer regression cases.
  This is follow-up coverage for an already counted milestone.

Neither receipt adds a numbered milestone. The four historical rows remain
unticked; Q1-TRACE-001 and production exit gates remain open.

### Qualified Q7b and Q9a follow-ups (2026-12-15)

- Q7b #1090 exact head 3bb0f3c1af619d9cc17c13b2314363d688d7ec7f:
  CI 49634104266 and full preflight 49634094980 passed before pinned
  squash d293c97f96e545a91e4d771c1708be02fe4304c5 at 20:36:04 UTC.
  Current-main compatibility 4226254c: 1 ledger test passed; merged
  tree 56f12b0b6df14de27b06442f7e885261772c1192 matched. All four
  historical qualification deficiencies are documented; no numbered tick.
- Q9a #1091 exact head 1fcdc33ab74134ea5800e3e7f9f9b7d9ab85268c:
  CI 49635840642 and full preflight 49635828450 passed before pinned
  squash 9264b51f38dd6e1dd9f3e13f77bf859812186552 at 20:40:07 UTC.
  Current-main compatibility 96efc469: 13 passed; merged tree
  db02943b532228daa0b675a7d2d2814fc9b90eaf matched. Three local
  acceptances and mid-cycle stops are proved, not the three-PR
  publication/CI/merge sequence. Q9 remains partial.

## Major demonstrations

- [ ] Milestone 1: GitHub outage cannot stop development and two milestones
  publish in order after transport recovers.
- [ ] Milestone 2: accepted slice → PR → CI → safe merge → next slice with no
  user "continue".
- [ ] Milestone 3: all four product families advance autonomously under
  the complete local-first system.

## Build queue evidence

- Q0: reconciliation merged in #1062 at 23:40:53 UTC on 2026-12-14.
  On exact head `ddf3e435f06a369282205b15abace2a78dbd52ba`, aggregate
  test 49419574817 and full preflight 49419601767 succeeded; the latter
  completed at 23:58:36 UTC, after the merge. Retrospective qualification
  is distinct from compliance with merge order.
- Q1: roadmap-to-publication trace merged in #1063 at 01:16:16 UTC on
  2026-12-15 as `fa53a71c7a95c90f418aa854b03fbbcc400858e1`.
  Exact head `224ed56454fbef24f6e20a77cddeaf306ba7e859` passed aggregate
  test 49431444414 and full preflight 49431443457 (completed 01:14:49 UTC,
  before merge). Independent Codex review completed without findings; no
  unresolved review threads. Current-main focused verification: 3 passed,
  1 strict xfail Q1-TRACE-001; merged tree identical to qualified head.
  See `docs/IRON_GOD_SLICE_TRACE_FINDINGS.md` for the remaining legacy
  durable-publication/refill gap. No additional numbered milestone or live
  autonomous operation is claimed.

- Development loop and ordered build queue: #1066 squash-merged as
  `06d4505474cd7d10c268bfb871127837bbc92f12` at 03:18:48 UTC on
  2026-12-15. Exact head `1ba62904212b1099d5bfac403ca34f6a3dfee725`
  passed aggregate test 49450523415 and full preflight 49450515776.
  The preflight completed after the merge; this is retrospective
  qualification, not compliance with the required merge order.
  No additional numbered milestone is accepted.

## Q6b - mixed-work-type rotation characterization (2026-12-15, merged)

PR #1093 exact head `01aeac085adcafdf9005cf24c40f0b1f7fe285ea` passed
aggregate CI `49641156842` and full preflight `49641226859` before squash
`587a8133998c0af58648bc4f00247f42094bd204` at 21:18:11 UTC.
The merged tree differs from the PR head tree; the exact-head checks are
verified, but a pre-merge current-main compatibility receipt was not
independently located in this tick. Retrospective current-main verification
at `83482d16c3648ad91eeeb270cbec2e9730e34752`: 5 relevant tests passed.
This is not evidence of pre-merge compatibility or complete Q6.

The existing ProductLane repository cursor and canonical backlog selector
are exercised together over six fixture turns, reopening both persisted
states on every turn. Eligible BUILD, FIX, TEST, REVIEW, SIMPLIFY and one
legacy untagged item are selected exactly once; ready repositories each get
a turn before the next cycle. Fixture-only completed outcomes advance
eligibility; no work is launched. Proposed RECOVER, level-above-capability
DECOMPOSE and dependency-blocked RESEARCH remain excluded. In-flight items
cannot be selected again, and input metadata remains unchanged.

This is a repository-fairness characterization with mixed tags, not proof
of independent within-repository type fairness. The current next_item still
selects the first eligible item in backlog order. Dynamic classification
and type-aware selection remain Q6 follow-ups; avoid overlapping the
pending Q1.1 product-lane/refill changes. No numbered tick.

## Q2 eligibility baseline (candidate evidence)

The source-only call graph and five findings are recorded in
[IRON_GOD_ELIGIBILITY_CALL_GRAPH.md](IRON_GOD_ELIGIBILITY_CALL_GRAPH.md).
Existing focused baseline suites passed 31, 43 and 58 tests respectively;
the direct scope probes reproduced case-alias and ancestor comparison
divergences in legacy eligibility. No production logic has changed.
Q3 consolidation and its regression evidence are still required.
Q2 documentation PR #1064 squash merged at 01:57:49 UTC on 2026-12-15
as `e633fc98fb16ab4a09547293c278e90874a25258`.
Exact head `bb1183481f1bac5caaf9b61e87136c9bde824001` passed aggregate
CI 49438434794 and full preflight 49438432914 before merge. Current-main
integration and independent Codex review passed with zero unresolved
threads; merged tree matched the qualified head. The separate local full
suite was interrupted for storage pressure and is not a qualifying receipt.
This entry qualifies no additional numbered IG milestones.

## Q3 canonical eligibility (candidate evidence)

The local candidate reuses the existing conservative mutation-scope
comparison in backlog, draft admission, advisory offload, capable builder,
resident selection, conflict-aware scheduling and late dispatch. It preserves
known-empty reservation inventories, concrete-path validation and existing
owner, lease, base and resource fences. Malformed stale-dispatch inventories
cannot release a repository merely by coercing strings or mappings to lists.

At local code head `745577885d4b0fae1e4ae58dec0e0121a9993066`, importer
batches A-D passed 2,213 tests across 101 of 104 manifest files, with one
strict expected failure (Q1-TRACE-001). Batch E on that historical head
was interrupted for storage pressure (IMPORT_EXIT=-1); final-head importer
and full-suite qualification remain outstanding. Integrated code head
`b24b04b8788df973dfea1b5b6cccfe6e0599704b` on Q2's candidate preserves
all executable/test inputs; Ruff and 27 focused tests passed. These are local
candidate receipts, not exact-head remote qualification. No numbered
milestone is newly accepted and no live cutover is claimed.

Follow-up `69a8a7423ebd6c3bfa6ad9c89222091aac41bbed` rejected malformed
resident reservation inventories before normalization: two regressions
failed before the fix, then 35 focused tests passed. The candidate was
rebased onto the actual Q2 merge as
`6e147d5edbec18693939be86e8fd74b398a48b2f` with an identical tree.
Earlier test receipts do not constitute final-head qualification.
Local heavy testing remains held below 25 GiB free.

Q1.1 remains queued after Q2/Q3: repair the durable-publication to legacy
roadmap-refill bridge and prove Q1-TRACE-001 without the strict xfail.
Historical exact-head preflight authorization for IG-002/061/065/066
remains owner-only; no historical verification refs or dispatches created.

## Q1.1a — durable publication evidence boundary (candidate)

An explicit read-only adapter requires matching durable acceptance and
publication identities plus authenticated current-release observation
before projecting an admitted roadmap ID as done. This does not wire the
legacy caller or retire Q1-TRACE-001; see IRON_GOD_SLICE_TRACE_FINDINGS.md.
Exact-head CI/preflight and independent review pending; no additional
numbered milestone is ticked.

## Q3 exact-head qualification

PR #1065 squash-merged as
`22a55c4900b6cd67034a21fd4895e7244fef162e`.
Exact head `0bcf6b124ed1cd57f3443f028b0e008995f04495` passed
aggregate test CI 49443829310 and full-preflight 49443827973 before
merge. Independent review found no code findings; its 101-file local
run reported 2591 passed, one strict xfail and seven failures reproduced
on the then-current main in that environment. No unresolved review
threads. Main parent e633fc98 and the identical qualified and merged
tree `1598d260aaf29774a4f5154d717f0ee81346a8e4` were verified.
Q3 is merged engineering evidence, not proof of all live scheduling
paths. No additional numbered milestone is ticked.

## Q1.1b — closed publication PR discovery (candidate)

The evidence adapter can discover a unique matching closed publication PR
from its immutable contract and rechecks discovery after authenticated
release observation. No legacy caller binding or historical-release proof
yet. Exact-head CI/preflight and independent review pending; no additional
numbered milestone is ticked.

## Q5b - recovery identity boundary (candidate)

A padded or revision-only ID could bypass the Q5a independent-lineage
check. Reject malformed request/alternative identities and count padded
aliases as ambiguous, without granting approval or reopening a spent
lineage. Nine regression cases reproduced the defect on Q5a; the focused
recovery suites passed 58 tests after the fix. Importer and exact-head
remote qualification are pending; Q5 category-specific recovery remains open.

## Q5a ? bounded alternate-work advice (candidate)

While Q1.1 and Q4 importer/merge qualification is in progress, the
existing recovery selector is hardened independently. A generic recovery
counter cannot reopen a canonical exclusion (including NOT_APPROVED,
ATTEMPTS_EXHAUSTED, REPEATED_FAILED_SOURCE, DIRECTED_ATTEMPT_SPENT
and environmental exhaustion) merely because the old request can be
decomposed. Alternative selection retains the blocked request identity,
rejects revisions of the same lineage and ambiguous duplicate candidate
IDs, and may continue an independently approved/eligible different task.
Ten red-first fixture failures demonstrate the prior false-positive
advice; the existing size-recovery path is preserved.

This is advisory selection only, not evidence of a new worker launch.
Existing dispatch, attempt, owner, lease and resource checks remain.
Category-specific investigation and verified changed-method/decomposition
for the excluded parent still need Q5 follow-up; no numbered milestone
or live throughput is newly qualified.

## Q1.1a and Q1.1b qualification receipts

- Q1.1a #1067: exact head `c34e096463061084b80d300ee1c5dffa8391838e`,
  aggregate test 49453997693 and full preflight 49454715275 succeeded.
  Squash `ab77c63772cbf55071a5e627b6c69c5a691d0955` preceded preflight
  completion; retrospective qualification only.
- Q1.1b #1068: exact head `ba857c353559586911de65d6fce07b39a7111908`,
  aggregate test 49456188982 and full preflight 49456183482 succeeded
  before squash `2aaede6248f6de8df626717f6b1a8f63c1a0dd05`.
  The merged and tested trees match. Current-main focused tests:
  229 passed, one strict xfail. Independent review covered identical
  executable inputs, with only two rule documents changed afterward.
  No unresolved review threads.

Q1.1 is not yet complete; these receipts do not tick a numbered ID.

## Q1.1d ? historical release evidence (candidate)

The roadmap-specific observer recognizes an exact previously delivered
squash in the current authenticated release lineage, including a durable
RELEASE_SYNCED job. It checks the original protected accepted commit,
same-repository PR and exact squash parent/tree, local Git ancestry,
authenticated remote comparison and stable repeated observations.
The queue synchronization observer retains its exact-current-tip MERGED
contract. Historical delivery is not proof that subsequent changes retain
the feature. No extra numbered qualification; CI and preflight pending.

## Q1.1c ? explicitly bound roadmap refill (candidate)

The existing refill function now consumes authenticated durable publication
evidence when the caller supplies its existing state instance. Only matching
runtime-admitted items with roadmap provenance are eligible. Primary
derivation and local lookahead use the same evidence set; a verified squash
at the released tip unlocks the next dependent slice without manufacturing a
backlog MERGED record. Wrong tree/tip and absent admission/provenance fail
closed. The unbound production-caller trace remains a strict xfail, and
the production caller and cross-pass redispatch remain unfinished. Historical
recognition is supplied by Q1.1d above. No numbered milestone is ticked;
exact-head qualification pending.

## Q1.1b exact-head qualification

PR #1068 squash-merged as `2aaede6248f6de8df626717f6b1a8f63c1a0dd05`.
Exact head `ba857c353559586911de65d6fce07b39a7111908` passed
aggregate test 49456188982 and full preflight 49456183482 before merge.
Current-main integrated focused verification: 229 passed, one existing
strict xfail. Independent Codex review on a56ed365 found no findings;
the subsequent changes comprised only the two development-rule docs.
There were no unresolved review threads. The qualified and merged trees
both equal `3fc33f6fbef60ba812552eef34dbe0fc77f5012c`; the squash
parent is the actual previous main. Q1.1 remains incomplete and no
numbered milestone is newly qualified.

## Q1.1e ? final discovery/release recheck (candidate)

The no-PR-hint path formerly verified release identity, then made a
second paginated discovery read before projecting completion. A remote
tip change during that final lookup was missed. Two hermetic regressions
reproduce the stale projection for MERGED and RELEASE_SYNCED jobs.
The candidate repeats the existing exact release observer after the final
discovery, before the durable job/intent reread. The read-only contract
and local-first continuation are unchanged. This does not supply an
atomic remote snapshot or the missing production caller binding.
No additional numbered milestone is ticked.

## Q1.1a retrospective qualification

PR #1067 squash-merged as `ab77c63772cbf55071a5e627b6c69c5a691d0955`.
Exact head `c34e096463061084b80d300ee1c5dffa8391838e` passed
aggregate test 49453997693 and full preflight 49454715275. The
preflight completed after the merge; this is retrospective test
qualification, not merge-order compliance. The caller binding and
Q1-TRACE-001 remain open. No numbered milestone is newly qualified.

## Q1.1f ? canonical repair identity (candidate)

Admission and completion formerly disagreed on multi-step numbered
repairs: the canonical revision parser accepted them, while completion
matched only one suffix. Use the existing canonical revision parser
for delivered repair IDs and numeric ordering. Three positive
regressions failed before the fix; four malformed repair identities
remain excluded. This recognizes already authenticated delivery, not
new admission, authority or a production caller binding. No numbered
milestone is newly qualified.

## Q1.1h ? explicit product-turn binding and late replay veto (candidate)

Pass the caller's existing durable store/observer through
advance_product_lane into refill_from_roadmaps. Hold runtime-admitted
canonical revisions with a durable acceptance intent before selection;
the MVE and already-admitted coding paths retain the same veto. Report
reconciliation rather than idle for held work. Re-read the selected
admission and acceptance facts at the existing final backlog admission
boundary. A sibling revision omitted from the selection view must still
veto replay; unavailable intent reads do not grant authority. Preserve
the transient verified done projection and static backlog behavior.
Four regressions reproduce the missing binding and omitted-sibling gap.
This is an explicit API seam with hermetic tests, not proof that an
installed supervisor provides its authoritative store, and not an
atomic cross-process reservation or late execution guarantee.
No owner-control files, live database paths or activation changed.
Q1-TRACE-001 remains strict on the unbound path.

## Q1.1g ? explicit legacy caller binding (candidate)

The existing refill_from_roadmaps selection now accepts an explicit
durable store and release observer. A runtime-admitted canonical slice
with an acceptance intent, including its numeric repairs, is held
from legacy redispatch even if an old backlog row remains approved.
Unavailable intent reads are negative holds, not proof of delivery.
The exact authenticated delivery can project a matching admitted item
as done in a transient selection view, without writing fake MERGED
rows. Unverified held items do not count as done; same-slice replay
requests are suppressed before draft/routing output. Tests use the
actual refill caller with disposable Git and SQLite and fake remote
edges. This covers direct admitted roadmap revisions, not every
decomposed child path, late dispatch races, or installed supervisor
composition. The runtime must supply its existing store; no database
location, live transition, or new execution authority is inferred.
Q1-TRACE-001 remains strict on the unbound path.

## Q1.1c and Q4a post-merge exact-head qualification (2026-12-15)

- Q1.1c PR #1073 exact head `8fadc3499955ef393d97cc5dba2eda5f0415cb2f`: aggregate CI `49544131845` passed 13:04:03 UTC; external squash `212486964f96e05c5f9b74026d98fcf2373d15df` at 13:04:10 UTC, tree `319717fb76f8a07e78b1e3c869b9a901291c69e9` matches the tested 473-pass/1 strict-xfail integration. Exact-head full-preflight `49544448300` passed 13:27:50 UTC, **after** merge. Q1-TRACE-001 remains open.
- Q4a PR #1071 exact head `fd5196858752e2fce978b0f76f620cb41573f053`: aggregate CI `49535440237` passed 12:14:12 UTC; external squash `f312d0e697f9a4fa9644c226072f91c4ded3f4fd` at 12:14:19 UTC, tree `b6afbd07bf8a7ed5d520f0bb533710a6d28d26b5`. Full-preflight `49535437455` attempt 1 timed out; attempt 2 passed 13:27:22 UTC on the same head, **after** merge, without changing the timeout or test gates. Q4 legacy binding remains open.

Both historical heads now have exact-head qualification; neither merge satisfied the preflight-before-merge rule at the time. No numbered milestone or major demonstration is newly completed.

## Q7c - authoritative roadmap parser evidence (2026-12-15, candidate)

The checked-in section 28 fixture matches the project-supplied Roadmap.txt
section byte-for-byte after newline normalization and trimming (SHA-256
88b4c93e641014d3ed295985c341deac2b88619fd9479897849c5194abfb1b7d).
Read-only comparisons of the #1011 base 9b9d9da5, head ab0e9a43 and
current parser recover identical ordered phase/deliverable pairs: 11
phases, 72 distinct IDs. Pin the source digest and exercise tabs, trailing
spaces, CRLF, noncanonical dash rejection and realistic phase references
in testing/exit prose. No historical preflight dispatch or numbered tick.
This is source/format evidence, not SliceSpec or production qualification.

## Q7b - remaining numbered inventory (2026-12-15, candidate)

Read-only assessment at main 3b02c716fe2603cb07b2b0977ce32a8506cb685c.
The numbered ledger has four unticked rows; these are already merged
engineering changes awaiting historical qualification, not four unbuilt
implementation tasks. The exact historical head run listings contained
successful CI only; no exact-head full preflight was found. Historical
ref creation/dispatch is reserved for the owner (Q0/Q7). No ref or
dispatch was created for these historical heads.

| Remaining IG | Existing PR / exact head | CI | Specific slicing blocker |
|---|---|---|---|
| IG-002 | #1018 / c518b760028606002ebc2fe12346c97af546c3a8 | 49356047193 | Owner-gated historical preflight absent; separate IG-002 contract evidence required despite shared PR with IG-066. |
| IG-061 | #1011 / ab0e9a43d38893f75bce38a44d2f9f71f1333af6 | 49317230093 | Roadmap parser/inventory change already merged; historical preflight absent and owner-gated. |
| IG-065 | #1016 / 4f0bdceca0db7348e49cf8260c6292545727bed8 | 49350261514 | Dependency-evidence quarantine change already merged; historical preflight absent and owner-gated. |
| IG-066 | #1018 / c518b760028606002ebc2fe12346c97af546c3a8 | 49356047193 | SliceSpec baseline/evidence/scope change already merged; historical preflight absent and owner-gated. |

Q7a #1088 explicit baseline validation is merged and qualified (receipt above).
The existing engine capability graph contains two slices; the Q7a real-main
validation reported missing capability_level for both and an unsatisfied
cutover dependency for Fix-It. Production activation is owner-only; no
measured capability level or execution grant may be invented. The four
historical items above remain unqualified, with no numbered count change.
This inventory covers all currently unticked numbered rows, not all
remaining queue/Phase 9-10/major demonstration exit gates. Q7 remains open.

### Protected recovery follow-up qualification (2026-12-15)

PR #1086 exact head 166f16df6ca52b22c1ee191417f457951dff0268:
CI 49625319832 and full preflight 49625309602 succeeded before squash
3b02c716fe2603cb07b2b0977ce32a8506cb685c at 19:51:42 UTC.
Current-main compatibility a2606d7c: 65 passed; merged tree
0ecface8db864f889edb1e88ffef23aedc9e7012 matched the tested tree.
Seven additional protected-recovery regression cases; no numbered tick.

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


## Q4 measured decomposition ? first candidate

Refreshed S3.1 eligibility baseline from the existing read-only product
eligibility projection observed 2026-12-15 03:02:28.973904 UTC.
The 16 LEVEL_ABOVE_MEASURED_CAPABILITY rows remain (same count as
2026-11-24); the projection also reports 4 ATTEMPTS_EXHAUSTED,
30 NEEDS_DIFFERENT_CAPABILITY, 3 DIRECTED_ATTEMPT_SPENT,
25 NOT_APPROVED, 11 ALREADY_COMPLETE, 20 IMPLEMENTATION_ALREADY_ON_MAIN,
32 ENGINEERING_RECOVERY_REQUIRED, 4 IN_FLIGHT and
1 ENVIRONMENT_ATTEMPTS_EXHAUSTED. These are observed row classifications,
not distinct root causes or a live execution/throughput demonstration.

Q4a supplies the existing decomposer with Level 1/2 qualifications from
the canonical measured route and declared lane limit. A Level 2 parent
above a Level 1 qualification can propose smaller work. New plans reject
unqualified children, preserve omitted criteria as explicit residuals via
the existing salvage path, and retain parent IDs/dependency and attempt
bounds. An uncalibrated, unsupported, forced, native or nested request
does not gain a decomposition grant. Historic persisted requests without
the new field retain the existing compatibility path; child dispatch still
uses the existing fresh gates. No new dispatcher or authority.

This is only the measured-bound planning slice: routing the 16 existing
backlog exclusions into verified graph-bound decomposition candidates
and demonstrating their completed children remain Q4 work. No numbered
milestone is ticked, no production run or owner-control change performed.
## Q6a qualification and Q10a process-loss extension (2026-12-15)

Q6a #1087 exact head c65fd8e7629cac1e0db1b9e6591e3e8a23353251:
CI 49629052414 and preflight 49629092474 passed before pinned squash
5327e0b267d380cab43da9b6ae076dd3faa9be59 at 20:17:36 UTC.
Current-main integration 4996253d: 109 passed; merged tree
719cbd985774f60edecc41c447ecb32c42a02b0a matched the tested tree.
Static proposed work-type metadata is on main; dynamic tags and fair
rotation remain unfinished. No numbered tick.

Q10a extends the existing abrupt subprocess-loss acceptance harness to
the protected milestone ref boundary before SQLite prepare. A surviving
ref alone does not establish acceptance or dispatch eligibility.
Recovery requires explicit receipt and owner revalidation. At each
uncommitted tested boundary, changed receipt bytes and owner takeover
fail closed; the original accepted/protected commits are preserved.
The fixture restores the exact receipt and finishes once, with duplicate
dispatch rejected. Four process-loss boundaries are now covered in the
merged harness. PR #1092 exact head `15683bd5a70026cd3d8f08b236ea0b672de36dd3`
passed aggregate CI `49642707329` and full preflight `49642690387` before
head-pinned squash `83482d16c3648ad91eeeb270cbec2e9730e34752` at 21:27:34 UTC.
Current-main compatibility at `587a8133998c0af58648bc4f00247f42094bd204`:
Ruff passed; 22 tests passed. Tested and merged tree
`1f95b80e0353ef284e3875f6272ae0bbe713eec3` matched; zero open review threads.
Storage, transport and the full cross-boundary stress matrix
remain open. No real reboot, live activation or authority modification.

## Q8a ? two-milestone outage and post-squash boundary (candidate)

Baseline: Q3 #1065 is verified merged on main as
`22a55c4900b6cd67034a21fd4895e7244fef162e`. Exact PR head
`0bcf6b124ed1cd57f3443f028b0e008995f04495` passed aggregate test
49443829310 and full-preflight 49443827973; no extra numbered ID.


A hermetic real-Git/SQLite test extends the Phase 9 outage evidence:
A is verified and durably accepted, a confirmed pre-PR transport failure
is deferred, and the existing local acceptance refill selects B without
remote publication. B is then verified and accepted locally. After a
restart and retry deadline, the existing publication transport creates
one branch and one draft for A despite replay, observes exact-head CI
and review through a fake GitHub service, and the release observer
verifies A's simulated squash parent and tree. The original A and B
protected refs and durable acceptance rows remain unchanged.

The test deliberately proves the remaining safe hold: B cannot publish
against either its obsolete remote base or a merely rewritten base after
A's squash. The existing observer reports B as requiring reconciliation.
Q8 is NOT complete: a verified successor reconciliation and subsequent
ordered B publication are still required. The fixture simulates external
GitHub responses and does not authorize a live merge, run or migration.
No extra numbered milestone is ticked. Q1.1 and Q4 remain ahead of Q8
for implementation and merge order; this independent test avoids
invalidating their in-progress importer runs.

## Q8b - post-squash successor tree evidence (2026-12-15, merged)

- PR #1095 exact head `c25b8efa61c47e117b82bcad6c310794748a9a5b`: aggregate CI `49644765902` and full-preflight `49644760035` succeeded before squash `cd746318c55a345023fb068defa4faef29b8aa25` at 21:37:31 UTC.
- Current-main compatibility receipt (mailbox seq 2334/2336): main `5f40ff29ecb5370978d8f213ac803381954289dc`, Ruff clean, 33 tests passed across the outage, post-merge synchronization and ledger tests; tested tree `d8cb2ae38653d6aac1e09c3c903a7d8799441b3b` matched the squash tree. This is recorded qualification, not a fresh local test run.

The existing two-milestone outage fixture now proposes a separate commit
with B's complete protected tree and the observed squash of A as its sole
parent. The read-only observer verifies authenticated release evidence,
protected refs, exact commit identities, parent edges and tree equality
twice. It refuses wrong trees, wrong parents, rewritten contract bases
and a moved remote default. Git refs, durable acceptance state, B's
publication contract and remote writes are unchanged.

The result explicitly requires fresh candidate verification and cannot
authorize publication. Durable adoption of a distinct verified successor
identity, ordered second publication and release synchronization remain
open. No new numbered tick or live execution.

## Q1.1d and Q8a merged-head evidence (2026-12-15)

Q1.1d (#1069) merged as `2794fdb227ceb450faa764d735ac8fcfd0ab7120`.
Exact head `2359fcbbdaed94c854622d79d153815448524ab1` passed aggregate
`test` 49461254808 and `full-preflight` 49461244995. This qualifies the
historical-release observer only, not the complete Q1.1 production binding.

Q8a (#1070) merged as `483b7d80fbd55e8cd1e8581a5073c2e5110d42f9`.
Exact head `dc0b284347aef1ab3a30b256e6a6b5c0a5c1b476` passed aggregate
`test` 49519380656. No exact-head full-preflight run was found in the
workflow_dispatch, push or pull_request run listings. Full qualification
is not established; historical dispatch is deferred for owner decision.
Neither receipt adds a numbered milestone. Q8 remains unfinished.

## Q10b - preserve completed outcomes on storage refusal (2026-12-15, candidate)

The Q9a consecutive-slice fixture injects 24 GiB free after two accepted
milestones, exercising the real allocation decision before the third Git
worktree. Previously the allocation error discarded the caller's two
completed outcomes even though their protected commits survived. Preserve
those outcomes when propagating the existing refusal. The third worktree,
branch, milestone and dispatch claim are absent; both earlier commits and
claims remain intact. The storage threshold, owner authority, and
verification gates are unchanged. Q10 remains partial; no numbered tick.

## Q4e - complete residual checkpoint evidence (candidate, 2026-12-16 UTC)

The merged Q4d change preserves the full durable residual, but the existing
microtask checkpoint still projected only five entries and 300 characters
per entry. Preserve the entire residual in the advisory checkpoint so that
all outstanding parent requirements remain visible. Oversized residuals are
stored in an immutable content-addressed advisory sidecar, published before
its digest/count reference. The existing 60,000-byte checkpoint replay
limit is unchanged; oversized non-residual checkpoint data is refused
rather than persisted as self-invalidating evidence. Existing mismatched
sidecars are preserved and reported, not overwritten. No new authorization,
execution, attempt reset, or completion claim. The existing exhausted-child
repair advisor is unchanged. Regression covers seven long requirements,
verified sibling evidence, and idempotent checkpoint replay. Q4 legacy
identity binding remains open; no numbered tick. Qualification pending.

## Q4 legacy-row reconciliation baseline (2026-12-15, candidate)

The 12:30:18 UTC read-only eligibility projection still reports sixteen
LEVEL_ABOVE_MEASURED_CAPABILITY rows, all at levels 3–5 with zero recorded
attempts in that projection. The orchestrator backlog at
`93e313e424c1824b5fd4b64cb330349b87276ffe` contains all sixteen as
legacy proposed rows without an origin field. The existing
`verified_owner_roadmaps` and `promote_by_roadmap` paths explain how
verified standing roadmap authority can approve them in memory; the
projection alone is not a fresh execution authorization.

All six product main control planes declare
`engineering/capability-graph.json` as authoritative. The following
crosswalk is an investigation aid, NOT an identity or completion mapping.
No graph contains any of the sixteen exact legacy IDs as a quoted string.
Graph declarations of VERIFIED_COMPLETE are not independent verification
of the legacy acceptance criteria.

| Legacy ID(s) | Product graph blob | Related declared capability/slices |
|---|---|---|
| RS-1 | b56d46fbbe3719be991f478d619de35642c47d1e | rs-audit-import-to-export-chain (VERIFIED_COMPLETE; real song unexercised per graph) |
| KEC-1, KEC-3, KEC-5 | f327d2fa26a71e7555acb6086eae99a2e2780d3b | ke-core-online-evidence-adapter and core-corpus-free-provenance-proof; remaining corpus-free capability is PLANNED |
| KEA-1, KEA-4, KEA-5 | 71ad5a61b0ed922a40f94b5cea222922d948f2e6 | ai-audit-corpus-ollama-dependencies, ai-online-evidence-orchestration, ai-single-request-report-e2e (all VERIFIED_COMPLETE) |
| KEW-2, KEW-3, KEW-4 | f8eb1453bbbae77920535a6bbaa342c2eeceeb59 | web-audit-local-corpus-dependencies, web-one-request-report-orchestration, web-online-report-acceptance (all VERIFIED_COMPLETE) |
| VS-3, VS-4, VS-5 | 2b9b1ccfab78ba1873444d894658c6016fa7d806 | singing-s2-project-model, singing-s3-pitch-analysis, s5-singing-workspace-ui and s5-export-ui; human listening remains pending |
| EW-1, EW-3, EW-5 | 82ad6e14e9074391c994238e111df588629cbac8 | inventory-playable-mechanics, first-loop-integration-slice, first-loop-verification (VERIFIED_COMPLETE; native proof may remain pending) |

A legacy ID is not the digest-bearing identity produced by
`roadmap_refill.item_id`. Further, `derive` skips already pending
canonical identities, and `backlog.exclusion` checks the capability
ceiling before attempts, active packets and dependencies. Do not route
an above-level row as if these later gates had passed. Do not match on
title similarity, synthesize approval, retire a row, or mark it done
based on this crosswalk.

Next Q4 implementation boundary: bind an exact legacy requirement to
current graph authority and independently verified completion evidence,
or preserve it as an explicit residual. For an unfinished requirement,
reuse the existing qualified decomposition route with parent traceability,
dependency and failure history, scope and current authority checks.
Tests should cover an unambiguous binding, a missing/ambiguous binding,
in-flight or spent work, partial acceptance, and replay without duplicate
children. No changes to product graphs, legacy backlog, runtime state,
dispatch or owner controls are made by this evidence-only slice.

## Preflight throughput exact-head qualification (2026-12-15)

PR #1083 head fcf2023107337376d636a871e4b74da21b163205 passed CI 49610016021 and full-preflight 49610114219 before pinned squash 000ce8ee4edd0fae929b507a545a0dfb81f68c97 at 18:39:43 UTC. Current-main integration 966c08bffb473355d537491d57dc3cdad4cc608a passed 87 tests; merged tree 3cff423dab4c4a6be80c557a38c9a27273674305 matches tested tree. Q5b exact head 26a7dab886abbaac51a4777b171d5555155e9ddf subsequently passed CI 49620054232 and full preflight 49620202329; new integration is required after Q4b merged. No numbered milestone added.

## Preflight throughput — slot fixture reuse (candidate)

CI 49541376130 module timings report 360.61 seconds across 85 product-slot cases. The slot fixture rebuilt three seed/bare repositories per case; the product-lane fixture already uses private physical copies of immutable module-scoped seeds. Reuse that isolation pattern for slots, preserving all existing cases and real Git operations; add an independent remote/branch/config regression. On the four sampled cases, baseline setup 2.73–2.82 seconds each versus 0.72–0.85 seconds each after template creation (observational, overlapping local workloads). Baseline 4 passed in 23.56 seconds; candidate 5 passed including new regression in 19.84 seconds. Full module and exact-head CI/preflight qualification pending. No timeout, gate, or numbered milestone changed; not a proof that this alone resolves remote preflight timeouts.

Prior exact candidate 4fb839262ae798120ceb72a1a65b8c0fb600c550 passed aggregate CI 49552504911 and full preflight 49552497112. Fresh qualification required for the integration head. No numbered milestone newly qualified.

## Q4b - persisted decomposition qualification (candidate)

Replayed child requests and the sibling DAG now enforce the stored explicit
qualified-local-level ceiling. Six regression cases reproduced unauthorized
child request generation from a narrowed or malformed ceiling; all six pass
after the fix. The projection exposes CHILD_LEVEL_NOT_QUALIFIED without
mutating the plan or claiming completion. Legacy plans without the field
retain their prior behavior; current runtime routing remains independent.
Exact-head CI, preflight and importer evidence pending.

## Preflight fixture improvement qualification and Q6a metadata (2026-12-15)

PR #1083 exact head fcf2023107337376d636a871e4b74da21b163205:
aggregate CI 49610016021 and full preflight 49610114219 passed before
squash 000ce8ee4edd0fae929b507a545a0dfb81f68c97 at 18:39:43 UTC.
Current-main integration tests: 87 passed; merged tree
3cff423dab4c4a6be80c557a38c9a27273674305 matches the tested tree.
No test coverage or timeout was removed.

Q1.1 is blocked on production authoritative-store composition (the
supervisor's commissioning_products caller does not bind the existing
durable store); #1081 is published and qualifying. Q4b #1082 is merged and qualified (Q4 remains partial); Q5b #1080 has passed exact-head CI/preflight but needs conflict resolution against current main. Q6a can proceed
independently without changing those paths.

Q6a adds advisory work_type tags to the 29 proposed static backlog
items, based on their existing objectives. All other fields and all
non-proposed entries remain unchanged; no approval or scheduling
behavior changes. Existing recovery proofs bind full admitted items,
so this slice deliberately avoids retagging previously approved,
done, or retired records. Untagged old items remain valid. Dynamic
item tagging and fair repository/type rotation are still unfinished.
This is candidate evidence, not a numbered milestone tick.


## Q4d - preserve full outstanding parent criteria (candidate, 2026-12-15)

The existing salvage path retained only the first 300 characters of
uncovered or partially lost parent criteria in the durable residual.
The parent acceptance list remained intact, but downstream residual
consumers could receive incomplete requirements. Preserve the original
criterion verbatim in the stored residual; display excerpts and all
validation, attempt and dispatch gates are unchanged. Two regression
cases cover an uncovered criterion and a dropped owner, persisted reload
and PARTIAL settlement after verified sibling delivery. No new queue,
approval or completion claim. Q4 identity binding remains open.
Local tests deferred below 25 GiB; exact-head remote qualification pending.

## Q4c - report persisted child qualification holds (candidate, 2026-12-15)

The existing child request and sibling DAG paths refuse unqualified replay,
but settlement previously counted an unqualified NEW/FAILED child as
reachable and could leave the parent ACTIVE without a durable blocker.
Settlement now records a CHILD_LEVEL_NOT_QUALIFIED hold after all
independent qualified progress is exhausted. Pending and verified DONE
children retain their existing evidence and ownership; the original
coverage, residual, subtasks and attempt budgets are unchanged. An ACTIVE
parent fence is retained rather than releasing the plan for offload.
Regression fixtures cover malformed/narrowed ceilings, dependency waits,
independent qualified work, an admitted pending child and replay without
repeated writes. No runtime activation or new queue. Q4 legacy identity
binding remains unresolved; no numbered tick. Local tests deferred below
25 GiB; exact-head CI/preflight and current-main qualification pending.

## Q5c - preserve canonical recovery holds (candidate, 2026-12-15)

The generic advisory recovery selector could treat an existing failed/spent
exclusion relabelled IMPLEMENTATION_ALREADY_ON_MAIN, or a canonical
dependency/model/test-environment cooldown, as a decomposable request merely
because a fresh planning counter was zero. Preserve those seven holds in
the existing selector; an independently eligible approved alternative may
still be selected, otherwise report the parent blocked. This neither
marks work complete nor spends, resets, or grants attempts. No new recovery
queue, authority, cooldown or dispatch path. Regression cases cover each
hold, repeated selection, absence of alternatives, owner pause and memory
floor. Local verification deferred under the 25 GiB rule; exact-head
CI/preflight and current-main compatibility remain required. Q5 remains
partial; evidence-bound changed-method/decomposition and caller integration
remain open. No numbered milestone tick.

## Q4c/Q5c retrospective exact-head receipt (2026-12-16 UTC)

The combined PR #1100 includes both decomposition settlement (Q4c)
and canonical recovery holds (Q5c), including their regression tests.
Its exact head b92a1d979315b1c94f5abca75df86562c2633f77 passed
aggregate CI 49698688713 and full preflight 49698697894. The squash
a37c77a65ff0fecfba6f87bf2a0aaaa4a7b0ba25 at 02:22:57 UTC has the
identical tree dce586b29e48350f543a2ac2aa7ae3bc3d26ad1d, with parent
2db6f22bce0265bd3f656a723d48e9fa500f80f8.

Full preflight completed at 02:36:28 UTC, AFTER the observed concurrent
merge. This is retrospective exact-tree qualification, not evidence
that preflight was green before merge. PR #1101's former code and test
blobs are already present via #1100; its updated head reports zero
changed files. Do not count it as an additional delivered slice.
Q4 legacy identity binding and Q5 category-specific recovery remain
open. No numbered milestone newly qualified.

## Q5d - ambiguous alternate revision lineages (candidate, 2026-12-16 UTC)

The advisory recovery selector previously rejected duplicate exact IDs but
could select one of several revisions of the same independent alternative,
including conflicting eligibility or noncanonical whitespace variants.
Count observations using the existing backlog lineage_base normalization;
retain exact approved/eligible ID validation and return the unchanged
canonical request ID only for an unambiguous lineage. A separate eligible
lineage can still proceed; otherwise block the parent. Six regression cases
exercise both input orders, conflicting eligibility, whitespace aliases,
no safe alternative and a lone valid revision. Five failed on the old
selector; all pass after the change. No new authority, queue, budget or
completion claim. Q5 remains partial; no numbered milestone tick.

## Q10c - reconstruction evidence failure characterization (candidate, 2026-12-16 UTC)

Extend #1008 read-only reconstruction coverage with seven hermetic cases:
Git warning on success, subprocess timeout, missing Git, bare repository,
invalid candidate or milestone ref identity, and annotated-tag object at a
milestone ref. All preserve AMBIGUOUS quarantine without claiming lost work;
a subsequent clean observation recovers the original protected commit.
The existing stderr refusal is deliberately retained: a successful return
code does not establish unambiguous Git evidence in the presence of a warning.
A bare repository is not a verified worktree identity. No production code,
owner controls, ref rules or gates change. Junction/subst alias testing is
not included (requires a separately controlled Windows fixture).
Ruff and all 19 reconstruction tests passed. Q10 remains partial; no numbered
milestone tick, physical reboot or live execution.

## Q1.1i - automatic supervisor binding of the durable store (candidate, 2026-12-16 UTC)

Q1-TRACE-001 stayed open through eight adjacent patches because no production
caller supplied the durable store to the legacy product lane. The supervisor now
discovers the single canonical ledger path, admits it with the dispatcher's
existing read-only schema/integrity probe (extracted as
`verify_acceptance_state_db`, behaviour of the original function unchanged), and
passes it with the roadmap release observer. It binds nothing when the ledger is
absent, never creates or migrates it, and reports status to
`iron-god-products/local-first-binding.json`. Fifteen hermetic cases cover
absent, bound, non-mutation, wrong schema, old schema (not migrated), garbage,
symlinked file and directory, Windows junction, unwritable root, locked open, and the supervisor seam including a
binding crash. No owner control, authorisation flag or live activation changes;
nothing calls the local-first cycle in production. Q1-TRACE-001's strict xfail on
the unbound refill path is retained. Q12 (activation runner) is owner-gated.
No numbered milestone tick. Qualification pending.


## Q12 - dormant owner-gated local-first cycle runner (candidate, 2026-12-16 UTC)

Adds `iron_god_local_first_runner`: the single door to `run_continuous_development_cycle`,
shut by default. Readiness reuses the dispatcher's own gate unchanged
(`require_existing_dispatch_authority`: owner Take-the-Wheel, candidate mode plus
candidate flag, admitted ledger) and adds only read-only checks: ledger not
redirected, repository in the authorised set, protected baseline ref present.
It never creates a ledger, never calls `bootstrap_accepted`, never writes a ref.
Orchestration authorization is an independent, explicit grant carried in
`RunnerInputs` (default `False`); the runner never derives it from owner control,
candidate mode or any other gate, and reports `ORCHESTRATION_NOT_GRANTED` while it
is absent (review finding on the first head, fixed). `run_if_ready` runs at most
five cycles, passes the caller's grant through only after every gate held on that
call, stops at the first blocker and reports instead of raising. The supervisor calls only `report_supervisor_dormancy`, which
publishes `iron-god-products/local-first-runner.json` (`DORMANT` plus reason) and
executes nothing. Seventeen hermetic cases cover each closed gate including the
missing and non-`True` orchestration grant, no-bootstrap, read-only evaluation,
clamped bounds, failure containment and the supervisor seam; removing the
baseline gate fails the matching test. The resident-wake subprocess test needs
`PYTHONPATH=src` on this host and passes with it. No production inputs
factory, owner control, flag or baseline is created: activation still needs an
owner-approved baseline. No numbered milestone tick.

## Q1.1j - canonical supervisor-to-refill trace (candidate, 2026-12-17 UTC)

Two hermetic trace cases link the actual commissioning supervisor binding
to the actual legacy refill projection, using a disposable canonical
SQLite store, actual Git objects, simulated authenticated GitHub reads
and a dispatch-free product-lane boundary. Correct publication evidence
advances the successor; a wrong observed head does not. Both preserve
the repair-lineage replay hold and original durable and legacy state.
The existing unbound strict xfail remains. This is test coverage only,
not an implemented production inputs factory or a full live cycle.
No numbered milestone tick; exact-head CI and preflight pending.

## Q4f - empty persisted plan settlement (candidate, 2026-12-16 UTC)

An ACTIVE decomposition record with a lost/empty child list previously
settled as DONE (or PARTIAL with residual criteria), because all() over
zero child observations is vacuously true. Retain the ACTIVE parent fence,
original coverage, acceptance text and residual; report EMPTY_PERSISTED_PLAN
without repeated writes. Two fixture regressions reproduce both erroneous
terminal states. No legacy requirement mapping, new dispatch authority,
attempt reset or numbered milestone tick. Q4 remains partial; exact-head
CI/preflight and current-main compatibility are pending.

## Q12 and evidence-PR merge audit (2026-12-16 UTC)

- #1110 exact head `1d628d4b06c1400722769f55c23d8ad106e267c8`:
  CI 49917536194 succeeded before squash `b4567a40f02bf91f8a1551c3e8c8ccc5cb331d27`
  at 22:23:00 UTC. Full-preflight 49917549076 passed at 22:43:15 UTC,
  AFTER merge. Retrospective candidate qualification only; not a compliant
  pre-merge receipt. Q12 production input composition and owner-approved
  bootstrap remain outstanding; the supervisor stays dormant.
- #1111 docs-only exact merged head `f07ef987cf117d4c459394a5e33d4f2134be0fa7`:
  aggregate CI 49931834226 passed at 23:45:08 UTC, before squash
  `6ae403904dd5f7a466d0b3ce2e15b4a8d6f54e3e` at 23:45:12 UTC.
  No exact-head workflow_dispatch preflight was found at audit time;
  the earlier branch head is not interchangeable. This is not full qualification.

No numbered milestone tick. IG-002/061/065/066 historical preflights,
IG-001/006 contract changes, bootstrap/cutover, physical reboot and live/paid
acceptance demonstrations remain owner-only.


## Q3a - shared merge-train scope comparison (candidate, 2026-12-17 UTC)

The advisory merge-train allocator duplicated exact-token and ancestry
comparison. It now consumes the existing conservative path-scope and
explicit shared-contract comparison functions, retaining repository-local
path conflicts and portfolio-wide shared-contract conflicts. Candidate
and active paths containing ASCII control characters fail closed. A
bracket-bearing path is conservatively held against a sibling under the
same literal prefix (the shared comparator's existing glob policy);
disjoint prefixes and repositories remain independent. Four regression
cases failed before the fix and passed afterward; 69 related tests passed.
No execution authority, resource counts, owner controls or merge gates
changed. The allocator currently has no production caller identified by
the importer search; this is a bounded Q3 consolidation, not proof of
end-to-end resident eligibility parity. Exact-head qualification pending;
no numbered milestone tick.


## Q4f and Q1.1j qualification receipts (2026-12-17 UTC)

- #1112 Q4f exact head `30dd70fc594955c34e8dfe0d0ce63ca7aad6c18d`:
  aggregate test CI 49936738656 passed at 00:12:15 UTC and full-preflight
  49936747311 passed at 00:39:45 UTC, before squash
  `b5c6369a7a1ee61bd81b6b9b1d7669540ff702d3` at 01:19:41 UTC.
  Exact tested and merged tree `ada123f9d91cec17ff7b8163cefbd6e394e1d20b`
  matches; squash parent was the PR's tested base.
- #1113 Q1.1j exact final head `b92d0912a22de9c25a71de3d5bec06db5f2fe75b`:
  aggregate test CI 49950685782 passed at 01:39:43 UTC; squash
  `4005bcdaa6ee165bd35321494606760227af30bc` at 01:39:50 UTC.
  Full-preflight 49950692846 passed at 02:09:02 UTC, AFTER merge.
  The final head and squash share tree `1e6d3a0547a7726ce7520d890144c7e5021153cd`;
  this is retrospective exact-tree qualification, not compliant pre-merge
  evidence. The earlier bb9b3844 head's local results are not interchangeable
  with final-head verification.

No open review threads at audit time. Q4f is qualified; Q1.1j is
retrospectively qualified. Neither establishes completion of the entire
queue item, production composition or a live milestone. Numbered count
remains 68/72. Historical IG-002/061/065/066 preflights remain owner-gated.


## Q3b - advisory scheduling explanation identity (candidate, 2026-12-17 UTC)

The Rocksmith per-candidate explanation accepted a scheduling decision for
a different slice, including SELECTED, and could therefore claim the wrong
candidate had passed the scheduling checks. Bind a supplied decision to
the exact candidate identity before interpreting its status. Earlier
ownership, dependency and resource refusals retain precedence; optional
absent evidence retains the existing advisory contract. Three red-before
regressions now pass; 31 related tests passed. No production caller was
identified by static importer search. No execution grant, resource limit,
or numbered milestone tick. Exact-head qualification pending.

The #1114 ledger-only PR merged at 10:27:04 UTC as
1340b7ba241a35687b708f3a717f41cbf50fed47, exact head
4589eaf8fd3e8072e0f54557030616465c08e35a; aggregate test
50028071662 passed at 10:24:25 UTC. Full preflight 50028084180
was still running at audit time, after the merge; do not represent it
as pre-merge qualification.


## Q2 follow-up - quantified repeated eligibility decisions (2026-12-17 UTC)

The Q2 call graph now includes a reproducible synthetic benchmark at
1340b7ba241a35687b708f3a717f41cbf50fed47. Selection and diagnostics
evaluate 192 decisions across 126 unique items; 66 repeat at the same
fixture generation. Six further final checks are deliberately retained.
Five batches of 100 iterations measured both wall and process CPU time.
This is not a full tick or production throughput measurement. No behavior
change, authority change or numbered milestone tick.

#1114 exact-head full-preflight 50028084180 passed at 10:35:28 UTC after
the 10:27:04 UTC merge. Aggregate CI 50028071662 passed before merge.
Tested head 4589eaf8fd3e8072e0f54557030616465c08e35a and squash
1340b7ba241a35687b708f3a717f41cbf50fed47 share tree
5d1440823d29d21aedf9bd218e993cbdd7e959fb. Retrospective qualification only.


## Q8c - fresh post-squash successor verification (candidate, 2026-12-17 UTC)

Compose the existing read-only successor-tree observer with the existing
exact-head native preflight verifier. Require the same repository, a clean
checkout at the proposed successor identity, current owner authority, and
a matching full green receipt. Repeat both observations; refuse changed
receipt bytes or changed release/tree evidence. The old accepted commit's
receipt does not verify a different commit with identical content.
Product Reality requirements remain enforced by the existing verifier.
The returned evidence explicitly cannot publish; no original acceptance,
ref, publication contract or SQLite row is rewritten. Extend the two-
milestone outage fixture to exercise stale, fresh, wrong-policy, red,
required-Product-Reality and changed-receipt observations. Fixture receipts
are synthetic, not live preflight or Product Reality demonstrations.
Durable adoption of the verified distinct identity and ordered second
publication remain open. No numbered milestone tick or authority change.


## Q3b qualification receipt (2026-12-17 UTC)

#1117 exact head a92a941327c0b6813c1aa1bdadfdceaddf62f597,
aggregate test CI 50031758328 passed 10:45:18 UTC; full-preflight
50031772948 passed 11:01:50 UTC. Both preceded pinned squash
1d8519fe27be1169ca07e091a607abe2e11dec55 at 11:02:55 UTC.
Tested and merged tree 6904a50fb62f86cde3e89d7c52836e142d6b65c9
identical, tested base 1340b7ba, no unresolved review threads.
Q3b qualified, not entire Q3 or production throughput. No numbered milestone
tick; count 68/72.

## Q5e - canonical recovery alternative recheck (candidate, 2026-12-17 UTC)

The real failed-worker diversion selector trusted cross-repository choices
without binding them back to the supplied canonical backlog. Recheck
unique exact item identity, repository, canonical eligibility and current
scope before interpreting the choice; keep sibling and repository
preference, independent lineage and the existing failure-packet diversion
receipt. Apply the same check to same-repository alternatives rather than
performing their eligibility check twice. Five red-before cases cover
withdrawn approval, exhausted budget, absent and duplicate rows, and a
changed canonical payload. No attempt reset, new approval, lease reclaim
or execution grant. This closes a caller-side selection defect, not all
category-specific Q5 recovery. Qualification pending; no numbered tick.

The #1114 exact-head full-preflight 50028084180 succeeded at 10:35:28 UTC,
after the squash at 10:27:04 UTC. Exact head and squash share tree
5d1440823d29d21aedf9bd218e993cbdd7e959fb. Retrospective qualification only.

Q5e local wide verification on 22c2ff4b0d978b8dc57098c64dd4c36dfdb0ee97:
56-file importer manifest, 1589 passed, 1 xfailed in 2137.57s, exit 0.
Current-main integration retains Q5e source and tests; exact-head
remote qualification required.

## Q4g - persisted duplicate child identity (candidate, 2026-12-17 UTC)

A damaged ACTIVE decomposition record could collapse two distinct child
steps onto the same key, replay duplicate requests, or treat one merged
receipt as the delivery of both steps. The existing replay-veto boundary
now rejects duplicate persisted keys before reading or refreshing checkpoint
evidence. Withhold existing approved child/revision identities of that
parent, including a key replaced by the duplicate; independent work stays
eligible. The readiness projection reports the blocked plan without duplicate
nodes. Settlement retains the ACTIVE parent fence and original criteria,
coverage and residual with an idempotent explicit blocker. Regression
covers new and merged child evidence. This does not repair a corrupted
plan, change attempts, confer authority or resolve legacy requirement
identity binding. Exact-head qualification pending; no numbered tick.

Q4g local verification on 37bf859653198309aea4356d4c2c1f3d383b8a15:
60-file importer manifest, 2074 passed, 1 xfailed in 2462.64s.
Exit 0. Current-main integration changes only this ledger relative to
that tested source and test tree. Exact-head CI and preflight pending.

## Q3a and Q8c merge audit (2026-12-17 UTC)

#1115 exact merged head 57de1778d4cf5dd5d532db1869cf32793fc36e0b:
CI 50043207155 success; squash adc3f11d57b3c6458986d122f50ce10b7ec99a21
at 11:45:57 UTC; matching tree de4608068be7840eb6dfe464517e19d24268c0a0.
#1116 exact merged head 822d82870553145cc531af5f2a62b02bd34ad76b:
CI 50045481863 success; squash 609157a136d03ffa9329fe06e07d9ece28f11aa2
at 12:03:06 UTC; matching tree ba2ff9c44d42d1b4895ef13193e276689d4f8ff1.
No exact-final-head workflow_dispatch preflight found for either at
audit time. Earlier head receipts are not interchangeable. Both source
changes are on main but not fully qualified under the current merge rule.
No numbered milestone tick.


## Q5e qualification receipt (2026-12-17 UTC)

#1120 exact head 669fe62de9a171f494e6e9060483dfb0acc86477:
aggregate CI 50066315772 passed 13:57:56 UTC; full-preflight
50066333665 passed 14:11:18 UTC, both before pinned squash
5ce36d9528c1dac9d7f994bb199ef71dd0176a43 at 14:13:38 UTC.
Tested and merged tree 55b145e137e607d958b749be98e54ffaf8f74a86
identical, current-main integration 107 tests passed; no unresolved
review threads. Q5e qualified, not all Q5. No numbered milestone tick.

## Q10d - process loss plus native receipt loss (candidate, 2026-12-17 UTC)

Extend the existing actual abrupt subprocess-exit acceptance fixture:
after a crash at protected-ref creation, missing native evidence refuses
preparation. At all three uncommitted boundaries, missing or torn JSON
evidence refuses recovery without changing the SQLite snapshot or either
protected/accepted ref. Restoring the original receipt permits the
existing recovery and single successor claim; changed valid receipt bytes
remain refused. The four process-loss cases passed (26.61s), Ruff and
git diff --check clean. Test-only change; synthetic fixture receipts and
no live run, physical reboot, or numbered milestone tick. Exact-head
qualification pending.

## Q5f - bind retry guidance to current failure (candidate, 2026-12-17 UTC)

A durable memory row classified a previous build failure correctly, but
the recovery selector only compared FAIL prefixes, allowing a different
canonical failure outcome to borrow that old strategy. It also accepted
a latest packet already invalidated by the existing fixed-defect registry.
Require the exact current outcome to match the immutable observation and
decline guidance from an invalidated packet. Existing static diagnostics
may still refine the classification of a matching test-failure outcome.
Two red-before regressions, 23 focused tests passed, Ruff clean.
No budget changes, new authority, invalidation records, or live retries.
This is a bounded Q5 evidence-integrity fix, not completion of VoiceStudio
existing-file reconciliation or the Q11 contract. No numbered tick.

Q5f original commit fe286c1891998a4e82fda4007656896e6eb617ef:
50-file direct/reverse importer batch, 1367 passed, 1 xfailed
in 1843.93s, exit 0. Current-main integration includes Q5e; fresh
exact-head CI and preflight required.


## Q3c - consolidate post-fetch idle eligibility diagnostics (candidate, 2026-12-18 CST)

The resident idle report previously evaluated canonical exclusion to identify
repositories to inspect, again to annotate every item in fetched repositories,
and again to explain the annotated backlog. Re-evaluate the canonical
exclusions once after repository I/O, at the actual selection ceiling, then
relabel only an existing failed exclusion with observed file-presence evidence.
The initial configured-level fetch filter is retained, as are all selection,
late dispatch, lease, owner and resource checks. The report cannot complete or
admit work, and failed/unknown fetches preserve canonical reasons. Regression
fixtures count calls, compare both capability levels with the prior report,
and change state during repository fetch. No numbered tick or live activation;
exact-head qualification pending.


## P0 production recovery (2026-12-20 Central) — candidate, not qualified

Owner-provided 06:55 UTC snapshot: 146 rows, zero eligible and zero occupied of 19 logical development slots; the exclusion distribution matches the December 15 evidence. See P0 in `docs/IRON_GOD_BUILD_QUEUE.md` for the ordered Q5/Q4 recovery track. PR0 hardens the existing fixed-defect path and adds an explicitly bounded, authority-fenced callable; it does not change the resident runtime or clear live packets. Direct execution of 12 regression cases using the fetched repository modules on temporary state: baseline 6/12 (two reproduced defects, four absent callable cases), candidate 12/12; compileall passed. Full pytest, Ruff, reverse-import tests, exact-head CI/preflight and review remain unverified; no roadmap tick or deploy. Next: PR1 wire the callable to the existing active product-lane idle/recovery path using current owner authority and bounded evidence. No live engine start.


## P0 PR1 active-lane recovery integration (2026-12-20 Central) — candidate, not qualified

Dependent on PR #1138 (head 885630027e378d94bc03a66c22cb0ed582dde873). The existing product lane invokes the fixed-defect reconciler only after normal idle selection, ownership/reservation reconciliation, native external recovery and replay-veto checks; no commissioning, draining, verification or local model work. The caller fences owner generation and supervisor instance; the registry uses the installed release root, remotely proves fix ancestry and limits writes to eight packets per idle pass. It reloads canonical state and refreshes eligibility diagnostics after release, then returns without dispatch; normal next-turn selection rechecks resources, authority, ownership and native gates. Tests cover recovery then ordinary dispatch, unlanded fix, owner control/drain/commissioning. Isolated direct execution of the exact helper and authority predicate with real backlog/SQLite/registry modules passed 7/7 cases; prior 12/12 direct regression cases and compile checks passed. Windows full product-lane integration tests, pytest/Ruff, reverse-import checks and exact-head CI/preflight/review remain pending. No live deployment, mailbox posting or recovery count claimed. No tick.


## P0 PR2 recovery evidence and exact-row identity (2026-12-20 Central) — candidate, not qualified

Depends on PR1 #1139 (head 3d42741957cc960ed50bff3bc98efec1d738db3d). VoiceStudio #55 verified merged; merge commit bd1b563d620bc2308b71031ee44069643e67039f matches the shipped registry. Recovery now requires the exact item ID from immutable attempt memory as well as the packet/category/repository/landed-fix/timestamp/test evidence; the evidence digest binds item and repository. A reconstructed redacted fixture uses the repository's historical failure-context test shape (37 post / 36 base failures, service-count test), actual shipped registry and real SQLite record_attempt writer. It proves 3 covered packets released, 6 unrelated/mixed/truncated/post-fix/missing/mismatched rows still held, one eligible row selected then one ordinary backlog DISPATCHED ownership record; repeat is unchanged and immutable attempts unchanged. This is not the owner's live database or a real worker/lease/PR demonstration. Baseline failed both new proofs; candidate passed both. All 59 direct fixed-defect test cases (including parameterized cases and fixture equivalents) passed; 7 prior isolated idle-helper checks also passed; py_compile passed. pytest/Ruff, reverse imports, Windows active-lane tests, exact-head CI/preflight/review pending. Azathoth offline, no live records or SQLite coordination access, no install/start. PR2 remains unchecked until real-state and independent reservation qualification. No owner controls changed.
