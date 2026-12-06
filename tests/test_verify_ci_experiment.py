from __future__ import annotations

from copy import deepcopy
import hashlib
import io
import json
import zipfile

import pytest

from engineering.ci_experiment_context import digest, summarize_context
from engineering.run_ci_shard import partition
from engineering.verify_ci_experiment import COUNT, REPOSITORY, ROOT, SPLIT, verify_ci_run
from tests.test_ci_experiment_context import ENVIRONMENT

HEAD, BASE, CHECKOUT = "a" * 40, "b" * 40, "c" * 40
RUN_ID = 123
RUN_PATH = f"{ROOT}/actions/runs/{RUN_ID}"
IDENTITY = {"GITHUB_REPOSITORY": REPOSITORY, "GITHUB_RUN_ID": str(RUN_ID),
            "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": CHECKOUT}


class Fixture:
    def __init__(self):
        self.run = {"id": RUN_ID, "run_attempt": 1, "head_sha": HEAD, "event": "pull_request",
                    "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "success",
                    "repository": {"id": 10, "full_name": REPOSITORY}, "pull_requests": [],
                    "updated_at": "2026-12-06T10:05:00Z"}
        self.commit = {"sha": CHECKOUT, "parents": [{"sha": BASE}, {"sha": HEAD}]}
        self.jobs = [{"name": f"Windows tests ({i})", "started_at": "2026-12-06T10:00:00Z",
                      "completed_at": "2026-12-06T10:04:00Z"} for i in range(COUNT)]
        self.jobs.append({"name": "test", "started_at": "2026-12-06T10:04:00Z",
                          "completed_at": "2026-12-06T10:05:00Z"})
        for job in self.jobs:
            job.update(head_sha=HEAD, run_id=RUN_ID, run_attempt=1, status="completed", conclusion="success")
        ids = [f"tests/test_{i}.py::test_x" for i in range(8)]
        rows = []
        profile = {}
        self.artifacts = []
        self.bytes = {}
        for i, shard in enumerate(partition(ids, COUNT, split_modules=SPLIT)):
            costs = {node.split("::")[0]: 10 for node in shard}
            row = {"count": COUNT, "index": i, "collected": ids, "selected": shard,
                   "finished": shard, "module_ms": costs, "native_context": {
                       "schema_version": 1, "identity": IDENTITY,
                       "tracked_test_inputs_sha256": "d" * 64,
                       "environment": ENVIRONMENT, "environment_sha256": digest(ENVIRONMENT)}}
            rows.append(row)
            for name in costs:
                profile[name] = {"cases": 1, "milliseconds": 10}
            self.put(f"ci-shard-{i}", f"shard-{i}.json", row)
        self.put("ci-module-timings", "module-timings.json", {"schema": 1, "modules": profile})
        self.put("ci-experiment-context", "experiment-context.json", summarize_context(rows, IDENTITY))

    def put(self, name, member, payload):
        existing = next((a for a in self.artifacts if a["name"] == name), None)
        if existing is not None:
            self.artifacts.remove(existing)
        aid = existing["id"] if existing else len(self.artifacts) + 1
        url = f"https://api.github.com{ROOT}/actions/artifacts/{aid}/zip"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(member, json.dumps(payload))
        blob = buffer.getvalue()
        self.bytes[url] = blob
        self.artifacts.append({"id": aid, "name": name, "size_in_bytes": len(blob), "expired": False,
                               "workflow_run": {"id": RUN_ID, "head_sha": HEAD,
                                                "repository_id": 10, "head_repository_id": 10},
                               "created_at": "2026-12-06T10:03:00Z" if name.startswith("ci-shard-")
                               else "2026-12-06T10:04:30Z",
                               "archive_download_url": url,
                               "digest": "sha256:" + hashlib.sha256(blob).hexdigest()})

    def payload(self, name):
        row = next(a for a in self.artifacts if a["name"] == name)
        with zipfile.ZipFile(io.BytesIO(self.bytes[row["archive_download_url"]])) as archive:
            return json.loads(archive.read(archive.namelist()[0]))

    def get_json(self, path):
        return deepcopy({RUN_PATH: self.run,
                         f"{RUN_PATH}/attempts/1/jobs?per_page=100": {"jobs": self.jobs, "total_count": len(self.jobs)},
                         f"{RUN_PATH}/artifacts?per_page=100": {"artifacts": self.artifacts, "total_count": len(self.artifacts)},
                         f"{ROOT}/commits/{CHECKOUT}": self.commit}[path])

    def get_bytes(self, url):
        return self.bytes[url]


def test_replay_verifies_coverage_context_and_archive_integrity():
    fixture = Fixture()
    result = verify_ci_run(fixture, fixture, RUN_ID, HEAD, BASE)
    assert result["state"] == "REPLAY_VERIFIED"
    assert result["test_count"] == 8
    assert len(result["artifact_receipts"]) == 6
    assert result["checkout_sha"] == CHECKOUT
    assert result["authority"] == "OBSERVATION_ONLY"
    assert result["matching"] == "NOT_ESTABLISHED"


@pytest.mark.parametrize("kind", ["attempt", "job", "expired", "digest", "wrong_url", "wrong_time",
    "wrong_head", "missing", "duplicate", "checkout", "coverage", "profile", "context"])
def test_replay_fails_closed(kind):
    fixture = Fixture()
    first = fixture.artifacts[0]
    if kind == "attempt":
        fixture.run["run_attempt"] = 2
    elif kind == "job":
        fixture.jobs[0]["conclusion"] = "failure"
    elif kind == "expired":
        first["expired"] = True
    elif kind == "digest":
        first["digest"] = "sha256:" + "0" * 64
    elif kind == "wrong_url":
        first["archive_download_url"] = "https://example.com/zip"
    elif kind == "wrong_time":
        first["created_at"] = "2026-12-06T09:00:00Z"
    elif kind == "wrong_head":
        first["workflow_run"]["head_sha"] = "f" * 40
    elif kind == "missing":
        fixture.artifacts.pop()
    elif kind == "duplicate":
        fixture.artifacts.append(deepcopy(first))
    elif kind == "checkout":
        fixture.commit["parents"].reverse()
    elif kind == "coverage":
        row = fixture.payload("ci-shard-0")
        row["finished"] = []
        fixture.put("ci-shard-0", "shard-0.json", row)
    elif kind == "profile":
        profile = fixture.payload("ci-module-timings")
        profile["modules"].clear()
        fixture.put("ci-module-timings", "module-timings.json", profile)
    else:
        context = fixture.payload("ci-experiment-context")
        context["test_count"] = 99
        fixture.put("ci-experiment-context", "experiment-context.json", context)
    with pytest.raises(ValueError):
        verify_ci_run(fixture, fixture, RUN_ID, HEAD, BASE)


def test_replay_rejects_run_changed_during_verification():
    fixture = Fixture()
    original = fixture.get_json
    reads = 0
    def changed(path):
        nonlocal reads
        data = original(path)
        if path == RUN_PATH:
            reads += 1
            if reads == 2:
                data["run_attempt"] = 2
        return data
    fixture.get_json = changed
    with pytest.raises(ValueError, match="run changed"):
        verify_ci_run(fixture, fixture, RUN_ID, HEAD, BASE)


def test_replay_uses_exact_checkout_weighted_assignment(monkeypatch):
    import base64

    fixture = Fixture()
    ids = fixture.payload("ci-shard-0")["collected"]
    profile = {node.split("::")[0]: {"cases": 1, "milliseconds": (index + 1) * 100}
               for index, node in enumerate(ids)}
    raw = json.dumps({"schema": 1, "modules": profile}).encode()
    from engineering.verify_ci_experiment import PROFILE_PATH
    profile_response = {
        "path": PROFILE_PATH, "type": "file", "encoding": "base64",
        "size": len(raw), "content": base64.b64encode(raw).decode(),
        "sha": hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(),
    }
    original = fixture.get_json
    def get_json(path):
        if path == f"{ROOT}/contents/{PROFILE_PATH}?ref={CHECKOUT}":
            return deepcopy(profile_response)
        return original(path)
    monkeypatch.setattr(fixture, "get_json", get_json)
    for i, selected in enumerate(partition(ids, COUNT, profile, split_modules=SPLIT)):
        row = fixture.payload(f"ci-shard-{i}")
        row.update(selected=selected, finished=selected,
                   module_ms={node.split("::")[0]: 10 for node in selected},
                   assignment_profile_sha256=digest(profile))
        fixture.put(f"ci-shard-{i}", f"shard-{i}.json", row)
    result = verify_ci_run(fixture, fixture, RUN_ID, HEAD, BASE)
    assert result["test_count"] == len(ids)
    assert result["assignment_profile_sha256"] == digest(profile)
    profile_response["sha"] = "0" * 40
    with pytest.raises(ValueError, match="Git blob mismatch"):
        verify_ci_run(fixture, fixture, RUN_ID, HEAD, BASE)


def test_replay_rejects_inconsistent_assignment_fingerprints():
    fixture = Fixture()
    row = fixture.payload("ci-shard-0")
    row["assignment_profile_sha256"] = "f" * 64
    fixture.put("ci-shard-0", "shard-0.json", row)
    with pytest.raises(ValueError, match="inconsistent assignment"):
        verify_ci_run(fixture, fixture, RUN_ID, HEAD, BASE)
