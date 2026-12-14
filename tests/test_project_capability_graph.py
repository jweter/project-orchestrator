import json
import random
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.project_capability_graph import validate

def cap(id,state="PLANNED",deps=None,evidence=None,verification=None):
    x={"id":id,"capability":f"Capability {id}","state":state,"depends_on":deps or [],"completion_evidence":evidence or ["passing acceptance test"]}
    if verification is not None:x["verification"]=verification
    return x

def test_selects_only_dependency_ready_remaining_work():
    r=validate({"capabilities":[cap("C1","VERIFIED_COMPLETE",verification={"test":"green"}),cap("C2",deps=["C1"]),cap("C3",deps=["C2"])],"roadmap":["C2","C3"]})
    assert r["status"]=="READY"
    assert r["eligible"]==["C2"]
    assert r["remaining"]==["C2","C3"]

def test_verified_complete_requires_evidence_of_verification():
    r=validate({"capabilities":[cap("C1","VERIFIED_COMPLETE")]})
    assert r["status"]=="DIRECTION_REQUIRED"
    assert any(i["code"]=="VERIFICATION_REQUIRED" for i in r["issues"])

def test_unknown_dependency_fails_closed():
    r=validate({"capabilities":[cap("C1",deps=["C404"])],"roadmap":["C1"]})
    assert r["status"]=="DIRECTION_REQUIRED"
    assert any(i["code"]=="UNKNOWN_DEPENDENCY" for i in r["issues"])

def test_dependency_cycle_fails_closed():
    r=validate({"capabilities":[cap("C1",deps=["C2"]),cap("C2",deps=["C1"])],"roadmap":["C1","C2"]})
    assert r["status"]=="DIRECTION_REQUIRED"
    assert any(i["code"]=="DEPENDENCY_CYCLE" for i in r["issues"])

def test_all_verified_is_complete():
    r=validate({"capabilities":[cap("C1","VERIFIED_COMPLETE",verification={"pr":12})]})
    assert r["status"]=="COMPLETE"
    assert r["remaining"]==[]

def test_roadmap_selects_first_dependency_eligible_capability():
    r=validate({"capabilities":[cap("C1"),cap("C2")],"roadmap":["C2","C1"]})
    assert r["status"]=="READY"
    assert r["selected"]=="C2"

def test_roadmap_cannot_skip_remaining_capability():
    r=validate({"capabilities":[cap("C1"),cap("C2")],"roadmap":["C1"]})
    assert r["status"]=="DIRECTION_REQUIRED"
    assert any(i["code"]=="ROADMAP_OMITS_REMAINING" for i in r["issues"])

def test_empty_roadmap_with_remaining_work_requests_direction():
    r=validate({"capabilities":[cap("C1")],"roadmap":[]})
    assert r["status"]=="DIRECTION_REQUIRED"
    assert any(i["code"]=="ROADMAP_REQUIRED_FOR_REMAINING_WORK" for i in r["issues"])

def test_roadmap_cannot_keep_verified_complete_work():
    r=validate({"capabilities":[cap("C1","VERIFIED_COMPLETE",verification={"test":"green"}),cap("C2")],"roadmap":["C1","C2"]})
    assert r["status"]=="DIRECTION_REQUIRED"
    assert any(i["code"]=="ROADMAP_STALE_COMPLETE" for i in r["issues"])

def payload(caps, roadmap):
    return {"capabilities": caps, "roadmap": roadmap}


@pytest.mark.parametrize("graph,code", [
    ([], "INVALID_GRAPH"),
    ({}, "CAPABILITIES_REQUIRED"),
    (payload([cap("A"), cap("A")], ["A"]), "INVALID_CAPABILITY_IDS"),
    (payload([{**cap("A"), "capability": None}], ["A"]), "CAPABILITY_DESCRIPTION_REQUIRED"),
    (payload([cap("A", state=[])], ["A"]), "INVALID_STATE"),
    (payload([{**cap("A"), "completion_evidence": [None]}], ["A"]), "COMPLETION_EVIDENCE_REQUIRED"),
    (payload([cap("A", deps=["B"])], ["A"]), "UNKNOWN_DEPENDENCY"),
    (payload([cap("A", deps=["B", "B"]), cap("B")], ["A", "B"]), "DUPLICATE_DEPENDENCY"),
    (payload([cap("A", deps=["A"])], ["A"]), "SELF_DEPENDENCY"),
    (payload([cap("A", state="VERIFIED_COMPLETE")], []), "VERIFICATION_REQUIRED"),
    (payload([cap("A", deps=["B"]), cap("B", deps=["A"])], ["A", "B"]), "DEPENDENCY_CYCLE"),
    (payload([cap("A")], []), "ROADMAP_REQUIRED_FOR_REMAINING_WORK"),
    (payload([cap("A")], [{}]), "ROADMAP_INVALID_CAPABILITY"),
    (payload([cap("A")], ["A", "Z"]), "ROADMAP_UNKNOWN_CAPABILITY"),
    (payload([cap("A")], ["A", "A"]), "ROADMAP_DUPLICATE_CAPABILITY"),
    (payload([cap("A", state="VERIFIED_COMPLETE", verification="receipt"), cap("B")],
             ["A", "B"]), "ROADMAP_STALE_COMPLETE"),
    (payload([cap("A"), cap("B")], ["A"]), "ROADMAP_OMITS_REMAINING"),
])
def test_direct_refusal_contract(graph, code):
    result = validate(graph)
    assert result["status"] == "DIRECTION_REQUIRED"
    assert code in {issue["code"] for issue in result["issues"]}
    assert result["eligible"] == result["remaining"] == []
    assert result["selected"] is None


def test_invalid_structure_stops_before_cycle_and_roadmap_selection():
    graph = payload([cap("A", deps=["B"]), cap("B", deps=["A"]),
                     {**cap("C"), "state": [], "capability": None}], [])
    result = validate(graph)
    assert {issue["code"] for issue in result["issues"]} == {
        "INVALID_STATE", "CAPABILITY_DESCRIPTION_REQUIRED"
    }
    assert result["selected"] is None


@pytest.mark.parametrize("edges", [
    {"A": ["B"], "B": ["A"]},
    {"A": ["B"], "B": ["C"], "C": ["A"]},
    {"A": ["B"], "B": ["A"], **{f"N{i}": [f"N{i-1}"] if i else [] for i in range(2000)}},
])
def test_cycle_shapes(edges):
    result = validate(payload([cap(cid, deps=deps) for cid, deps in edges.items()], list(edges)))
    assert result["issues"] == [{"code": "DEPENDENCY_CYCLE"}]


def test_diamond_is_not_cycle():
    graph = payload([cap("A"), cap("B", deps=["A"]), cap("C", deps=["A"]),
                     cap("D", deps=["B", "C"])], ["D", "C", "B", "A"])
    assert validate(graph)["selected"] == "A"


def test_fifty_thousand_nodes_without_recursion():
    count = 50_000
    ids = [f"N{i}" for i in range(count)]
    caps = [cap(cid, deps=[ids[i-1]] if i else []) for i, cid in enumerate(ids)]
    result = validate(payload(caps[::-1], ids))
    assert result["status"] == "READY"
    assert result["eligible"] == ["N0"]
    assert result["selected"] == "N0"
    assert len(result["remaining"]) == count


def test_generated_valid_graphs_match_independent_selection_oracle():
    rng = random.Random(604)
    for _ in range(200):
        ids = [f"C{i}" for i in range(rng.randrange(1, 30))]
        caps = []
        for i, cid in enumerate(ids):
            state = rng.choice(["PLANNED", "IN_PROGRESS", "BLOCKED",
                                "IMPLEMENTED_UNVERIFIED", "VERIFIED_COMPLETE"])
            deps = [prev for prev in ids[:i] if rng.random() < 0.15]
            caps.append(cap(cid, state=state, deps=deps,
                            verification="receipt" if state == "VERIFIED_COMPLETE" else None))
        rng.shuffle(caps)
        complete = {c["id"] for c in caps if c["state"] == "VERIFIED_COMPLETE"}
        remaining = [c["id"] for c in caps if c["id"] not in complete]
        roadmap = remaining.copy()
        rng.shuffle(roadmap)
        eligible = [c["id"] for c in caps if c["id"] not in complete
                    and c["state"] in {"PLANNED", "IN_PROGRESS"}
                    and set(c["depends_on"]) <= complete]
        result = validate(payload(caps, roadmap))
        assert result["remaining"] == remaining
        assert result["eligible"] == eligible
        assert result["selected"] == next((cid for cid in roadmap if cid in eligible), None)
        assert result["status"] == ("COMPLETE" if not remaining else "READY" if eligible else "BLOCKED")


@pytest.mark.parametrize("contents,code", [
    (b"[]", "INVALID_GRAPH"),
    (b"{", "GRAPH_UNAVAILABLE"),
    (b"\xff", "GRAPH_UNAVAILABLE"),
    (None, "GRAPH_UNAVAILABLE"),
])
def test_cli_fail_closed(tmp_path, contents, code):
    graph_path = tmp_path / "graph.json"
    if contents is not None:
        graph_path.write_bytes(contents)
    script = Path(__file__).resolve().parents[1] / "scripts" / "project_capability_graph.py"
    result = subprocess.run([sys.executable, str(script), str(graph_path)],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report["issues"][0]["code"] == code
    assert report["status"] == "DIRECTION_REQUIRED"
    assert report["selected"] is None
