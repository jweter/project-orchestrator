"""Q6a: proposed static backlog tags are advisory and backward compatible."""

import json
import random
from pathlib import Path

from project_orchestrator import iron_god_backlog as backlog
from project_orchestrator import iron_god_product_lane as lane_module

ROOT = Path(__file__).resolve().parents[1]
WORK_TYPES = {"BUILD", "FIX", "TEST", "REVIEW", "DECOMPOSE", "RECOVER", "RESEARCH", "SIMPLIFY"}


def test_proposed_backlog_has_work_type_metadata():
    raw = json.loads((ROOT / backlog.BACKLOG_PATH).read_text(encoding="utf-8"))
    proposed = [item for item in raw["items"] if item["status"] == "proposed"]
    assert proposed
    assert all(item.get("work_type") in WORK_TYPES for item in proposed)


def test_static_tags_do_not_change_eligibility_or_selection(tmp_path):
    items, rejected = backlog.load_backlog(ROOT)
    old_items = [{k: v for k, v in item.items() if k != "work_type"} for item in items]
    path = tmp_path / backlog.BACKLOG_PATH
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"schema_version": 1, "items": old_items}), encoding="utf-8")
    legacy_items, legacy_rejected = backlog.load_backlog(tmp_path)
    assert legacy_items == old_items
    assert not legacy_rejected
    assert not rejected

    state = {"schema_version": 1, "items": {}}
    for level in (1, 2):
        assert backlog.explain_candidates(items, state, max_level=level) == backlog.explain_candidates(
            legacy_items, state, max_level=level,
        )
        for repo in {item["repository"] for item in items}:
            tagged = backlog.next_item(items, state, repo, max_level=level)
            old = backlog.next_item(legacy_items, state, repo, max_level=level)
            assert (tagged or {}).get("id") == (old or {}).get("id")


def test_mixed_work_types_rotate_ready_repositories_across_restarts(tmp_path):
    # Exercise only the existing selector and durable fixture cursor/ledger.
    # Tags are advisory, not approval or capability evidence.
    repos = ["fixture/a", "fixture/b", "fixture/c"]

    def item(repo, suffix, kind, *, status="approved", level=1, depends_on=()):
        row = {
            "id": f"{repo}-{suffix}", "repository": repo, "status": status,
            "assignee": backlog.AGENT_ID, "level": level,
            "depends_on": list(depends_on), "interfaces": [f"{suffix}.py"],
        }
        if kind is not None:
            row["work_type"] = kind
        return row

    items = [
        item(repos[0], "proposed", "RECOVER", status="proposed"),
        item(repos[1], "high", "DECOMPOSE", level=5),
        item(repos[2], "waiting", "RESEARCH", depends_on=("absent",)),
        item(repos[0], "first", "BUILD"),
        item(repos[1], "first", "FIX"),
        item(repos[2], "first", "TEST"),
        item(repos[0], "second", "REVIEW"),
        item(repos[1], "second", None),
        item(repos[2], "second", "SIMPLIFY"),
    ]
    original = json.dumps(items, sort_keys=True)
    state_root = tmp_path / "state"
    picks = []
    for turn in range(6):
        # Reopen the actual persisted rotation and backlog on every turn.
        lane = lane_module.ProductLane(state_root)
        state = backlog.load_state(lane.root)
        ready = {
            repo: backlog.next_item(items, state, repo, max_level=1)
            for repo in repos
        }
        repo = lane_module.next_repository(
            lane, repos, {r for r, row in ready.items() if row is None},
            random.Random(17),
        )
        selected = ready[repo]
        assert selected is not None
        packet = f"fixture-packet-{turn}"
        backlog.record_item(lane.root, selected["id"], packet_id=packet, outcome="DISPATCHED")
        assert backlog.next_item(
            items, backlog.load_state(lane.root), repo, max_level=1,
        ) != selected
        backlog.record_item(lane.root, selected["id"], packet_id=packet, outcome="MERGED")
        lane_module._advance_cursor(lane, repo, packet)
        picks.append((repo, selected["id"], selected.get("work_type")))

    assert len({row[1] for row in picks}) == 6
    assert {row[0] for row in picks[:3]} == set(repos)
    assert [row[0] for row in picks[:3]] == [row[0] for row in picks[3:]]
    assert {row[2] for row in picks[:3]} == {"BUILD", "FIX", "TEST"}
    assert {row[2] for row in picks[3:]} == {"REVIEW", None, "SIMPLIFY"}
    lane = lane_module.ProductLane(state_root)
    state = backlog.load_state(lane.root)
    assert all(backlog.next_item(items, state, repo, max_level=1) is None for repo in repos)
    assert lane_module.next_repository(lane, repos, set(repos)) is None
    blocked = {row["id"]: row["reason"] for row in backlog.explain_candidates(items, state, max_level=1)}
    assert blocked[f"{repos[0]}-proposed"] == "NOT_APPROVED"
    assert blocked[f"{repos[1]}-high"] == "LEVEL_ABOVE_MEASURED_CAPABILITY"
    assert blocked[f"{repos[2]}-waiting"] == "WAITING_ON_DEPENDENCY"
    assert json.dumps(items, sort_keys=True) == original
