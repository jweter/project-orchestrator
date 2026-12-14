"""Issue/task importer (roadmap section 3.1 / Phase 6: Capability
Compiler).

Section 3.1 lists "GitHub issues" and "local issue mirrors" among the
Capability Compiler's inputs. GitHub fetch operations are out of
scope for this module -- it imports from an already-in-memory list of
mirrored issue/task records (however they got there is someone else's
concern) and normalizes them into a typed, read-only
ImportedTask/ImportedTaskBatch representation for later Capability
Compiler stages to consume.

Fails closed rather than guessing: a malformed record (missing or
wrong-typed required field, an unrecognized state) raises, and a
duplicate id within the same repository raises rather than silently
picking a winner. This module performs no file, network, or state
mutation itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

OPEN = "open"
CLOSED = "closed"
KNOWN_STATES = frozenset({OPEN, CLOSED})

_REQUIRED_STRING_FIELDS = ("id", "title", "repository")


class IssueImportError(RuntimeError):
    """Raised when an issue/task record is malformed or ambiguous."""


@dataclass(frozen=True)
class ImportedTask:
    task_id: str
    title: str
    repository: str
    state: str
    actionable: bool
    labels: tuple[str, ...]
    body: str


@dataclass(frozen=True)
class ImportedTaskBatch:
    tasks: tuple[ImportedTask, ...]


def _require_nonempty_string(record: dict[str, Any], field: str) -> str:
    value = record.get(field)
    if not isinstance(value, str) or not value.strip():
        raise IssueImportError(
            f"record is missing a non-empty string field {field!r}"
        )
    return value


def _optional_string_list(record: dict[str, Any], field: str) -> tuple[str, ...]:
    value = record.get(field, [])
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise IssueImportError(
            f"record field {field!r} must be a list of strings"
        )
    return tuple(value)


def import_local_issues(records: list[dict[str, Any]]) -> ImportedTaskBatch:
    """Normalize `records` (already-mirrored local issue/task dicts)
    into a typed, read-only ImportedTaskBatch.

    Raises IssueImportError for any malformed record or for a
    duplicate id within the same repository. The same id in two
    different repositories is not a conflict.
    """
    if not isinstance(records, list):
        raise IssueImportError("issue inventory must be a list")
    tasks: list[ImportedTask] = []
    seen_ids_by_repository: dict[str, set[str]] = {}

    for record in records:
        if not isinstance(record, dict):
            raise IssueImportError("record must be an object")

        for field in _REQUIRED_STRING_FIELDS:
            _require_nonempty_string(record, field)

        task_id = record["id"].strip()
        title = record["title"]
        repository = record["repository"].strip()
        state = record.get("state")
        if not isinstance(state, str) or state not in KNOWN_STATES:
            raise IssueImportError(
                f"record {task_id!r} has unrecognized state {state!r}; "
                f"must be one of {sorted(KNOWN_STATES)}"
            )

        repo_ids = seen_ids_by_repository.setdefault(repository.casefold(), set())
        if task_id in repo_ids:
            raise IssueImportError(
                f"duplicate id {task_id!r} within repository {repository!r}"
            )
        repo_ids.add(task_id)

        body = record.get("body", "")
        if not isinstance(body, str):
            raise IssueImportError(f"record {task_id!r} field 'body' must be a string")

        tasks.append(
            ImportedTask(
                task_id=task_id,
                title=title,
                repository=repository,
                state=state,
                actionable=state == OPEN,
                labels=_optional_string_list(record, "labels"),
                body=body,
            )
        )

    return ImportedTaskBatch(tasks=tuple(tasks))


def import_github_issues(repository: str, records: list[dict[str, Any]]) -> ImportedTaskBatch:
    """Normalize already-retrieved GitHub REST issue rows, not pull requests.

    The caller is responsible for retrieving all pages from an authenticated
    source. An imported open issue is merely a planning input; its body,
    labels and open state do not authorize execution or scope expansion.
    """
    if not isinstance(repository, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository
    ):
        raise IssueImportError("invalid GitHub repository identity")
    if not isinstance(records, list):
        raise IssueImportError("GitHub issue inventory must be a list")
    expected_url = "https://api.github.com/repos/" + repository
    normalized = []
    seen_numbers = set()
    for row in records:
        if not isinstance(row, dict):
            raise IssueImportError("GitHub issue row must be an object")
        source = row.get("repository_url")
        if not isinstance(source, str) or source.casefold() != expected_url.casefold():
            raise IssueImportError("GitHub issue repository mismatch")
        number = row.get("number")
        if type(number) is not int or number <= 0 or number in seen_numbers:
            raise IssueImportError("invalid or duplicate GitHub issue number")
        seen_numbers.add(number)
        if "pull_request" in row:
            if not isinstance(row["pull_request"], dict) or not row["pull_request"]:
                raise IssueImportError("ambiguous pull request marker")
            continue
        labels = row.get("labels")
        if not isinstance(labels, list):
            raise IssueImportError("invalid GitHub issue labels")
        names = []
        for label in labels:
            if not isinstance(label, dict):
                raise IssueImportError("invalid GitHub issue label")
            names.append(_require_nonempty_string(label, "name"))
        body = row.get("body")
        normalized.append({
            "id": str(number), "repository": repository,
            "title": row.get("title"), "state": row.get("state"),
            "labels": names, "body": "" if body is None else body,
        })
    return import_local_issues(normalized)
