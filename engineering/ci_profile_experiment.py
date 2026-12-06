"""Preregister a controlled timing-profile-only CI experiment.

The existing four-runner workflow must already use the checked-in profile.
No workflow dispatch, authority grant, experiment-store write or retention.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path

from engineering.ci_experiment_context import digest
from engineering.compare_verified_ci import REPOSITORY, ROOT, _sha, _tree, preview_decision
from project_orchestrator.evidence_collector import UrllibArtifactDownloader
from project_orchestrator.github_evidence import UrllibGitHubTransport

PROFILE = "engineering/fixtures/ci-timing-profile.json"
WORKFLOW = ".github/workflows/ci.yml"
MAX_BLOB = 2 * 1024 * 1024


def _files(tree):
    return {path: (row.get("type"), row.get("mode"), row.get("sha"))
            for path, row in tree.items() if row.get("type") != "tree"}


def _blob(transport, head, tree, path):
    entry = tree.get(path, {})
    if entry.get("type") != "blob" or entry.get("mode") not in {"100644", "100755"}:
        raise ValueError(f"missing regular tracked file: {path}")
    row = transport.get_json(f"{ROOT}/contents/{path}?ref={head}")
    size, content = row.get("size"), row.get("content")
    if (row.get("path") != path or row.get("type") != "file" or row.get("encoding") != "base64"
            or type(size) is not int or not 0 < size <= MAX_BLOB or not isinstance(content, str)
            or len(content) > MAX_BLOB * 2):
        raise ValueError("invalid bounded GitHub blob response")
    raw = base64.b64decode("".join(content.split()), validate=True)
    sha = hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()
    if len(raw) != size or sha != row.get("sha") or sha != entry.get("sha"):
        raise ValueError("content does not match independently retrieved Git tree")
    return raw


def _profile(transport, head, tree):
    raw = _blob(transport, head, tree, PROFILE)
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("modules"), dict):
        raise ValueError("invalid profile schema")
    modules = data["modules"]
    for name, row in modules.items():
        if (not isinstance(name, str) or not isinstance(row, dict)
                or type(row.get("cases")) is not int or row["cases"] <= 0
                or type(row.get("milliseconds")) is not int or row["milliseconds"] < 0):
            raise ValueError("invalid module timing")
    return digest(modules) if modules else None


def _descendant(transport, base, ref):
    row = transport.get_json(f"{ROOT}/compare/{base}...{ref}")
    if (row.get("base_commit", {}).get("sha") != base
            or row.get("merge_base_commit", {}).get("sha") != base
            or row.get("status") not in {"ahead", "identical"}
            or row.get("behind_by") != 0):
        raise ValueError("required common base ancestry not verified")


def qualify_design(transport, base, baseline, candidate, replications=3):
    """Prove that the only tracked intervention is the timing profile."""
    if not all(_sha(s) for s in (base, baseline, candidate)) or len({base, baseline, candidate}) != 3:
        raise ValueError("distinct exact base and arm heads required")
    if type(replications) is not int or not 3 <= replications <= 5:
        raise ValueError("three to five replications required")
    for ref in ("main", baseline, candidate):
        _descendant(transport, base, ref)
    trees = {name: _tree(transport, head) for name, head in
             (("base", base), ("baseline", baseline), ("candidate", candidate))}
    common = _files(trees["base"])
    if PROFILE not in common:
        raise ValueError("base must already contain reviewed timing profile workflow")
    workflow = _blob(transport, base, trees["base"], WORKFLOW).decode("utf-8")
    # A deliberately narrow supported protocol, not arbitrary workflow parsing.
    for command in ("run", "verify"):
        if f"engineering.run_ci_shard {command} --count 4 --profile {PROFILE} " not in workflow:
            raise ValueError("base workflow is not the supported weighted protocol")
    fingerprints = {}
    for name, head in (("baseline", baseline), ("candidate", candidate)):
        files = _files(trees[name])
        changed = {p for p in common.keys() | files.keys() if common.get(p) != files.get(p)}
        if changed - {PROFILE} or PROFILE not in files or files[PROFILE][:2] != common[PROFILE][:2]:
            raise ValueError("trial arm changes files other than the timing profile")
        fingerprints[name] = _profile(transport, head, trees[name])
    if fingerprints["baseline"] == fingerprints["candidate"]:
        raise ValueError("profiles do not change effective assignment weights")
    design = {
        "schema_version": 1, "repository": REPOSITORY, "base_sha": base,
        "baseline_head": baseline, "candidate_head": candidate,
        "assignment_profiles": fingerprints, "replications": replications,
        "trial_order": [["baseline", "candidate"] if i % 2 == 0 else ["candidate", "baseline"]
                        for i in range(replications)],
        "metrics": ["ci_elapsed_seconds", "ci_total_job_seconds"],
        "tolerance_percent": 5,
        "protocol": "PROFILE_ONLY_FOUR_RUNNER_V1",
        "authority": "DESIGN_ONLY",
    }
    return {**design, "design_id": "fix-it-design:" + digest(design)}


def preview_profile_experiment(transport, downloader, experiment, request, *, now=None):
    """Requalify immutable design and feed the existing read-only evaluator."""
    design = qualify_design(transport, request["base_sha"], request["baseline_head"],
                            request["candidate_head"], len(request["pairs"]))
    if request.get("design_id") != design["design_id"] or design["design_id"] not in experiment.get("verification_refs", []):
        raise ValueError("experiment must reference the exact qualified design")
    result = preview_decision(transport, downloader, experiment, request, now=now,
                              expected_assignment_profiles=design["assignment_profiles"],
                              expected_trial_order=design["trial_order"])
    return {**result, "qualified_design": design,
            "limitations": ["run windows check planned order and non-overlap, not randomized assignment or outside workload",
                            "matching metadata does not establish equal runner load",
                            "independent safety acceptance and retention remain separate"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("design")
    plan.add_argument("--base", required=True)
    plan.add_argument("--baseline", required=True)
    plan.add_argument("--candidate", required=True)
    plan.add_argument("--replications", type=int, default=3)
    preview = sub.add_parser("preview")
    preview.add_argument("experiment", type=Path)
    preview.add_argument("request", type=Path)
    args = parser.parse_args()
    transport = UrllibGitHubTransport.from_environment()
    if args.command == "design":
        result = qualify_design(transport, args.base, args.baseline, args.candidate, args.replications)
    else:
        result = preview_profile_experiment(transport, UrllibArtifactDownloader(token=transport.token),
            json.loads(args.experiment.read_text(encoding="utf-8")),
            json.loads(args.request.read_text(encoding="utf-8")))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
