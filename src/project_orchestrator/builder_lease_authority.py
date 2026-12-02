"""Initial resource authority bound to the supervisor-issued execution grant."""
from __future__ import annotations

import json
from pathlib import Path


def initial_lease_authority_matches(
    path: Path, worker_id: str, runtime_id: str | None,
    parent_token: str | None, resource_tokens: object,
) -> bool:
    """Require the supervisor-issued initial lease generation, not just any live token."""
    try:
        grant = json.loads(path.read_text(encoding="utf-8"))
        authority = grant["execution_slice"]
        expected = authority.get("resource_lease_ids", {})
        return (
            isinstance(worker_id, str) and bool(worker_id)
            and grant.get("worker_id") == worker_id
            and isinstance(runtime_id, str) and bool(runtime_id)
            and authority.get("execution_runtime") == runtime_id
            and isinstance(parent_token, str) and bool(parent_token)
            and authority.get("runtime_lease_id") == parent_token
            and isinstance(resource_tokens, dict)
            and isinstance(expected, dict)
            and all(isinstance(k, str) and k.startswith("resource:")
                    and isinstance(v, str) and bool(v) for k, v in expected.items())
            and resource_tokens == expected
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def initial_lease_arguments_match(args, worker_id: str) -> bool:
    """Fail closed on malformed resource arguments or missing durable state."""
    if not args.runtime_lease_state:
        return False
    try:
        resources = json.loads(args.resource_lease_ids)
    except (ValueError, TypeError):
        return False
    return initial_lease_authority_matches(
        args.execution_grant, worker_id, args.runtime_id,
        args.runtime_lease_id, resources,
    )
