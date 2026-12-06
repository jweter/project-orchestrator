"""Explain existing roadmap blockers without inventing product direction."""
from __future__ import annotations

import hashlib
import json
from typing import Any

# These are diagnostic categories, not new execution or authorization states.
_GUIDANCE = {
    "SLICE_AUTHORITY_INCOMPLETE": ("SCOPE_OR_ACCEPTANCE",
        "The declared slice has incomplete execution scope or acceptance criteria.",
        ["Complete the existing slice's objective, acceptance criteria and allowed paths.",
         "Split the outcome into smaller independently testable slices."],
        "Complete the existing slice if its intended outcome is already agreed."),
    "ALLOWED_PATHS_MISSING": ("SCOPE_OR_ACCEPTANCE",
        "No file scope is declared, so a worker cannot safely infer permission.",
        ["Declare the smallest allowed file scope for the intended change.",
         "Split into independently scoped slices if the change crosses boundaries."],
        "Declare the smallest scope that permits the agreed outcome."),
    "EXECUTION_SLICE_REQUIRED": ("ROADMAP_DECOMPOSITION",
        "The next capability has no executable slice.",
        ["Describe a concrete next outcome and observable acceptance test.",
         "If the roadmap already specifies these, repair the graph compiler mapping."],
        "Reuse the existing roadmap outcome before asking for new product direction."),
    "NO_EXECUTABLE_SLICE": ("ROADMAP_DECOMPOSITION",
        "No next executable slice was derived; the intended outcome may already be documented.",
        ["Translate the approved outcome into a bounded slice.",
         "Provide completion evidence if the outcome is already delivered."],
        "Check existing roadmap and completion evidence first."),
    "IMPLEMENTED_UNVERIFIED": ("VERIFICATION",
        "The capability is declared implemented; its completion evidence has not yet been verified.",
        ["Run the declared acceptance checks and collect exact-head evidence.",
         "Clarify acceptance criteria only if the existing documents cannot establish them."],
        "Verify the existing implementation rather than commission another implementation slice."),
    "PRODUCT_COMPLETION_EVIDENCE_REQUIRED": ("VERIFICATION",
        "The graph does not establish verified product completion.",
        ["Collect the required completion evidence.",
         "Clarify the product acceptance criterion only if it is genuinely missing."],
        "Collect evidence before escalating a product decision."),
    "REAUTHOR_LIMIT_REACHED": ("ENGINEERING_RECOVERY",
        "Existing bounded authoring attempts are exhausted. This does not prove the roadmap is ambiguous.",
        ["Investigate the recorded failures and propose a narrower reversible slice.",
         "Escalate only a specific remaining product or out-of-scope decision."],
        "Investigate the failure evidence without resetting retry limits."),
    "DEPENDENCY_UNMAPPED": ("DEPENDENCY_EVIDENCE",
        "The engine cannot establish which milestone proves a dependency.",
        ["Locate the existing completion evidence.",
         "Correct the dependency mapping if the roadmap identifies the prerequisite."],
        "Repair the mapping before asking for a product decision."),
}


def _text(value: Any, limit: int = 600) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _objects(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _evidence(value):
    if isinstance(value, str):
        return [_text(value)]
    if not isinstance(value, list):
        return []
    return [_text(row) if isinstance(row, str) else {
        key: _text(row.get(key), 200) for key in ("code", "capability", "slice", "detail", "message")
        if isinstance(row.get(key), str)} for row in value[:10] if isinstance(row, (str, dict))]


def explain(repository: str, head: str, source: str, graph: dict | None,
            row: dict, continuing: list[str]) -> dict:
    """Preserve the observed reason and question; suggestions are advisory."""
    reason = _text(row.get("reason"))
    issues = row.get("evidence")
    issue = next((i for i in issues if isinstance(i, dict) and i.get("code") == reason), {}) if isinstance(issues, list) else {}
    capability = _text(row.get("capability") or issue.get("capability"), 160)
    slice_id = _text(row.get("slice") or issue.get("slice"), 160)
    node = next((c for c in _objects((graph or {}).get("capabilities"))
                 if isinstance(c, dict) and c.get("id") == capability), {})
    declared = next((s for s in _objects(node.get("slices")) if isinstance(s, dict)
                     and s.get("id") == slice_id), {})
    objective = _text(declared.get("objective") or node.get("capability") or node.get("description"))
    if node.get("state") == "BLOCKED" and "human product choice" in reason:
        category, why, options, recommendation = (
            "PRODUCT_DIRECTION", "The authoritative capability is explicitly blocked pending a product choice.",
            ["Specify the intended behavior and acceptance criteria.",
             "Defer the capability explicitly and clarify its dependency impact."],
            "Specify intended behavior if the capability remains in scope.")
    else:
        category, why, options, recommendation = _GUIDANCE.get(reason, (
            "AUTHORITY_OR_DIAGNOSTIC", "The existing compiler could not establish executable authority.",
            ["Investigate the reported validation or evidence problem against the guiding documents.",
             "Ask for a specific product decision only if the documents cannot resolve it."],
            "Resolve the engineering or authority evidence first."))
    identity = [repository, source or "engineering/control-plane.json", capability, slice_id, reason]
    return {
        "clarification_id": "roadmap-" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16],
        "repository": repository, "exact_head": head,
        "source": source or "engineering/control-plane.json", "capability": capability or None,
        "slice": slice_id or None, "declared_objective": objective or None,
        "classification": category,
        "product_decision_required": category == "PRODUCT_DIRECTION",
        "observed_reason": reason, "observed_evidence": _evidence(issues), "why_blocked": why,
        "question": _text(row.get("question")), "options": options,
        "recommendation": recommendation,
        "continuing_request_ids": sorted(set(continuing)),
        "impact": "Only the affected work remains blocked; other work remains subject to normal eligibility and dependency gates.",
        "authority": "ADVISORY_ONLY",
    }



def explain_rows(repository, head, source, graph, rows, continuing):
    """Explain explicit dependency-ready product-choice and verification blockers."""
    nodes = _objects((graph or {}).get("capabilities"))
    done = {node.get("id") for node in nodes if node.get("state") == "VERIFIED_COMPLETE"
            and isinstance(node.get("id"), str) and node.get("verification")}
    result = []
    for row in rows:
        blocked = []
        if row.get("reason") == "BLOCKED" and not row.get("capability"):
            blocked = [node for node in nodes if node.get("state") in {"BLOCKED", "IMPLEMENTED_UNVERIFIED"}
                       and isinstance(node.get("id"), str)
                       and isinstance(node.get("depends_on", []), list)
                       and all(isinstance(dep, str) and dep in done for dep in node.get("depends_on", []))]
        if blocked:
            for node in blocked:
                verification = node["state"] == "IMPLEMENTED_UNVERIFIED"
                result.append(explain(repository, head, source, graph, {
                    **row, "capability": node["id"],
                    "reason": "IMPLEMENTED_UNVERIFIED" if verification else
                              "capability state is BLOCKED; requires a human product choice",
                    "question": (f"What declared acceptance evidence remains to verify {node['id']}?"
                                 if verification else
                                 f"What intended behavior and acceptance criteria should unblock {node['id']}?"),
                }, continuing))
        else:
            result.append(explain(repository, head, source, graph, row, continuing))
    return result
