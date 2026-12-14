from dataclasses import replace

import pytest

from project_orchestrator import iron_god_accepted_publication_transport as transport
from project_orchestrator.iron_god_publication_job import PublicationJob

REPO = "jweter/project-orchestrator"
HEAD = "a"*40
BASE = "b"*40
BRANCH = "iron-god/publication/PUB-001"


def job(state="PUSHING"):
    return PublicationJob("PUB-001", REPO, "M-001", HEAD, None, BASE,
                          "receipt", None, ("test",), "one-approval", BRANCH, state)


class Fixture:
    def __init__(self, monkeypatch, tmp_path):
        self.heads = {"main": BASE}
        self.rows = []
        self.writes = []
        self.authorized = True
        self.pin = HEAD
        self.origin = f"https://github.com/{REPO}.git"
        monkeypatch.setattr(transport, "remote_head", lambda clone, branch: self.heads.get(branch))
        monkeypatch.setattr(transport, "_run", self.run)
        self.adapter = transport.AcceptedPublicationTransport(
            tmp_path, authority=lambda job, action: self.authorized, api=lambda args: [self.rows])

    def run(self, *args):
        if args[0] == "git":
            op = args[3]
            if op == "remote":
                return self.origin
            if op == "rev-parse":
                return self.pin
            if op == "merge-base":
                return ""
            assert op == "push" and args[4] == f"--force-with-lease=refs/heads/{BRANCH}:"
            assert BRANCH not in self.heads
            self.heads[BRANCH] = HEAD
        else:
            assert args[:3] == ("gh", "pr", "create") and "--draft" in args
            self.rows.append({"number": 12, "html_url": f"https://github.com/{REPO}/pull/12",
                "state": "open", "draft": True,
                "head": {"repo": {"full_name": REPO}, "ref": BRANCH, "sha": HEAD},
                "base": {"repo": {"full_name": REPO}, "ref": "main", "sha": BASE}})
        self.writes.append(args)
        return ""


def test_idempotent_branch_and_draft(monkeypatch, tmp_path):
    f = Fixture(monkeypatch, tmp_path)
    assert f.adapter.push_branch(job()).ok
    assert f.adapter.push_branch(job()).ok
    assert f.adapter.open_pull_request(job("BRANCH_PUBLISHED")).pr_number == 12
    assert f.adapter.open_pull_request(job("BRANCH_PUBLISHED")).ok
    assert len(f.writes) == 2


@pytest.mark.parametrize("fault", ["authority", "pin", "base", "origin", "branch", "state", "scope"])
def test_invalid_authority_never_writes(monkeypatch, tmp_path, fault):
    f = Fixture(monkeypatch, tmp_path)
    j = job()
    if fault == "authority":
        f.authorized = False
    elif fault == "pin":
        f.pin = BASE
    elif fault == "base":
        f.heads["main"] = HEAD
    elif fault == "origin":
        f.origin += "\nhttps://github.com/other/repo"
    elif fault == "branch":
        f.heads[BRANCH] = BASE
    elif fault == "state":
        j = replace(j, current_state="READY_TO_PUBLISH")
    elif fault == "scope":
        j = replace(j, publication_branch="main")
    assert not f.adapter.push_branch(j).ok
    assert f.writes == []


def test_existing_ready_pr_is_not_silently_adopted(monkeypatch, tmp_path):
    f = Fixture(monkeypatch, tmp_path)
    assert f.adapter.push_branch(job()).ok
    assert f.adapter.open_pull_request(job("BRANCH_PUBLISHED")).ok
    f.rows[0]["draft"] = False
    assert not f.adapter.open_pull_request(job("BRANCH_PUBLISHED")).ok
    assert len(f.writes) == 2


def test_unverified_pr_is_not_success(monkeypatch, tmp_path):
    f = Fixture(monkeypatch, tmp_path)
    f.heads[BRANCH] = HEAD
    monkeypatch.setattr(transport, "_run", lambda *args: "" if args[0] == "gh" else f.run(*args))
    assert not f.adapter.open_pull_request(job("BRANCH_PUBLISHED")).ok
