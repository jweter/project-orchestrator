#!/usr/bin/env python3
"""Validate a machine-readable project capability graph without inventing direction."""
from __future__ import annotations
import argparse,json,sys
from pathlib import Path

STATES={"PLANNED","IN_PROGRESS","BLOCKED","IMPLEMENTED_UNVERIFIED","VERIFIED_COMPLETE"}

def validate(payload: dict) -> dict:
    """Validate shape before traversal; structural failures stop later stages.

    Report all per-capability defects when IDs are safe, but do not traverse
    an invalid graph or select work from it. Refusals expose no eligible work.
    """
    issues = []

    def refused():
        return {"schema_version": 1, "status": "DIRECTION_REQUIRED",
                "issues": issues, "eligible": [], "remaining": [], "selected": None}

    def nonempty(value):
        return isinstance(value, str) and bool(value.strip())

    if not isinstance(payload, dict):
        issues.append({"code": "INVALID_GRAPH"})
        return refused()
    caps = payload.get("capabilities")
    if not isinstance(caps, list) or not caps:
        issues.append({"code": "CAPABILITIES_REQUIRED"})
        return refused()
    ids = [c.get("id") for c in caps if isinstance(c, dict)]
    if len(ids) != len(caps) or not all(nonempty(x) for x in ids) or len(set(ids)) != len(ids):
        issues.append({"code": "INVALID_CAPABILITY_IDS"})
        return refused()
    known = set(ids)
    graph = {}
    for c in caps:
        cid = c["id"]
        if not nonempty(c.get("capability")):
            issues.append({"code": "CAPABILITY_DESCRIPTION_REQUIRED", "capability": cid})
        state = c.get("state")
        if not isinstance(state, str) or state not in STATES:
            issues.append({"code": "INVALID_STATE", "capability": cid})
        evidence = c.get("completion_evidence")
        if not isinstance(evidence, list) or not evidence or not all(nonempty(x) for x in evidence):
            issues.append({"code": "COMPLETION_EVIDENCE_REQUIRED", "capability": cid})
        deps = c.get("depends_on", [])
        if not isinstance(deps, list) or not all(nonempty(d) and d in known for d in deps):
            issues.append({"code": "UNKNOWN_DEPENDENCY", "capability": cid})
        elif len(set(deps)) != len(deps):
            issues.append({"code": "DUPLICATE_DEPENDENCY", "capability": cid})
        elif cid in deps:
            issues.append({"code": "SELF_DEPENDENCY", "capability": cid})
        else:
            graph[cid] = deps
        if state == "VERIFIED_COMPLETE" and not c.get("verification"):
            issues.append({"code": "VERIFICATION_REQUIRED", "capability": cid})
    if issues:
        return refused()

    # Iterative topological traversal avoids recursion-depth failures on
    # long valid roadmaps. Every edge is visited once.
    from collections import deque

    successors = {cid: [] for cid in ids}
    indegree = {cid: len(graph[cid]) for cid in ids}
    for cid, deps in graph.items():
        for dep in deps:
            successors[dep].append(cid)
    ready = deque(cid for cid in ids if indegree[cid] == 0)
    visited = 0
    while ready:
        cid = ready.popleft()
        visited += 1
        for child in successors[cid]:
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
    if visited != len(ids):
        issues.append({"code": "DEPENDENCY_CYCLE"})
        return refused()

    complete = {c["id"] for c in caps if c["state"] == "VERIFIED_COMPLETE"}
    remaining = [cid for cid in ids if cid not in complete]
    eligible = [c["id"] for c in caps if c["id"] not in complete
                and c["state"] not in {"BLOCKED", "IMPLEMENTED_UNVERIFIED"}
                and all(d in complete for d in graph[c["id"]])]
    roadmap = payload.get("roadmap")
    selected = None
    if remaining:
        if not isinstance(roadmap, list) or not roadmap:
            issues.append({"code": "ROADMAP_REQUIRED_FOR_REMAINING_WORK"})
        elif not all(nonempty(x) for x in roadmap):
            issues.append({"code": "ROADMAP_INVALID_CAPABILITY"})
        else:
            seen = set()
            duplicates = set()
            for cid in roadmap:
                if cid in seen:
                    duplicates.add(cid)
                seen.add(cid)
            unknown = [x for x in roadmap if x not in known]
            stale = [x for x in roadmap if x in complete]
            omitted = [x for x in remaining if x not in seen]
            if unknown:
                issues.append({"code": "ROADMAP_UNKNOWN_CAPABILITY", "capabilities": unknown})
            if duplicates:
                issues.append({"code": "ROADMAP_DUPLICATE_CAPABILITY", "capabilities": sorted(duplicates)})
            if stale:
                issues.append({"code": "ROADMAP_STALE_COMPLETE", "capabilities": stale})
            if omitted:
                issues.append({"code": "ROADMAP_OMITS_REMAINING", "capabilities": omitted})
            if not issues:
                eligible_set = set(eligible)
                selected = next((x for x in roadmap if x in eligible_set), None)
                if eligible and selected is None:
                    issues.append({"code": "ROADMAP_HAS_NO_ELIGIBLE_PRIORITY", "eligible": eligible})
    if issues:
        return refused()
    status = "COMPLETE" if not remaining else ("READY" if eligible else "BLOCKED")
    return {"schema_version": 1, "status": status, "issues": issues,
            "eligible": eligible, "remaining": remaining, "selected": selected}

def main()->int:
    p=argparse.ArgumentParser();p.add_argument("graph",type=Path);a=p.parse_args()
    try: data=json.loads(a.graph.read_text(encoding="utf-8"));report=validate(data)
    except (OSError,UnicodeError,json.JSONDecodeError) as e: report={"schema_version":1,"status":"DIRECTION_REQUIRED","issues":[{"code":"GRAPH_UNAVAILABLE","detail":str(e)}],"eligible":[],"remaining":[],"selected":None}
    print(json.dumps(report,indent=2,sort_keys=True));return 0 if report["status"] in {"READY","COMPLETE","BLOCKED"} else 1
if __name__=="__main__":sys.exit(main())
