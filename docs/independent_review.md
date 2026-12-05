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
