from datetime import UTC, datetime, timedelta
import scripts.green_pr_merger as merger

def _iso(seconds_ago):
    return (datetime.now(UTC)-timedelta(seconds=seconds_ago)).isoformat().replace("+00:00","Z")

def test_exact_head_recent_review_keeps_merge_in_settlement_window(monkeypatch):
    created=_iso(600)
    def fake(args):
        if args[-1].endswith("/comments"):
            return [{"commit_id":"head","updated_at":_iso(60),"body":"reviewing"}]
        if args[-1].endswith("/reviews"):
            return []
        raise AssertionError(args)
    monkeypatch.setattr(merger,"gh_json",lambda args:{"commit":{"committer":{"date":created}}})
    monkeypatch.setattr(merger,"gh_paginated",lambda endpoint: fake(["api",endpoint]))
    assert merger.review_settled("o/r",1,"head",created) is False

def test_old_exact_head_review_allows_settlement(monkeypatch):
    head = "a" * 40
    created = _iso(900)

    def gh_fake(args):
        if args[-1].endswith("/pulls/1"):
            return {"user": {"login": "jweter"}}
        return {"commit": {"committer": {"date": created}}}

    def paged(endpoint):
        if endpoint.endswith("/pulls/1/comments"):
            return [{"commit_id": head, "updated_at": _iso(600), "body": "done"}]
        if endpoint.endswith("/pulls/1/reviews"):
            return [{
                "user": {"login": "reviewer"},
                "author_association": "COLLABORATOR",
                "state": "APPROVED",
                "commit_id": head,
                "submitted_at": _iso(550),
            }]
        return []

    monkeypatch.setattr(merger, "gh_json", gh_fake)
    monkeypatch.setattr(merger, "gh_paginated", paged)
    assert merger.review_settled("o/r", 1, head, created) is True


def test_stale_head_comment_does_not_delay_current_head(monkeypatch):
    head = "a" * 40
    created = _iso(900)

    def gh_fake(args):
        if args[-1].endswith("/pulls/1"):
            return {"user": {"login": "jweter"}}
        return {"commit": {"committer": {"date": created}}}

    def paged(endpoint):
        if endpoint.endswith("/pulls/1/comments"):
            return [{"commit_id": "old", "updated_at": _iso(10), "body": "late old-head finding"}]
        if endpoint.endswith("/pulls/1/reviews"):
            return [{
                "user": {"login": "reviewer"},
                "author_association": "COLLABORATOR",
                "state": "APPROVED",
                "commit_id": head,
                "submitted_at": _iso(550),
            }]
        return []

    monkeypatch.setattr(merger, "gh_json", gh_fake)
    monkeypatch.setattr(merger, "gh_paginated", paged)
    assert merger.review_settled("o/r", 1, head, created) is True


def test_decision_rejects_unsettled_review_even_when_ci_green():
    pr={"isDraft":False,"baseRefName":"main","author":{"login":"jweter"},"mergeStateStatus":"CLEAN",
        "reviewDecision":"","statusCheckRollup":[{"status":"COMPLETED","conclusion":"SUCCESS"}]}
    decision=merger.decide(pr,age_seconds=600,review_settled=False)
    assert not decision.eligible
    assert decision.reason=="REVIEW_SETTLE_WINDOW"


def test_new_head_restarts_settlement_clock_on_old_pr(monkeypatch):
    created=_iso(86400)
    head_time=_iso(30)
    monkeypatch.setattr(merger,"gh_json",lambda args:{"commit":{"committer":{"date":head_time}}})
    monkeypatch.setattr(merger,"gh_paginated",lambda endpoint:[])
    assert merger.review_settled("o/r",1,"new-head",created) is False

def test_paginated_review_activity_uses_late_page(monkeypatch):
    created=_iso(900)
    head_time=_iso(800)
    monkeypatch.setattr(merger,"gh_json",lambda args:{"commit":{"committer":{"date":head_time}}})
    def pages(endpoint):
        if endpoint.endswith("/comments"):
            return [{"commit_id":"head","updated_at":_iso(700)},{"commit_id":"head","updated_at":_iso(20)}]
        return []
    monkeypatch.setattr(merger,"gh_paginated",pages)
    assert merger.review_settled("o/r",1,"head",created) is False

def test_authenticated_exact_head_finding_can_start_repair_without_clean_approval(monkeypatch):
    head = "a"*40
    body = "P2 regression <!-- codex-code-review-finding:v1 -->"
    threads = [{"id": "T", "resolved": False, "path": "pkg/a.py",
                "comments": [{"commit": head, "body": body}]}]
    comment = {"commit_id": head, "path": "pkg/a.py", "body": body,
               "updated_at": _iso(600), "user": {"login": "chatgpt-codex-connector[bot]"}}
    monkeypatch.setattr(merger, "gh_paginated", lambda endpoint: [comment] if "/comments" in endpoint else [])
    assert merger.review_repair_ready("o/r", 1, head, threads)
    for changes in ({"commit_id": "b"*40},
                    {"user": {"login": "untrusted"}}, {"body": "P2 other"}, {"path": "pkg/b.py"}):
        monkeypatch.setattr(merger, "gh_paginated", lambda endpoint, changes=changes: [{**comment, **changes}] if "/comments" in endpoint else [])
        assert not merger.review_repair_ready("o/r", 1, head, threads)

def test_repair_does_not_wait_on_clock_but_authenticates_all_findings(monkeypatch):
    head = "a"*40
    body = "P2 regression <!-- codex-code-review-finding:v1 -->"
    first = {"commit_id": head, "path": "pkg/a.py", "body": body,
             "updated_at": _iso(600), "user": {"login": "chatgpt-codex-connector[bot]"}}
    threads = [{"id": "T", "resolved": False, "path": "pkg/a.py",
                "comments": [{"commit": head, "body": body}]}]
    comments = [first]
    reviews = []
    monkeypatch.setattr(merger, "gh_paginated", lambda endpoint: comments if "/comments" in endpoint else reviews)
    assert merger.review_repair_ready("o/r", 1, head, threads)
    comments.append({**first, "body": "follow-up", "updated_at": _iso(10)})
    assert merger.review_repair_ready("o/r", 1, head, threads)
    comments[-1]["commit_id"] = "b"*40
    assert merger.review_repair_ready("o/r", 1, head, threads)
    reviews.append({"commit_id": head, "submitted_at": _iso(10), "state": "COMMENTED"})
    assert merger.review_repair_ready("o/r", 1, head, threads)
    reviews[0]["submitted_at"] = _iso(600)
    assert merger.review_repair_ready("o/r", 1, head, threads)
    reviews[0]["state"] = "PENDING"
    assert not merger.review_repair_ready("o/r", 1, head, threads)
    reviews.clear()
    threads[0]["comments"].append({"commit": head, "body": "P2 unverified finding"})
    assert not merger.review_repair_ready("o/r", 1, head, threads)

def test_recent_completed_review_passes_but_pending_review_still_blocks(monkeypatch):
    head = "a" * 40
    created = _iso(10)
    reviews = [{"user": {"login": "reviewer"}, "author_association": "COLLABORATOR",
                "state": "APPROVED", "commit_id": head, "submitted_at": _iso(1)}]
    monkeypatch.setattr(merger, "gh_json", lambda args:
                        {"user": {"login": "jweter"}} if args[-1].endswith("/pulls/1")
                        else {"commit": {"committer": {"date": created}}})
    monkeypatch.setattr(merger, "gh_paginated", lambda endpoint: reviews if endpoint.endswith("/reviews") else [])
    assert merger.review_settled("o/r", 1, head, created)
    reviews.append({"state": "PENDING", "commit_id": head})
    assert not merger.review_settled("o/r", 1, head, created)
    reviews.pop()
    reviews[0]["commit_id"] = "b" * 40
    assert not merger.review_settled("o/r", 1, head, created)
