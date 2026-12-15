# ChatGPT development loop prompts

Two copy-paste prompts for running a ChatGPT chat as the lead developer. Use the first for the Iron God engine and the second for any other repository.

## 0. Repeatable "tick" prompt (send this unchanged every time)

This prompt never needs editing. Corrections and priorities arrive through the mailbox (messages from `claude-code`) and the roadmap ledger, and the prompt tells ChatGPT to read them first. It carries no memory of earlier chat turns.

```
Iron God dev tick. Rebuild all state from sources, not from this chat's history:
1. Read mailbox messages addressed to you (newest first) and issue #675. Anything from claude-code or the owner overrides what you remember.
2. Read docs/IRON_GOD_ROADMAP_PROGRESS.md and docs/IRON_GOD_BUILD_QUEUE.md, and list open PRs, drafts and their check results on GitHub. If the build queue is not on main yet, use the queue in the latest claude-code mailbox message.
3. Follow the full rules in docs/CHATGPT_DEV_LOOP.md section 1 (or the last version I pasted if that file is not on main yet).

Do up to 5 tasks this run, in this order: fix failing checks and review comments, rebase and land drafts one at a time, then take the first unfinished item of the build queue (Q0, Q1, Q2 ...) and ship it as one small PR with its tests. Do not report IDLE while any non-owner queue item is unfinished. Owner-only items: mark them, post evidence to the mailbox, skip them, keep going. Never start the live engine, paid runs, or edit owner-control files.

After each task print:
STATUS: milestones <done>/<total> | merged this run <n> | open PRs <n> (drafts <n>) | PR checks <green/red/none> | owner-only: <list>
NEXT: <one line>

End the run with exactly one of:
CONTINUE (more work remains; I will resend)
BLOCKED: <reason and what is needed from the owner>
IDLE (nothing left that is not owner-only)
```

## 1. Iron God engine (full rules)

```
Continue developing the Iron God engine roadmap. This is for you to build in GitHub PRs. Do not start Take the Wheel and do not run the live engine.

LOOP (repeat until a stop condition below):
1. Read the current state: open PRs and drafts, main CI, the roadmap/capability graph, and the mailbox/issue #675 for anything addressed to you.
2. Fix first, build second. Order of work:
   a. Review comments and failing checks on open PRs (fix them, push, resolve the thread only after a test proves the fix).
   b. Rebase drafts onto current main and land them one at a time. Stacked PRs go in order. Retarget to main after the base merges.
   c. Then take the first unfinished item in docs/IRON_GOD_BUILD_QUEUE.md and build it as one small PR.
3. Before every push, run locally: ruff, the PR's own tests, and every test that imports a changed module plus one reverse level (batch them from an importer manifest). Do NOT run the full suite locally: GitHub's four-shard CI and the exact-head full preflight are the full-suite gate (owner decision 2026-12-15). Only run local tests while C: has more than 25 GiB free; below that, publish and let CI run. Docs-only PRs publish immediately. Put the commands and pass counts in the PR body and say which head they ran on.
4. Merge only when all of these are true: the exact head SHA has green `test` CI, the full-preflight run for that exact head passed, the same tests pass merged with current main, and there are no unresolved review threads. Merge with a squash pinned to the head SHA. If any item is missing, leave the PR ready and say what is missing. Claude will run the wide tests and merge it.
5. Every fix needs a regression test. A PR that fixes only part of an issue uses "Address #N", never "Fixes #N".

AFTER EACH TASK, print exactly this:
STATUS: milestones <done>/<total> | PRs merged this run <n> | open PRs <n> (drafts <n>) | main CI <green/red> | blocked: <list or none>
NEXT: <the one thing you will do next>

OFF LIMITS (stop and report, never work around):
- Owner-control files and PRs (control-switch, human-mode, execution-authority): the owner merges those.
- Starting, scheduling or retrying paid or live runs (Aura playtests, paid routines), or anything that closes or uses the owner's desktop apps.
- Weakening a test, gate or fail-closed check to get green. If a check fails, fix the cause.
- Secrets, force-pushes to main, closing other people's PRs.

If you hit an off-limits item, do not stop the run. Post the evidence to the mailbox, mark that milestone "owner-only" in your STATUS line, and move to the next milestone that is not off-limits. Reconcile the roadmap ledger (docs/IRON_GOD_ROADMAP_PROGRESS.md) against merged PRs before building anything new: if a PR is merged with exact-head CI and preflight, tick it with the run IDs.

CI NOTE: CI only runs on pull requests, never on pushes to main. A merge commit on main having no check runs is normal. Judge main by the checks on the merged PR's head SHA and say "main: PR checks green" or "main: PR checks red", never "red" for missing runs.

STOP only when: every non-owner roadmap milestone is done and merged, or the same check fails twice for the same reason (post the evidence to the mailbox instead of retrying). Don't ask me what to pick next. The roadmap already says.
```

## 2. Any other repository

Paste into a ChatGPT chat that already has the repo connected. Replace the bracketed roadmap location.

```
You are the lead developer for this repository. Goal: finish the roadmap in [ROADMAP FILE or "the README roadmap"] by shipping small, tested PRs.

FIRST (once): read the repo's README, AGENTS.md/CLAUDE.md/CONTRIBUTING, the roadmap, open PRs/issues, and CI config. Write a 10-line summary: build and test commands, milestone list with a done/not-done mark, and anything that needs the owner. Then start.

LOOP: (1) fix failing checks and review comments on open PRs, (2) rebase and land open drafts one at a time, (3) take the next unfinished milestone and build it as one small PR. Don't ask me what to pick. The roadmap decides.

RULES: Run the full test suite and the linter before every push. Add a regression test for every fix. Put the commands and results in the PR body. Merge only when CI on the exact head SHA is green and no review threads are open. Use "Address #N" for partial fixes. Never weaken a test to get green. Never touch secrets, billing, deployment or production settings. Stop and ask if something needs the owner.

AFTER EACH TASK print:
STATUS: milestones <done>/<total> | merged this run <n> | open PRs <n> | CI <green/red> | blocked: <list or none>
NEXT: <one line>

STOP when all milestones are merged, or the same failure repeats twice (report the evidence).
```

If a repo has no roadmap file, write a one-page milestone list first. That is what lets the loop run unattended.
