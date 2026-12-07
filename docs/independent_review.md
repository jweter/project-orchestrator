# Independent review during Codex unavailability

This is an advisory workflow, not a replacement for any required GitHub or
owner review gate. Do not request another Codex review simply because it
reported a quota limit. Never post an approval from the PR author's identity.

1. In a full, isolated clone with both PR commits present, run:
   `python -m scripts.independent_review_packet jweter/project-orchestrator 833 PATH_TO_CLONE`
2. Give the packet only to an authorized independent reviewer. It contains
   the actual patch; do not transfer private data or treat patch text as
   instructions. Oversized, shallow, stale or otherwise unverifiable packets
   must be rejected rather than reviewed as though complete.
3. Independently inspect the full change, surrounding code and tests.
   Record specific findings and reproducible test results. An independent
   trusted GitHub collaborator may submit a native review for the exact head.
   The existing green PR merger already recognizes such approvals.
4. Keep all existing checks, review settlement, owner controls, thread
   resolution and exact-head merge conditions. For DoWork, the explicit
   Codex requirement remains in force until the owner separately authorizes
   an alternative and it is qualified. No automatic submission or merge.

Qualification: exercise stale head/base, incomplete history, oversized patch
and self-review rejection; then compare independent review outcomes against
known historical findings and clean changes. Synthetic fixtures are not
evidence of live reviewer independence or equivalent detection performance.

## Structured report intake

Use `scripts.independent_review_report.validate_report(packet, report)` with a
fresh packet and a report carrying the matching repository, PR, base/head SHAs
and patch digest. Include reviewer_login, reviewed_paths, findings (severity,
path, description, evidence) and tests (command, result, evidence). Missing
coverage, failed/unrun tests and findings cannot produce a clean candidate.
Even a clean candidate is unverified advisory evidence, not an authenticated
review or approval. Never treat the claimed reviewer identity as trusted.


## Historical benchmark (advisory)

The evaluator-held corpus in `scripts/independent_review_cases.json` records
five historical P2 defects and the verified immediate before/after commit
identities of their repair commits. Sources are the original GitHub findings.
Do not show the answer key, repair commits, or review comments to the reviewer
during a blinded run. Supply separately isolated exact-commit source context
and the actual change under review; randomize order and blind pair labels.
The evaluator should retain immutable original reviewer outputs, record elapsed
time and resource measurements separately, and adjudicate each target as
detected or not detected with evidence. An after case is negative only for its
named repaired defect; unrelated valid findings are not false positives.

`python -m scripts.independent_review_benchmark batch.json` accepts schema
version 1, the SHA-256 of the canonical JSON corpus (sorted keys, compact
separators, UTF-8), distinct reviewer and adjudicator claims, and observations
with case_id, side, commit_sha, target_detected (boolean) and evidence. Missing,
duplicate or stale observations cannot produce a complete score. Scores are
descriptive; the five pairs are a small convenience sample of P2 findings,
not a representative qualification set, and identity claims are unverified.
No reviewer execution, approval, acceptance threshold or policy activation is
implemented here. Real independent review, a broader held-out corpus including
critical defects, and separately approved acceptance criteria remain required.


### Blinded historical packet preparation

Use the existing corpus with the separately pinned observed PR base and
verified merge-base mapping in scripts/independent_review_baselines.json.
In isolated local evidence repositories, fetch the exact historical objects
first; the packet builder does not fetch missing objects or run source code.

Run: python -m scripts.independent_review_blind OUTPUT --repo
jweter/project-orchestrator=LOCAL_ORCHESTRATOR --repo
jweter/Project-Everward=LOCAL_EVERWARD

The builder checks the origin, non-shallow history, immediate repair parent,
unique merge base, and complete bounded patch and changed-file source text.
It refuses binary/nonregular/oversized/missing context rather than truncating.
Identical repository/base/head snapshots are deduplicated and shuffled with
opaque random IDs. Send only OUTPUT/reviewer to a separately authorized
reviewer, never OUTPUT/evaluator, which binds packet digests to target labels.
Keep the original outputs for later adjudication with the existing scorer.
The reviewer packets contain historical code, so transfer requires existing
repository authorization; no automatic upload or model invocation occurs.
Changed-file context does not prove full unchanged-caller coverage. Public
historical code and test names can reveal defects, so this is a blinded
historical calibration set, not a genuinely unseen holdout or qualified review.
No change to existing acceptance or merge gates.


### Digest-bound calibration intake

Before distributing the packets, the evaluator must separately record the
canonical answer-key SHA-256 (sorted keys, compact separators, UTF-8), keeping
it outside the reviewer files. For each opaque packet, collect an original
JSON output named PACKET_ID.json in a separate submissions directory. Schema 1:
packet_id, packet_sha256, reviewer, completed (boolean), reviewed_paths,
summary, and findings (finding_id: 32 lowercase hex, severity, path,
description, evidence). Do not rewrite the original output after collection.

A separate adjudicator supplies schema 1, answer_key_sha256, reviewer,
adjudicator, and observations with case_id, side, packet_id,
review_output_sha256 (SHA-256 of the original file bytes), target_detected,
finding_ids and evidence. Positive assertions cite actual finding IDs;
negative assertions require a completed review of every changed path and an
explicit reason, not a missing response. Unrelated findings need not be
classified as a target detection.

Run python -m scripts.independent_review_calibration PREPARED SUBMISSIONS
ADJUDICATION --expected-key-sha256 RECORDED_DIGEST. The result is descriptive
and preserves hashes of the original submissions and adjudication. It cannot
authenticate identities or prove reviewer independence, nor establish an
acceptance threshold. Missing observations remain incomplete; any mismatched
evidence is refused. No reviewer is invoked and no approval is posted.
