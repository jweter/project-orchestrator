"""IG-042: authenticated read-only adapter with deterministic transport fixtures."""
from __future__ import annotations

from dataclasses import replace

import pytest

from project_orchestrator.iron_god_github_adapter import GitHubPublicationAdapter
from project_orchestrator.iron_god_publication_job import PublicationJob
from project_orchestrator.iron_god_publication_observer import GitHubPublicationObserver

REPO = "jweter/project-orchestrator"
HEAD = "a" * 40
BASE = "b" * 40
BRANCH = "iron-god/publication/PUB-001"


def job():
    return PublicationJob(
        publication_id="PUB-001", repository=REPO, milestone_id="M-001",
        accepted_sha=HEAD, parent_accepted_sha=None, github_base_sha=BASE,
        verification_receipt_ref="receipt-001", product_reality_receipt_ref=None,
        required_ci=("test",), required_review_policy="one-approval",
        publication_branch=BRANCH, current_state="CI_PENDING",
    )


def check(name, number, **changes):
    return {"name": name, "id": number, "head_sha": HEAD,
            "status": "completed", "conclusion": "success",
            "details_url": f"https://github.com/{REPO}/actions/runs/42/job/{number}",
            **changes}


class API:
    def __init__(self):
        self.calls = []
        self.pr_reads = 0
        self.change_head = False
        self.duplicate_pr = False
        self.repo_id = 15
        self.fork_id = 15
        self.base = BASE
        self.checks = [check("test", 1), check("full-preflight", 2)]
        self.statuses = []
        self.total_override = None
        self.workflow_overrides = {}
        self.rollup_head = HEAD
        self.proof_url = None

    def __call__(self, args):
        if args[:2] == ["pr", "view"]:
            assert args == ["pr", "view", "12", "--repo", REPO,
                            "--json", "headRefOid,statusCheckRollup"]
            return {"headRefOid": self.rollup_head, "statusCheckRollup": [
                {"__typename": "CheckRun", "name": row["name"],
                 "workflowName": self.workflow_overrides.get(
                     row["name"], {"test": "CI", "full-preflight": "Preflight"}.get(row["name"])
                 ),
                 "detailsUrl": self.proof_url or row["details_url"],
                 "status": row["status"].upper(),
                 "conclusion": (row["conclusion"] or "").upper()}
                for row in self.checks
            ]}
        assert args[:3] == ["api", "--method", "GET"]
        self.calls.append(args)
        endpoint = args[-1]
        if endpoint == f"repos/{REPO}":
            return {"id": self.repo_id, "full_name": REPO, "default_branch": "main"}
        if "/pulls?" in endpoint:
            self.pr_reads += 1
            row = {"number": 12, "state": "open", "draft": False,
                   "head": {"repo": {"id": self.fork_id}, "ref": BRANCH,
                            "sha": "c" * 40 if self.change_head and self.pr_reads > 1 else HEAD},
                   "base": {"repo": {"id": self.repo_id}, "ref": "main", "sha": self.base}}
            return [[row, row]] if self.duplicate_pr else [[row]]
        assert endpoint.startswith(f"repos/{REPO}/commits/{HEAD}/")
        assert "--paginate" in args and "--slurp" in args
        if "/check-runs?" in endpoint:
            return [{"total_count": len(self.checks) if self.total_override is None else self.total_override,
                     "check_runs": self.checks}]
        if "/statuses?" in endpoint:
            return [self.statuses]
        pytest.fail(f"unexpected request: {endpoint}")


def test_observes_exact_head_and_mandatory_preflight():
    api = API()
    observer = GitHubPublicationObserver(api)
    assert isinstance(observer, GitHubPublicationAdapter)
    assert observer.get_ci_status(job()) == "success"
    assert api.pr_reads == 2


def test_missing_preflight_is_pending_even_if_job_omits_it():
    api = API()
    api.checks.pop()
    assert GitHubPublicationObserver(api).get_ci_status(job()) == "pending"


@pytest.mark.parametrize("status,conclusion,expected", [
    ("in_progress", None, "pending"),
    ("completed", "failure", "failure"),
    ("completed", "cancelled", "cancelled"),
    ("completed", "skipped", "error"),
    ("completed", "neutral", "error"),
])
def test_required_check_not_green(status, conclusion, expected):
    api = API()
    api.checks[1] = check("full-preflight", 2, status=status, conclusion=conclusion)
    assert GitHubPublicationObserver(api).get_ci_status(job()) == expected


@pytest.mark.parametrize("scenario", ["wrong-head", "duplicate-name", "incomplete", "status-collision",
                                      "fork", "base-drift", "head-drift", "duplicate-pr"])
def test_ambiguous_or_changed_evidence_is_not_green(scenario):
    api = API()
    if scenario == "wrong-head":
        api.checks[0]["head_sha"] = "c" * 40
    elif scenario == "duplicate-name":
        api.checks.append(check("test", 3))
    elif scenario == "incomplete":
        api.total_override = 3
    elif scenario == "status-collision":
        api.statuses = [{"context": "test", "state": "success"}]
    elif scenario == "fork":
        api.fork_id = 99
    elif scenario == "base-drift":
        api.base = "c" * 40
    elif scenario == "head-drift":
        api.change_head = True
    elif scenario == "duplicate-pr":
        api.duplicate_pr = True
    assert GitHubPublicationObserver(api).get_ci_status(job()) == "error"


def test_legacy_context_observes_only_latest_state():
    api = API()
    api.statuses = [{"context": "custom-build", "state": "success"},
                    {"context": "custom-build", "state": "failure"}]
    custom_job = replace(job(), required_ci=("test", "custom-build"))
    assert GitHubPublicationObserver(api).get_ci_status(custom_job) == "success"


@pytest.mark.parametrize("name", ["test", "full-preflight"])
def test_legacy_context_cannot_replace_mandatory_native_check(name):
    api = API()
    api.checks = [row for row in api.checks if row["name"] != name]
    api.statuses = [{"context": name, "state": "success"}]
    assert GitHubPublicationObserver(api).get_ci_status(job()) == "pending"


def test_unauthorized_repository_and_missing_base_refused_without_transport():
    api = API()
    observer = GitHubPublicationObserver(api)
    assert observer.get_ci_status(replace(job(), repository="other/repository")) == "error"
    assert observer.get_ci_status(replace(job(), github_base_sha=None)) == "error"
    assert not api.calls


def test_transport_exception_is_unverified():
    def unavailable(args):
        raise OSError("transport unavailable")
    assert GitHubPublicationObserver(unavailable).get_ci_status(job()) == "error"


@pytest.mark.parametrize("method", ["push_branch", "open_pull_request"])
def test_unwired_mutation_and_review_remain_refused(method):
    api = API()
    with pytest.raises(NotImplementedError):
        getattr(GitHubPublicationObserver(api), method)(job())
    assert not api.calls


@pytest.mark.parametrize("workflow", [None, "Lookalike"])
@pytest.mark.parametrize("name", ["test", "full-preflight"])
def test_mandatory_check_requires_canonical_workflow_provenance(name, workflow):
    api = API()
    api.workflow_overrides[name] = workflow
    assert GitHubPublicationObserver(api).get_ci_status(job()) == "error"


def test_failure_precedes_missing_preflight():
    api = API()
    api.checks = [check("test", 1, conclusion="failure")]
    assert GitHubPublicationObserver(api).get_ci_status(job()) == "failure"


@pytest.mark.parametrize("scenario", ["head", "url"])
def test_rollup_must_match_exact_native_evidence(scenario):
    api = API()
    if scenario == "head":
        api.rollup_head = "c" * 40
    else:
        api.proof_url = "https://github.com/other/repo/actions/runs/42/job/1"
    assert GitHubPublicationObserver(api).get_ci_status(job()) == "error"


class ReviewAPI(API):
    def __init__(self):
        super().__init__()
        self.views = 0
        self.decision = "APPROVED"
        self.late_decision = None
        self.view_head = HEAD
        self.view_draft = False
        self.view_cross_repository = False

    def __call__(self, args):
        if args[:2] == ["pr", "view"]:
            self.views += 1
            assert args[2:5] == ["12", "--repo", REPO]
            return {
                "number": 12, "headRefOid": self.view_head, "headRefName": BRANCH,
                "baseRefName": "main", "state": "OPEN", "isDraft": self.view_draft,
                "isCrossRepository": self.view_cross_repository,
                "reviewDecision": self.late_decision if self.views > 1 and self.late_decision else self.decision,
                "createdAt": "2020-01-01T00:00:00Z",
            }
        return super().__call__(args)


class ReviewPort:
    def __init__(self):
        self.thread_rows = []
        self.stamp = "2020-01-02T00:00:00+00:00"
        self.proof_reads = 0
        self.revoke_proof = False
        self.late_thread = False
        self.thread_reads = 0

    def threads(self, repository, number):
        assert (repository, number) == (REPO, 12)
        self.thread_reads += 1
        if self.late_thread and self.thread_reads > 1:
            return [{"id": "new-finding", "resolved": False}]
        return self.thread_rows

    def quiet_since(self, repository, number, head, created_at):
        assert (repository, number, head, created_at) == (
            REPO, 12, HEAD, "2020-01-01T00:00:00Z",
        )
        self.proof_reads += 1
        if self.revoke_proof and self.proof_reads > 1:
            return None
        return self.stamp


@pytest.mark.parametrize("decision", ["APPROVED", None])
def test_review_requires_independent_exact_head_evidence(decision):
    api, port = ReviewAPI(), ReviewPort()
    api.decision = decision
    observer = GitHubPublicationObserver(api, review_port=port)
    assert observer.get_review_status(job()) == "approved"
    assert port.proof_reads == 2
    assert api.pr_reads == 2
    assert api.views == 2


@pytest.mark.parametrize("scenario", [
    "missing-proof", "future-proof", "unresolved-thread", "malformed-thread",
    "stale-head", "fork", "draft", "late-dismissal", "late-finding",
    "late-proof-revocation", "head-drift", "review-required",
])
def test_incomplete_or_changed_review_never_approves(scenario):
    api, port = ReviewAPI(), ReviewPort()
    if scenario == "missing-proof":
        port.stamp = None
    elif scenario == "future-proof":
        port.stamp = "2999-01-01T00:00:00Z"
    elif scenario == "unresolved-thread":
        port.thread_rows = [{"id": "finding", "resolved": False}]
    elif scenario == "malformed-thread":
        port.thread_rows = [{"resolved": True}]
    elif scenario == "stale-head":
        api.view_head = "c" * 40
    elif scenario == "fork":
        api.view_cross_repository = True
    elif scenario == "draft":
        api.view_draft = True
    elif scenario == "late-dismissal":
        api.late_decision = "REVIEW_REQUIRED"
    elif scenario == "late-finding":
        port.late_thread = True
    elif scenario == "late-proof-revocation":
        port.revoke_proof = True
    elif scenario == "head-drift":
        api.change_head = True
    elif scenario == "review-required":
        api.decision = "REVIEW_REQUIRED"
    observer = GitHubPublicationObserver(api, review_port=port)
    assert observer.get_review_status(job()) == "pending"


def test_explicit_changes_requested_never_approves():
    api, port = ReviewAPI(), ReviewPort()
    api.decision = "CHANGES_REQUESTED"
    assert GitHubPublicationObserver(api, review_port=port).get_review_status(job()) == "changes_requested"
    assert port.proof_reads == 0


def test_unknown_policy_and_unauthorized_repository_do_not_contact_transport():
    api, port = ReviewAPI(), ReviewPort()
    observer = GitHubPublicationObserver(api, review_port=port)
    assert observer.get_review_status(replace(job(), required_review_policy="unknown")) == "pending"
    assert observer.get_review_status(replace(job(), repository="other/repository")) == "pending"
    assert not api.calls and api.views == 0 and port.proof_reads == 0
