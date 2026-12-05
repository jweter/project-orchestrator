import copy
import json

import pytest

from project_orchestrator import iron_god_portfolio_merger as pm
from project_orchestrator.native_stack_merge import merge_verified

REPO = "jweter/Project-Everward"
HEAD = "a" * 40
BASE = "b" * 40
MERGED = "c" * 40
UID = "c465ccae-a140-4f65-b6aa-b0d3ff02c05f"


def ref(name, sha):
    return {"ref": name, "sha": sha, "repo": {"id": 123}}


class Api:
    def __init__(self):
        self.pull = {"number": 7, "state": "open", "draft": False, "merged": False,
                     "auto_merge": None, "head": ref("child", HEAD), "base": ref("main", BASE),
                     "stack": {"number": 3, "id": 5, "position": 2, "size": 3,
                               "base": {"ref": "main", "sha": BASE}}}
        self.inventory = {"number": 3, "id": 5, "open": True, "base": {"ref": "main"},
                          "pull_requests": [
                              {"number": 6, "state": "closed", "merged_at": "2026-12-01",
                               "head": ref("parent", "d" * 40), "base": ref("main", "e" * 40)},
                              {"number": 7, "state": "open", "draft": False, "merged_at": None,
                               "head": ref("child", HEAD), "base": ref("main", BASE)},
                              {"number": 8, "state": "open", "draft": True, "merged_at": None,
                               "head": ref("grandchild", "f" * 40), "base": ref("child", HEAD)},
                          ]}
        self.rules = [{"type": "required_status_checks"}]
        self.pending = {"status": "pending", "details": {"uuid": UID,
                        "expected_head_sha": HEAD, "merge_method": "squash",
                        "merge_action": "direct_merge", "bypass_rules": False}}
        self.result = {"status": "merged", "details": {"sha": MERGED}}
        self.calls = []
        self.writes = []
        self.reads = 0
        self.drift = False
        self.merged = False
        self.never_complete = False
        self.fail_write = False

    def __call__(self, command):
        self.calls.append(command)
        assert command[:3] == ["api", "-H", "X-GitHub-Api-Version: 2026-03-10"]
        path = command[3]
        if path.endswith("/merge-async"):
            self.writes.append(command)
            if self.fail_write:
                raise RuntimeError("connection lost after submission")
            return json.dumps(self.pending)
        if path.endswith("/merge-async/" + UID):
            if self.never_complete:
                return json.dumps(self.pending)
            self.merged = True
            return json.dumps(self.result)
        if path.endswith("/pulls/7"):
            self.reads += 1
            value = copy.deepcopy(self.pull)
            if self.merged:
                value.update(state="closed", merged=True, merge_commit_sha=MERGED)
            return json.dumps(value)
        if path.endswith("/stacks/3"):
            value = copy.deepcopy(self.inventory)
            if self.drift and self.reads >= 2:
                value["pull_requests"][2]["head"]["sha"] = "1" * 40
            return json.dumps(value)
        if path.endswith("/rules/branches/main"):
            return json.dumps(self.rules)
        raise AssertionError(path)


def execute(api, guard=lambda: None, ordinary=lambda: pytest.fail("legacy merge called")):
    merge_verified(api, REPO, 7, HEAD, BASE, guard, ordinary_merge=ordinary, sleep=lambda _: None)


def test_native_frontier_requests_exact_head_once_and_verifies_result():
    api = Api()
    execute(api)
    assert len(api.writes) == 1
    write = api.writes[0]
    assert write[4:] == ["-X", "PUT", "-f", "sha=" + HEAD, "-f", "merge_method=squash",
                        "-f", "merge_action=direct_merge", "-F", "bypass_rules=false"]
    assert api.merged
    assert api.reads == 3


def test_nonstack_preserves_existing_merge_transport():
    api = Api()
    api.pull["stack"] = None
    calls = []
    execute(api, ordinary=lambda: calls.append("ordinary"))
    assert calls == ["ordinary"] and not api.writes


@pytest.mark.parametrize("kind", ["open_parent", "closed_unmerged", "draft", "fork",
                                 "wrong_base", "wrong_head", "missing_member",
                                 "duplicate", "wrong_position", "queue", "drift",
                                 "auto_merge", "unknown_stack"])
def test_invalid_or_unsafe_stack_is_blocked_before_write(kind):
    api = Api()
    if kind == "open_parent":
        api.inventory["pull_requests"][0].update(state="open", merged_at=None)
    elif kind == "closed_unmerged":
        api.inventory["pull_requests"][0]["merged_at"] = None
    elif kind == "draft":
        api.pull["draft"] = True
    elif kind == "fork":
        api.pull["head"]["repo"]["id"] = 44
    elif kind == "wrong_base":
        api.pull["base"]["sha"] = "0" * 40
    elif kind == "wrong_head":
        api.pull["head"]["sha"] = "0" * 40
    elif kind == "missing_member":
        api.inventory["pull_requests"].pop()
    elif kind == "duplicate":
        api.inventory["pull_requests"][2]["number"] = 7
    elif kind == "wrong_position":
        api.pull["stack"]["position"] = 3
    elif kind == "queue":
        api.rules.append({"type": "merge_queue"})
    elif kind == "drift":
        api.drift = True
    elif kind == "auto_merge":
        api.pull["auto_merge"] = {}
    else:
        api.pull["stack"] = []
    with pytest.raises(RuntimeError, match="STACK_MERGE_BLOCKED"):
        execute(api)
    assert not api.writes


def test_guard_revocation_between_reads_blocks_write():
    api = Api()
    grants = iter([None, "OWNER_VETO"])
    with pytest.raises(RuntimeError, match="OWNER_VETO"):
        execute(api, guard=lambda: next(grants))
    assert not api.writes


def test_no_guard_never_authorizes_native_merge():
    api = Api()
    with pytest.raises(RuntimeError, match="OWNER_VETO_OR_MISSING"):
        execute(api, guard=None)
    assert not api.writes


def test_pending_and_lost_response_never_resubmit():
    api = Api()
    api.never_complete = True
    with pytest.raises(RuntimeError, match="STACK_MERGE_PENDING:" + UID):
        execute(api)
    assert len(api.writes) == 1
    api = Api()
    api.fail_write = True
    with pytest.raises(RuntimeError, match="connection lost"):
        execute(api)
    assert len(api.writes) == 1


@pytest.mark.parametrize("field,value", [
    ("expected_head_sha", "0" * 40), ("merge_method", "rebase"),
    ("merge_action", "merge_queue"), ("bypass_rules", True), ("uuid", "../unsafe"),
])
def test_wrong_request_receipt_stops_polling(field, value):
    api = Api()
    api.pending["details"][field] = value
    with pytest.raises(RuntimeError, match="STACK_MERGE_BLOCKED"):
        execute(api)
    assert len(api.writes) == 1
    assert not any(call[3].endswith("/" + UID) for call in api.calls)


def test_merged_receipt_must_match_actual_pr_commit():
    api = Api()
    api.result["details"]["sha"] = "0" * 40
    with pytest.raises(RuntimeError, match="MERGE_NOT_INDEPENDENTLY_CONFIRMED"):
        execute(api)
    assert len(api.writes) == 1


def test_port_integration_uses_existing_guard_and_rejects_other_repositories(monkeypatch):
    api = Api()
    port = pm.GhPort()
    monkeypatch.setattr(port, "_gh", api)
    # Avoid real wait in the integration test.
    import project_orchestrator.native_stack_merge as transport
    monkeypatch.setattr(pm, "merge_verified_transport",
                        lambda *a, **kw: transport.merge_verified(*a, **kw, sleep=lambda _: None))
    port.merge_verified(REPO, 7, HEAD, BASE, lambda: None)
    assert len(api.writes) == 1
    with pytest.raises(RuntimeError, match="REPOSITORY_OUTSIDE_PORTFOLIO"):
        port.merge_verified("other/repo", 7, HEAD, BASE, lambda: None)


def test_submission_intent_is_written_before_network_and_can_block_it():
    api = Api()
    calls = []
    def intent():
        assert not api.writes
        calls.append("intent")
        raise RuntimeError("prior request")
    with pytest.raises(RuntimeError, match="prior request"):
        merge_verified(api, REPO, 7, HEAD, BASE, lambda: None,
                       ordinary_merge=lambda: None, before_submit=intent,
                       sleep=lambda _: None)
    assert calls == ["intent"] and not api.writes
