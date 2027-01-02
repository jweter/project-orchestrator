# REC-03: Ghost source audit and integration contract

Audited 2027-01-02 UTC on Azathoth, source only.
Upstream: https://github.com/Gh0st2222/ghost-harness
Pinned revision: a3f32c6775b2ba2285586f8b83f325ef771a4c12.
Disposition: candidate backend, NOT approved for execution.

## Source evidence

- crates/ghost-cli/src/main.rs: one request in current directory; supports
  --mode plan|ask|auto|full, --json, --model SERVICE:MODEL, --session ID,
  --copy and --yes. JSON mode without --yes denies permission requests.
  --yes allows every non-question request; do not use it.
- CLI calls refresh_models before applying explicit model selection.
  crates/ghost-core/src/engine.rs refresh_models queries all connected services.
  An Ollama model argument alone therefore does not prove offline operation.
- crates/ghost-core/src/services.rs: Ollama default endpoint is
  http://127.0.0.1:11434/v1. Verify effective configuration and network isolation.
- engine.rs shutdown stops sessions, shells, types and browser on normal exit.
  kill_on_drop in several subprocess helpers is not proof of Windows process
  tree termination after forced kill. External containment is required.
- CLI exit status reflects Ended.ok; channel closure can leave ok initialized
  true. Require a matching terminal event, not exit code alone.
- perm.rs uses command-risk heuristics, not an OS security boundary.
- LICENSE.md: personal/evaluation use permitted; commercial use requires
  applicable Pro or written license. Embedding upstream code in a paid
  product requires written agreement. Do not vendor source or bypass checks.

## REC-04 adapter contract

Iron God owns worktree, grant, lifecycle, verification and publication.
Use an independently implemented subprocess adapter, no upstream code copied.
Candidate argv: ghost --mode auto --json --model ollama:<approved-model> <task>.
No --yes, --copy, --session, shell interpolation, cloud fallback or auto-push.
Do not execute until all activation gates are satisfied.

Activation gates:
1. Owner-approved licensing scope; pinned source build and binary hash.
2. Isolated low-privilege identity, no inherited credentials, isolated settings
   with only approved local provider, enforced loopback-only network access.
3. OS-enforced write scope, no browser/desktop/MCP access outside grant.
4. Windows job/process-tree containment, timeout and owner-stop verification.
5. Bounded JSON parsing, terminal event and exit status agreement; deny on
   missing, malformed or contradictory evidence. Independent acceptance.
6. Existing runner capacity, Ollama lock, grants and checkpoint preservation.
7. Disposable fixture benchmark, no paid calls, compare accepted work/hour
   and memory against Aider; no live dispatch until owner authorization.

REC-03 is a static source audit only. No executable built, installed or run.
Runtime behavior, license applicability, containment and performance remain
unverified. Keep backend unavailable by default.
