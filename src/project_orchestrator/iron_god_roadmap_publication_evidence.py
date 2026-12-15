"""Read-only Q1.1 evidence boundary for legacy roadmap continuation.

The caller supplies its existing durable store, admitted roadmap identities,
known PR numbers and exact released head. Neither a MERGED database row nor
an accepted local commit alone establishes legacy completion. No state is
discovered, created, mutated, or treated as execution authority here.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Mapping
from urllib.parse import urlencode

from .iron_god_post_merge_sync import PostMergeSyncError, ReleaseSyncObserver, _exact_sha
from .iron_god_portfolio_merger import PORTFOLIO_REPOS
from .iron_god_publication_job import PublicationJob
from .local_first_state import LocalFirstState, LocalStateError
from .iron_god_state_reconstruction import _git_read

_SHA = re.compile(r"[0-9a-f]{40}")


class RoadmapReleaseObserver(ReleaseSyncObserver):
    """Resolve a unique closed PR from an existing immutable publication contract."""

    def find_merged_pr(self, job: PublicationJob) -> int:
        """Return a lookup hint, not proof of a release.

        The roadmap release observer must still verify the selected PR,
        its squash parent and tree, and the current authenticated remote tip.
        """
        try:
            if (job.repository not in PORTFOLIO_REPOS or job.current_state not in {"MERGED", "RELEASE_SYNCED"}
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", job.publication_id)
                    or job.publication_branch != "iron-god/publication/" + job.publication_id
                    or not _SHA.fullmatch(job.accepted_sha)
                    or job.accepted_sha == "0" * 40):
                raise PostMergeSyncError("PUBLICATION_LOOKUP_IDENTITY_UNVERIFIED")
            root = f"repos/{job.repository}"
            meta = self._get(root)
            if (meta["full_name"] != job.repository or type(meta["id"]) is not int
                    or meta["id"] <= 0 or meta["default_branch"] != "main"):
                raise PostMergeSyncError("PUBLICATION_LOOKUP_REPOSITORY_UNVERIFIED")
            query = urlencode({"state": "closed",
                               "head": f"{job.repository.split('/')[0]}:{job.publication_branch}",
                               "per_page": 100})
            pages = self._pages(f"{root}/pulls?{query}")
            if any(not isinstance(page, list) for page in pages):
                raise PostMergeSyncError("PUBLICATION_LOOKUP_MALFORMED")
            matches: list[int] = []
            seen: set[int] = set()
            for row in (row for page in pages for row in page):
                number = row["number"]
                if type(number) is not int or number <= 0 or number in seen:
                    raise PostMergeSyncError("PUBLICATION_LOOKUP_AMBIGUOUS")
                seen.add(number)
                if (row["state"] != "closed" or row["draft"] is not False
                        or not isinstance(row["merged_at"], str) or not row["merged_at"]
                        or row["head"]["repo"]["id"] != meta["id"]
                        or row["base"]["repo"]["id"] != meta["id"]
                        or row["head"]["ref"] != job.publication_branch
                        or row["head"]["sha"] != job.accepted_sha
                        or row["base"]["ref"] != "main"):
                    continue
                matches.append(number)
            if len(matches) != 1:
                raise PostMergeSyncError("PUBLICATION_LOOKUP_NOT_UNIQUE")
            return matches[0]
        except PostMergeSyncError:
            raise
        except Exception as exc:
            raise PostMergeSyncError("PUBLICATION_LOOKUP_UNAVAILABLE") from exc

    def observe_roadmap_release(self, clone: Path, job: PublicationJob, pr_number: int,
                                released_head: str) -> str:
        """Prove delivery at the current release or in its authenticated history.

        This is not a queue-base rewrite or proof that later code retains the
        delivered feature. Require the exact squash parent/tree, protected
        local acceptance and agreement between local Git and GitHub ancestry.
        """
        try:
            identity = self._release_identity(clone, job, pr_number)
            _repo_id, merged, merged_tree, tip, local_tree = identity
            if (not all(_exact_sha(v) for v in (merged, merged_tree, tip, local_tree))
                    or tip != released_head or merged == job.github_base_sha
                    or merged_tree != local_tree):
                raise PostMergeSyncError("ROADMAP_RELEASE_IDENTITY_UNVERIFIED")
            if merged == tip:
                return tip
            root = f"repos/{job.repository}"

            def ancestry() -> None:
                if (_git_read(clone, "cat-file", "-t", tip) != "commit"
                        or _git_read(clone, "rev-parse", merged + "^{tree}") != merged_tree
                        or _git_read(clone, "merge-base", merged, tip) != merged):
                    raise PostMergeSyncError("LOCAL_RELEASE_ANCESTRY_UNVERIFIED")
                comparison = self._get(f"{root}/compare/{merged}...{tip}")
                if (comparison["status"] != "ahead"
                        or type(comparison["ahead_by"]) is not int or comparison["ahead_by"] <= 0
                        or type(comparison["behind_by"]) is not int or comparison["behind_by"] != 0
                        or comparison["base_commit"]["sha"] != merged
                        or comparison["merge_base_commit"]["sha"] != merged):
                    raise PostMergeSyncError("REMOTE_RELEASE_ANCESTRY_UNVERIFIED")

            ancestry()
            if self._release_identity(clone, job, pr_number) != identity:
                raise PostMergeSyncError("ROADMAP_RELEASE_EVIDENCE_CHANGED")
            ancestry()
            return tip
        except PostMergeSyncError:
            raise
        except Exception as exc:
            raise PostMergeSyncError("ROADMAP_RELEASE_OBSERVATION_UNAVAILABLE") from exc


def confirmed_roadmap_publications(
    *,
    state: LocalFirstState,
    observer: ReleaseSyncObserver,
    repository: str,
    clone: Path,
    released_head: str,
    roadmap_ids: frozenset[str],
    pr_numbers: Mapping[str, int] | None,
) -> frozenset[str]:
    """Return admitted IDs independently observed in the released lineage.

    Historical and synchronized jobs require the roadmap-specific observer.
    Never use this result to authorize a worker or block local-first acceptance.
    """
    if (not isinstance(released_head, str) or not _SHA.fullmatch(released_head)
            or released_head == "0" * 40):
        return frozenset()
    confirmed: set[str] = set()
    for ident in sorted(roadmap_ids):
        number = pr_numbers.get(ident) if pr_numbers is not None else None
        if pr_numbers is not None and (type(number) is not int or number <= 0):
            continue
        try:
            job = state.publication_job(ident)
            if (job.repository != repository or job.milestone_id != ident
                    or job.current_state not in {"MERGED", "RELEASE_SYNCED"}):
                continue
            intent = state.acceptance_intent(ident)
            if (intent is None or intent["state"] != "COMMITTED"
                    or intent["repository"] != repository
                    or intent["accepted_sha"] != job.accepted_sha
                    or intent["verification_sha256"] != job.verification_receipt_ref):
                continue
            # The existing observer verifies the protected Git milestone,
            # same-repository PR/head, actual squash parent/tree and stable
            # remote default branch. A PR number is merely a lookup hint.
            if pr_numbers is None:
                if not isinstance(observer, RoadmapReleaseObserver):
                    continue
                number = observer.find_merged_pr(job)
            if type(number) is not int or number <= 0:
                continue
            if isinstance(observer, RoadmapReleaseObserver):
                if observer.observe_roadmap_release(clone, job, number, released_head) != released_head:
                    continue
            else:
                if job.current_state != "MERGED":
                    continue
                evidence = observer.observe(clone, job, number, ())
                if (evidence.repository != repository
                        or evidence.new_released_sha != released_head):
                    continue
            if pr_numbers is None and isinstance(observer, RoadmapReleaseObserver):
                if observer.find_merged_pr(job) != number:
                    continue
                # The second paginated lookup is itself remote I/O. Recheck
                # the release after it rather than treating the earlier
                # observation as current if the branch moved during lookup.
                if observer.observe_roadmap_release(clone, job, number, released_head) != released_head:
                    continue
            # Avoid promoting stale or changed durable evidence after I/O.
            if (state.publication_job(ident) == job
                    and state.acceptance_intent(ident) == intent):
                confirmed.add(ident)
        except (LocalStateError, PostMergeSyncError, sqlite3.Error, OSError):
            # Evidence unavailable is not evidence of completion.
            continue
    return frozenset(confirmed)
