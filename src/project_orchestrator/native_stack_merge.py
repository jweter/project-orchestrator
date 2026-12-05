"""Native GitHub stack merge transport for one already-authorized frontier.

GitHub merges the entire open downstack prefix. Never submit a request unless
the target is the only unmerged member of that prefix. This transport is not
an independent merge authority; the caller must supply the existing policy
decision, exact verified head/base and live owner guard.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Callable
from uuid import UUID

_API_VERSION = "2026-03-10"
_SHA = re.compile(r"[0-9a-f]{40}")
Command = Callable[[list[str]], str | None]
Guard = Callable[[], str | None]


def _api(command: Command, path: str, *options: str) -> Any:
    return json.loads(command(["api", "-H", f"X-GitHub-Api-Version: {_API_VERSION}",
                               path, *options]) or "null")


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise RuntimeError("STACK_MERGE_BLOCKED:" + reason)


def _identity(pull: dict[str, Any], number: int, head: str, base: str) -> int:
    _require(pull.get("number") == number and pull.get("state") == "open"
             and pull.get("draft") is False and pull.get("merged") is False
             and "auto_merge" in pull and pull["auto_merge"] is None,
             "PULL_NOT_READY")
    h, b = pull.get("head") or {}, pull.get("base") or {}
    rid = (h.get("repo") or {}).get("id")
    _require(type(rid) is int and rid > 0 and (b.get("repo") or {}).get("id") == rid
             and h.get("sha") == head and b.get("ref") == "main" and b.get("sha") == base,
             "HEAD_BASE_OR_REPOSITORY_CHANGED")
    return rid


def _snapshot(command: Command, repository: str, number: int, head: str,
              base: str) -> tuple[Any, Any]:
    pull = _api(command, f"repos/{repository}/pulls/{number}")
    _require(isinstance(pull, dict), "PULL_OBSERVATION_INVALID")
    rid = _identity(pull, number, head, base)
    stack = pull.get("stack")
    if stack is None:
        return pull, None
    _require(isinstance(stack, dict), "STACK_METADATA_INVALID")
    sn, sid, pos, size = (stack.get(k) for k in ("number", "id", "position", "size"))
    _require(all(type(v) is int and v > 0 for v in (sn, sid, pos, size)),
             "STACK_METADATA_INCOMPLETE")
    _require(stack.get("base") == {"ref": "main", "sha": base},
             "STACK_BASE_CHANGED")
    inventory = _api(command, f"repos/{repository}/stacks/{sn}")
    _require(isinstance(inventory, dict) and inventory.get("number") == sn
             and inventory.get("id") == sid and inventory.get("open") is True
             and (inventory.get("base") or {}).get("ref") == "main",
             "STACK_IDENTITY_CHANGED")
    rows = inventory.get("pull_requests")
    _require(isinstance(rows, list) and len(rows) == size and 1 <= pos <= size
             and all(isinstance(row, dict) for row in rows), "STACK_INVENTORY_INCOMPLETE")
    numbers = [row.get("number") for row in rows]
    _require(all(type(n) is int and n > 0 for n in numbers)
             and len(set(numbers)) == len(numbers) and numbers[pos - 1] == number,
             "STACK_ORDER_CHANGED")
    _require(all(row.get("state") == "closed" and isinstance(row.get("merged_at"), str)
                 and bool(row["merged_at"]) for row in rows[:pos - 1]),
             "UNMERGED_DOWNSTACK_MEMBER")
    target = rows[pos - 1]
    _require(target.get("state") == "open" and target.get("draft") is False
             and not target.get("merged_at"), "STACK_TARGET_NOT_READY")
    for key, sha in (("head", head), ("base", base)):
        ref = target.get(key) or {}
        _require(ref.get("sha") == sha and (ref.get("repo") or {}).get("id") == rid,
                 "STACK_TARGET_IDENTITY_CHANGED")
    _require((target.get("base") or {}).get("ref") == "main", "STACK_TARGET_BASE_CHANGED")
    # Restrict comparison to identity and membership, not mutable description fields.
    return (rid, sn, sid, pos, size, tuple(
        (row["number"], row.get("state"), row.get("merged_at"),
         (row.get("head") or {}).get("sha"), (row.get("base") or {}).get("ref"))
        for row in rows
    )), stack


def merge_verified(command: Command, repository: str, number: int, head: str,
                   base: str, guard: Guard | None, *,
                   ordinary_merge: Callable[[], None],
                   sleep: Callable[[float], None] = time.sleep,
                   before_submit: Callable[[], None] | None = None) -> None:
    """Choose native transport only for observed native stacks; preserve gates.

    No retry after an ambiguous write. A pending request ID is reported to the
    caller's existing ledger; subsequent recovery must re-observe the server.
    No queue enrollment, bypass, force push, branch deletion or bulk merge.
    """
    _require(bool(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository))
             and type(number) is int and number > 0
             and bool(_SHA.fullmatch(head)) and bool(_SHA.fullmatch(base)),
             "INVALID_IDENTITY")
    first, stack = _snapshot(command, repository, number, head, base)
    if stack is None:
        if guard is not None and guard() is not None:
            raise RuntimeError("STACK_MERGE_BLOCKED:OWNER_VETO")
        ordinary_merge()
        return
    _require(guard is not None and guard() is None, "OWNER_VETO_OR_MISSING")
    rules = _api(command, f"repos/{repository}/rules/branches/main")
    _require(isinstance(rules, list) and all(isinstance(rule, dict)
             and isinstance(rule.get("type"), str) for rule in rules), "RULES_UNAVAILABLE")
    _require(not any(rule["type"] == "merge_queue" for rule in rules), "MERGE_QUEUE_REQUIRED")
    second, second_stack = _snapshot(command, repository, number, head, base)
    _require(second == first and second_stack == stack, "STACK_CHANGED_BEFORE_REQUEST")
    _require(guard is not None and guard() is None, "OWNER_VETO_OR_MISSING")
    endpoint = f"repos/{repository}/pulls/{number}/merge-async"
    if before_submit is not None:
        before_submit()
    _require(guard is not None and guard() is None, "OWNER_VETO_OR_MISSING")
    result = _api(command, endpoint, "-X", "PUT", "-f", f"sha={head}",
                  "-f", "merge_method=squash", "-f", "merge_action=direct_merge",
                  "-F", "bypass_rules=false")
    request_id: str | None = None
    for attempt in range(9):
        _require(isinstance(result, dict), "MERGE_RESPONSE_INVALID")
        status = result.get("status")
        details = result.get("details") or {}
        if status == "merged":
            merged_sha = details.get("sha")
            _require(isinstance(merged_sha, str) and bool(_SHA.fullmatch(merged_sha)),
                     "MERGE_RECEIPT_INVALID")
            observed = _api(command, f"repos/{repository}/pulls/{number}")
            _require(isinstance(observed, dict) and observed.get("merged") is True
                     and observed.get("state") == "closed"
                     and (observed.get("head") or {}).get("sha") == head
                     and observed.get("merge_commit_sha") == merged_sha,
                     "MERGE_NOT_INDEPENDENTLY_CONFIRMED")
            return
        if status != "pending":
            raise RuntimeError("STACK_MERGE_NOT_CONFIRMED:" + str(status)[:60])
        try:
            uid = str(UUID(str(details.get("uuid"))))
        except ValueError as exc:
            raise RuntimeError("STACK_MERGE_BLOCKED:INVALID_REQUEST_ID") from exc
        _require(details.get("expected_head_sha") == head
                 and details.get("merge_method") == "squash"
                 and details.get("merge_action") == "direct_merge"
                 and details.get("bypass_rules") is False
                 and (request_id is None or request_id == uid), "REQUEST_IDENTITY_CHANGED")
        request_id = uid
        if attempt == 8:
            raise RuntimeError(f"STACK_MERGE_PENDING:{request_id}")
        # Polling is read-only, even if owner authorization changes after
        # submission. Do not resubmit an uncertain or still-pending write.
        sleep(2)
        result = _api(command, f"{endpoint}/{request_id}")
