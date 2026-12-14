# IG-007 - Storage safety contract

This is the Phase 0 policy definition from roadmap sections 12, 17 and 18.
It does not grant authority, change the 19+1 worker policy, or certify the
Phase 5 live reboot/recovery exit gate.

## Allocation and evidence

| Roadmap state | Current monitor | Default free space | New candidate worktree |
|---|---|---|---|
| GREEN | HEALTHY | >=35 GiB | Storage gate permits; all other gates still apply |
| YELLOW | STORAGE_PRESSURE | >=25 GiB and <35 GiB | Block new disk-consuming allocation |
| RED | BLOCKED | <25 GiB | Preserve active work; only authorized checkpoint and safe recovery |
| Unknown | BLOCKED with no free-byte reading | Unavailable/invalid | Hold allocation and diagnose; do not infer reclamation pressure |

The 25 GiB floor cannot be lowered. Higher thresholds are permitted;
the normal warning margin is 10 GiB. The gate must measure the actual
allocation volume, not an unrelated root. Resolve the authorized worktree
root; reject absolute/relative path escapes, device names and redirected
targets. Reusing an existing directory requires the same Git common object
store, exact root, branch and base, and a clean tracked/untracked state.
Preserve mismatched or dirty work for recovery; do not reset or delete it.

## Retention

Recognized idle caches need positive regenerability evidence. Class 1
worker artifacts need explicit irrelevance and inactivity; classes 2-5
are not eligible for reclamation under the current artifact policy.
A worktree requires no active owner, committed meaningful work, resolved
candidate disposition, protected required refs and permitted recovery
exposure. Age alone is never evidence. Never use forced Git removal.

Before any actual cleanup, independently establish current owner authority,
path containment, current measured pressure, exact inventory identity,
ownership and checkpoint/recovery evidence. UNKNOWN pressure is not
authorization to clean. The existing cache/artifact decision APIs accept
classification strings; they cannot independently distinguish an unreadable
probe from measured RED. Their decisions are advisory, not deletion
authority. Never clean user Documents, Pictures, Rocksmith libraries,
unrelated personal data, unknown directories or the sole copy of work.

## Coverage and exit

Monitor free space, worktrees, Git objects, test temp, model/cache storage,
build/log/evidence artifacts and checkpoint bundles. Existing candidate
allocation wiring and retention/checkpoint modules cover parts of this
contract. Full resident inventory, concurrent volume reservations,
off-device exposure limits, authorized reclamation and real reboot/state
loss demonstrations remain separate qualification tasks. No live cleanup
or owner-control change is implied.
