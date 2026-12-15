"""Q6a: proposed static backlog tags are advisory and backward compatible."""

import json
from pathlib import Path

from project_orchestrator import iron_god_backlog as backlog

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
