"""Draft-only transport for an independently validated incomplete checkpoint.

The resident must supply its existing durable claim, current authorization and
promotion protection proof. This module does not discover work, acquire leases,
accept a candidate, promote a PR or merge. A retry observes the same branch/PR.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Callable


BRANCH_PREFIX = "iron-god/checkpoint/"
PR_FIELDS = "number,url,state,isDraft,headRefName,headRefOid,headRepository,isCrossRepository,baseRefName"


class CheckpointPublicationError(RuntimeError):
    pass


def branch_name(packet_id: str) -> str:
    if not isinstance(packet_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", packet_id):
        raise CheckpointPublicationError("CHECKPOINT_PACKET_INVALID")
    return BRANCH_PREFIX + packet_id.lower()


def _run(*args: str) -> str:
    result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                            check=False, timeout=300)
    if result.returncode:
        raise CheckpointPublicationError(f"CHECKPOINT_TRANSPORT_FAILED: {result.stderr[-300:]}")
    return result.stdout.strip()


def remote_head(clone: Path, branch: str) -> str | None:
    ref = "refs/heads/" + branch
    raw = _run("git", "-C", str(clone), "ls-remote", "--refs", "origin", ref)
    if not raw:
        return None
    fields = raw.split()
    if len(fields) != 2 or fields[1] != ref or not re.fullmatch(r"[0-9a-f]{40}", fields[0]):
        raise CheckpointPublicationError("CHECKPOINT_REMOTE_REF_UNVERIFIED")
    return fields[0]


def create_branch(clone: Path, branch: str, head: str) -> None:
    if not branch.startswith(BRANCH_PREFIX) or branch_name(branch.removeprefix(BRANCH_PREFIX)) != branch:
        raise CheckpointPublicationError("CHECKPOINT_BRANCH_INVALID")
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise CheckpointPublicationError("CHECKPOINT_HEAD_INVALID")
    ref = "refs/heads/" + branch
    # An empty expected ref is Git's atomic create-only lease: it cannot
    # overwrite an existing branch, even with a fast-forward candidate.
    _run("git", "-C", str(clone), "push", f"--force-with-lease={ref}:", "origin", f"{head}:{ref}")


def list_prs(repository: str, branch: str) -> list[dict]:
    rows = json.loads(_run("gh", "pr", "list", "--repo", repository, "--state", "all", "--head", branch,
                           "--limit", "100", "--json", PR_FIELDS))
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise CheckpointPublicationError("CHECKPOINT_PR_LOOKUP_UNVERIFIED")
    return rows


def create_draft(repository: str, branch: str, title: str, body: str) -> None:
    _run("gh", "pr", "create", "--repo", repository, "--base", "main", "--head", branch,
         "--draft", "--title", title, "--body", body)


def exact_draft(rows: list[dict], repo: str, branch: str, head: str) -> dict | None:
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise CheckpointPublicationError("CHECKPOINT_PR_LOOKUP_UNVERIFIED")
    if not rows:
        return None
    if len(rows) != 1:
        raise CheckpointPublicationError("CHECKPOINT_PR_AMBIGUOUS")
    pr = rows[0]
    number = pr.get("number")
    source = pr.get("headRepository")
    if (type(number) is not int or number <= 0 or pr.get("url") != f"https://github.com/{repo}/pull/{number}"
            or pr.get("state") != "OPEN" or pr.get("isDraft") is not True
            or pr.get("isCrossRepository") is not False or pr.get("headRefName") != branch
            or pr.get("headRefOid") != head or pr.get("baseRefName") != "main"
            or not isinstance(source, dict) or source.get("nameWithOwner") != repo):
        raise CheckpointPublicationError("CHECKPOINT_PR_IDENTITY_CHANGED")
    return {"number": number, "url": pr["url"], "branch": branch, "head_sha": head, "is_draft": True}


def publish_checkpoint(clone: Path, checkpoint: dict[str, Any], *,
                       authorized: Callable[[], bool], protection_ready: Callable[[str], bool],
                       current_claim: Callable[[], bool],
                       observe_head: Callable = remote_head, observe_prs: Callable = list_prs,
                       push_new: Callable = create_branch, open_draft: Callable = create_draft) -> dict:
    """Create or recover one exact draft; no delivery/acceptance credit is issued.

    Must be called under the resident's existing publication ownership boundary;
    injected claim/authority/protection checks must re-read real evidence.
    """
    repo, pid, head, base = (checkpoint.get(k) for k in ("repository", "packet_id", "head_sha", "base_sha"))
    branch = branch_name(pid)
    if (not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
            or not all(isinstance(s, str) and re.fullmatch(r"[0-9a-f]{40}", s) and s != "0" * 40 for s in (head, base))
            or head == base or checkpoint.get("kind") != "INCOMPLETE_IMPLEMENTATION"
            or checkpoint.get("completion_verified") is not False or checkpoint.get("preflight_passed") is not False
            or checkpoint.get("published") is not False
            or checkpoint.get("ref") != f"refs/iron-god/checkpoints/{pid.lower()}"):
        raise CheckpointPublicationError("CHECKPOINT_RECORD_INVALID")
    criteria = checkpoint.get("remaining_criteria")
    if not isinstance(criteria, list) or not criteria or not all(isinstance(c, str) and c for c in criteria):
        raise CheckpointPublicationError("CHECKPOINT_CRITERIA_INVALID")
    origin = _run("git", "-C", str(clone), "remote", "get-url", "--push", "origin")
    fetch = _run("git", "-C", str(clone), "remote", "get-url", "origin")
    urls = {f"https://github.com/{repo}", f"https://github.com/{repo}.git", f"git@github.com:{repo}.git",
            f"ssh://git@github.com/{repo}.git"}
    if origin not in urls or fetch not in urls:
        raise CheckpointPublicationError("CHECKPOINT_ORIGIN_MISMATCH")
    if _run("git", "-C", str(clone), "rev-parse", "--verify", checkpoint["ref"]) != head:
        raise CheckpointPublicationError("CHECKPOINT_PIN_CHANGED")
    _run("git", "-C", str(clone), "merge-base", "--is-ancestor", base, head)

    def fence() -> None:
        if authorized() is not True or current_claim() is not True or protection_ready(repo) is not True:
            raise CheckpointPublicationError("CHECKPOINT_PUBLICATION_NOT_AUTHORIZED")

    fence()
    observed = observe_head(clone, branch)
    if observed not in {None, head}:
        raise CheckpointPublicationError("CHECKPOINT_REMOTE_HEAD_CHANGED")
    pr = exact_draft(observe_prs(repo, branch), repo, branch, head)
    if pr is not None:
        if observed != head:
            raise CheckpointPublicationError("CHECKPOINT_REMOTE_HEAD_UNVERIFIED")
        return pr
    if observed is None:
        fence()
        push_new(clone, branch, head)
    if observe_head(clone, branch) != head:
        raise CheckpointPublicationError("CHECKPOINT_REMOTE_HEAD_CHANGED")
    # A previous create may have succeeded before its caller recorded the PR.
    pr = exact_draft(observe_prs(repo, branch), repo, branch, head)
    if pr is None:
        fence()
        stage = checkpoint.get("failure_stage")
        diagnostic = {"INTERRUPTED": "Worker exited before returning verification; tests and native preflight remain unverified.",
                      "SLICE_TESTS": "Targeted slice tests failed; native preflight not run."}.get(stage, "Native preflight failed.")
        open_draft(repo, branch, f"Iron God incomplete checkpoint [{pid}]"[:120],
                   f"Incomplete implementation; not accepted or ready for merge.\n\nPacket: {pid}\n"
                   f"Original base: {base}\nCheckpoint head: {head}\n{diagnostic}\n\n"
                   "Remaining acceptance criteria:\n" + "\n".join(f"- {c}" for c in criteria))
        pr = exact_draft(observe_prs(repo, branch), repo, branch, head)
    if pr is None or observe_head(clone, branch) != head:
        raise CheckpointPublicationError("CHECKPOINT_PUBLICATION_UNCONFIRMED")
    return pr


def verify_origin(clone: Path, repo: str) -> None:
    urls = {f"https://github.com/{repo}", f"https://github.com/{repo}.git", f"git@github.com:{repo}.git",
            f"ssh://git@github.com/{repo}.git"}
    if any(_run("git", "-C", str(clone), *args) not in urls for args in (
            ("remote", "get-url", "--push", "origin"), ("remote", "get-url", "origin"))):
        raise CheckpointPublicationError("CHECKPOINT_ORIGIN_MISMATCH")


def advance_branch(clone: Path, branch: str, previous: str, head: str) -> None:
    """Compare-and-swap, strictly fast-forward. Never replace someone else's head."""
    if not branch.startswith(BRANCH_PREFIX) or branch_name(branch.removeprefix(BRANCH_PREFIX)) != branch:
        raise CheckpointPublicationError("CHECKPOINT_BRANCH_INVALID")
    if previous == head or not all(isinstance(s, str) and re.fullmatch(r"[0-9a-f]{40}", s) and s != "0" * 40
                                   for s in (previous, head)):
        raise CheckpointPublicationError("CHECKPOINT_HEAD_INVALID")
    _run("git", "-C", str(clone), "merge-base", "--is-ancestor", previous, head)
    ref = "refs/heads/" + branch
    _run("git", "-C", str(clone), "push", f"--force-with-lease={ref}:{previous}", "origin", f"{head}:{ref}")


def verify_draft(clone: Path, repo: str, pid: str, pr: dict, *, observe_head: Callable = remote_head,
                 observe_prs: Callable = list_prs) -> dict:
    """Re-observe exact same-repository draft and remote ref before adoption."""
    branch = branch_name(pid)
    head = pr.get("head_sha")
    if (not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head)
            or pr.get("branch") != branch or pr.get("is_draft") is not True):
        raise CheckpointPublicationError("CHECKPOINT_PR_IDENTITY_CHANGED")
    verify_origin(clone, repo)
    exact = exact_draft(observe_prs(repo, branch), repo, branch, head)
    if exact != pr or observe_head(clone, branch) != head:
        raise CheckpointPublicationError("CHECKPOINT_PR_IDENTITY_CHANGED")
    return exact


def update_draft(clone: Path, repo: str, pid: str, pr: dict, head: str, *, candidate_ref: str,
                 authorized: Callable[[], bool], current_claim: Callable[[], bool],
                 protection_ready: Callable[[str], bool], observe_head: Callable = remote_head,
                 observe_prs: Callable = list_prs, push: Callable = advance_branch) -> dict:
    """Update the original draft, including crash replay after the push succeeded.

    This neither marks the implementation complete nor makes the PR ready.
    The caller must have independently checked the entire candidate and own
    the existing publication record.
    """
    branch = branch_name(pid)
    previous = pr.get("head_sha")
    if (not isinstance(previous, str) or not isinstance(head, str) or previous == head
            or not all(re.fullmatch(r"[0-9a-f]{40}", s) and s != "0" * 40 for s in (previous, head))
            or pr.get("branch") != branch or pr.get("is_draft") is not True
            or not re.fullmatch(r"refs/iron-god/(?:accepted|checkpoints)/[a-z0-9_-]{1,160}", candidate_ref)):
        raise CheckpointPublicationError("CHECKPOINT_UPDATE_IDENTITY_INVALID")
    verify_origin(clone, repo)
    if _run("git", "-C", str(clone), "rev-parse", "--verify", candidate_ref) != head:
        raise CheckpointPublicationError("CHECKPOINT_PIN_CHANGED")
    _run("git", "-C", str(clone), "merge-base", "--is-ancestor", previous, head)

    def fence() -> None:
        if authorized() is not True or current_claim() is not True or protection_ready(repo) is not True:
            raise CheckpointPublicationError("CHECKPOINT_PUBLICATION_NOT_AUTHORIZED")

    fence()
    observed = observe_head(clone, branch)
    if observed not in {previous, head}:
        raise CheckpointPublicationError("CHECKPOINT_REMOTE_HEAD_CHANGED")
    expected = {**pr, "head_sha": observed}
    if exact_draft(observe_prs(repo, branch), repo, branch, observed) != expected:
        raise CheckpointPublicationError("CHECKPOINT_PR_IDENTITY_CHANGED")
    if observed == previous:
        fence()
        push(clone, branch, previous, head)
    exact = exact_draft(observe_prs(repo, branch), repo, branch, head)
    if exact != {**pr, "head_sha": head} or observe_head(clone, branch) != head:
        raise CheckpointPublicationError("CHECKPOINT_PUBLICATION_UNCONFIRMED")
    return exact


def other_pr_paths(repository: str, pid: str, pr: dict) -> list[str]:
    """Exclude ONLY the exact owned draft, not every PR editing the same file."""
    fields = PR_FIELDS + ",files,changedFiles"
    rows = json.loads(_run("gh", "pr", "list", "--repo", repository, "--state", "open", "--limit", "100",
                           "--json", fields))
    if not isinstance(rows, list) or len(rows) >= 100 or any(not isinstance(r, dict) for r in rows):
        raise CheckpointPublicationError("CHECKPOINT_OPEN_PR_SCOPE_UNVERIFIED")
    own = [r for r in rows if r.get("number") == pr.get("number")]
    expected_draft = pr.get("is_draft")
    if (type(expected_draft) is not bool or len(own) != 1 or own[0].get("isDraft") is not expected_draft
            or exact_draft([{**own[0], "isDraft": True}], repository, branch_name(pid), pr["head_sha"])
            != {**pr, "is_draft": True}):
        raise CheckpointPublicationError("CHECKPOINT_PR_IDENTITY_CHANGED")
    held = set()
    for r in rows:
        if r.get("number") == pr["number"]:
            continue
        files = r.get("files")
        count = r.get("changedFiles")
        if (not isinstance(files, list) or type(count) is not int or len(files) != count
                or any(not isinstance(f, dict) or not isinstance(f.get("path"), str) or not f["path"] for f in files)):
            raise CheckpointPublicationError("CHECKPOINT_OPEN_PR_SCOPE_UNVERIFIED")
        held.update(f["path"] for f in files)
    return sorted(held)


def ready_checkpoint(repository: str, pid: str, pr: dict, *, authorized: Callable[[], bool],
                     current_claim: Callable[[], bool], ready_intent: bool) -> bool:
    """Observe or promote the exact completed draft. The ordinary merge gate still applies."""
    branch, number, head = branch_name(pid), pr["number"], pr["head_sha"]
    def observe() -> dict:
        row = json.loads(_run("gh", "pr", "view", str(number), "--repo", repository, "--json",
                              PR_FIELDS + ",statusCheckRollup"))
        if not isinstance(row, dict) or type(row.get("isDraft")) is not bool:
            raise CheckpointPublicationError("CHECKPOINT_READY_OBSERVATION_INVALID")
        # Validate identity independently of the draft bit to recover a lost ready response.
        if exact_draft([{**row, "isDraft": True}], repository, branch, head) != pr:
            raise CheckpointPublicationError("CHECKPOINT_PR_IDENTITY_CHANGED")
        return row
    row = observe()
    if not row["isDraft"]:
        if not ready_intent:
            raise CheckpointPublicationError("CHECKPOINT_UNEXPECTED_READY")
        return True
    checks = row.get("statusCheckRollup")
    if not isinstance(checks, list) or not checks:
        return False
    failed = [str(c.get("name") or "unnamed check") for c in checks if isinstance(c, dict)
              and c.get("status") == "COMPLETED" and c.get("conclusion") in {"FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED"}]
    if failed:
        raise CheckpointPublicationError("CHECKPOINT_CI_FAILED: " + ", ".join(failed)[:200])
    if any(not isinstance(c, dict) or c.get("status") != "COMPLETED" or
           c.get("conclusion") not in {"SUCCESS", "NEUTRAL", "SKIPPED"} for c in checks):
        return False
    if not any(c.get("conclusion") == "SUCCESS" for c in checks):
        return False
    if not ready_intent or authorized() is not True or current_claim() is not True:
        raise CheckpointPublicationError("CHECKPOINT_READY_NOT_AUTHORIZED")
    # Refresh immediately before mutation. GitHub's ready operation has no head-CAS;
    # re-observe after it and rely on the normal exact-head review/merge gate.
    fresh = observe()
    if fresh != row or authorized() is not True or current_claim() is not True:
        return False
    _run("gh", "pr", "ready", str(number), "--repo", repository)
    return observe()["isDraft"] is False


def scoped_ci_failure(repository: str, pid: str, pr: dict, *, paths: set[str]) -> dict | None:
    """Read only exact-head GitHub Actions failure annotations inside the approved slice.

    Missing/ambiguous evidence, cancelled or pending runs and infrastructure errors
    do not authorize an implementation retry. Annotations are untrusted diagnostics.
    """
    if not paths or not all(isinstance(p, str) and re.fullmatch(r"(?:[A-Za-z_][A-Za-z0-9_]*/)*[A-Za-z_][A-Za-z0-9_]*[.]py", p) for p in paths):
        return None
    head, number = pr["head_sha"], pr["number"]
    def observe():
        row = json.loads(_run("gh", "pr", "view", str(number), "--repo", repository, "--json",
                              PR_FIELDS + ",statusCheckRollup"))
        if (not isinstance(row, dict) or type(row.get("isDraft")) is not bool
                or exact_draft([{**row, "isDraft": True}], repository, branch_name(pid), head) != pr):
            raise CheckpointPublicationError("CHECKPOINT_PR_IDENTITY_CHANGED")
        return row.get("statusCheckRollup") if row["isDraft"] else None
    before = observe()
    if not isinstance(before, list) or not before or any(not isinstance(c, dict) or c.get("status") != "COMPLETED"
            or c.get("conclusion") not in {"SUCCESS", "NEUTRAL", "SKIPPED", "FAILURE"} for c in before):
        return None
    failures = [c.get("name") for c in before if c["conclusion"] == "FAILURE"]
    if not failures or any(not isinstance(n, str) or not n for n in failures) or len(set(failures)) != len(failures):
        return None
    def runs():
        data = json.loads(_run("gh", "api", f"repos/{repository}/commits/{head}/check-runs?filter=latest&per_page=100"))
        rows = data.get("check_runs")
        if (not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows)
                or data.get("total_count") != len(rows) or len(rows) >= 100):
            return None
        return rows
    rows = runs()
    if rows is None:
        return None
    findings = []
    for name in failures:
        matches = [r for r in rows if r.get("name") == name]
        if len(matches) != 1:
            return None
        run = matches[0]
        run_id, count = run.get("id"), (run.get("output") or {}).get("annotations_count")
        if (run.get("head_sha") != head or run.get("status") != "completed" or run.get("conclusion") != "failure"
                or (run.get("app") or {}).get("slug") != "github-actions" or type(run_id) is not int or run_id <= 0
                or type(count) is not int or not 0 < count < 100):
            return None
        annotations = json.loads(_run("gh", "api", f"repos/{repository}/check-runs/{run_id}/annotations?per_page=100"))
        if (not isinstance(annotations, list) or len(annotations) != count
                or any(not isinstance(a, dict) for a in annotations)):
            return None
        errors = [a for a in annotations if a.get("annotation_level") == "failure"]
        if not errors:
            return None
        for a in errors:
            message = a.get("message")
            if (a.get("path") not in paths or not isinstance(message, str) or not message.strip()
                    or type(a.get("start_line")) is not int or a["start_line"] < 1):
                return None
            findings.append({"check": name, "run_id": run_id, "path": a["path"], "line": a["start_line"],
                             "message": message[:1000]})
    # A rerun or changed PR during collection invalidates the observation.
    if observe() != before or runs() != rows:
        return None
    return {"head_sha": head, "pr_number": number, "findings": findings}
