import json
import sqlite3

import pytest

from project_orchestrator.iron_god_milestone_schema import MilestoneSchemaError, project_milestone
from project_orchestrator.local_first_state import LocalFirstState


def _prepare(tmp_path, evidence=None, *, status="PASSED"):
    store = LocalFirstState(tmp_path / "ledger.sqlite")
    context = {} if evidence is None else {"milestone_evidence_v1": evidence}
    store.prepare_acceptance(repository="jweter/VoiceStudio", milestone_id="M-1",
        accepted_base_sha="b"*40, accepted_sha="a"*40,
        verification_sha256="c"*64, product_reality=status, context_json=json.dumps(context))
    store.finish_prepared_acceptance(milestone_id="M-1", expected_sha="a"*40,
                                     expected_verification_sha256="c"*64)
    return store


def _evidence():
    return {"candidate_sha": "d"*40, "slice_ids": ["SL-1", "SL-2"],
            "product_reality_receipt_or_exemption": "e"*64}


def test_projection_preserves_metadata_after_reopen(tmp_path):
    store = _prepare(tmp_path, _evidence())
    before = store.snapshot()
    result = project_milestone(LocalFirstState(store.path), "M-1")
    assert result.metadata_complete
    assert result.candidate_sha == "d"*40
    assert result.accepted_sha == "a"*40
    assert result.parent_accepted_sha == "b"*40
    assert result.slice_ids == ("SL-1", "SL-2")
    assert result.protected_ref == "refs/iron-god/milestone/M-1"
    assert store.snapshot() == before


def test_legacy_intent_does_not_invent_provenance(tmp_path):
    store = _prepare(tmp_path)
    result = project_milestone(store, "M-1")
    assert not result.metadata_complete
    assert result.missing_fields == ("candidate_sha", "slice_ids", "product_reality_receipt_or_exemption")
    assert result.parent_accepted_sha == "b"*40


def test_legacy_without_intent_has_no_parent(tmp_path):
    store = LocalFirstState(tmp_path / "ledger.sqlite")
    store.record_accepted_milestone(repository="jweter/VoiceStudio", milestone_id="M-1",
        accepted_sha="a"*40, verification_sha256="c"*64, product_reality="NOT_REQUIRED")
    result = project_milestone(store, "M-1")
    assert result.parent_accepted_sha is None
    assert result.product_reality_receipt_or_exemption == "NOT_REQUIRED"
    assert not result.metadata_complete


@pytest.mark.parametrize("change", [
    {"candidate_sha": "0"*40}, {"slice_ids": []}, {"slice_ids": ["SL-1", "sl-1"]},
    {"slice_ids": ["../bad"]}, {"product_reality_receipt_or_exemption": "NOT_REQUIRED"},
    {"extra": "unknown"},
])
def test_malformed_context_cannot_establish_complete_metadata(tmp_path, change):
    store = _prepare(tmp_path, {**_evidence(), **change})
    with pytest.raises(MilestoneSchemaError, match="CONTEXT_INVALID"):
        project_milestone(store, "M-1")


@pytest.mark.parametrize("sql,code", [
    ("UPDATE acceptance_intents SET repository='jweter/Other'", "INTENT_CONFLICT"),
    ("UPDATE journal SET detail='wrong' WHERE event_type='MILESTONE_ACCEPTED'", "JOURNAL_CONFLICT"),
    ("UPDATE milestones SET accepted_at='2026-12-14T00:00:00'", "TIMESTAMP_INVALID"),
])
def test_conflicting_persistence_refused(tmp_path, sql, code):
    store = _prepare(tmp_path, _evidence())
    with sqlite3.connect(store.path) as db:
        db.execute(sql)
    with pytest.raises(MilestoneSchemaError, match=code):
        project_milestone(store, "M-1")
