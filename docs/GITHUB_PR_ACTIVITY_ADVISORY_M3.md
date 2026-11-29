# M3 — GitHub pull-request activity → advisory SQLite handoffs

**Status:** source-only adapter; no event trigger, webhook, scheduled check,
owner-control change, or new supervisor has been installed.

This milestone prepares a small bridge for a caller who **already has
authorized GitHub PR event access** (for example, an eligible ChatGPT Work
event-trigger or the existing hourly DoWork task). The platform must explicitly
support delivery of that event to the configured environment. Merely merging
this code does not wake ChatGPT, Claude Code, or Iron God.

## Supported contract

Import `project_orchestrator.github_pr_activity_advisory.publish_pr_advisory`
and call it only after the host **independently authenticates** the GitHub
source. The function does not authenticate webhook requests or establish GitHub
factual correctness itself. Its input is a JSON-like mapping with:

- `event_name: pull_request`
- `action`: opened, synchronize, ready_for_review, reopened or closed
- `number`: positive PR number
- `repository.full_name`: one of the seven exact registered repositories
- `pull_request.number`: same PR number
- `pull_request.base.repo.full_name`: same repository
- `pull_request.head.sha`: 40-character lower-case commit SHA

The adapter selects only those fields. It never forwards PR title, body,
diff, arbitrary review text, sender or host-supplied instructions. It posts
sanitized `github_pr_activity_v1` notifications, using the existing
`chatgpt` advisory identity to the existing `claude-code` and `iron-god`
mailboxes. A deterministic per-event/per-recipient key deduplicates retries
and permits a crash after one recipient without losing the other.

**Trust:** these notifications are `CALLER_REPORTED_NOT_INDEPENDENTLY_VERIFIED`
and `ADVISORY_ONLY_NO_EXECUTION_GRANTS`. A successful database write is
not a read receipt, merge gate or owner grant. Every recipient must re-check
current GitHub exact-head CI, review threads and merge status before acting.

## Rollout and acceptance

1. Keep the existing DoWork Hourly cadence and review protections. Do not
   create a duplicate ChatGPT scheduled poller or a local public listener.
2. If the platform/account supplies an authenticated GitHub PR event into a
   supported ChatGPT Work process **and the user approves that trigger**, map
   the provider fields to the schema above and call this function against
   the already authorized coordination DB through the connected device.
   Do not expose the SQLite file remotely.
3. Without that trigger, an authorized *existing* DoWork run may call the
   same function using fields just retrieved from GitHub; mark event origin
   as snapshot-derived, not genuine push notification.
4. Test repeated delivery, stale and malformed data, independent per-peer
   receipt/ack, and an interruption between the two posts. Confirm no
   automatic Claude launch, task claim, CI waiver or release.
5. A witnessed authenticated event and actual recipient receipt must be
   recorded separately before calling M3 end-to-end complete.

Related: project-orchestrator issue #675, IRON CONTINUUM issue #747.
