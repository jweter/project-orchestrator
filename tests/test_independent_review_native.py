"""Native reviewer evidence is observed, never submitted or used as merge authority."""
import hashlib
import json

import pytest

from scripts import independent_review_native as native

@pytest.fixture
def evidence(monkeypatch):
    patch = "patch"
    packet = {"repository":"jweter/project-orchestrator","pr":842,
              "base_sha":"a"*40,"head_sha":"b"*40,"author_login":"author",
              "patch":patch,"patch_sha256":hashlib.sha256(patch.encode()).hexdigest(),
              "changed_paths":["x.py"]}
    report = {k:packet[k] for k in ("repository","pr","base_sha","head_sha","patch_sha256")}
    report.update(reviewer_login="reviewer",reviewed_paths=["x.py"],findings=[],
                  tests=[{"command":"pytest","result":"passed","evidence":"fixture"}])
    digest = hashlib.sha256(json.dumps(report,sort_keys=True,separators=(",",":"),
                                       ensure_ascii=False).encode()).hexdigest()
    row = {"user":{"login":"reviewer"},"author_association":"COLLABORATOR",
           "id":1,"state":"APPROVED","commit_id":packet["head_sha"],
           "submitted_at":"2026-12-05T11:00:00Z",
           "body":"Iron God review report SHA256: "+digest}
    rows, threads = [row], []
    monkeypatch.setattr(native,"_identity",lambda *a:(packet["base_sha"],packet["head_sha"],packet["author_login"]))
    monkeypatch.setattr(native.green_pr_merger,"gh_paginated",lambda *a:rows)
    monkeypatch.setattr(native.green_pr_merger,"review_threads",lambda *a:threads)
    return packet,report,rows,threads

def test_matching_native_evidence_never_grants_merge(evidence):
    packet,report,_,_=evidence
    result=native.observe_native_review(packet,report)
    assert result["status"]=="NATIVE_REVIEW_EVIDENCE_MATCHED"
    assert result["reviewer_authenticated"]
    assert not result["merge_authorized"]

@pytest.mark.parametrize("field,value",[("commit_id","c"*40),("author_association","NONE"),
                                        ("body","unrelated approval"),("state","DISMISSED"),
                                        ("user",{"login":"someone-else"})])
def test_wrong_or_untrusted_native_review(evidence,field,value):
    p,r,rows,_=evidence
    rows[0][field]=value
    assert native.observe_native_review(p,r)["status"]=="NATIVE_REVIEW_NOT_QUALIFIED"

def test_later_changes_requested_blocks(evidence):
    p,r,rows,_=evidence
    rows.append({**rows[0],"id":2,"state":"CHANGES_REQUESTED"})
    assert native.observe_native_review(p,r)["status"]=="NATIVE_REVIEW_NOT_QUALIFIED"

def test_unresolved_thread_blocks(evidence):
    p,r,_,threads=evidence
    threads.append({"resolved":False})
    assert native.observe_native_review(p,r)["status"]=="NATIVE_REVIEW_NOT_QUALIFIED"

def test_report_changed_after_approval(evidence):
    p,r,_,_=evidence
    r["tests"][0]["evidence"]="different evidence"
    assert not native.observe_native_review(p,r)["reviewer_authenticated"]

def test_live_head_drift(evidence,monkeypatch):
    p,r,_,_=evidence
    snapshots=iter([(p["base_sha"],p["head_sha"],p["author_login"]),
                    (p["base_sha"],"c"*40,p["author_login"])])
    monkeypatch.setattr(native,"_identity",lambda *a:next(snapshots))
    with pytest.raises(ValueError,match="IDENTITY_CHANGED"):
        native.observe_native_review(p,r)
