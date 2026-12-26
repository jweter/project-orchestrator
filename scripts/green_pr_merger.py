"""Conservative always-on green-PR merger for the portfolio."""
from __future__ import annotations
import json, re, subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

PORTFOLIO_REPOS=(
    "jweter/project-orchestrator","jweter/knowledge-engine-core",
    "jweter/knowledge-engine-web","jweter/knowledge-engine-ai",
    "jweter/rocksmith-cdlc-generator","jweter/Project-Everward",
    "jweter/VoiceStudio",
)
PASS_CONCLUSIONS={"SUCCESS","NEUTRAL","SKIPPED"}
ALLOWED_AUTHORS={"jweter","dependabot[bot]","app/dependabot"}
BLOCKING_RE=re.compile(r"(?i)(?:\bP[0-3]\b|blocking|must fix|security|incorrect|regression|data loss|usage limits?|review unavailable|unable to review|could not review)")
ORCHESTRATOR_REPO="jweter/project-orchestrator"
CHECKPOINT_BRANCH_PREFIXES=("iron-god/checkpoint/","orchestrator/checkpoint/","agent/checkpoint/")

@dataclass(frozen=True)
class MergeDecision:
    eligible: bool
    reason: str

def decide(pr:dict[str,Any], *, blocking_findings:bool=False, age_seconds:float=9999, review_settled:bool=True, allow_draft:bool=False, repository:str="")->MergeDecision:
    if pr.get("isDraft"):
        if not allow_draft: return MergeDecision(False,"DRAFT")
        branch=pr.get("headRefName")
        if not isinstance(branch,str) or not branch: return MergeDecision(False,"DRAFT_BRANCH_UNVERIFIED")
        if branch.startswith(CHECKPOINT_BRANCH_PREFIXES): return MergeDecision(False,"DRAFT_IMPLEMENTATION_INCOMPLETE")
    if pr.get("baseRefName")!="main": return MergeDecision(False,"BASE_NOT_MAIN")
    if pr.get("author",{}).get("login") not in ALLOWED_AUTHORS: return MergeDecision(False,"AUTHOR_NOT_ALLOWED")
    if not review_settled: return MergeDecision(False,"REVIEW_SETTLE_WINDOW")
    if pr.get("mergeStateStatus")!="CLEAN": return MergeDecision(False,f"MERGE_STATE_{pr.get('mergeStateStatus','UNKNOWN')}")
    if pr.get("reviewDecision") in {"CHANGES_REQUESTED","REVIEW_REQUIRED"}: return MergeDecision(False,f"REVIEW_{pr['reviewDecision']}")
    if blocking_findings: return MergeDecision(False,"BLOCKING_REVIEW_FINDING")
    checks=pr.get("statusCheckRollup")
    if not isinstance(checks,list) or not checks: return MergeDecision(False,"CHECKS_MISSING")
    # The orchestrator's GitHub ruleset currently requires only "test".
    # Auto-merge may therefore fire while FULL native preflight is still
    # running. Our own merger must never mistake ruleset-clean for
    # repository-policy-green. Check the exact PR-head workflow rollup.
    if repository == ORCHESTRATOR_REPO:
        native = [check for check in checks if isinstance(check, dict)
                  and check.get("name") == "full-preflight"
                  and check.get("workflowName") == "Preflight"]
        if len(native) != 1:
            return MergeDecision(False, "FULL_PREFLIGHT_CHECK_MISSING")
        if str(native[0].get("status", "")).upper() != "COMPLETED":
            return MergeDecision(False, "FULL_PREFLIGHT_CHECK_PENDING")
        if str(native[0].get("conclusion", "")).upper() != "SUCCESS":
            return MergeDecision(False, "FULL_PREFLIGHT_NOT_GREEN")
    for check in checks:
        status=str(check.get("status","")).upper()
        conclusion=str(check.get("conclusion","")).upper()
        if status!="COMPLETED": return MergeDecision(False,"CHECKS_PENDING")
        if conclusion not in PASS_CONCLUSIONS: return MergeDecision(False,f"CHECK_{conclusion or 'UNKNOWN'}")
    return MergeDecision(True,"GREEN")

def gh_json(args:list[str])->Any:
    p=subprocess.run(["gh",*args],text=True,encoding="utf-8",errors="replace",capture_output=True,check=False)
    if p.returncode: raise RuntimeError(p.stderr.strip() or "gh failed")
    return json.loads(p.stdout)

def gh_paginated(endpoint:str)->list[dict[str,Any]]:
    p=subprocess.run(["gh","api","--paginate","--slurp",endpoint],text=True,encoding="utf-8",errors="replace",capture_output=True,check=False)
    if p.returncode: raise RuntimeError(p.stderr.strip() or "gh api pagination failed")
    pages=json.loads(p.stdout)
    if not isinstance(pages,list): raise RuntimeError("invalid paginated GitHub response")
    return [item for page in pages if isinstance(page,list) for item in page if isinstance(item,dict)]

def open_prs(repo:str)->list[dict[str,Any]]:
    fields="number,title,isDraft,headRefOid,headRefName,baseRefName,mergeStateStatus,reviewDecision,statusCheckRollup,createdAt,author"
    return gh_json(["pr","list","--repo",repo,"--state","open","--json",fields,"--limit","100"])

def _age_seconds(created_at:str)->float:
    created=datetime.fromisoformat(created_at.replace("Z","+00:00"))
    return max(0.0,(datetime.now(UTC)-created).total_seconds())

CODEX_CLEAN_RE = re.compile(r"Codex Review:\s*Didn't find any major issues", re.IGNORECASE)
CODEX_REVIEWED_SHA_RE = re.compile(r"\*\*Reviewed commit:\*\*\s*`([0-9a-f]{10,40})`", re.IGNORECASE)
CODEX_REVIEW_BOTS = frozenset({"chatgpt-codex-connector[bot]"})


CODEX_SUMMARY_MARKER = "<!-- codex-pull-request-review-summary -->"
CODEX_STATE_RE = re.compile(r"<!-- codex-review-state:v1 ([^\r\n]+) -->")
CODEX_COMMENT_QUERY = """query($id:ID!) {
  node(id:$id) { ... on IssueComment {
    id databaseId body author { login ... on Bot { id } }
    editor { login ... on Bot { id } }
    createdAt updatedAt lastEditedAt includesCreatedEdit
    userContentEdits(first:100) {
      totalCount pageInfo { hasNextPage }
      nodes { editedAt editor { login ... on Bot { id } } deletedAt }
    }
  } }
}"""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate review field")
        result[key] = value
    return result


def _review_time(raw):
    stamp = datetime.fromisoformat(str(raw or "").replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("review timestamp missing timezone")
    return stamp


def authenticated_codex_summary(repo: str, number: int, head: str, comment: dict, *,
                                fetch_json=None, fetch_pages=None):
    """An editable summary alone is never acceptance. Require bot-only edit
    history, exact current SHA, and a later authenticated bot PR reaction.
    """
    fetch_json = fetch_json if fetch_json is not None else gh_json
    fetch_pages = fetch_pages if fetch_pages is not None else gh_paginated
    try:
        body = comment["body"]
        bot = comment["user"]
        bot_id = bot["node_id"]
        if (bot["login"] not in CODEX_REVIEW_BOTS or bot.get("type") != "Bot"
                or not isinstance(bot_id, str) or not bot_id
                or body.count(CODEX_SUMMARY_MARKER) != 1):
            return None
        matches = CODEX_STATE_RE.findall(body)
        if len(matches) != 1:
            return None
        state = json.loads(matches[0], object_pairs_hook=_unique_object)
        code = state["code_review"]
        def clean(value):
            return (value.get("commit_sha") == head and value.get("status") == "completed"
                    and value.get("has_any_findings") is False
                    and value.get("has_unresolved_findings") is False)
        if not clean(code):
            return None
        security = state.get("security_review")
        if not isinstance(security, dict):
            return None
        if not (all(security.get(k) is None for k in
                    ("commit_sha", "status", "has_any_findings", "has_unresolved_findings"))
                or clean(security)):
            return None
        created = _review_time(comment["created_at"])
        updated = _review_time(comment["updated_at"])
        if updated < created:
            return None
        reactions = fetch_pages(f"repos/{repo}/issues/{number}/reactions?per_page=100")
        thumbs = [_review_time(r["created_at"]) for r in reactions
                  if (r.get("user") or {}).get("node_id") == bot_id
                  and (r.get("user") or {}).get("login") == bot["login"]
                  # The reactions endpoint labels this authenticated Bot node as User.
                  and (r.get("user") or {}).get("type") in {"Bot", "User"}
                  and r.get("content") == "+1"]
        if len(thumbs) != 1 or not updated < thumbs[0] <= datetime.now(UTC):
            return None
        payload = fetch_json(["api", "graphql", "-f", f"query={CODEX_COMMENT_QUERY}",
                           "-f", f"id={comment['node_id']}"])
        node = payload["data"]["node"]
        last_edit = _review_time(node["lastEditedAt"])
        if (payload.get("errors") or node["id"] != comment["node_id"]
                or node["databaseId"] != comment["id"] or node["body"] != body
                or node["author"]["id"] != bot_id or node["editor"]["id"] != bot_id
                or _review_time(node["createdAt"]) != created
                or _review_time(node["updatedAt"]) != updated
                # GitHub's record update timestamp may lag the content edit.
                # Both API surfaces must agree on updatedAt, and the complete
                # bot-only content history must end at the actual last edit.
                or not created <= last_edit <= updated
                or node["includesCreatedEdit"] is not True):
            return None
        history = node["userContentEdits"]
        edits = history["nodes"]
        if (history["pageInfo"]["hasNextPage"] is not False
                or type(history["totalCount"]) is not int
                or not isinstance(edits, list) or not 1 <= len(edits) < 100
                or history["totalCount"] != len(edits)):
            return None
        if any(e["editor"]["id"] != bot_id or e["deletedAt"] is not None for e in edits):
            return None
        stamps = [_review_time(e["editedAt"]) for e in edits]
        if min(stamps) != created or max(stamps) != last_edit:
            return None
        return thumbs[0]
    except (KeyError, TypeError, ValueError, AttributeError, RuntimeError, OSError):
        return None


def independent_exact_head_review(
    repo: str, number: int, head_sha: str, author_login: str,
    reviews: list[dict[str, Any]], receipt_times: list[datetime] | None = None, *,
    fetch_json=None, fetch_pages=None,
) -> bool:
    """Require independently authenticated evidence on the current exact PR head."""
    fetch_json = fetch_json if fetch_json is not None else gh_json
    fetch_pages = fetch_pages if fetch_pages is not None else gh_paginated
    if not re.fullmatch(r"[0-9a-f]{40}", head_sha) or not author_login:
        return False

    # A material finding can live in the submitted review body without an
    # inline thread or CHANGES_REQUESTED decision. COMMENTED is not a waiver
    # of that finding, even when a different reviewer has cleared this head.
    # A missing commit identity cannot establish that the finding is stale.
    for review in reviews:
        if (str(review.get("state") or "").upper() == "COMMENTED"
                and review.get("commit_id") in (None, "", head_sha)
                and BLOCKING_RE.search(str(review.get("body") or ""))):
            return False

    # Last actionable decision per trusted reviewer wins: an earlier APPROVED cannot
    # survive a later CHANGES_REQUESTED, COMMENTED or DISMISSED submission.
    active: dict[str, tuple[datetime, str, str]] = {}
    for review in reviews:
        who = str((review.get("user") or {}).get("login") or "")
        if (not who or who == author_login or
                review.get("author_association") not in {"OWNER", "MEMBER", "COLLABORATOR"}):
            continue
        submitted = review.get("submitted_at")
        try:
            when = datetime.fromisoformat(str(submitted).replace("Z", "+00:00"))
            if when.tzinfo is None:
                continue
        except ValueError:
            continue
        # COMMENTED has no actionable review decision. Do not clear a prior
        # CHANGES_REQUESTED (or approval) until an explicit new decision arrives.
        # DISMISSED explicitly removes the prior decision.
        state = str(review.get("state") or "").upper()
        if state not in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            continue
        if who not in active or when >= active[who][0]:
            active[who] = (when, state, str(review.get("commit_id") or ""))
    if any(state == "CHANGES_REQUESTED" for _, state, _ in active.values()):
        return False
    authorized = any(state == "APPROVED" and reviewed_head == head_sha for _, state, reviewed_head in active.values())

    comments = fetch_pages(f"repos/{repo}/issues/{number}/comments?per_page=100")
    summaries = [c for c in comments if
                 (c.get("user") or {}).get("login") in CODEX_REVIEW_BOTS
                 and CODEX_SUMMARY_MARKER in str(c.get("body") or "")]
    if summaries:
        # A newer summary supersedes legacy clean comments; ambiguity fails closed.
        if len(summaries) == 1:
            reviewed = authenticated_codex_summary(repo, number, head_sha, summaries[0],
                                                   fetch_json=fetch_json, fetch_pages=fetch_pages)
            if reviewed is not None:
                authorized = True
                if receipt_times is not None:
                    receipt_times.append(reviewed)
        return authorized

    for comment in comments:
        if str((comment.get("user") or {}).get("login") or "") not in CODEX_REVIEW_BOTS:
            continue
        # Repository writers can edit even bot-authored comments: an edited receipt
        # is no longer immutable reviewer evidence regardless of original creator.
        created = str(comment.get("created_at") or "")
        if not created or created != str(comment.get("updated_at") or ""):
            continue
        try:
            posted = datetime.fromisoformat(created.replace("Z", "+00:00"))
            if posted.tzinfo is None:
                continue
        except ValueError:
            continue
        body = str(comment.get("body") or "")
        match = CODEX_REVIEWED_SHA_RE.search(body)
        if not (CODEX_CLEAN_RE.search(body) and match):
            continue
        abbreviated = match.group(1).lower()
        if not head_sha.startswith(abbreviated):
            continue
        # Never treat a ten-character prefix as a full commit identity.
        resolved = fetch_json(["api", f"repos/{repo}/commits/{abbreviated}"])
        if str(resolved.get("sha") or "").lower() != head_sha:
            continue
        authorized = True
        if receipt_times is not None:
            receipt_times.append(posted)
    return authorized

def review_settled(repo:str, number:int, head_sha:str, created_at:str)->bool:
    """Require completed independent exact-head review; elapsed time is not evidence."""
    created=datetime.fromisoformat(created_at.replace("Z","+00:00"))
    commit=gh_json(["api",f"repos/{repo}/commits/{head_sha}"])
    committed_at=((commit.get("commit") or {}).get("committer") or {}).get("date")
    if not committed_at:
        return False
    head_time=datetime.fromisoformat(str(committed_at).replace("Z","+00:00"))
    latest=max(created,head_time)
    comments=gh_paginated(f"repos/{repo}/pulls/{number}/comments")
    for comment in comments:
        if str(comment.get("commit_id") or "") != head_sha:
            continue
        stamp=comment.get("updated_at") or comment.get("created_at")
        if stamp:
            latest=max(latest,datetime.fromisoformat(str(stamp).replace("Z","+00:00")))
    reviews=gh_paginated(f"repos/{repo}/pulls/{number}/reviews")
    for review in reviews:
        commit=str(review.get("commit_id") or "")
        if commit and commit != head_sha:
            continue
        if str(review.get("state") or "").upper() == "PENDING":
            return False
        stamp=review.get("submitted_at")
        if stamp:
            latest=max(latest,datetime.fromisoformat(str(stamp).replace("Z","+00:00")))
    if latest > datetime.now(UTC):
        return False
    author = gh_json(["api", f"repos/{repo}/pulls/{number}"])
    accepted_receipts: list[datetime] = []
    if not independent_exact_head_review(
        repo, number, head_sha, str((author.get("user") or {}).get("login") or ""),
        reviews, accepted_receipts,
    ):
        return False
    if accepted_receipts:
        latest = max(latest, *accepted_receipts)
    return latest <= datetime.now(UTC)

def review_repair_ready(repo: str, number: int, head_sha: str, threads: list[dict[str, Any]]) -> bool:
    """A completed exact-head blocking finding can authorize scoped repair, never merge.

    The clean-review receipt required for merge cannot exist until the finding
    is repaired. Authenticate the finding using GitHub's actual comment
    authorship, not the text of a PR comment or a claimed reviewer identity.
    """
    if not re.fullmatch(r"[0-9a-f]{40}", head_sha):
        return False
    open_findings = {(t.get("path"), c.get("body")) for t in blocking_threads(threads, head_sha)
                     for c in t["comments"] if c.get("commit") == head_sha
                     and BLOCKING_RE.search(c.get("body", ""))}
    if not open_findings:
        return False
    comments = gh_paginated(f"repos/{repo}/pulls/{number}/comments?per_page=100")
    reviews = gh_paginated(f"repos/{repo}/pulls/{number}/reviews?per_page=100")
    latest = None
    authenticated = set()
    def observe(stamp):
        nonlocal latest
        when = datetime.fromisoformat(str(stamp or "").replace("Z", "+00:00"))
        if when.tzinfo is None:
            raise ValueError("REVIEW_ACTIVITY_TIME_UNVERIFIED")
        latest = when if latest is None else max(latest, when)
    try:
        for comment in comments:
            if comment.get("commit_id") != head_sha:
                continue
            observe(comment.get("updated_at") or comment.get("created_at"))
            key = (comment.get("path"), comment.get("body"))
            if (key in open_findings
                    and (comment.get("user") or {}).get("login") in CODEX_REVIEW_BOTS
                    and "<!-- codex-code-review-finding:v1 -->" in str(comment.get("body") or "")):
                authenticated.add(key)
        for review in reviews:
            if review.get("commit_id") not in (None, "", head_sha):
                continue
            if review.get("state") == "PENDING":
                return False
            observe(review.get("submitted_at"))
    except (TypeError, ValueError):
        return False
    # Every current blocking finding must have authenticated source evidence.
    # Authenticated findings can be repaired immediately once the review is not pending.
    return (authenticated == open_findings and latest is not None
            and latest <= datetime.now(UTC))



def review_threads(repo:str, number:int)->list[dict[str,Any]]:
    """Every review thread as {id, resolved, path, line, comments:[{body, commit}]}; fails closed if unavailable."""
    owner,name=repo.split("/",1)
    query="""query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){pullRequest(number:$number){reviewThreads(first:100){pageInfo{hasNextPage} nodes{id isResolved path line comments(first:100){pageInfo{hasNextPage} nodes{body commit{oid}}}}}}}}"""
    payload=gh_json(["api","graphql","-f",f"query={query}","-F",f"owner={owner}","-F",f"name={name}","-F",f"number={number}"])
    threads=((((payload.get("data") or {}).get("repository") or {}).get("pullRequest") or {}).get("reviewThreads") or {}).get("nodes")
    if not isinstance(threads,list):
        raise RuntimeError("review thread resolution state unavailable")
    # GraphQL's first:100 is a cap, not a complete review inventory.
    # Fail closed on unknown/truncated pages rather than silently treating
    # review findings on a subsequent page as absent.
    review_data=((((payload.get("data") or {}).get("repository") or {}).get("pullRequest") or {}).get("reviewThreads") or {})
    page=review_data.get("pageInfo")
    if not isinstance(page,dict) or type(page.get("hasNextPage")) is not bool:
        raise RuntimeError("REVIEW_THREADS_INCOMPLETE: pagination metadata unavailable")
    if page["hasNextPage"] or len(threads)>=100:
        raise RuntimeError("REVIEW_THREADS_INCOMPLETE: pagination required")
    if any(not isinstance(t,dict) for t in threads):
        raise RuntimeError("REVIEW_THREAD_INVALID: incomplete GitHub review evidence")
    for thread in threads:
        comments=thread.get("comments") or {}
        nodes=comments.get("nodes")
        comment_page=comments.get("pageInfo")
        if (not isinstance(nodes,list) or not isinstance(comment_page,dict) or
                type(comment_page.get("hasNextPage")) is not bool or
                comment_page["hasNextPage"] or len(nodes)>=100 or
                any(not isinstance(c,dict) for c in nodes)):
            raise RuntimeError("REVIEW_COMMENTS_INCOMPLETE: pagination required")
    return [{"id":str(t.get("id") or ""),"resolved":t.get("isResolved") is True,"path":t.get("path"),"line":t.get("line"),
             "comments":[{"body":str(c.get("body","")),"commit":str(((c.get("commit") or {}).get("oid")) or "")}
                         for c in (t["comments"]["nodes"])]}
            for t in threads]

def blocking_threads(threads:list[dict[str,Any]], head_sha:str)->list[dict[str,Any]]:
    """Unresolved threads with a blocking finding commented on the exact current head."""
    return [t for t in threads if not t["resolved"] and any(
        c["commit"]==head_sha and BLOCKING_RE.search(c["body"]) for c in t["comments"])]

def blocking_review_findings(repo:str, number:int, head_sha:str)->bool:
    return bool(blocking_threads(review_threads(repo,number),head_sha))

def with_exact_preflight_evidence(repo: str, pr: dict[str, Any]) -> dict[str, Any]:
    """PR rollups can omit manually dispatched Actions runs.

    Recover only one exact-head run of the canonical workflow, with one
    matching job and successful run AND job. Never replace conflicting
    rollup evidence or infer a pass from absent, duplicate or partial data.
    """
    checks = pr.get("statusCheckRollup")
    head = pr.get("headRefOid")
    if (repo != ORCHESTRATOR_REPO or not isinstance(checks, list) or not checks
            or not all(isinstance(c, dict) for c in checks)
            or any(c.get("name") == "full-preflight" for c in checks)
            or not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head)
            or head == "0" * 40):
        return pr
    prefix = f"repos/{repo}/actions"
    try:
        workflow = gh_json(["api", f"{prefix}/workflows/preflight.yml"])
        if (workflow.get("path") != ".github/workflows/preflight.yml"
                or workflow.get("name") != "Preflight"
                or type(workflow.get("id")) is not int):
            return pr
        payload = gh_json(["api", f"{prefix}/workflows/preflight.yml/runs?head_sha={head}&per_page=100"])
        runs = payload.get("workflow_runs")
        if payload.get("total_count") != 1 or not isinstance(runs, list) or len(runs) != 1:
            return pr
        run = runs[0]
        if (run.get("head_sha") != head or run.get("workflow_id") != workflow["id"]
                or run.get("path") != workflow["path"] or run.get("name") != workflow["name"]
                or run.get("status") != "completed" or run.get("conclusion") != "success"
                or type(run.get("id")) is not int or type(run.get("run_attempt")) is not int):
            return pr
        rid, attempt = run["id"], run["run_attempt"]
        payload = gh_json(["api", f"{prefix}/runs/{rid}/attempts/{attempt}/jobs?per_page=100"])
        jobs = payload.get("jobs")
        if payload.get("total_count") != 1 or not isinstance(jobs, list) or len(jobs) != 1:
            return pr
        job = jobs[0]
        if (job.get("head_sha") != head or job.get("run_id") != rid
                or job.get("run_attempt") != attempt or job.get("name") != "full-preflight"
                or job.get("workflow_name") != "Preflight"
                or job.get("status") != "completed" or job.get("conclusion") != "success"):
            return pr
        return {**pr, "statusCheckRollup": [*checks, {
            "name": "full-preflight", "workflowName": "Preflight",
            "status": "COMPLETED", "conclusion": "SUCCESS",
        }]}
    except (RuntimeError, OSError, ValueError, TypeError, AttributeError, KeyError):
        return pr


def promote(repo:str,pr:dict[str,Any],dry_run:bool=False)->dict[str,Any]:
    pr=with_exact_preflight_evidence(repo,pr)
    head=str(pr.get("headRefOid") or "")
    findings=blocking_review_findings(repo,int(pr["number"]),head)
    decision=decide(pr,blocking_findings=findings,age_seconds=_age_seconds(str(pr["createdAt"])),review_settled=review_settled(repo,int(pr["number"]),head,str(pr["createdAt"])),allow_draft=True,repository=repo)
    result={"repository":repo,"pr":pr["number"],"head":head,"decision":decision.reason,"promoted":False}
    if not pr.get("isDraft"):
        result["decision"]="ALREADY_READY"
        return result
    if not decision.eligible or dry_run:return result
    proc=subprocess.run(["gh","pr","ready",str(pr["number"]),"--repo",repo],text=True,encoding="utf-8",errors="replace",capture_output=True,check=False)
    result["promoted"]=proc.returncode==0
    result["promotion_result"]="SUCCESS" if proc.returncode==0 else "FAILED"
    if proc.returncode: result["error_class"]="GH_PROMOTION_FAILED"
    return result

def merge(repo:str,pr:dict[str,Any],dry_run:bool=False)->dict[str,Any]:
    pr=with_exact_preflight_evidence(repo,pr)
    head=str(pr.get("headRefOid") or "")
    findings=blocking_review_findings(repo,int(pr["number"]),head)
    decision=decide(pr,blocking_findings=findings,age_seconds=_age_seconds(str(pr["createdAt"])),review_settled=review_settled(repo,int(pr["number"]),head,str(pr["createdAt"])),repository=repo)
    result={"repository":repo,"pr":pr["number"],"head":head,"decision":decision.reason,"merged":False}
    if not decision.eligible or dry_run:return result
    cmd=["gh","pr","merge",str(pr["number"]),"--repo",repo,"--squash","--match-head-commit",head]
    proc=subprocess.run(cmd,text=True,encoding="utf-8",errors="replace",capture_output=True,check=False)
    result["merged"]=proc.returncode==0
    result["merge_result"]="SUCCESS" if proc.returncode==0 else "FAILED"
    if proc.returncode:
        result["error_class"]="GH_MERGE_FAILED"
    return result

def cycle(dry_run:bool=False)->list[dict[str,Any]]:
    results=[]
    for repo in PORTFOLIO_REPOS:
        try:
            prs=open_prs(repo)
        except Exception as exc:
            results.append({"repository":repo,"decision":"REPOSITORY_QUERY_FAILED","merged":False,"error_class":type(exc).__name__})
            continue
        for pr in prs:
            try:
                if pr.get("isDraft"):
                    promotion=promote(repo,pr,dry_run)
                    results.append(promotion)
                    # Promotion changes GitHub state. Re-fetch the exact PR before any
                    # merge decision so a stale draft snapshot can never authorize merge.
                    if promotion.get("promoted") and not dry_run:
                        refreshed=gh_json(["pr","view",str(pr["number"]),"--repo",repo,"--json",
                            "number,isDraft,headRefOid,headRefName,baseRefName,mergeStateStatus,reviewDecision,statusCheckRollup,createdAt,author"])
                        results.append(merge(repo,refreshed,dry_run))
                else:
                    results.append(merge(repo,pr,dry_run))
            except Exception as exc:
                results.append({"repository":repo,"pr":pr.get("number"),"head":pr.get("headRefOid"),"decision":"PR_PROCESSING_FAILED","merged":False,"error_class":type(exc).__name__})
    return results

if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--dry-run",action="store_true")
    args=parser.parse_args()
    print(json.dumps(cycle(args.dry_run),indent=2))
