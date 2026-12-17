# Q2 - Eligibility call-graph baseline (S3.1, step 1)

Baseline: `8484bbd32d80a04322b3e2ec7b1914855994684f` (main).
Scope: static source inspection of the roadmap-to-worker path, not a live
execution trace. Q1 is still undergoing verification; this is preparatory
findings only, not a claim that Q2 is merged or Q3 is implemented.

## Current call paths

Names below are relative to `src/project_orchestrator/` unless explicitly
prefixed by `scripts/`. Line numbers refer to the baseline commit.

| Stage | Entry and downstream call | Decision / evidence |
|---|---|---|
| Roadmap planning | `iron_god_roadmap_refill.py:840 refill_repository -> derive:331 -> (with_lane_progress:301, then derive_slices)` | Exact-head graph and recorded completion, dependencies and ambiguity; requests are not grants. |
| Builder routing | `iron_god_roadmap_refill.py:559 route -> iron_god_calibration.py:376 capability_gate` | Declared capability, model/hardware/ladder freshness and measured level, then local lane limit; returns LOCAL, CAPABLE or NONE. |
| Draft admission | `iron_god_roadmap_refill.py:585 draft_problems -> iron_god_backlog.py:92 item_problems` | Draft identity and roadmap scope, level, LOCAL route, approved tests and reserved paths; no execution authority. |
| Backlog selection | `iron_god_backlog.py:846 next_item -> exclusion:742` | Done, approval, assignee, static conflicts, measured/buildable level, recovery and attempt caps, cooldowns, in-flight and dependencies. |
| Diagnostics | `iron_god_backlog.py explain_candidates -> exclusion`; product lane:2676; main-presence checks | Same logical verdict, using the supplied snapshot and level. |
| Focused selection | `iron_god_product_lane.py:2929 focused_milestone_candidates -> exclusion` | Exact active child identity, parent dependency status, then canonical backlog and optional routability. |
| Alternate selection | `iron_god_product_lane.py:3036 choose_failed_worker_alternative`, `3125 next_routable_backlog_item` | Canonical exclusion, lineage and verified failure evidence; model routing or bounded recovery decision. |
| Model routing | `iron_god_model_routing.py:72 route -> qualified_models:55 -> _valid:50 -> capability_gate` | Uses same calibration primitive; adds current RAM/start thresholds and pressure hysteresis. Unknown memory is not available memory. |
| Batch selection | `iron_god_product_lane.py:2992 disjoint_milestone_candidates` | Proposed single-repo batch, explicit capacity, Windows case/path normalization, malformed scope rejection and ancestor conflicts; not a lease. |
| Candidate-only conflict scheduler | `iron_god_conflict_aware_scheduling.py:55 schedule_conflict_aware -> iron_god_conflict_detector.py:49 detect_conflict` | Ranked footprint selection and per-candidate reasons; exact string intersection, no Git or claim. Static grep found no production call in src/scripts at baseline. |
| Late eligibility | `iron_god_product_lane.py:2764 -> final_backlog_exclusion:3116 -> exclusion` | Reloads backlog state and reconciles immutable microtask checkpoints; then resource admission, authority proof and runtime lease. |
| Dispatch | `iron_god_product_lane.py:3958 dispatch` | Sync/base validation where expected base is supplied, live owned and held paths, slot authority, package support, continuation guard; reserve exact packet before spawn. |
| Offload inspection | `iron_god_offload_eligibility.py:71 inspect_difficult_slice -> exclusion:182` | Advisory only; additionally validates canonical state, exact packet, SQLite failure history and live path evidence. |
| One-shot plan recovery | `iron_god_recovery_reservation.py:42,77 -> backlog.plan_recovery_exclusion -> exclusion(_plan_recovery=True)` | Separate bounded pre-build invalid-plan recovery, checked again against current state; not ordinary eligibility. |
| Local-first continuation | `iron_god_orchestration_caller.py:304 run_continuous_development_cycle -> local_acceptance_refill.py:31 select_next_after_acceptance` | Committed intent, journal, protected refs, dependency/controller and exact accepted base. Proposal, not execution. |
| Local-first event claim | `scripts/iron_god_local/accepted_event_dispatch_coordinator.py:160 dispatch_one_accepted_event -> select_next_after_acceptance -> claim_accepted_next -> invoke_once` | Exact task and handoff identity before claim, rechecked after claim and again at invocation. Uncertain invocation remains reserved. |

## Overlap and divergence

- **Q2-ELIG-001: capability vocabulary and decision inputs.** Planning
  route and runtime routing already share `capability_gate`. Backlog
  exclusion and draft admission each separately enforce buildable levels
  and their caller-supplied ceiling. These are overlapping logical checks,
  but not identical stages. A measured limit differs from instantaneous
  memory admission. A temporary resource hold must not become a permanent
  capability refusal or consume an attempt.
- **Q2-ELIG-002: conflict semantics.** `backlog.conflicts` compares exact
  edit-file sets against approved same-repo items assigned elsewhere.
  `detect_conflict` compares exact footprint strings. The resident
  `disjoint_milestone_candidates` adds Windows alias normalization,
  ancestor/descendant overlap, same-repository capacity and explicit
  reservations. Offload separately considers canonical in-flight ownership,
  including same-agent packets. These are not interchangeable: replacing
  the resident selector with the exact-string scheduler would lose
  safeguards. Static caller absence is not proof of runtime absence
  (dynamic imports/external callers were not traced).
- **Q2-ELIG-003: stage-dependent completion evidence.** Legacy
  `backlog.is_done` accepts done/MERGED/EXTERNAL; `with_lane_progress`
  projects that into graph completion. Local-first selection instead uses
  durable committed acceptance and protected refs. Q1-TRACE-001 concerns
  the legacy publication-to-refill bridge. Do not make remote publication
  a prerequisite for local-first continuation.
- **Q2-ELIG-004: revalidation is not duplication to remove.** The late
  backlog check at product lane:2764 deliberately reloads the state.
  Resource, owner generation, slot authority, runtime lease, exact base,
  live paths and invocation reservation are independent temporal fences.
  Local-first selection is intentionally repeated before and after the
  durable event claim. Keep these checks; do not cache an earlier grant.
- **Q2-ELIG-005: separate recovery semantics.** Normal exclusion contains
  hard attempt caps. Plan recovery has a narrower, reservation-protected
  exception for a proven pre-build invalid-plan lineage. Offload has
  extra evidence requirements; environment exhaustion is not proven
  model incapability. Neither should be folded into a permissive retry.

## Existing shared scope comparator (reuse, not replacement)

The existing `iron_god_conflict_detector.py:118 mutation_scopes_conflict`
is already called by `planning_dispatch.py:57 slice_paths_conflict`.
It compares case-folded literal prefixes, handles glob scopes
conservatively, and fails closed for missing or malformed scopes.
`iron_god_capable_builder.py:77 paths_overlap` separately compares
case-sensitive prefixes for stale-dispatch release decisions.
It must not be treated as equivalent to the existing grant-fence comparator.

Direct baseline probe (same fictional repository, no runtime writes):

| Scope pair | mutation_scopes_conflict | paths_overlap |
|---|---|---|
| pkg/Core.py vs pkg/core.py | True | False |
| pkg vs pkg/core.py | True | True |
| pkg/a.py vs pkg/b.py | False | False |
| pkg/** vs pkg/core.py | True | True |
| pkg./core.py vs pkg/core.py | True | False |

An absent allowed_paths field also returned True from mutation_scopes_conflict.
Existing conflict-detector and merge-train contract-fence tests:
31 passed in 0.98s (python -m pytest -q tests/test_merge_train_contract_fence.py
tests/test_iron_god_conflict_detector.py --basetemp C:/IronGod/TestTemp/q2scopebaseline --tb=short).

Q3 should evaluate reuse of this existing pure comparison for concrete
edit-file scopes, retaining the resident path validation (including
reserved device names and rejecting wildcard edit paths), repository
identity, and independent live ownership checks. Do not edit the
owner-control/grant contract or weaken the existing comparator.
The probe identifies divergent helper semantics, not a live unauthorized
dispatch; stale-release and exact-file semantics have different inputs.

### Known-empty reservations versus unknown mutation envelopes

The shared grant-fence comparator requires two nonempty allowed_paths
envelopes. A known-empty reservation inventory is different: the resident
selector must still admit a valid candidate when nothing is reserved.
Directly substituting an empty inventory into mutation_scopes_conflict
would report a conflict and starve all candidates.

Baseline probes with no actual reservation and a comparison envelope
of pkg/other.py:

| Candidate envelope | Shared comparator conflicts | Resident selects |
|---|---|---|
| empty | yes | no |
| pkg/core.py | no | yes |
| pkg/CON.py | no | no |
| pkg/** | yes | no |
| pkg/core.py. | yes | no |
| pkg/a.py, pkg/b.py | no | yes |

The existing comparator is intentionally about mutation scopes, including
glob prefixes, not validation of concrete editable files. The reserved
Windows device-name example demonstrates why that validation must remain
at the concrete-path boundary. An empty, successfully read inventory
must be represented separately from absent/unreadable ownership evidence.
Do not change the grant-fence comparator to make empty scopes permissive.

## Canonical reason precedence and alternate-work boundary

At baseline, `backlog.exclusion:742` returns the first applicable reason:
completion, approval, assignee, other-developer reservations, level
ceiling, supported level, engineering recovery, attempt cap, outage
cooldowns, lineage cap, repeated failed source, directed attempt cap,
in-flight state, and finally incomplete dependencies. This ordering is
observable through `next_item` and `explain_candidates`. It is not
permission to erase a later hard veto when handling an earlier reason.

For Q4/Q5, a LEVEL_ABOVE_MEASURED_CAPABILITY diagnosis by itself is not
proof that a new child can execute: selection can supply a temporary RAM
ceiling. Check the measured profile independently. Likewise NOT_APPROVED
includes proposed and retired records; neither creates execution authority.
A retired or superseded item must not be revived, and an alternate action
must not be a disguised repeat of an exhausted attempt. Preserve the
distinction between engineering recovery and environment exhaustion.

The draft admission path (`draft_problems:585`) uses an exact set intersection
for reserved files and for changed files when an approved base differs.
These are additional Q3 comparison sites to examine, with different evidence
inputs. Any conservative overlap change needs regressions for true overlap,
disjoint edits, unknown scope, and stale/unreadable history; preserve all
identity, roadmap-scope, declared-level and duplicate-target checks.

### Draft admission comparison probe

Using the existing test fixture helpers in test_iron_god_roadmap_refill.py
on the baseline, evaluated a sound draft targeting pkg/core.py against
each reserved path and, separately, each supplied changed-file set with
a different approved head.

| Evidence path | Reservation rejection | Stale-base rejection |
|---|---|---|
| pkg/core.py | FILE_RESERVED_BY_OPEN_WORK | APPROVED_BASE_STALE |
| pkg/Core.py | none | none |
| pkg | none | none |
| pkg/other.py | none | none |

Reproduce from the baseline checkout with src on PYTHONPATH:

```python
import runpy
t = runpy.run_path("tests/test_iron_god_roadmap_refill.py")
r = t["request_for"]()
d = t["good_draft"](r)
for p in ["pkg/core.py", "pkg/Core.py", "pkg", "pkg/other.py"]:
    print(p, t["problems"](d, r, reserved={p}),
          t["problems"](d, r, head="b"*40, changed=lambda a,b:{p}))
```

This confirms the earlier source observation with real admission logic.
The ancestor example is a synthetic scope observation, not a claim
that Git normally returns directory names in its changed-file list.
No real branch, reservation, or execution state was altered.

### Advisory offload comparison probe

The offload inspector uses exact set intersections for canonical in-flight
paths and caller-supplied open PR paths. It independently corroborates
the same failed packet against read-only SQLite development memory
(`_attempt`, query_only mode), and cannot grant execution or claim a worker.

The existing test_iron_god_offload_eligibility.py fixture creates disposable
backlog, packet and SQLite evidence for a failed src/unit.py slice. Calling
its inspect helper yielded:

| Supplied open PR paths | Advisory candidate |
|---|---|
| empty | CANDIDATE_UNVERIFIED |
| src/unit.py | NO_VERIFIED_OFFLOAD_CANDIDATE |
| src/Unit.py | CANDIDATE_UNVERIFIED |
| src (synthetic ancestor) | CANDIDATE_UNVERIFIED |
| src/other.py | CANDIDATE_UNVERIFIED |

Every result returned execution_authorized=False and can_claim_worker=False.
The exact conflict was correctly rejected; case aliases were not. This is
a divergence in advisory eligibility, not proof of a live authority bypass.
Any Q3 change must preserve the triple-evidence requirement, unknown
in-flight owner refusal, and independent current-owner and worker-lease
checks, including at execution. No live data was used.

## Proposed Q3 boundary (not implemented)

Keep `backlog.exclusion` as the existing canonical normal-backlog
verdict. Reuse a pure common capability/level predicate and a conservative
shared path comparison only where inputs and meaning are genuinely the
same. Preserve planner-specific validation, model/RAM routing, durable
local-first identity and special recovery evidence. Make diagnostics
consume the same typed reason as selection; test the reason at each
stage. At execution, recompute the appropriate verdict from fresh
authoritative evidence, then independently revalidate owner, lease,
base, resource and reservation fences. Do not change owner-control
contracts or production activation.

Prioritize parity tests for (1) invalid or missing calibration versus
temporary low memory, (2) Windows aliases and ancestor overlap, including
same-agent held work and unknown footprints, (3) spent and in-flight
items, (4) changed state between selection and lease, and (5) locally
accepted continuation while publication is unavailable. Any actual
mismatch must be reproduced before changing behavior; do not weaken
gates to get a green test.

## Reproduction and existing tests

Read-only source inspection:
```text
git grep -n 'backlog.exclusion' 8484bbd -- src scripts
git grep -n 'final_backlog_exclusion(' 8484bbd -- src scripts
git grep -n 'disjoint_milestone_candidates(' 8484bbd -- src scripts
git grep -n 'schedule_conflict_aware(' 8484bbd -- src scripts
git show 8484bbd:src/project_orchestrator/iron_god_backlog.py
git show 8484bbd:src/project_orchestrator/iron_god_product_lane.py
git show 8484bbd:src/project_orchestrator/iron_god_roadmap_refill.py
git show 8484bbd:src/project_orchestrator/local_acceptance_refill.py
git show 8484bbd:scripts/iron_god_local/accepted_event_dispatch_coordinator.py
```

Existing relevant regression suites (inventory, not a new pass claim):
`test_iron_god_roadmap_refill.py`, `test_iron_god_model_routing.py`,
`test_iron_god_product_lane.py`, `test_iron_god_conflict_aware_scheduling.py`,
`test_iron_god_offload_eligibility.py`, `test_iron_god_recovery_reservation.py`,
`test_iron_god_backlog_inflight_guard.py`,
`test_iron_god_backlog_environment_failures.py`,
`test_local_acceptance_refill.py`, and
`test_accepted_event_dispatch_coordinator_path_validation.py`.

## Verified baseline guard coverage

On the baseline, product-lane selection computes its current ceiling via
`model_routing.max_level_now` (line 2421), passes configured development
level to roadmap refill (lines 2547-2580), and computes a temporary
`select_level = min(level, ceiling)` at line 2584. When that ceiling
excludes all work, lines 2603-2617 repeat the lookup at configured level
and distinguish WAITING_FOR_MEMORY from WAITING_FOR_CALIBRATION using
the detailed route. Roadmap refill separately chooses the best measured
profile at line 916. Preserve this existing distinction; the call graph
alone does not prove a capability-versus-memory bug.

Executed on the Q2 documentation-only checkout (source matches baseline):

```text
python -m pytest -q tests/test_iron_god_model_routing.py tests/test_iron_god_conflict_aware_scheduling.py tests/test_iron_god_backlog_inflight_guard.py --basetemp C:/IronGod/TestTemp/q2-baseline-probes --tb=short
43 passed in 1.65s
```

Additional focused baseline run on the same source tree:

```text
python -m pytest -q tests/test_iron_god_offload_eligibility.py tests/test_iron_god_recovery_reservation.py --basetemp C:/IronGod/TestTemp/q2-offload-recovery --tb=short
58 passed in 1.78s
```

These exercise the existing offload and separate bounded plan-recovery
reservation safeguards. They do not verify a consolidated implementation.

These existing tests establish a focused baseline, not exact-head CI,
full preflight, or proof of the complete resident dispatch path.

## Verified conflict-comparison probe (2026-12-15 UTC)

On the baseline source, evaluated `backlog.conflicts`, `detect_conflict`
and `disjoint_milestone_candidates` directly using disposable in-memory
item records in the same fictional repository. No repository or runtime
state was changed.

| Left path | Right path | Backlog conflict | Candidate conflict | Resident rejects |
|---|---|---|---|---|
| pkg/Core.py | pkg/core.py | No | No | Yes |
| pkg | pkg/core.py | No | No | Yes |
| pkg/core.py | pkg/core.py | Yes | Yes | Yes |
| pkg/a.py | pkg/b.py | No | No | No |

The following probe reproduces the four observations with the baseline
Python modules on PYTHONPATH:

```python
from project_orchestrator import iron_god_backlog as b
from project_orchestrator.iron_god_conflict_detector import (
    detect_conflict, footprint,
)
from project_orchestrator.iron_god_product_lane import (
    disjoint_milestone_candidates,
)

repo = "fixture/repo"
for left, right in [
    ("pkg/Core.py", "pkg/core.py"),
    ("pkg", "pkg/core.py"),
    ("pkg/core.py", "pkg/core.py"),
    ("pkg/a.py", "pkg/b.py"),
]:
    a = dict(id="a", repository=repo, status="approved",
             assignee=b.AGENT_ID, interfaces=[left])
    c = dict(id="b", repository=repo, status="approved",
             assignee="other", interfaces=[right])
    print(left, right, bool(b.conflicts(a, [a, c])),
          detect_conflict(footprint("a", b.edit_files(a)),
                          footprint("b", b.edit_files(c))).conflicts,
          not disjoint_milestone_candidates(
              [(repo, a)], reserved_paths=b.edit_files(c), capacity=1))
```

This confirms Q2-ELIG-002 at the helper-contract level: the earlier
comparisons under-report two overlaps that the resident selector rejects.
It does not establish an unauthorized live launch. A shared conservative
comparison in Q3 must preserve repository identity, scope validation,
late ownership and capacity checks. No production behavior changed.

No new numbered IG milestone, live behavior, or deployment is qualified
by this document.


## Q2 follow-up: repeated decision measurement (2026-12-17 UTC)

Baseline source 1340b7ba241a35687b708f3a717f41cbf50fed47, Azathoth,
Python in isolated checkout, no live engine. Six fictional repositories,
each with 20 approved Iron God items, first ten DISPATCHED, and one
other-developer reservation of src/19.py. All levels 1. Expected diagnostic
totals verified: 60 IN_FLIGHT, 54 ELIGIBLE, 6 FILES_RESERVED_BY_OTHER_DEVELOPER,
6 ASSIGNED_ELSEWHERE. Selection returns item 10 for every repo; all six
final eligibility checks pass.

Wrapped the real backlog.exclusion in a counter, retaining its behavior.
Median per operation over five batches of 100 iterations (perf_counter
wall and process_time CPU); background local importer tests were running,
so timings are descriptive, not controlled capacity estimates.

| Operation | Calls | Unique item IDs | Repeated calls | Median wall ms | Median CPU ms |
|---|---:|---:|---:|---:|---:|
| Six next_item selections | 66 | 66 | 0 | 1.765 | 1.719 |
| explain_candidates | 126 | 126 | 0 | 6.946 | 6.719 |
| Selection + diagnostics | 192 | 126 | 66 | 14.321 | 13.750 |
| Combined + final checks | 198 | 126 | 72 | 15.509 | 14.375 |

Earlier five single-iteration samples returned wall medians 2.086,
6.568, 8.421, 8.753 ms respectively; CPU timer resolution was too coarse.
Do not subtract medians of separate measurements as measured savings.

Call sites at this baseline: backlog.py:853 next_item, :863
explain_candidates; iron_god_product_lane.py:2621 selection, :2628
configured-level fallback, :2705 diagnostics, :3162 final_backlog_exclusion
(backlog.py here means iron_god_backlog.py). The benchmark composes these
helpers, not a replay of the complete tick; actual diagnostics may use a
different inventory and the fallback uses a different capability ceiling.
Only an identical input generation permits reuse. The six final checks
remain required and must not be cached. A future consolidation must
preserve scope, input ordering, outcome/cooldown changes, and final
owner/lease/resource checks. No live throughput or speedup is established.

Reproduction (from repo root with PYTHONPATH=src):

```python
import collections
import statistics
import time
from unittest.mock import patch
from project_orchestrator import iron_god_backlog as b
from project_orchestrator import iron_god_product_lane as lane

repos = [f"fixture/repo-{i}" for i in range(6)]
items, state = [], {"items": {}}
for repo in repos:
    for i in range(20):
        ident = f"{repo}-item-{i}"
        items.append(dict(id=ident, repository=repo, status="approved",
                          assignee=b.AGENT_ID, level=1, depends_on=[],
                          interfaces=[f"src/{i}.py"]))
        if i < 10:
            state["items"][ident] = {"outcome": "DISPATCHED", "attempts": 1}
    items.append(dict(id=f"{repo}-held", repository=repo, status="approved",
                      assignee="other", level=1, depends_on=[],
                      interfaces=["src/19.py"]))

def selection():
    return [b.next_item(items, state, r, max_level=1) for r in repos]
def diagnostic():
    return b.explain_candidates(items, state, max_level=1)
chosen = selection()
def final():
    return [lane.final_backlog_exclusion(item, items, state, max_level=1)
            for item in chosen]
def same_snapshot():
    return selection(), diagnostic()
def with_final():
    return selection(), diagnostic(), final()
assert all(x is not None and x["id"].endswith("-item-10") for x in chosen)
assert final() == [None]*6
assert collections.Counter(x["reason"] for x in diagnostic()) == {
    "IN_FLIGHT": 60, "ELIGIBLE": 54, "FILES_RESERVED_BY_OTHER_DEVELOPER": 6,
    "ASSIGNED_ELSEWHERE": 6}
original = b.exclusion
for fn in (selection, diagnostic, same_snapshot, with_final):
    samples = []
    for _ in range(5):
        count = collections.Counter()
        def counted(item, *args, **kwargs):
            count[item["id"]] += 1
            return original(item, *args, **kwargs)
        with patch.object(b, "exclusion", counted):
            t, c = time.perf_counter(), time.process_time()
            for _ in range(100):
                fn()
            samples.append(((time.perf_counter()-t)*10,
                            (time.process_time()-c)*10,
                            sum(count.values())//100, len(count)))
    assert len({x[2:] for x in samples}) == 1
    print(fn.__name__, "median_wall_ms", round(statistics.median(x[0] for x in samples),3),
          "median_cpu_ms", round(statistics.median(x[1] for x in samples),3),
          "calls unique", samples[0][2:])
```
