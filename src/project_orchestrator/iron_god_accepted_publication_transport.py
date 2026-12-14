"""Candidate-only accepted milestone transport; no promotion or merge.

Reuse the existing authenticated GitHub observer and checkpoint transport
helpers. The caller must hold the existing publication lane and supply a
fresh authority check for each write. No production caller is enabled here.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from .iron_god_checkpoint_publication import _run, remote_head
from .iron_god_github_adapter import PullRequestResult, PushResult
from .iron_god_portfolio_merger import PORTFOLIO_REPOS
from .iron_god_publication_job import PublicationJob
from .iron_god_publication_observer import GitHubPublicationObserver

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_SHA = re.compile(r"[a-f0-9]{40}")


class AcceptedPublicationTransport(GitHubPublicationObserver):
    def __init__(self, clone: Path, *, authority: Callable[[PublicationJob, str], bool],
                 **kwargs):
        super().__init__(**kwargs)
        self.clone = clone
        self.authority = authority

    def _git(self, *args: str) -> str:
        return _run("git", "-C", str(self.clone), *args)

    def _fence(self, job: PublicationJob, action: str) -> None:
        if (job.repository not in PORTFOLIO_REPOS
                or not _ID.fullmatch(job.publication_id)
                or not _ID.fullmatch(job.milestone_id)
                or job.publication_branch != "iron-god/publication/" + job.publication_id
                or not all(isinstance(s, str) and _SHA.fullmatch(s) and s != "0"*40
                           for s in (job.accepted_sha, job.github_base_sha))
                or job.accepted_sha == job.github_base_sha
                or self.authority(job, action) is not True):
            raise ValueError("publication authority or identity unverified")
        urls = {f"https://github.com/{job.repository}", f"https://github.com/{job.repository}.git"}
        if (self._git("remote", "get-url", "--all", "origin") not in urls
                or self._git("remote", "get-url", "--push", "--all", "origin") not in urls):
            raise ValueError("publication origin mismatch")
        if self._git("rev-parse", "--verify", "refs/iron-god/milestone/" + job.milestone_id) != job.accepted_sha:
            raise ValueError("accepted milestone pin changed")
        if remote_head(self.clone, "main") != job.github_base_sha:
            raise ValueError("publication base changed")
        self._git("merge-base", "--is-ancestor", job.github_base_sha, job.accepted_sha)

    def push_branch(self, job: PublicationJob) -> PushResult:
        try:
            if job.current_state != "PUSHING":
                raise ValueError("wrong publication state")
            self._fence(job, "push")
            observed = remote_head(self.clone, job.publication_branch)
            if observed is None:
                self._fence(job, "push")
                if self.authority(job, "push") is not True:
                    raise ValueError("publication authority revoked")
                ref = "refs/heads/" + job.publication_branch
                # Empty expected ref is an atomic create-only guard. It can
                # never overwrite an existing ref, even by fast-forward.
                self._git("push", f"--force-with-lease={ref}:", "origin", f"{job.accepted_sha}:{ref}")
            elif observed != job.accepted_sha:
                raise ValueError("publication branch changed")
            self._fence(job, "push")
            if remote_head(self.clone, job.publication_branch) != job.accepted_sha:
                raise ValueError("publication branch unverified")
            return PushResult(True, job.publication_branch, None)
        except Exception:
            return PushResult(False, job.publication_branch, "PUBLICATION_PUSH_UNVERIFIED")

    def _existing_draft(self, job: PublicationJob) -> tuple[int, str] | None:
        from urllib.parse import urlencode

        query = urlencode({"state": "all", "head": f"{job.repository.split('/')[0]}:{job.publication_branch}",
                           "per_page": 100})
        pages = self._pages(f"repos/{job.repository}/pulls?{query}")
        if any(not isinstance(page, list) for page in pages):
            raise ValueError("invalid PR listing")
        rows = [row for page in pages for row in page]
        if not rows:
            return None
        if len(rows) != 1:
            raise ValueError("ambiguous PR")
        row = rows[0]
        number = row["number"]
        url = f"https://github.com/{job.repository}/pull/{number}"
        if (type(number) is not int or number <= 0 or row["html_url"] != url
                or row["state"] != "open" or row["draft"] is not True
                or row["head"]["repo"]["full_name"] != job.repository
                or row["base"]["repo"]["full_name"] != job.repository
                or row["head"]["ref"] != job.publication_branch
                or row["head"]["sha"] != job.accepted_sha
                or row["base"]["ref"] != "main" or row["base"]["sha"] != job.github_base_sha):
            raise ValueError("PR identity changed")
        return number, url

    def open_pull_request(self, job: PublicationJob) -> PullRequestResult:
        try:
            if job.current_state != "BRANCH_PUBLISHED":
                raise ValueError("wrong publication state")
            self._fence(job, "open")
            if remote_head(self.clone, job.publication_branch) != job.accepted_sha:
                raise ValueError("branch changed")
            existing = self._existing_draft(job)
            if existing is None:
                self._fence(job, "open")
                if (remote_head(self.clone, job.publication_branch) != job.accepted_sha
                        or self.authority(job, "open") is not True):
                    raise ValueError("authority or branch changed")
                _run("gh", "pr", "create", "--repo", job.repository, "--base", "main",
                     "--head", job.publication_branch, "--draft", "--title",
                     "Iron God accepted milestone " + job.milestone_id,
                     "--body", "Local acceptance only. Fresh CI and independent review required.")
            self._fence(job, "open")
            observed = self._existing_draft(job)
            if observed is None or remote_head(self.clone, job.publication_branch) != job.accepted_sha:
                raise ValueError("PR unverified")
            return PullRequestResult(True, observed[0], observed[1], None)
        except Exception:
            return PullRequestResult(False, None, None, "PUBLICATION_PR_UNVERIFIED")
