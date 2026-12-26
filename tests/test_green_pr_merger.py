from scripts.green_pr_merger import decide

def pr(**kw):
    x={"isDraft":False,"headRefName":"orchestrator/ordinary","baseRefName":"main","author":{"login":"jweter"},"mergeStateStatus":"CLEAN",
       "reviewDecision":"","statusCheckRollup":[{"status":"COMPLETED","conclusion":"SUCCESS"}]}
    x.update(kw); return x

def test_actual_merge_and_promotion_paths_pass_repository_policy(monkeypatch):
    import scripts.green_pr_merger as merger

    # Simulates PR #774: only the ruleset-required "test" is green, while
    # the policy-required FULL preflight is still in progress.
    checks = [{"name": "test", "workflowName": "CI",
               "status": "COMPLETED", "conclusion": "SUCCESS"},
              {"name": "full-preflight", "workflowName": "Preflight",
               "status": "IN_PROGRESS", "conclusion": ""}]
    candidate = pr(
        number=774, headRefOid="a" * 40,
        createdAt="2020-01-01T00:00:00Z",
        statusCheckRollup=checks,
    )
    monkeypatch.setattr(merger, "blocking_review_findings", lambda *args: False)
    monkeypatch.setattr(merger, "review_settled", lambda *args: True)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("MUST_NOT_INVOKE_GITHUB_MUTATION")

    monkeypatch.setattr(merger.subprocess, "run", forbidden)
    result = merger.merge("jweter/project-orchestrator", candidate)
    assert result["decision"] == "FULL_PREFLIGHT_CHECK_PENDING"
    assert result["merged"] is False
    candidate["isDraft"] = True
    result = merger.promote("jweter/project-orchestrator", candidate)
    assert result["decision"] == "FULL_PREFLIGHT_CHECK_PENDING"
    assert result["promoted"] is False


def test_orchestrator_merger_rejects_ci_only_rule_with_preflight_missing():
    checks = [{"name": "test", "workflowName": "CI",
               "status": "COMPLETED", "conclusion": "SUCCESS"}]
    result = decide(pr(statusCheckRollup=checks),
                    repository="jweter/project-orchestrator", age_seconds=121)
    assert not result.eligible
    assert result.reason == "FULL_PREFLIGHT_CHECK_MISSING"


def test_orchestrator_merger_waits_for_exact_head_full_preflight():
    checks = [{"name": "test", "workflowName": "CI",
               "status": "COMPLETED", "conclusion": "SUCCESS"},
              {"name": "full-preflight", "workflowName": "Preflight",
               "status": "IN_PROGRESS", "conclusion": ""}]
    result = decide(pr(statusCheckRollup=checks),
                    repository="jweter/project-orchestrator", age_seconds=121)
    assert not result.eligible
    assert result.reason == "FULL_PREFLIGHT_CHECK_PENDING"
    # This is the GitHub state that existed when PR #774 auto-merged.


def test_orchestrator_merger_requires_full_native_preflight_success():
    checks = [{"name": "test", "workflowName": "CI",
               "status": "COMPLETED", "conclusion": "SUCCESS"},
              {"name": "full-preflight", "workflowName": "Preflight",
               "status": "COMPLETED", "conclusion": "FAILURE"}]
    blocked = decide(pr(statusCheckRollup=checks),
                     repository="jweter/project-orchestrator", age_seconds=121)
    assert blocked.reason == "FULL_PREFLIGHT_NOT_GREEN"
    checks[1]["conclusion"] = "SKIPPED"
    assert decide(pr(statusCheckRollup=checks),
                  repository="jweter/project-orchestrator",
                  age_seconds=121).reason == "FULL_PREFLIGHT_NOT_GREEN"
    checks[1]["conclusion"] = "SUCCESS"
    assert decide(pr(statusCheckRollup=checks),
                  repository="jweter/project-orchestrator", age_seconds=121).eligible


def test_orchestrator_merge_check_rejects_duplicate_or_wrong_workflow_provenance():
    checks = [{"name": "test", "workflowName": "CI",
               "status": "COMPLETED", "conclusion": "SUCCESS"},
              {"name": "full-preflight", "workflowName": "Misleading",
               "status": "COMPLETED", "conclusion": "SUCCESS"}]
    assert decide(pr(statusCheckRollup=checks), repository="jweter/project-orchestrator",
                  age_seconds=121).reason == "FULL_PREFLIGHT_CHECK_MISSING"
    checks[1]["workflowName"] = "Preflight"
    checks.append(checks[1].copy())
    assert decide(pr(statusCheckRollup=checks), repository="jweter/project-orchestrator",
                  age_seconds=121).reason == "FULL_PREFLIGHT_CHECK_MISSING"


def test_non_orchestrator_merge_rules_are_not_mistakenly_restricted():
    checks = [{"name": "test", "workflowName": "CI",
               "status": "COMPLETED", "conclusion": "SUCCESS"}]
    assert decide(pr(statusCheckRollup=checks),
                  repository="jweter/VoiceStudio", age_seconds=121).eligible


def test_green_pr_is_eligible(): assert decide(pr(),age_seconds=121).eligible
def test_draft_blocked(): assert decide(pr(isDraft=True),age_seconds=121).reason=="DRAFT"
def test_unknown_author_blocked(): assert decide(pr(author={"login":"other"}),age_seconds=121).reason=="AUTHOR_NOT_ALLOWED"
def test_dependabot_app_author_is_allowed(): assert decide(pr(author={"login":"app/dependabot"}),age_seconds=121).reason!="AUTHOR_NOT_ALLOWED"
def test_verified_young_pr_is_not_blocked_by_age(): assert decide(pr(),age_seconds=0).eligible
def test_conflict_blocked(): assert not decide(pr(mergeStateStatus="DIRTY"),age_seconds=121).eligible
def test_missing_checks_fail_closed(): assert decide(pr(statusCheckRollup=[]),age_seconds=121).reason=="CHECKS_MISSING"
def test_pending_checks_fail_closed():
    checks=[{"status":"IN_PROGRESS","conclusion":""}]
    assert decide(pr(statusCheckRollup=checks),age_seconds=121).reason=="CHECKS_PENDING"
def test_failed_check_blocked():
    checks=[{"status":"COMPLETED","conclusion":"FAILURE"}]
    assert decide(pr(statusCheckRollup=checks),age_seconds=121).reason=="CHECK_FAILURE"
def test_changes_requested_blocked():
    assert decide(pr(reviewDecision="CHANGES_REQUESTED"),age_seconds=121).reason=="REVIEW_CHANGES_REQUESTED"
def test_current_blocking_review_finding_blocks_merge():
    assert decide(pr(),blocking_findings=True,age_seconds=121).reason=="BLOCKING_REVIEW_FINDING"
def test_neutral_and_skipped_checks_allowed():
    checks=[{"status":"COMPLETED","conclusion":"NEUTRAL"},{"status":"COMPLETED","conclusion":"SKIPPED"}]
    assert decide(pr(statusCheckRollup=checks),age_seconds=121).eligible

def test_green_draft_can_be_promoted():
    assert decide(pr(isDraft=True),age_seconds=121,allow_draft=True).eligible

def test_green_draft_promotion_still_respects_review_gate():
    d=decide(pr(isDraft=True,reviewDecision="CHANGES_REQUESTED"),age_seconds=121,allow_draft=True)
    assert d.reason=="REVIEW_CHANGES_REQUESTED"

def test_green_draft_promotion_still_requires_checks():
    d=decide(pr(isDraft=True,statusCheckRollup=[]),age_seconds=121,allow_draft=True)
    assert d.reason=="CHECKS_MISSING"

def test_draft_requires_refetch_before_merge(monkeypatch):
    import scripts.green_pr_merger as merger
    draft=pr(isDraft=True,number=7,headRefOid="abc",createdAt="2020-01-01T00:00:00Z")
    monkeypatch.setattr(merger,"PORTFOLIO_REPOS",("owner/repo",))
    monkeypatch.setattr(merger,"open_prs",lambda repo:[draft])
    monkeypatch.setattr(merger,"blocking_review_findings",lambda *args:False)
    monkeypatch.setattr(merger,"review_settled",lambda *args:True)
    monkeypatch.setattr(merger.subprocess,"run",lambda *args,**kwargs:type("P",(),{"returncode":0})())
    refreshed=pr(isDraft=False,number=7,headRefOid="abc",createdAt="2020-01-01T00:00:00Z")
    monkeypatch.setattr(merger,"gh_json",lambda args:refreshed)
    seen=[]
    monkeypatch.setattr(merger,"merge",lambda repo,p,dry_run=False:seen.append(p) or {"merged":True})
    results=merger.cycle(False)
    assert seen==[refreshed]
    assert results[-1]["merged"] is True


def test_review_usage_limit_is_blocking_evidence(monkeypatch):
    import scripts.green_pr_merger as merger
    payload={"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":False},"nodes":[{"isResolved":False,"comments":{"pageInfo":{"hasNextPage":False},"nodes":[{"body":"You have reached your Codex usage limits for code reviews.","commit":{"oid":"head"}}]}}]}}}}}
    monkeypatch.setattr(merger,"gh_json",lambda args:payload)
    assert merger.blocking_review_findings("o/r",1,"head") is True


def test_repository_failure_does_not_block_other_repositories(monkeypatch):
    import scripts.green_pr_merger as merger
    good=pr(number=8,headRefOid="good",createdAt="2020-01-01T00:00:00Z")
    monkeypatch.setattr(merger,"PORTFOLIO_REPOS",("broken/repo","good/repo"))
    def fake_open(repo):
        if repo=="broken/repo": raise RuntimeError("transient GitHub failure")
        return [good]
    monkeypatch.setattr(merger,"open_prs",fake_open)
    monkeypatch.setattr(merger,"merge",lambda repo,p,dry_run=False:{"repository":repo,"pr":p["number"],"merged":True})
    results=merger.cycle(False)
    assert results[0]["decision"]=="REPOSITORY_QUERY_FAILED"
    assert results[1]["repository"]=="good/repo"
    assert results[1]["merged"] is True


def test_pr_failure_does_not_block_next_pr(monkeypatch):
    import scripts.green_pr_merger as merger
    bad=pr(number=1,headRefOid="bad",createdAt="2020-01-01T00:00:00Z")
    good=pr(number=2,headRefOid="good",createdAt="2020-01-01T00:00:00Z")
    monkeypatch.setattr(merger,"PORTFOLIO_REPOS",("owner/repo",))
    monkeypatch.setattr(merger,"open_prs",lambda repo:[bad,good])
    def fake_merge(repo,p,dry_run=False):
        if p["number"]==1: raise RuntimeError("one PR failed")
        return {"repository":repo,"pr":p["number"],"merged":True}
    monkeypatch.setattr(merger,"merge",fake_merge)
    results=merger.cycle(False)
    assert results[0]["decision"]=="PR_PROCESSING_FAILED"
    assert results[0]["pr"]==1
    assert results[1]["pr"]==2
    assert results[1]["merged"] is True


def test_resolved_blocking_review_thread_does_not_block(monkeypatch):
    import scripts.green_pr_merger as merger
    payload={"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":False},"nodes":[{"isResolved":True,"comments":{"pageInfo":{"hasNextPage":False},"nodes":[{"body":"P1 blocking regression","commit":{"oid":"head"}}]}}]}}}}}
    monkeypatch.setattr(merger,"gh_json",lambda args:payload)
    assert merger.blocking_review_findings("o/r",1,"head") is False


def test_unresolved_blocking_review_thread_blocks(monkeypatch):
    import scripts.green_pr_merger as merger
    payload={"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":False},"nodes":[{"isResolved":False,"comments":{"pageInfo":{"hasNextPage":False},"nodes":[{"body":"P1 blocking regression","commit":{"oid":"head"}}]}}]}}}}}
    monkeypatch.setattr(merger,"gh_json",lambda args:payload)
    assert merger.blocking_review_findings("o/r",1,"head") is True


def test_review_thread_resolution_unavailable_fails_closed(monkeypatch):
    import pytest
    import scripts.green_pr_merger as merger
    monkeypatch.setattr(merger,"gh_json",lambda args:{"data":{"repository":{"pullRequest":{}}}})
    with pytest.raises(RuntimeError,match="resolution state unavailable"):
        merger.blocking_review_findings("o/r",1,"head")


def test_review_reader_refuses_incomplete_graphql_pages(monkeypatch):
    """A GitHub GraphQL first:100 cap must not hide a blocking review."""
    import pytest
    import scripts.green_pr_merger as merger

    thread={"isResolved":False,"path":"src/safety.py","comments":{
        "nodes":[{"body":"P1 authorization regression","commit":{"oid":"head"}}]}}
    def check(review_nodes, *, review_more=False, comment_more=False):
        review={"nodes":review_nodes,"pageInfo":{"hasNextPage":review_more}}
        if comment_more:
            review_nodes[0]["comments"]["pageInfo"]={"hasNextPage":True}
        monkeypatch.setattr(merger,"gh_json",lambda _args:{
            "data":{"repository":{"pullRequest":{"reviewThreads":review}}}})
        with pytest.raises(RuntimeError,match="REVIEW_(THREADS|COMMENTS)_INCOMPLETE"):
            merger.review_threads("o/r",1)

    check([thread.copy()],review_more=True)
    check([thread.copy() for _ in range(100)])
    check([thread.copy()],comment_more=True)
    large={"isResolved":False,"comments":{"pageInfo":{"hasNextPage":False},"nodes":[{"body":"P1","commit":{"oid":"head"}}] * 100}}
    check([large])


def test_review_reader_rejects_malformed_comment_payload(monkeypatch):
    import pytest
    import scripts.green_pr_merger as merger

    monkeypatch.setattr(merger,"gh_json",lambda _args:{
        "data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":False},"nodes":[
            {"isResolved":False,"comments":{}}]}}}}})
    with pytest.raises(RuntimeError,match="REVIEW_COMMENTS_INCOMPLETE"):
        merger.review_threads("o/r",1)


def test_review_reader_rejects_missing_or_invalid_pagination_metadata(monkeypatch):
    """Missing pageInfo is not proof that all review findings were delivered."""
    import pytest
    import scripts.green_pr_merger as merger

    comment={"body":"P1 must not merge", "commit":{"oid":"current-head"}}
    payloads=[
        {"nodes":[]},
        {"pageInfo":{},"nodes":[]},
        {"pageInfo":{"hasNextPage":None},"nodes":[]},
        {"pageInfo":{"hasNextPage":"false"},"nodes":[]},
        {"pageInfo":{"hasNextPage":False},"nodes":[
            {"isResolved":False,"comments":{"nodes":[comment]}}]},
        {"pageInfo":{"hasNextPage":False},"nodes":[
            {"isResolved":False,"comments":{"pageInfo":{},"nodes":[comment]}}]},
        {"pageInfo":{"hasNextPage":False},"nodes":[
            {"isResolved":False,"comments":{"pageInfo":{"hasNextPage":"false"},
                                             "nodes":[comment]}}]},
    ]
    for review_data in payloads:
        monkeypatch.setattr(merger,"gh_json",lambda _args,data=review_data:{
            "data":{"repository":{"pullRequest":{"reviewThreads":data}}}})
        with pytest.raises(RuntimeError,match="REVIEW_(THREADS|COMMENTS)_INCOMPLETE"):
            merger.review_threads("o/r",1)

    # A genuinely complete empty review page remains valid (not a missing response).
    monkeypatch.setattr(merger,"gh_json",lambda _args:{
        "data":{"repository":{"pullRequest":{"reviewThreads":{
            "pageInfo":{"hasNextPage":False},"nodes":[]}}}}})
    assert merger.review_threads("o/r",1)==[]

def test_independent_exact_head_review_requires_clean_codex_receipt_and_resolved_sha(monkeypatch):
    import scripts.green_pr_merger as merger

    head = "a" * 40
    body = (
        "<!-- codex-review-receipt:v1 -->\n"
        "Codex Review: Didn't find any major issues.\n"
        "**Reviewed commit:** `aaaaaaaaaa`"
    )
    monkeypatch.setattr(merger, "gh_paginated", lambda _endpoint: [
        {"user": {"login": "chatgpt-codex-connector[bot]"}, "body": body,
         "created_at": "2026-11-16T14:00:00Z", "updated_at": "2026-11-16T14:00:00Z"}
    ])
    monkeypatch.setattr(merger, "gh_json", lambda _args: {"sha": head})
    assert merger.independent_exact_head_review("o/r", 1, head, "jweter", []) is True
    monkeypatch.setattr(merger, "gh_json", lambda _args: {"sha": "b" * 40})
    assert merger.independent_exact_head_review("o/r", 1, head, "jweter", []) is False


def test_stale_or_spoofed_codex_receipts_do_not_unlock_merge(monkeypatch):
    import scripts.green_pr_merger as merger

    head = "a" * 40
    body = (
        "Codex Review: Didn't find any major issues.\n"
        "**Reviewed commit:** `bbbbbbbbbb`"
    )
    comments = [{"user": {"login": "chatgpt-codex-connector[bot]"}, "body": body}]
    monkeypatch.setattr(merger, "gh_paginated", lambda _endpoint: comments)
    monkeypatch.setattr(merger, "gh_json", lambda _args: {"sha": "b" * 40})
    assert not merger.independent_exact_head_review("o/r", 1, head, "jweter", [])
    comments[0] = {
        "user": {"login": "jweter"},
        "body": body.replace("bbbbbbbbbb", "aaaaaaaaaa"),
    }
    assert not merger.independent_exact_head_review("o/r", 1, head, "jweter", [])


def test_only_independent_current_head_approval_counts(monkeypatch):
    import scripts.green_pr_merger as merger

    head = "c" * 40
    monkeypatch.setattr(merger, "gh_paginated", lambda _endpoint: [])
    accepted = [{"user": {"login": "reviewer"}, "commit_id": head, "state": "APPROVED",
                 "author_association": "COLLABORATOR", "submitted_at": "2026-11-16T13:00:00Z"}]
    assert merger.independent_exact_head_review("o/r", 1, head, "jweter", accepted)
    accepted[0]["author_association"] = "CONTRIBUTOR"
    assert not merger.independent_exact_head_review("o/r", 1, head, "jweter", accepted)
    accepted[0]["author_association"] = "COLLABORATOR"
    assert not merger.independent_exact_head_review("o/r", 1, head, "reviewer", accepted)
    accepted[0]["commit_id"] = "d" * 40
    assert not merger.independent_exact_head_review("o/r", 1, head, "jweter", accepted)
    accepted[0]["commit_id"] = head
    accepted[0]["state"] = "COMMENTED"
    assert not merger.independent_exact_head_review("o/r", 1, head, "jweter", accepted)


def test_quiet_period_without_independent_current_head_review_still_blocks(monkeypatch):
    import scripts.green_pr_merger as merger

    head = "a" * 40
    def gh_fake(args):
        if args[1].startswith("repos/o/r/commits/"):
            return {"commit": {"committer": {"date": "2020-01-01T00:00:00Z"}}}
        return {"user": {"login": "jweter"}}
    monkeypatch.setattr(merger, "gh_json", gh_fake)
    monkeypatch.setattr(merger, "gh_paginated", lambda _endpoint: [])
    assert not merger.review_settled("o/r", 1, head, "2020-01-01T00:00:00Z")


def test_clean_receipt_edited_by_repository_writer_is_not_independent_evidence(monkeypatch):
    import scripts.green_pr_merger as merger

    head = "a" * 40
    comment = {
        "user": {"login": "chatgpt-codex-connector[bot]"},
        "body": "Codex Review: Didn't find any major issues.\n**Reviewed commit:** `aaaaaaaaaa`",
        "created_at": "2026-11-16T14:00:00Z",
        "updated_at": "2026-11-16T14:00:02Z",
    }
    monkeypatch.setattr(merger, "gh_paginated", lambda _endpoint: [comment])
    monkeypatch.setattr(merger, "gh_json", lambda _args: {"sha": head})
    assert not merger.independent_exact_head_review("o/r", 1, head, "jweter", [])


def test_later_changes_requested_revokes_an_earlier_exact_head_approval(monkeypatch):
    import scripts.green_pr_merger as merger

    head = "a" * 40
    monkeypatch.setattr(merger, "gh_paginated", lambda _endpoint: [])
    who = {"login": "trusted-reviewer"}
    earlier = {"user": who, "author_association": "COLLABORATOR", "commit_id": head,
               "state": "APPROVED", "submitted_at": "2026-11-16T13:00:00Z"}
    later = {**earlier, "state": "CHANGES_REQUESTED", "submitted_at": "2026-11-16T14:00:00Z"}
    assert not merger.independent_exact_head_review("o/r", 1, head, "jweter", [earlier, later])
    assert not merger.independent_exact_head_review("o/r", 1, head, "jweter", [later, earlier])


def test_recent_valid_codex_receipt_needs_no_arbitrary_delay(monkeypatch):
    import scripts.green_pr_merger as merger

    head = "a" * 40
    created = (merger.datetime.now(merger.UTC) - __import__("datetime").timedelta(seconds=900)).isoformat()
    recent = (merger.datetime.now(merger.UTC) - __import__("datetime").timedelta(seconds=10)).isoformat()
    def gh_fake(args):
        if "/commits/" in args[-1]:
            return {"sha": head, "commit": {"committer": {"date": created}}}
        return {"user": {"login": "jweter"}}
    def paged(endpoint):
        if "issues/1/comments" in endpoint:
            return [{"user": {"login": "chatgpt-codex-connector[bot]"},
                     "body": "Codex Review: Didn't find any major issues.\n**Reviewed commit:** `aaaaaaaaaa`",
                     "created_at": recent, "updated_at": recent}]
        return []
    monkeypatch.setattr(merger, "gh_json", gh_fake)
    monkeypatch.setattr(merger, "gh_paginated", paged)
    assert merger.review_settled("o/r", 1, head, created) is True


def test_comment_only_review_does_not_clear_active_changes_request(monkeypatch):
    import scripts.green_pr_merger as merger

    head = "a" * 40
    monkeypatch.setattr(merger, "gh_paginated", lambda _endpoint: [])
    requesting = {
        "user": {"login": "reviewer1"}, "commit_id": head,
        "author_association": "COLLABORATOR", "state": "CHANGES_REQUESTED",
        "submitted_at": "2026-11-16T13:00:00Z",
    }
    commented = {**requesting, "state": "COMMENTED",
                 "submitted_at": "2026-11-16T14:00:00Z"}
    other_approval = {
        "user": {"login": "reviewer2"}, "commit_id": head,
        "author_association": "MEMBER", "state": "APPROVED",
        "submitted_at": "2026-11-16T14:10:00Z",
    }
    assert not merger.independent_exact_head_review(
        "o/r", 1, head, "jweter", [requesting, commented, other_approval]
    )
    assert not merger.independent_exact_head_review(
        "o/r", 1, head, "jweter", [other_approval, commented, requesting]
    )

    # Only an explicit new decision can supersede the active rejection.
    approved_later = {**requesting, "state": "APPROVED",
                      "submitted_at": "2026-11-16T14:20:00Z"}
    assert merger.independent_exact_head_review(
        "o/r", 1, head, "jweter", [requesting, commented, approved_later]
    )
    assert merger.independent_exact_head_review(
        "o/r", 1, head, "jweter", [approved_later, commented, requesting]
    )


def test_comment_only_review_preserves_a_prior_approval(monkeypatch):
    import scripts.green_pr_merger as merger

    head = "a" * 40
    monkeypatch.setattr(merger, "gh_paginated", lambda _endpoint: [])
    approved = {
        "user": {"login": "reviewer"}, "commit_id": head,
        "author_association": "COLLABORATOR", "state": "APPROVED",
        "submitted_at": "2026-11-16T13:00:00Z",
    }
    commented = {**approved, "state": "COMMENTED",
                 "submitted_at": "2026-11-16T14:00:00Z"}
    assert merger.independent_exact_head_review(
        "o/r", 1, head, "jweter", [approved, commented]
    )
    dismissed = {**approved, "state": "DISMISSED",
                 "submitted_at": "2026-11-16T14:20:00Z"}
    assert not merger.independent_exact_head_review(
        "o/r", 1, head, "jweter", [approved, commented, dismissed]
    )


def test_old_head_changes_request_blocks_clean_current_head_codex_receipt(monkeypatch):
    import scripts.green_pr_merger as merger

    head = "a" * 40
    old_head = "b" * 40
    bot = {
        "user": {"login": "chatgpt-codex-connector[bot]"},
        "body": "Codex Review: Didn't find any major issues.\n"
        "**Reviewed commit:** `aaaaaaaaaa`",
        "created_at": "2026-11-16T14:00:00Z",
        "updated_at": "2026-11-16T14:00:00Z",
    }
    monkeypatch.setattr(merger, "gh_paginated", lambda _endpoint: [bot])
    monkeypatch.setattr(merger, "gh_json", lambda _args: {"sha": head})
    requested = {
        "user": {"login": "collaborator"}, "author_association": "COLLABORATOR",
        "commit_id": old_head, "state": "CHANGES_REQUESTED",
        "submitted_at": "2026-11-16T13:00:00Z",
    }
    new_head_comment = {
        **requested, "commit_id": head, "state": "COMMENTED",
        "submitted_at": "2026-11-16T13:40:00Z",
    }
    assert not merger.independent_exact_head_review(
        "o/r", 1, head, "jweter", [requested, new_head_comment]
    )
    explicit_approval = {
        **requested, "commit_id": head, "state": "APPROVED",
        "submitted_at": "2026-11-16T14:20:00Z",
    }
    assert merger.independent_exact_head_review(
        "o/r", 1, head, "jweter",
        [new_head_comment, explicit_approval, requested],
    )


def test_prior_head_approval_does_not_satisfy_exact_head_gate(monkeypatch):
    import scripts.green_pr_merger as merger

    monkeypatch.setattr(merger, "gh_paginated", lambda _endpoint: [])
    old_approval = {
        "user": {"login": "reviewer"}, "author_association": "COLLABORATOR",
        "commit_id": "b" * 40, "state": "APPROVED",
        "submitted_at": "2026-11-16T13:00:00Z",
    }
    newer_comment = {
        **old_approval, "commit_id": "a" * 40, "state": "COMMENTED",
        "submitted_at": "2026-11-16T14:00:00Z",
    }
    assert not merger.independent_exact_head_review(
        "o/r", 1, "a" * 40, "jweter", [old_approval, newer_comment]
    )


def test_stacked_child_cannot_be_promoted_or_merged():
    for allow_draft in (False, True):
        result = decide(pr(baseRefName="chatgpt/parent"), allow_draft=allow_draft)
        assert not result.eligible
        assert result.reason == "BASE_NOT_MAIN"


def test_missing_base_identity_fails_closed():
    candidate = pr()
    del candidate["baseRefName"]
    assert decide(candidate).reason == "BASE_NOT_MAIN"


def test_merge_preserves_parent_branch_for_dependent_slices(monkeypatch):
    import scripts.green_pr_merger as merger

    candidate = pr(number=621, headRefOid="a" * 40, createdAt="2020-01-01T00:00:00Z")
    monkeypatch.setattr(merger, "blocking_review_findings", lambda *args: False)
    monkeypatch.setattr(merger, "review_settled", lambda *args: True)
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return type("Result", (), {"returncode": 0})()

    monkeypatch.setattr(merger.subprocess, "run", run)
    assert merger.merge("jweter/Project-Everward", candidate)["merged"]
    assert "--delete-branch" not in commands[0]
    assert commands[0][-2:] == ["--match-head-commit", "a" * 40]

def test_dispatched_preflight_recovers_missing_rollup_without_relaxing_gates(monkeypatch):
    import scripts.green_pr_merger as merger
    import copy

    head = "a" * 40
    repo = merger.ORCHESTRATOR_REPO
    candidate = pr(headRefOid=head, statusCheckRollup=[
        {"name": "test", "workflowName": "CI", "status": "COMPLETED", "conclusion": "SUCCESS"}
    ])
    workflow = {"id": 1, "name": "Preflight", "path": ".github/workflows/preflight.yml"}
    run = {"id": 2, "name": "Preflight", "path": workflow["path"], "workflow_id": 1,
           "head_sha": head, "run_attempt": 1, "status": "completed", "conclusion": "success"}
    job = {"name": "full-preflight", "workflow_name": "Preflight", "head_sha": head,
           "run_id": 2, "run_attempt": 1, "status": "completed", "conclusion": "success"}
    replies = [workflow, {"total_count": 1, "workflow_runs": [run]},
               {"total_count": 1, "jobs": [job]}]

    def observe(responses, value=candidate):
        pending = iter(responses)
        monkeypatch.setattr(merger, "gh_json", lambda args: next(pending))
        return merger.with_exact_preflight_evidence(repo, value)

    recovered = observe(replies)
    assert len(candidate["statusCheckRollup"]) == 1
    assert merger.decide(recovered, repository=repo).eligible
    assert not merger.decide(recovered, repository=repo, review_settled=False).eligible
    for index, key, invalid in (
        (0, "path", ".github/workflows/other.yml"),
        (1, "head_sha", "b" * 40), (1, "workflow_id", 9),
        (1, "conclusion", "failure"), (1, "status", "in_progress"),
        (2, "head_sha", "b" * 40), (2, "run_id", 3),
        (2, "run_attempt", 2), (2, "conclusion", "skipped"),
        (2, "status", "queued"), (2, "workflow_name", "Other"),
    ):
        broken = copy.deepcopy(replies)
        row = broken[index] if index == 0 else broken[index][("workflow_runs", "jobs")[index-1]][0]
        row[key] = invalid
        assert observe(broken) == candidate
    for index in (1, 2):
        broken = copy.deepcopy(replies)
        broken[index]["total_count"] = 2
        assert observe(broken) == candidate
    conflicting = {**candidate, "statusCheckRollup": [*candidate["statusCheckRollup"],
        {"name": "full-preflight", "workflowName": "Preflight", "status": "IN_PROGRESS"}]}
    assert observe([], conflicting) == conflicting
    assert observe([], {**candidate, "statusCheckRollup": []})["statusCheckRollup"] == []
    monkeypatch.setattr(merger, "gh_json", lambda args: (_ for _ in ()).throw(RuntimeError("offline")))
    assert merger.with_exact_preflight_evidence(repo, candidate) == candidate


def test_dispatched_preflight_is_consumed_by_real_merge_and_promotion_paths(monkeypatch):
    import scripts.green_pr_merger as merger

    candidate = pr(number=9, headRefOid="a" * 40, createdAt="2020-01-01T00:00:00Z",
                   statusCheckRollup=[{"name": "test", "status": "COMPLETED", "conclusion": "SUCCESS"}])
    calls = []
    def recover(repo, value):
        calls.append(repo)
        return {**value, "statusCheckRollup": [*value["statusCheckRollup"],
            {"name": "full-preflight", "workflowName": "Preflight",
             "status": "COMPLETED", "conclusion": "SUCCESS"}]}
    monkeypatch.setattr(merger, "with_exact_preflight_evidence", recover)
    monkeypatch.setattr(merger, "blocking_review_findings", lambda *args: False)
    monkeypatch.setattr(merger, "review_settled", lambda *args: True)
    repo = merger.ORCHESTRATOR_REPO
    assert merger.merge(repo, candidate, dry_run=True)["decision"] == "GREEN"
    assert merger.promote(repo, {**candidate, "isDraft": True}, dry_run=True)["decision"] == "GREEN"
    assert calls == [repo, repo]

def test_authenticated_summary_requires_bot_edits_exact_sha_and_later_reaction(monkeypatch):
    import copy
    import json
    import scripts.green_pr_merger as merger

    head = "a" * 40
    bot = {"login": "chatgpt-codex-connector[bot]", "node_id": "BOT_fixture", "type": "Bot"}
    created = "2020-01-01T00:00:00Z"
    edited = "2020-01-01T00:01:00Z"
    reacted = "2020-01-01T00:01:03Z"
    state = {"code_review": {"commit_sha": head, "status": "completed",
                             "has_any_findings": False, "has_unresolved_findings": False},
             "security_review": dict.fromkeys(
                 ("commit_sha", "status", "has_any_findings", "has_unresolved_findings"))}
    body = merger.CODEX_SUMMARY_MARKER + "\n<!-- codex-review-state:v1 " + json.dumps(state) + " -->"
    c = {"id": 12, "node_id": "IC_fixture", "body": body, "user": bot,
         "created_at": created, "updated_at": edited}
    actor = {"id": bot["node_id"]}
    node = {"id": c["node_id"], "databaseId": 12, "body": body, "author": actor,
            "editor": actor, "createdAt": created, "updatedAt": edited, "lastEditedAt": edited,
            "includesCreatedEdit": True, "userContentEdits": {"totalCount": 2,
                "pageInfo": {"hasNextPage": False}, "nodes": [
                    {"editedAt": edited, "editor": actor, "deletedAt": None},
                    {"editedAt": created, "editor": actor, "deletedAt": None}]}}
    reactions = [{"user": {**bot, "type": "User"}, "content": "+1", "created_at": reacted}]
    def check(comment=c, record=node, votes=reactions, expected=head, extra=()):
        monkeypatch.setattr(merger, "gh_paginated", lambda endpoint:
                            votes if "/reactions?" in endpoint else [comment, *extra])
        monkeypatch.setattr(merger, "gh_json", lambda args: {"data": {"node": record}})
        return merger.independent_exact_head_review("o/r", 1, expected, "owner", [])
    assert check()
    # Observed on a real exact-head review: REST and GraphQL updatedAt
    # were one second later than the bot's final content edit.
    metadata_updated = "2020-01-01T00:01:01Z"
    lagged_comment = {**c, "updated_at": metadata_updated}
    lagged_node = {**node, "updatedAt": metadata_updated}
    assert check(comment=lagged_comment, record=lagged_node)
    assert not check(comment=lagged_comment, record=node)
    assert not check(comment=c, record=lagged_node)
    assert not check(comment=lagged_comment, record=lagged_node,
                     votes=[{**reactions[0], "created_at": metadata_updated}])
    assert not check(comment=lagged_comment,
                     record={**lagged_node, "lastEditedAt": metadata_updated})
    assert not check(comment=lagged_comment,
                     record={**lagged_node, "lastEditedAt": created})
    foreign_edit = copy.deepcopy(lagged_node)
    foreign_edit["userContentEdits"]["nodes"][0]["editor"] = {"id": "foreign"}
    assert not check(comment=lagged_comment, record=foreign_edit)
    assert not check(expected="b" * 40)
    assert not check(votes=[])
    assert not check(votes=[{**reactions[0], "created_at": edited}])
    assert not check(votes=[{**reactions[0], "user": {**bot, "node_id": "foreign"}}])
    assert not check(extra=[c])
    for key, value in (("body", "tampered"), ("editor", {"id": "foreign"}),
                       ("lastEditedAt", reacted), ("includesCreatedEdit", False)):
        assert not check(record={**node, key: value})
    for key, value in (("totalCount", 3), ("pageInfo", {"hasNextPage": True})):
        bad = copy.deepcopy(node)
        bad["userContentEdits"][key] = value
        assert not check(record=bad)
    bad = copy.deepcopy(node)
    bad["userContentEdits"]["nodes"][1]["editor"] = {"id": "foreign"}
    assert not check(record=bad)
    bad = copy.deepcopy(node)
    bad["userContentEdits"]["nodes"][0]["deletedAt"] = edited
    assert not check(record=bad)
    for field, value in (("status", "running"), ("has_any_findings", True),
                         ("has_unresolved_findings", None)):
        changed = copy.deepcopy(state)
        changed["code_review"][field] = value
        changed_body = merger.CODEX_SUMMARY_MARKER + "\n<!-- codex-review-state:v1 " + json.dumps(changed) + " -->"
        assert not check(comment={**c, "body": changed_body}, record={**node, "body": changed_body})


def test_checkpoint_green_draft_never_auto_promotes(monkeypatch):
    import scripts.green_pr_merger as merger

    monkeypatch.setattr(merger, "blocking_review_findings", lambda *args: False)
    monkeypatch.setattr(merger, "review_settled", lambda *args: True)
    def forbidden(*args, **kwargs):
        raise AssertionError("checkpoint must not be promoted")
    monkeypatch.setattr(merger.subprocess, "run", forbidden)
    for prefix in merger.CHECKPOINT_BRANCH_PREFIXES:
        row = pr(isDraft=True, headRefName=prefix + "task-1", number=7,
                 headRefOid="a" * 40, createdAt="2020-01-01T00:00:00Z")
        assert merger.promote("owner/repo", row)["decision"] == "DRAFT_IMPLEMENTATION_INCOMPLETE"
        assert merger.decide({**row, "isDraft": False}).eligible
    assert merger.decide(pr(isDraft=True, headRefName=None), allow_draft=True).reason == "DRAFT_BRANCH_UNVERIFIED"


def test_material_commented_review_body_blocks_even_with_exact_head_clear_receipt(monkeypatch):
    import scripts.green_pr_merger as merger

    head = "a" * 40
    clean = {
        "user": {"login": "chatgpt-codex-connector[bot]"},
        "body": "Codex Review: Didn't find any major issues.\n**Reviewed commit:** `aaaaaaaaaa`",
        "created_at": "2026-11-16T14:00:00Z",
        "updated_at": "2026-11-16T14:00:00Z",
    }
    monkeypatch.setattr(merger, "gh_paginated", lambda _endpoint: [clean])
    monkeypatch.setattr(merger, "gh_json", lambda _args: {"sha": head})
    finding = {
        "user": {"login": "reviewer"}, "author_association": "COLLABORATOR",
        "state": "COMMENTED", "commit_id": head,
        "submitted_at": "2026-11-16T14:01:00Z",
        "body": "P1: incorrect authoritative fixed-step update; must fix before merge.",
    }
    assert not merger.independent_exact_head_review("o/r", 1, head, "jweter", [finding])
    # A missing head is not evidence that a material finding is obsolete.
    assert not merger.independent_exact_head_review(
        "o/r", 1, head, "jweter", [{**finding, "commit_id": None}]
    )


def test_informational_and_old_head_commented_review_bodies_allow_fresh_review(monkeypatch):
    import scripts.green_pr_merger as merger

    head = "a" * 40
    monkeypatch.setattr(merger, "gh_paginated", lambda _endpoint: [])
    approval = {
        "user": {"login": "reviewer"}, "author_association": "COLLABORATOR",
        "state": "APPROVED", "commit_id": head, "submitted_at": "2026-11-16T14:00:00Z",
    }
    info = {
        **approval, "state": "COMMENTED", "submitted_at": "2026-11-16T14:01:00Z",
        "body": "Informational: optional naming suggestion.",
    }
    previous_head = {**info, "commit_id": "b" * 40, "body": "P1: must fix."}
    assert merger.independent_exact_head_review(
        "o/r", 1, head, "jweter", [approval, info, previous_head]
    )
