"""M3: opt-in GitHub PR activity to existing SQLite advisory mailbox.

Source-only bridge for an authorized caller already receiving GitHub PR event
metadata. Never installs a webhook, scheduler, network listener or worker. An
event from an arbitrary caller is NOT a verified GitHub status or execution
authority; recipients must recheck the exact PR head and review/CI gates.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import iron_god_observability as observability
from . import mcp_coordination as mail

_REPOS = frozenset(observability.REPOSITORIES)
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_ACTIONS = frozenset(
    {"opened", "synchronize", "ready_for_review", "reopened", "closed"}
)
_RECIPIENTS = ("claude-code", "iron-god")


def normalized_pr_event(event: Mapping[str, Any]) -> dict[str, str | int]:
    """Select only allowlisted PR metadata; reject ambiguous identity.

    The event envelope itself is untrusted and cannot authenticate its origin.
    Never forward a title, body, URL, actor, review text, or custom payload.
    """
    if not isinstance(event, Mapping) or event.get("event_name") != "pull_request":
        raise ValueError("UNSUPPORTED_GITHUB_EVENT")
    action = event.get("action")
    if not isinstance(action, str) or action not in _ACTIONS:
        raise ValueError("UNSUPPORTED_PR_ACTION")
    repo = event.get("repository")
    pr = event.get("pull_request")
    if not isinstance(repo, Mapping) or not isinstance(pr, Mapping):
        raise ValueError("PR_IDENTITY_UNVERIFIED")
    name = repo.get("full_name")
    if not isinstance(name, str) or name not in _REPOS:
        raise ValueError("PR_REPOSITORY_NOT_ALLOWED")
    number = pr.get("number")
    if type(number) is not int or not 1 <= number <= 2**31 - 1:
        raise ValueError("INVALID_PR_NUMBER")
    if event.get("number") != number or type(event.get("number")) is not int:
        raise ValueError("PR_IDENTITY_MISMATCH")
    base = pr.get("base")
    head = pr.get("head")
    if not isinstance(base, Mapping) or not isinstance(head, Mapping):
        raise ValueError("PR_IDENTITY_UNVERIFIED")
    base_repo = base.get("repo")
    if not isinstance(base_repo, Mapping) or base_repo.get("full_name") != name:
        raise ValueError("PR_BASE_REPOSITORY_MISMATCH")
    sha = head.get("sha")
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise ValueError("PR_HEAD_UNVERIFIED")
    return {
        "repository": name,
        "number": number,
        "action": action,
        "head_sha": sha,
    }


def publish_pr_advisory(
    database: Path, event: Mapping[str, Any], *, delivery_id: str
) -> dict[str, Any]:
    """Durable idempotent advisory to both peers, using existing mailbox only.

    Caller must have separately authenticated GitHub input and authorized
    advisory writes. This function cannot verify provenance itself.
    The caller supplies the authenticated delivery identifier, stable across
    retries and distinct for separate occurrences.
    """
    detail = normalized_pr_event(event)
    if not isinstance(delivery_id, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,128}", delivery_id
    ):
        raise ValueError("INVALID_GITHUB_DELIVERY_ID")
    if not database.is_file():
        raise ValueError("EXISTING_MAILBOX_REQUIRED")
    canonical = json.dumps(
        {**detail, "delivery_id": delivery_id}, sort_keys=True, separators=(",", ":")
    )
    identity = hashlib.sha256(canonical.encode("ascii")).hexdigest()
    body = json.dumps(
        {
            "protocol": "github_pr_activity_v1",
            **detail,
            "trust": "CALLER_REPORTED_NOT_INDEPENDENTLY_VERIFIED",
            "authority": "ADVISORY_ONLY_NO_EXECUTION_GRANTS",
            "next": "RECHECK_EXACT_HEAD_CI_REVIEW_AND_MERGE_GATES",
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    reference = f"{detail['repository']}#{detail['number']}"
    delivered = []
    for recipient in _RECIPIENTS:
        message = mail.post_message(
            database,
            sender_label="chatgpt",
            recipient=recipient,
            kind="notification",
            body=body,
            reference=reference,
            idempotency_key="github-pr-activity-" + identity + "-" + recipient,
        )
        delivered.append(
            {
                "recipient": recipient,
                "message_id": message["message_id"],
                "replayed": message["replayed"],
            }
        )
    return {
        "status": "ADVISORY_MESSAGES_STORED_NOT_ACKNOWLEDGED",
        "reference": reference,
        "head_sha": detail["head_sha"],
        "delivered": delivered,
        "authority": "ADVISORY_ONLY",
    }
