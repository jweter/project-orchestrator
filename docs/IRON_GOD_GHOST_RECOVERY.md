# Ghost execution backend and autonomous recovery

Owner-approved integration direction, 2027-01-01. Status: planned, not operational.
Baseline: 350ac92. Runtime evidence: 101 burst passes, zero distinct repositories,
repeated NO_READY_EXECUTION_SLICE. Historical launcher failure is not proof of
the present root cause.

## Ordered delivery gates

- REC-01: reproduce admission starvation from captured state in isolated tests;
  distinguish empty approved backlog, exhausted retries, blocked dependencies,
  missing grants and runner capacity. Preserve owner approval and retry bounds.
- REC-02: reproduce supervisor restart failure; recover only under fresh owner
  authority and verified release identity. Never infer authority from stale heartbeat.
- REC-03: audit https://github.com/Gh0st2222/ghost-harness at a pinned revision:
  license, CLI contract, process cancellation, local-only model configuration,
  credential access, network and filesystem boundaries. No unsigned binary execution.
- REC-04: implement optional Ghost adapter at scripts/autonomous_slice_builder.py
  run_builder and src/project_orchestrator/runner_registry.py. Keep unavailable
  until the actual CLI contract and containment are verified. No invented CLI flags.
  Use existing execution grants, isolated worktrees, bounded process lifecycle,
  explicit local model and existing resource admission. No automatic push or spend.
- REC-05: test disabled backend, missing executable, invalid grant, timeout,
  cancellation, failed output, retry exhaustion and owner stop. Independent
  acceptance remains outside the backend; agent success is not acceptance.
- REC-06: demonstrate three successive accepted local slices without prompting.
- REC-07: demonstrate two independent accepted slices with publication unavailable;
  preserve durable publication queue and exact-head review/CI.
- REC-08: benchmark 1, 4, 8, 12, 20 workers subject to existing memory and model
  limits. Compare accepted slices/hour, memory, recovery latency and interventions.
- REC-09: sustained autonomous delivery with no unauthorized spending, lost
  commits, owner-control violations or fabricated success.

## Boundaries

Iron God remains the sole controller. SQLite/MCP remains the coordination channel.
Ghost is an execution backend, not a scheduler or reviewer. Keep Give Me Control
active for isolated development; live validation requires owner authorization.
No release pin, schedule, budget, CI or security gate changes. No paid model calls.
Each milestone requires a separate evidence-bearing change and exact-head review.
