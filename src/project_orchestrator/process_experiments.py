from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median
from typing import Any

_ALLOWED_STATES = {"PROPOSED", "BASELINE_READY", "ACTIVE", "MEASURING", "KEEP", "REJECT", "INSUFFICIENT_DATA"}
_TERMINAL = {"KEEP", "REJECT", "INSUFFICIENT_DATA"}
_ALLOWED_RETENTION_SCOPES = {"repository", "portfolio"}


def _normalize_retention(proposal: dict[str, Any]) -> dict[str, Any] | None:
    retention = proposal.get("retention")
    if retention is None:
        return None
    if not isinstance(retention, dict):
        raise ValueError("retention must be an object")
    mechanism = retention.get("mechanism")
    applicability = retention.get("applicability")
    scope = retention.get("scope", "repository")
    if not isinstance(mechanism, str) or not mechanism.strip():
        raise ValueError("retention.mechanism is required")
    if not isinstance(applicability, dict) or not applicability:
        raise ValueError("retention.applicability is required")
    if scope not in _ALLOWED_RETENTION_SCOPES:
        raise ValueError("retention.scope is invalid")
    return {"mechanism": mechanism.strip(), "applicability": applicability, "scope": scope}


def empty_store() -> dict[str, Any]:
    return {"schema_version": 1, "experiments": []}


def load_store(path: Path) -> dict[str, Any]:
    if not path.exists():
        return empty_store()
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1 or not isinstance(data.get("experiments"), list):
        raise ValueError("invalid process experiment store")
    return data


def write_store(path: Path, store: dict[str, Any]) -> None:
    if store.get("schema_version") != 1 or not isinstance(store.get("experiments"), list):
        raise ValueError("invalid process experiment store")
    path.write_text(json.dumps(store, indent=2, sort_keys=True) + "\n", encoding="utf-8")



def replace_experiment(store: dict[str, Any], experiment: dict[str, Any]) -> dict[str, Any]:
    experiment_id = experiment.get("experiment_id")
    if not experiment_id:
        raise ValueError("experiment_id is required")
    found = False
    updated = []
    for item in store.get("experiments", []):
        if item.get("experiment_id") == experiment_id:
            updated.append(experiment)
            found = True
        else:
            updated.append(item)
    if not found:
        raise ValueError(f"unknown experiment_id: {experiment_id}")
    return {"schema_version": 1, "experiments": updated}


def build_experiment(proposal: dict[str, Any], *, target_metrics: list[str], baseline_refs: list[str]) -> dict[str, Any]:
    required = {"repository", "friction_type", "evidence_refs", "proposed_mechanism", "verification_plan", "safety_boundaries"}
    missing = required - proposal.keys()
    if missing:
        raise ValueError("proposal missing fields: " + ", ".join(sorted(missing)))
    if not target_metrics or not all(isinstance(x, str) and x.strip() for x in target_metrics):
        raise ValueError("target_metrics must contain non-empty metric names")
    if not baseline_refs or not all(isinstance(x, str) and x.strip() for x in baseline_refs):
        raise ValueError("baseline_refs must contain measured evidence references")
    evidence_refs = sorted(set(proposal["evidence_refs"]))
    if len(evidence_refs) < 2:
        raise ValueError("process experiments require recurring verified proposal evidence")
    retention = _normalize_retention(proposal)
    seed = json.dumps([proposal["repository"], proposal["friction_type"], evidence_refs, sorted(set(target_metrics)), retention], sort_keys=True)
    experiment_id = "pex-" + hashlib.sha256(seed.encode()).hexdigest()[:12]
    return {
        "experiment_id": experiment_id,
        "repository": proposal["repository"],
        "friction_type": proposal["friction_type"],
        "state": "BASELINE_READY",
        "proposal_evidence_refs": evidence_refs,
        "target_metrics": sorted(set(target_metrics)),
        "baseline_refs": sorted(set(baseline_refs)),
        "change_ref": None,
        "verification_refs": [],
        "post_change_refs": [],
        "safety_invariants": list(proposal["safety_boundaries"]),
        "retention": retention,
        "decision": None,
        "decision_evidence": [],
        "authority": "GOVERNED_ENGINEERING_ONLY",
    }


def activate(experiment: dict[str, Any], *, change_ref: str, verification_refs: list[str]) -> dict[str, Any]:
    if experiment.get("state") != "BASELINE_READY":
        raise ValueError("only BASELINE_READY experiments may activate")
    if not isinstance(change_ref, str) or not change_ref.strip():
        raise ValueError("change_ref is required")
    if not verification_refs:
        raise ValueError("verification_refs are required before activation")
    updated = dict(experiment)
    updated.update({"state": "ACTIVE", "change_ref": change_ref, "verification_refs": sorted(set(verification_refs))})
    return updated


def evaluate(
    experiment: dict[str, Any],
    *,
    metric_results: dict[str, dict[str, Any]],
    post_change_refs: list[str],
    safety_invariants_passed: bool | None,
) -> dict[str, Any]:
    if experiment.get("state") not in {"ACTIVE", "MEASURING"}:
        raise ValueError("only ACTIVE or MEASURING experiments may be evaluated")
    if not post_change_refs:
        return _decision(experiment, "INSUFFICIENT_DATA", [], "post-change evidence is missing")
    if safety_invariants_passed is not True:
        if safety_invariants_passed is False:
            return _decision(experiment, "REJECT", post_change_refs, "a safety or quality invariant regressed")
        return _decision(experiment, "INSUFFICIENT_DATA", post_change_refs, "safety invariant evidence is UNKNOWN")
    target_metrics = experiment["target_metrics"]
    if any(metric not in metric_results for metric in target_metrics):
        return _decision(experiment, "INSUFFICIENT_DATA", post_change_refs, "one or more target metrics are missing")
    states = []
    for metric in target_metrics:
        result = metric_results[metric]
        if result.get("status") != "MEASURED":
            return _decision(experiment, "INSUFFICIENT_DATA", post_change_refs, f"{metric} is not MEASURED")
        outcome = result.get("outcome")
        if outcome not in {"IMPROVED", "UNCHANGED", "DEGRADED"}:
            raise ValueError(f"invalid measured outcome for {metric}")
        states.append(outcome)
    if "DEGRADED" in states:
        return _decision(experiment, "REJECT", post_change_refs, "a target metric degraded")
    if "IMPROVED" in states:
        return _decision(experiment, "KEEP", post_change_refs, "measured improvement with safety invariants preserved")
    return _decision(experiment, "REJECT", post_change_refs, "no measured improvement")


def _decision(experiment: dict[str, Any], state: str, refs: list[str], reason: str) -> dict[str, Any]:
    if state not in _TERMINAL:
        raise ValueError("invalid terminal state")
    updated = dict(experiment)
    updated.update({
        "state": state,
        "post_change_refs": sorted(set(refs)),
        "decision": reason,
        "decision_evidence": sorted(set(experiment.get("verification_refs", []) + refs)),
    })
    return updated


def add_experiment(store: dict[str, Any], experiment: dict[str, Any]) -> dict[str, Any]:
    if store.get("schema_version") != 1 or not isinstance(store.get("experiments"), list):
        raise ValueError("invalid process experiment store")
    if experiment.get("state") not in _ALLOWED_STATES:
        raise ValueError("invalid experiment state")
    if any(item.get("experiment_id") == experiment.get("experiment_id") for item in store["experiments"]):
        raise ValueError("duplicate experiment_id")
    return {"schema_version": 1, "experiments": [*store["experiments"], experiment]}


_CI_METRICS = {"ci_elapsed_seconds": "elapsed_seconds", "ci_total_job_seconds": "total_job_seconds"}


def compare_matched_ci_trials(evidence: dict[str, Any]) -> dict[str, Any]:
    """Compare 3–5 supplied matched trials without conferring acceptance.

    Input observations and workload/environment digests must come from an
    independently checked evidence manifest. This pure comparator validates
    consistency, not the authenticity of those externally recorded facts.
    """
    if not isinstance(evidence, dict) or evidence.get("schema_version") != 1:
        raise ValueError("invalid matched CI evidence schema")
    repo = evidence.get("repository")
    baseline_head, candidate_head = evidence.get("baseline_head"), evidence.get("candidate_head")
    if (not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
            or any(not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head)
                   for head in (baseline_head, candidate_head))
            or baseline_head == candidate_head):
        raise ValueError("repository and distinct exact baseline/candidate heads required")
    pairs = evidence.get("pairs")
    if not isinstance(pairs, list) or len(pairs) > 5:
        raise ValueError("expected at most five matched trial pairs")
    result = {"schema_version": 1, "repository": repo, "baseline_head": baseline_head,
              "candidate_head": candidate_head, "pair_count": len(pairs),
              "authority": "COMPARISON_ONLY", "matching": "CALLER_ATTESTED",
              "tolerance_percent": 5,
              "metric_results": {key: {"status": "UNKNOWN"} for key in _CI_METRICS}}
    if len(pairs) < 3:
        return {**result, "state": "INSUFFICIENT_DATA", "reason": "need three to five matched pairs"}
    run_ids = set()
    refs = set()
    contexts = set()
    values: dict[str, list[tuple[float, float]]] = {key: [] for key in _CI_METRICS}
    for pair in pairs:
        if not isinstance(pair, dict):
            raise ValueError("invalid trial pair")
        match_ref = pair.get("match_evidence_ref")
        if not isinstance(match_ref, str) or not match_ref.strip():
            raise ValueError("independent matching evidence reference required")
        arms = [pair.get("baseline"), pair.get("candidate")]
        context = []
        for arm, head in zip(arms, (baseline_head, candidate_head)):
            if not isinstance(arm, dict) or arm.get("state") != "MEASURED" or arm.get("head_sha") != head:
                raise ValueError("trial must be measured at its exact arm head")
            run_id, ref = arm.get("run_id"), arm.get("evidence_ref")
            if (type(run_id) is not int or run_id <= 0 or run_id in run_ids
                    or not isinstance(ref, str)
                    or not re.fullmatch(rf"https://github\.com/{re.escape(repo)}/actions/runs/{run_id}/attempts/[1-9][0-9]*", ref)):
                raise ValueError("distinct repository-bound CI run evidence required")
            run_ids.add(run_id)
            refs.add(ref)
            digests = tuple(arm.get(key) for key in ("workload_sha256", "environment_sha256"))
            if any(not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                   for digest in digests):
                raise ValueError("workload and environment digests required")
            context.append(digests)
            for field in _CI_METRICS.values():
                number = arm.get(field)
                if type(number) not in (int, float) or not math.isfinite(number) or number <= 0:
                    raise ValueError("positive finite timing measurements required")
        if context[0] != context[1]:
            raise ValueError("unmatched workload or environment")
        contexts.add(context[0])
        if len(contexts) != 1:
            raise ValueError("mixed comparison contexts")
        refs.add(match_ref.strip())
        for metric, field in _CI_METRICS.items():
            values[metric].append((arms[0][field], arms[1][field]))
    metrics = {}
    for metric, samples in values.items():
        changes = [(candidate / baseline - 1) * 100 for baseline, candidate in samples]
        # Conservative policy: a material regression in any pair vetoes an
        # improvement; otherwise require every pair to beat the tolerance.
        def beyond(change: float, threshold: float) -> bool:
            return not math.isclose(change, threshold, rel_tol=0, abs_tol=1e-10)

        outcome = ("DEGRADED" if any(change > 5 and beyond(change, 5) for change in changes)
                   else "IMPROVED" if all(change < -5 and beyond(change, -5) for change in changes)
                   else "UNCHANGED")
        metrics[metric] = {"status": "MEASURED", "outcome": outcome,
                           "baseline_median": median(a for a, _ in samples),
                           "candidate_median": median(b for _, b in samples),
                           "paired_change_percent": changes,
                           "median_change_percent": median(changes),
                           "change_range_percent": [min(changes), max(changes)]}
    return {**result, "state": "COMPARED", "metric_results": metrics,
            "evidence_refs": sorted(refs),
            "next_gate": "independent evidence and safety verification through existing process experiment evaluation"}
