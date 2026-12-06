"""Independently replay CI coverage and context evidence from GitHub artifacts.

Read-only observation. Artifact integrity and replay are not proof that the
PR's test code or workflow was trustworthy, or that trial conditions match.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import re
import tempfile
import zipfile

from engineering.ci_experiment_context import digest, summarize_context
from engineering.run_ci_shard import load_profile, verify
from project_orchestrator.evidence_collector import ArtifactDownloader, UrllibArtifactDownloader
from project_orchestrator.github_evidence import Transport, UrllibGitHubTransport

REPOSITORY = "jweter/project-orchestrator"
ROOT = f"/repos/{REPOSITORY}"
COUNT = 4
SPLIT = frozenset({"tests/test_iron_god_product_lane.py"})
MAX_ARCHIVE = 2 * 1024 * 1024
MAX_MEMBER = 16 * 1024 * 1024
PROFILE_PATH = "engineering/fixtures/ci-timing-profile.json"


def _time(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return result


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value)


def _artifact(transport_row, downloader, run_id, head, repo_id, job, member):
    row = transport_row
    aid, size = row.get("id"), row.get("size_in_bytes")
    binding = row.get("workflow_run")
    if (type(aid) is not int or aid <= 0 or type(size) is not int or not 0 < size <= MAX_ARCHIVE
            or row.get("expired") is not False or not isinstance(binding, dict)
            or binding.get("id") != run_id or binding.get("head_sha") != head
            or binding.get("repository_id") != repo_id or binding.get("head_repository_id") != repo_id):
        raise ValueError("invalid artifact run binding")
    if not _time(job["started_at"]) <= _time(row["created_at"]) <= _time(job["completed_at"]):
        raise ValueError("artifact creation outside expected job")
    url = f"https://api.github.com{ROOT}/actions/artifacts/{aid}/zip"
    if row.get("archive_download_url") != url:
        raise ValueError("unexpected artifact download URL")
    archive_bytes = downloader.get_bytes(url)
    digest = "sha256:" + hashlib.sha256(archive_bytes).hexdigest()
    if len(archive_bytes) != size or digest != row.get("digest"):
        raise ValueError("artifact archive size or digest mismatch")
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        members = archive.infolist()
        if len(members) != 1 or members[0].filename != member or members[0].file_size > MAX_MEMBER:
            raise ValueError("unexpected artifact archive contents")
        with archive.open(members[0]) as handle:
            payload = json.loads(handle.read(MAX_MEMBER + 1))
    if not isinstance(payload, dict):
        raise ValueError("artifact must contain JSON object")
    return payload, {"id": aid, "digest": digest, "name": row["name"]}


def _assignment_profile(transport, checkout, rows, root):
    fingerprints = {row.get("assignment_profile_sha256") for row in rows}
    if fingerprints == {None}:
        return {}
    if len(fingerprints) != 1:
        raise ValueError("inconsistent assignment profile fingerprints")
    fingerprint = next(iter(fingerprints))
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise ValueError("invalid assignment profile fingerprint")
    row = transport.get_json(f"{ROOT}/contents/{PROFILE_PATH}?ref={checkout}")
    if (row.get("path") != PROFILE_PATH or row.get("type") != "file"
            or row.get("encoding") != "base64" or type(row.get("size")) is not int
            or not 0 < row["size"] <= MAX_ARCHIVE or not isinstance(row.get("content"), str)):
        raise ValueError("invalid checked-out assignment profile")
    if len(row["content"]) > MAX_ARCHIVE * 2:
        raise ValueError("encoded assignment profile exceeds limit")
    raw = base64.b64decode("".join(row["content"].split()), validate=True)
    blob = hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()
    if len(raw) != row["size"] or blob != row.get("sha"):
        raise ValueError("assignment profile Git blob mismatch")
    path = root / "assignment.json"
    path.write_bytes(raw)
    profile = load_profile(path)
    if not profile or digest(profile) != fingerprint:
        raise ValueError("checked-out assignment profile digest mismatch")
    return profile


def verify_ci_run(transport: Transport, downloader: ArtifactDownloader, run_id: int,
                  head: str, base: str, attempt: int = 1, *, include_measurements=False) -> dict:
    """Replay four-shard coverage with the exact assignment profile; fail closed on drift."""
    if (type(run_id) is not int or run_id <= 0 or type(attempt) is not int or attempt <= 0
            or not _sha(head) or not _sha(base) or head == base):
        raise ValueError("positive run/attempt and distinct exact head/base required")
    path = f"{ROOT}/actions/runs/{run_id}"
    run = transport.get_json(path)
    repo = run.get("repository") or {}
    repo_id = repo.get("id")
    if (run.get("id") != run_id or run.get("run_attempt") != attempt
            or run.get("head_sha") != head or run.get("event") != "pull_request"
            or run.get("path") != ".github/workflows/ci.yml"
            or run.get("status") != "completed" or run.get("conclusion") != "success"
            or repo.get("full_name") != REPOSITORY or type(repo_id) is not int or repo_id <= 0):
        raise ValueError("run identity or success mismatch")
    # GitHub may omit pull_requests for already merged/closed PRs.
    prs = run.get("pull_requests")
    if not isinstance(prs, list) or (prs and not any(
        pr.get("head", {}).get("sha") == head and pr.get("base", {}).get("sha") == base
        and pr.get("base", {}).get("ref") == "main" for pr in prs
    )):
        raise ValueError("run PR base/head mismatch")
    payload = transport.get_json(f"{path}/attempts/{attempt}/jobs?per_page=100")
    jobs = payload.get("jobs")
    names = {f"Windows tests ({i})" for i in range(COUNT)} | {"test"}
    if not isinstance(jobs, list) or payload.get("total_count") != len(jobs) or len(jobs) != len(names):
        raise ValueError("incomplete exact-attempt job evidence")
    by_name = {}
    for job in jobs:
        name = job.get("name")
        if (name not in names or name in by_name or job.get("head_sha") != head
                or job.get("run_id") != run_id or job.get("run_attempt") != attempt
                or job.get("status") != "completed" or job.get("conclusion") != "success"
                or _time(job["started_at"]) > _time(job["completed_at"])):
            raise ValueError("unverified exact-attempt job")
        by_name[name] = job
    if any(_time(by_name[f"Windows tests ({i})"]["completed_at"]) > _time(by_name["test"]["started_at"])
           for i in range(COUNT)):
        raise ValueError("aggregate started before shards completed")
    artifacts = transport.get_json(f"{path}/artifacts?per_page=100")
    items = artifacts.get("artifacts")
    expected = {f"ci-shard-{i}": (f"Windows tests ({i})", f"shard-{i}.json") for i in range(COUNT)}
    expected.update({"ci-experiment-context": ("test", "experiment-context.json"),
                     "ci-module-timings": ("test", "module-timings.json")})
    if not isinstance(items, list) or artifacts.get("total_count") != len(items):
        raise ValueError("incomplete artifact listing")
    selected = {}
    for row in items:
        name = row.get("name")
        if name in expected:
            if name in selected:
                raise ValueError("ambiguous artifact identity")
            selected[name] = row
    if set(selected) != set(expected) or len({r.get("id") for r in selected.values()}) != len(expected):
        raise ValueError("missing or duplicate required artifacts")
    data, receipts = {}, []
    for name, (job, member) in expected.items():
        data[name], receipt = _artifact(selected[name], downloader, run_id, head, repo_id,
                                        by_name[job], member)
        receipts.append(receipt)
    published = data["ci-experiment-context"]
    identity = published.get("identity")
    checkout = identity.get("GITHUB_SHA") if isinstance(identity, dict) else None
    expected_identity = {"GITHUB_REPOSITORY": REPOSITORY, "GITHUB_RUN_ID": str(run_id),
                         "GITHUB_RUN_ATTEMPT": str(attempt), "GITHUB_SHA": checkout}
    if not _sha(checkout) or identity != expected_identity:
        raise ValueError("native receipt identity mismatch")
    commit = transport.get_json(f"{ROOT}/commits/{checkout}")
    if commit.get("sha") != checkout or [p.get("sha") for p in commit.get("parents", [])] != [base, head]:
        raise ValueError("checkout is not the exact base/head merge commit")
    rows = [data[f"ci-shard-{i}"] for i in range(COUNT)]
    with tempfile.TemporaryDirectory(prefix="fix-it-replay-") as directory:
        root = Path(directory)
        for i, row in enumerate(rows):
            (root / f"shard-{i}.json").write_text(json.dumps(row), encoding="utf-8")
        profile = root / "profile.json"
        assignment = _assignment_profile(transport, checkout, rows, root)
        count = verify(root, COUNT, assignment, write_profile=profile, split_modules=SPLIT)
        if json.loads(profile.read_text(encoding="utf-8")) != data["ci-module-timings"]:
            raise ValueError("published timing profile differs from replay")
        if summarize_context(rows, expected_identity) != published:
            raise ValueError("published context differs from replay")
    fresh = transport.get_json(path)
    if any(fresh.get(key) != run.get(key) for key in
           ("id", "run_attempt", "head_sha", "status", "conclusion", "updated_at")):
        raise ValueError("run changed during verification")
    return {"state": "REPLAY_VERIFIED", "authority": "OBSERVATION_ONLY",
            "repository": REPOSITORY, "run_id": run_id, "attempt": attempt,
            "head_sha": head, "base_sha": base, "checkout_sha": checkout,
            "test_count": count, "context": published, "artifact_receipts": receipts,
            "evidence_ref": f"https://github.com/{REPOSITORY}/actions/runs/{run_id}/attempts/{attempt}",
            "assignment_profile_sha256": digest(assignment) if assignment else None,
            "matching": "NOT_ESTABLISHED",
            **({"measurements": {"collected": rows[0]["collected"],
                                 "modules": data["ci-module-timings"]["modules"],
                                 "run_started_at": run["run_started_at"],
                                 "run_completed_at": run["updated_at"]}}
               if include_measurements else {})}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=int)
    parser.add_argument("--head", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--attempt", type=int, default=1)
    args = parser.parse_args()
    transport = UrllibGitHubTransport.from_environment()
    result = verify_ci_run(transport, UrllibArtifactDownloader(token=transport.token),
                           args.run, args.head, args.base, args.attempt)
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
