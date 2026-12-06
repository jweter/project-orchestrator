"""Prepare governed retained-learning updates from freshly replayed CI experiments.

The review is evidence of independent safety acceptance, not authorization to
write production state. Output both existing store replacements for one
ordinary reviewed Git commit. Never dispatch jobs or write either store here.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

from engineering.ci_experiment_context import digest
from engineering.ci_machine_safety import verify_machine_safety
from engineering.ci_profile_experiment import PROFILE, REPOSITORY, ROOT, preview_profile_experiment
from project_orchestrator.process_experiments import evaluate, replace_experiment
from project_orchestrator.retained_learning import add_rule, retain_from_experiment
from project_orchestrator.self_improvement import _utc
from project_orchestrator.evidence_collector import UrllibArtifactDownloader
from project_orchestrator.github_evidence import UrllibGitHubTransport


def _experiment(store, experiment_id):
    if store.get("schema_version") != 1 or not isinstance(store.get("experiments"), list):
        raise ValueError("invalid process experiment store")
    matches = [row for row in store["experiments"] if row.get("experiment_id") == experiment_id]
    if len(matches) != 1:
        raise ValueError("exactly one registered experiment required")
    experiment = matches[0]
    retention = experiment.get("retention")
    invariants = experiment.get("safety_invariants")
    if not isinstance(invariants, list) or not invariants or any(
            not isinstance(item, str) or not item.strip() for item in invariants):
        raise ValueError("explicit safety invariants required")
    if (not isinstance(retention, dict) or retention.get("scope") != "repository"
            or retention.get("applicability", {}).get("path_prefixes") != [PROFILE]
            or experiment.get("repository") != REPOSITORY):
        raise ValueError("profile retention must be scoped to this repository and fixture")
    return experiment


def evidence_packet(transport, downloader, experiment, request, *, now=None):
    preview = preview_profile_experiment(transport, downloader, experiment, request, now=now)
    if preview.get("blockers") or not preview.get("comparison"):
        raise ValueError("all controlled trials must be independently replayed before safety review")
    comparison = preview["comparison"]
    if comparison.get("state") != "COMPARED" or comparison.get("matching") != "NATIVE_CONTEXT_EQUAL_ONLY":
        raise ValueError("qualified native comparison required")
    # Bind the actual inputs, retained mechanism, observed results, and artifact
    # references; no caller-supplied metric result or safety boolean accepted.
    evidence = {
        "experiment": experiment, "request": request,
        "qualified_design": preview["qualified_design"],
        "comparison": comparison, "evidence_refs": preview["evidence_refs"],
    }
    checksum = digest(evidence)
    return {"evidence": evidence, "evidence_sha256": checksum,
            "review_body": f"Fix_It safety attestation v1\nEvidence SHA-256: {checksum}\nSafety invariants: PASS",
            "authority": "REVIEW_REQUEST_ONLY"}


def _review(transport, packet, pr_number, review_id):
    if any(type(n) is not int or n <= 0 for n in (pr_number, review_id)):
        raise ValueError("positive exact PR and review IDs required")
    request = packet["evidence"]["request"]
    candidate = request["candidate_head"]
    path = f"{ROOT}/pulls/{pr_number}"
    pr = transport.get_json(path)
    author = pr.get("user", {}).get("login")
    head, base = pr.get("head", {}), pr.get("base", {})
    if (pr.get("number") != pr_number or not isinstance(author, str) or not author
            or head.get("sha") != candidate or head.get("repo", {}).get("full_name") != REPOSITORY
            or base.get("ref") != "main" or base.get("repo", {}).get("full_name") != REPOSITORY
            or pr.get("draft") is not False or not (pr.get("state") == "open" or pr.get("merged") is True)):
        raise ValueError("review must concern the exact candidate PR")
    reviews = transport.get_json(f"{path}/reviews?per_page=100")
    if not isinstance(reviews, list) or len(reviews) >= 100:
        raise ValueError("review history incomplete")
    decisive = {}
    for row in sorted(reviews, key=lambda r: (str(r.get("submitted_at") or ""), r.get("id", 0))):
        login = row.get("user", {}).get("login")
        state = row.get("state")
        if not isinstance(login, str) or not login:
            raise ValueError("unverified review identity")
        if state in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            decisive[login.casefold()] = row
    if any(row["state"] == "CHANGES_REQUESTED" for row in decisive.values()):
        raise ValueError("outstanding changes requested")
    selected = [row for row in decisive.values() if row.get("id") == review_id]
    if len(selected) != 1:
        raise ValueError("review superseded or missing")
    row = selected[0]
    reviewer = row["user"]["login"]
    if (not re.fullmatch(r"[A-Za-z0-9-]{1,39}", reviewer)
            or reviewer.casefold() == author.casefold() or row["user"].get("type") != "User"
            or row.get("state") != "APPROVED" or row.get("commit_id") != candidate
            or row.get("body", "").strip() != packet["review_body"]):
        raise ValueError("independent exact-evidence safety approval required")
    permission = transport.get_json(f"{ROOT}/collaborators/{reviewer}/permission")
    if (permission.get("user", {}).get("login", "").casefold() != reviewer.casefold()
            or permission.get("permission") not in {"write", "maintain", "admin"}):
        raise ValueError("reviewer does not have verified repository write permission")
    submitted = _utc(row.get("submitted_at"))
    for pair in request["pairs"]:
        for name in ("baseline", "candidate"):
            run, attempt = pair[name]["run_id"], pair[name]["attempt"]
            observed = transport.get_json(f"{ROOT}/actions/runs/{run}")
            expected_head = request[f"{name}_head"]
            if (observed.get("id") != run or observed.get("run_attempt") != attempt
                    or observed.get("head_sha") != expected_head or observed.get("status") != "completed"
                    or observed.get("conclusion") != "success" or _utc(observed.get("updated_at")) >= submitted):
                raise ValueError("review must follow all exact completed trials")
    # Recheck the candidate and decisive review after evidence/permission reads.
    if transport.get_json(path).get("head", {}).get("sha") != candidate:
        raise ValueError("candidate changed during approval verification")
    if transport.get_json(f"{path}/reviews?per_page=100") != reviews:
        raise ValueError("review history changed during approval verification")
    return f"https://github.com/{REPOSITORY}/pull/{pr_number}#pullrequestreview-{review_id}"


def prepare_retention(transport, downloader, experiments, retained, experiment_id,
                      request, pr_number, review_id, *, now=None):
    experiment = _experiment(experiments, experiment_id)
    if retained.get("schema_version") != 1 or not isinstance(retained.get("rules"), list):
        raise ValueError("invalid retained learning store")
    store_digests = {"experiments": digest(experiments), "retained": digest(retained)}
    packet = evidence_packet(transport, downloader, experiment, request, now=now)
    review_ref = _review(transport, packet, pr_number, review_id)
    return _prepare_update(experiments, retained, experiment, packet, review_ref, store_digests)


def prepare_machine_retention(transport, downloader, experiments, retained, experiment_id,
                              request, pr_number, *, port=None, now=None):
    """Prepare a narrow machine-verified proposal, never mutate the stores."""
    experiment = _experiment(experiments, experiment_id)
    if retained.get("schema_version") != 1 or not isinstance(retained.get("rules"), list):
        raise ValueError("invalid retained learning store")
    store_digests = {"experiments": digest(experiments), "retained": digest(retained)}
    packet = evidence_packet(transport, downloader, experiment, request, now=now)
    safety = verify_machine_safety(transport, packet, pr_number, port=port, now=now)
    result = _prepare_update(experiments, retained, experiment, packet, safety["review_ref"], store_digests)
    decision = {**result["decision"], "machine_safety": safety}
    return {**result, "decision": decision, "machine_safety": safety,
            "experiment_store": replace_experiment(experiments, decision)}


def _prepare_update(experiments, retained, experiment, packet, review_ref, store_digests):
    evidence = packet["evidence"]
    updated = evaluate(experiment, metric_results=evidence["comparison"]["metric_results"],
                       post_change_refs=[*evidence["evidence_refs"], review_ref],
                       safety_invariants_passed=True)
    updated = {**updated, "fix_it_evidence_sha256": packet["evidence_sha256"]}
    rule = None
    if updated["state"] == "KEEP":
        retention = experiment["retention"]
        rule = retain_from_experiment(updated, mechanism=retention["mechanism"],
                                      applicability=retention["applicability"], scope=retention["scope"])
        existing = [r for r in retained["rules"] if r.get("rule_id") == rule["rule_id"]]
        if existing and existing != [rule]:
            raise ValueError("existing retained rule differs from verified candidate")
        retained = add_rule(retained, rule)
        updated = {**updated, "retained_rule_id": rule["rule_id"]}
    return {"authority": "REVIEWED_STORE_UPDATE_PROPOSAL_ONLY",
            "decision": updated, "rule": rule,
            "expected_store_sha256": store_digests,
            "experiment_store": replace_experiment(experiments, updated),
            "retained_store": retained, "review_ref": review_ref}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["evidence", "prepare", "prepare-machine"])
    parser.add_argument("experiment_store", type=Path)
    parser.add_argument("experiment_id")
    parser.add_argument("request", type=Path)
    parser.add_argument("--retained-store", type=Path)
    parser.add_argument("--pr", type=int)
    parser.add_argument("--review", type=int)
    args = parser.parse_args()
    experiments = json.loads(args.experiment_store.read_text(encoding="utf-8"))
    request = json.loads(args.request.read_text(encoding="utf-8"))
    transport = UrllibGitHubTransport.from_environment()
    downloader = UrllibArtifactDownloader(token=transport.token)
    if args.command == "evidence":
        result = evidence_packet(transport, downloader, _experiment(experiments, args.experiment_id), request)
    else:
        if args.retained_store is None or args.pr is None:
            parser.error("prepare requires retained store and PR")
        if args.command == "prepare" and args.review is None:
            parser.error("human preparation requires review")
        if args.command == "prepare-machine" and args.review is not None:
            parser.error("machine preparation does not accept a supplied review ID")
        retained = json.loads(args.retained_store.read_text(encoding="utf-8"))
        if args.command == "prepare-machine":
            result = prepare_machine_retention(transport, downloader, experiments, retained,
                                               args.experiment_id, request, args.pr)
        else:
            result = prepare_retention(transport, downloader, experiments, retained,
                                       args.experiment_id, request, args.pr, args.review)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
