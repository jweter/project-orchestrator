"""Read-only implementation of the publication adapter's CI and review observation.

Uses the existing authenticated GitHub CLI transport. This is deliberately
not a second publication or merge executor: write operations remain refused.
Review evidence uses the established authenticated portfolio review verifier.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Callable
from urllib.parse import urlencode

from .iron_god_github_adapter import NotImplementedAdapter
from .iron_god_portfolio_merger import GhPort, PORTFOLIO_REPOS
from .iron_god_publication_job import PublicationJob
from .merge_train import _gh_json

_SHA = re.compile(r"[0-9a-f]{40}")
_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,240}")
_FAILED = {"failure", "timed_out", "action_required", "startup_failure"}


class GitHubPublicationObserver(NotImplementedAdapter):
    """Observe exact-head CI and review; never claim merge authority."""

    def __init__(self, api: Callable[[list[str]], Any] = _gh_json,
                 *, review_port: GhPort | None = None):
        self._api = api
        self._review_port = review_port

    def _get(self, endpoint: str) -> Any:
        return self._api(["api", "--method", "GET", endpoint])

    def _pages(self, endpoint: str) -> list:
        pages = self._api(["api", "--method", "GET", "--paginate", "--slurp", endpoint])
        if not isinstance(pages, list) or not pages:
            raise ValueError("incomplete GitHub pagination")
        return pages

    def _pull_identity(self, job: PublicationJob) -> tuple:
        if (job.repository not in PORTFOLIO_REPOS
                or not isinstance(job.publication_branch, str)
                or not _BRANCH.fullmatch(job.publication_branch)
                or ".." in job.publication_branch
                or not isinstance(job.accepted_sha, str)
                or not _SHA.fullmatch(job.accepted_sha)
                or job.accepted_sha == "0" * 40
                or not isinstance(job.github_base_sha, str)
                or not _SHA.fullmatch(job.github_base_sha)
                or job.github_base_sha == "0" * 40):
            raise ValueError("publication identity unavailable")
        root = f"repos/{job.repository}"
        meta = self._get(root)
        if (meta["full_name"] != job.repository or type(meta["id"]) is not int
                or meta["id"] <= 0 or not isinstance(meta["default_branch"], str)
                or not meta["default_branch"]):
            raise ValueError("repository identity unavailable")
        owner = job.repository.split("/")[0]
        query = urlencode({"state": "open", "head": f"{owner}:{job.publication_branch}", "per_page": 100})
        pages = self._pages(f"{root}/pulls?{query}")
        if any(not isinstance(page, list) for page in pages):
            raise ValueError("pull listing malformed")
        rows = [row for page in pages for row in page]
        if len(rows) != 1:
            raise ValueError("publication pull identity ambiguous or missing")
        row = rows[0]
        head, base = row["head"], row["base"]
        if (type(row["number"]) is not int or row["number"] <= 0
                or row["state"] != "open" or type(row["draft"]) is not bool
                or head["repo"]["id"] != meta["id"] or base["repo"]["id"] != meta["id"]
                or head["ref"] != job.publication_branch
                or head["sha"] != job.accepted_sha
                or base["ref"] != meta["default_branch"]
                or base["sha"] != job.github_base_sha
                or head["ref"] == base["ref"]):
            raise ValueError("publication pull identity changed")
        return (meta["id"], row["number"], head["sha"], base["sha"], row["draft"], base["ref"])

    def get_ci_status(self, job: PublicationJob) -> str:
        """Return the existing CI watcher's status vocabulary.

        Missing checks are pending, malformed/ambiguous evidence is error,
        and a required check must explicitly succeed on the accepted SHA.
        All observations remain provisional; existing merge gates still apply.
        """
        try:
            if (job.repository not in PORTFOLIO_REPOS
                    or not isinstance(job.publication_branch, str)
                    or not _BRANCH.fullmatch(job.publication_branch)
                    or ".." in job.publication_branch
                    or not isinstance(job.accepted_sha, str)
                    or not _SHA.fullmatch(job.accepted_sha)
                    or job.accepted_sha == "0" * 40
                    or not isinstance(job.github_base_sha, str)
                    or not _SHA.fullmatch(job.github_base_sha)
                    or job.github_base_sha == "0" * 40
                    or not isinstance(job.required_ci, tuple)
                    or not job.required_ci
                    or any(not isinstance(n, str) or not n.strip() for n in job.required_ci)
                    or len(set(job.required_ci)) != len(job.required_ci)):
                return "error"
            before = self._pull_identity(job)
            root = f"repos/{job.repository}/commits/{job.accepted_sha}"
            pages = self._pages(f"{root}/check-runs?filter=latest&per_page=100")
            totals = [p["total_count"] for p in pages]
            if (any(type(n) is not int or n < 0 for n in totals)
                    or len(set(totals)) != 1
                    or any(not isinstance(p["check_runs"], list) for p in pages)):
                return "error"
            runs = [row for page in pages for row in page["check_runs"]]
            if len(runs) != totals[0]:
                return "error"
            by_name: dict[str, list[str]] = {}
            ids: set[int] = set()
            for row in runs:
                name, check_id = row["name"], row["id"]
                if (not isinstance(name, str) or not name
                        or type(check_id) is not int or check_id <= 0 or check_id in ids
                        or row["head_sha"] != job.accepted_sha):
                    return "error"
                ids.add(check_id)
                status, conclusion = row["status"], row["conclusion"]
                if status in {"queued", "in_progress", "requested", "waiting", "pending"} and conclusion is None:
                    result = "pending"
                elif status == "completed":
                    if conclusion == "success":
                        result = "success"
                    elif conclusion in _FAILED:
                        result = "failure"
                    elif conclusion == "cancelled":
                        result = "cancelled"
                    else:
                        result = "error"
                else:
                    result = "error"
                by_name.setdefault(name, []).append(result)
            # Bind mandatory native checks to authenticated workflow provenance.
            mandatory = {"test": "CI", "full-preflight": "Preflight"} if (
                job.repository == "jweter/project-orchestrator"
            ) else {}
            native_names = set(by_name)
            if mandatory:
                rollup = self._api([
                    "pr", "view", str(before[1]), "--repo", job.repository,
                    "--json", "headRefOid,statusCheckRollup",
                ])
                if rollup["headRefOid"] != job.accepted_sha:
                    return "error"
                observations = rollup["statusCheckRollup"]
                if not isinstance(observations, list):
                    return "error"
                for name, workflow in mandatory.items():
                    native = [row for row in runs if row["name"] == name]
                    if not native:
                        continue
                    matches = [row for row in observations
                               if row.get("name") == name or row.get("context") == name]
                    if len(native) != 1 or len(matches) != 1:
                        return "error"
                    row, proof = native[0], matches[0]
                    if (proof.get("__typename") != "CheckRun"
                            or proof.get("workflowName") != workflow
                            or not isinstance(row.get("details_url"), str)
                            or not row["details_url"]
                            or proof.get("detailsUrl") != row["details_url"]
                            or str(proof.get("status") or "").lower() != row["status"]
                            or str(proof.get("conclusion") or "").lower()
                            != (row["conclusion"] or "")):
                        return "error"
            # Read legacy status contexts too, to avoid treating a check run
            # and a competing same-name status as one unambiguous success.
            status_pages = self._pages(f"{root}/statuses?per_page=100")
            if any(not isinstance(page, list) for page in status_pages):
                return "error"
            seen_statuses: set[str] = set()
            for page in status_pages:
                for row in page:
                    name = row["context"]
                    if not isinstance(name, str) or not name:
                        return "error"
                    # GitHub lists newest first; historical statuses are not
                    # independent current observations of the same context.
                    if name in seen_statuses:
                        continue
                    seen_statuses.add(name)
                    state = row["state"]
                    result = state if state in {"success", "failure", "error", "pending"} else "error"
                    by_name.setdefault(name, []).append(result)
            if self._pull_identity(job) != before:
                return "error"
            required = set(job.required_ci)
            required.update(mandatory)
            results = []
            for name in required:
                if name in mandatory and name not in native_names:
                    results.append("pending")
                    continue
                observed = by_name.get(name, [])
                if len(observed) > 1:
                    return "error"
                results.append(observed[0] if observed else "pending")
            for status in ("error", "failure", "cancelled", "pending"):
                if status in results:
                    return status
            return "success"
        except Exception:
            # No credentials, API response bodies or remote commands are
            # included in status output. Unverified is never green.
            return "error"

    def get_review_status(self, job: PublicationJob) -> str:
        """Observe an authenticated independent review on the accepted head.

        GitHub's review decision and every conversation must be clear, and
        the existing exact-head review verifier must confirm evidence.
        Unsupported policy, incomplete reads, and changed identity are
        pending, not approval. This observation never authorizes a merge.
        """
        if job.required_review_policy != "one-approval":
            return "pending"
        try:
            identity = self._pull_identity(job)
            _, number, head, _, draft, base_ref = identity
            if draft:
                return "pending"
            port = self._review_port if self._review_port is not None else GhPort()

            def view() -> dict:
                row = self._api([
                    "pr", "view", str(number), "--repo", job.repository,
                    "--json", "number,headRefOid,headRefName,baseRefName,state,"
                    "isDraft,isCrossRepository,reviewDecision,createdAt",
                ])
                if (type(row["number"]) is not int or row["number"] != number
                        or row["headRefOid"] != head
                        or row["headRefName"] != job.publication_branch
                        or row["baseRefName"] != base_ref
                        or row["state"] != "OPEN" or row["isDraft"] is not False
                        or row["isCrossRepository"] is not False
                        or row["reviewDecision"] not in (None, "", "APPROVED",
                                                         "REVIEW_REQUIRED", "CHANGES_REQUESTED")
                        or not isinstance(row["createdAt"], str) or not row["createdAt"]):
                    raise ValueError("review identity unavailable")
                return row

            def evidence(row: dict) -> tuple[str, str | None]:
                decision = row["reviewDecision"]
                if decision == "CHANGES_REQUESTED":
                    return "changes_requested", None
                if decision == "REVIEW_REQUIRED":
                    return "pending", None
                threads = port.threads(job.repository, number)
                if not isinstance(threads, list) or any(
                    not isinstance(t, dict) or not isinstance(t.get("id"), str)
                    or not t["id"] or t.get("resolved") is not True for t in threads
                ):
                    return "pending", None
                stamp = port.quiet_since(job.repository, number, head, row["createdAt"])
                if not isinstance(stamp, str):
                    return "pending", None
                when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                if when.tzinfo is None or when > datetime.now(UTC):
                    return "pending", None
                return "approved", stamp

            before = view()
            observed = evidence(before)
            # Re-observe review, threads and exact pull identity to detect
            # a concurrent dismissal or new finding. No cached green receipt
            # may be used as permission to merge.
            after = view()
            if before != after or evidence(after) != observed:
                return "pending"
            if self._pull_identity(job) != identity:
                return "pending"
            return observed[0]
        except Exception:
            return "pending"
