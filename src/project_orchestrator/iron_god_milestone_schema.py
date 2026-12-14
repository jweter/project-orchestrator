"""IG-003: read-only projection of the durable milestone evidence contract.

A record is evidence metadata, never acceptance authority. In particular the
legacy ledger does not retain candidate/slice identities or product receipt
references in all cases. Do not infer them from the milestone name or SHA.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime

from .local_first_state import LocalFirstState


class MilestoneSchemaError(ValueError):
    """The persisted evidence is missing, inconsistent, or malformed."""


@dataclass(frozen=True)
class MilestoneEvidence:
    milestone_id: str
    repository: str
    candidate_sha: str | None
    parent_accepted_sha: str | None
    accepted_sha: str
    slice_ids: tuple[str, ...] | None
    verification_receipt: str
    product_reality_receipt_or_exemption: str | None
    accepted_at: str
    protected_ref: str
    missing_fields: tuple[str, ...]

    @property
    def metadata_complete(self) -> bool:
        return not self.missing_fields


def _sha(value: object, width: int = 40) -> bool:
    return (isinstance(value, str) and value != "0" * width
            and re.fullmatch(r"[0-9a-f]{%d}" % width, value) is not None)


def _identifier(value: object) -> bool:
    return (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value)
            is not None and ".." not in value and not value.endswith((".", ".lock")))


def project_milestone(store: LocalFirstState, milestone_id: str) -> MilestoneEvidence:
    """Read a consistent SQLite snapshot and project recorded metadata.

    The optional versioned intent context is descriptive provenance only.
    The returned protected-ref name is the expected ref, not an observation
    that Git contains it. Authenticating receipts, Git and authority remains
    the responsibility of the acceptance/recovery controller.
    """
    if not _identifier(milestone_id):
        raise MilestoneSchemaError("INVALID_MILESTONE_ID")
    snapshot = store.snapshot()
    rows = [r for r in snapshot["milestones"] if r["milestone_id"] == milestone_id]
    if len(rows) != 1:
        raise MilestoneSchemaError("MILESTONE_NOT_RECORDED")
    row = rows[0]
    sha = row["accepted_sha"]
    digest = row["verification_sha256"]
    repo = row["repository"]
    stamp = row["accepted_at"]
    status = row["product_reality"]
    if (not _sha(sha) or not _sha(digest, 64) or not isinstance(repo, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", repo)
            or status not in {"PASSED", "NOT_REQUIRED"}):
        raise MilestoneSchemaError("MILESTONE_IDENTITY_INVALID")
    try:
        if datetime.fromisoformat(stamp).utcoffset() is None:
            raise ValueError("naive")
    except (TypeError, ValueError, OverflowError) as exc:
        raise MilestoneSchemaError("MILESTONE_TIMESTAMP_INVALID") from exc
    events = [e for e in snapshot["journal"]
              if e["milestone_id"] == milestone_id and e["event_type"] == "MILESTONE_ACCEPTED"]
    if len(events) != 1 or events[0]["detail"] != sha or events[0]["occurred_at"] != stamp:
        raise MilestoneSchemaError("MILESTONE_JOURNAL_CONFLICT")
    intents = [i for i in snapshot["acceptance_intents"] if i["milestone_id"] == milestone_id]
    parent = None
    candidate = None
    slices = None
    product = "NOT_REQUIRED" if status == "NOT_REQUIRED" else None
    if intents:
        if len(intents) != 1:
            raise MilestoneSchemaError("MILESTONE_INTENT_CONFLICT")
        intent = intents[0]
        if (intent["state"] != "COMMITTED" or any(intent[k] != row[k] for k in
                ("repository", "accepted_sha", "verification_sha256", "product_reality"))):
            raise MilestoneSchemaError("MILESTONE_INTENT_CONFLICT")
        base = intent["accepted_base_sha"]
        if base != "0"*40:
            if not _sha(base) or base == sha:
                raise MilestoneSchemaError("MILESTONE_PARENT_INVALID")
            parent = base
        try:
            context = json.loads(intent["context_json"])
            if not isinstance(context, dict):
                raise ValueError("not object")
        except (ValueError, TypeError) as exc:
            raise MilestoneSchemaError("MILESTONE_CONTEXT_INVALID") from exc
        if "milestone_evidence_v1" in context:
            evidence = context["milestone_evidence_v1"]
            if not isinstance(evidence, dict) or set(evidence) != {
                "candidate_sha", "slice_ids", "product_reality_receipt_or_exemption",
            }:
                raise MilestoneSchemaError("MILESTONE_CONTEXT_INVALID")
            candidate = evidence["candidate_sha"]
            raw_slices = evidence["slice_ids"]
            product = evidence["product_reality_receipt_or_exemption"]
            if (not _sha(candidate) or not isinstance(raw_slices, list) or not raw_slices
                    or not all(_identifier(s) for s in raw_slices)
                    or len({s.casefold() for s in raw_slices}) != len(raw_slices)
                    or (product != "NOT_REQUIRED" if status == "NOT_REQUIRED" else not _sha(product, 64))):
                raise MilestoneSchemaError("MILESTONE_CONTEXT_INVALID")
            slices = tuple(raw_slices)
    missing = tuple(name for name, value in (
        ("candidate_sha", candidate), ("parent_accepted_sha", parent),
        ("slice_ids", slices), ("product_reality_receipt_or_exemption", product),
    ) if value is None)
    return MilestoneEvidence(milestone_id, repo, candidate, parent, sha, slices, digest,
                             product, stamp, f"refs/iron-god/milestone/{milestone_id}", missing)
