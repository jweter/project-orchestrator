"""Bind independently collected review outputs and adjudications to blind packets.

All identities remain claims. This is descriptive calibration, not authentication,
reviewer qualification, policy activation, or merge authority.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from scripts.independent_review_benchmark import CORPUS, score
from scripts.independent_review_blind import BASELINES, _digest

ID = re.compile(r"[0-9a-f]{32}")
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_JSON = 12_000_000


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("CALIBRATION_DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _read(path: Path) -> tuple[dict, str]:
    if not path.is_file() or path.stat().st_size > MAX_JSON:
        raise ValueError("CALIBRATION_FILE_MISSING_OR_TOO_LARGE")
    raw = path.read_bytes()
    if len(raw) > MAX_JSON:
        raise ValueError("CALIBRATION_FILE_TOO_LARGE")
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    if not isinstance(obj, dict) or type(obj.get("schema_version")) is not int or obj["schema_version"] != 1:
        raise ValueError("CALIBRATION_SCHEMA_INVALID")
    return obj, hashlib.sha256(raw).hexdigest()


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _index(rows: object, key: str, pattern: re.Pattern) -> dict:
    if not isinstance(rows, list):
        raise ValueError("CALIBRATION_ROWS_INVALID")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get(key), str) or not pattern.fullmatch(row[key]):
            raise ValueError("CALIBRATION_ROW_ID_INVALID")
        if row[key] in result:
            raise ValueError("CALIBRATION_DUPLICATE_ID")
        result[row[key]] = row
    return result


def calibrate(corpus: dict, baselines: dict, prepared: Path, submissions: Path,
              adjudication_path: Path, *, expected_key_sha256: str) -> dict:
    """Use a separately recorded evaluator-key digest, never infer missing results."""
    answer, _ = _read(prepared / "evaluator/answer-key.json")
    manifest, _ = _read(prepared / "reviewer/manifest.json")
    if (not isinstance(expected_key_sha256, str) or not DIGEST.fullmatch(expected_key_sha256)
            or _digest(answer) != expected_key_sha256
            or answer.get("corpus_sha256") != _digest(corpus)
            or answer.get("baselines_sha256") != _digest(baselines)
            or answer.get("reviewer_manifest_sha256") != _digest(manifest)
            or answer.get("qualification_granted") is not False):
        raise ValueError("CALIBRATION_PREPARED_BATCH_MISMATCH")
    public = _index(manifest.get("packets"), "packet_id", ID)
    private = _index(answer.get("packets"), "packet_id", ID)
    if not public or public.keys() != private.keys():
        raise ValueError("CALIBRATION_PACKET_SET_MISMATCH")
    expected = {(c["id"], side): (c, side) for c in corpus["cases"] for side in ("before", "after")}
    targets = {}
    packets = {}
    for pid, row in public.items():
        packet, raw_sha = _read(prepared / "reviewer" / f"{pid}.json")
        bound = private[pid]
        if (packet.get("packet_id") != pid or raw_sha != row.get("packet_sha256")
                or raw_sha != bound.get("packet_sha256") or packet.get("advisory_only") is not True):
            raise ValueError("CALIBRATION_PACKET_DIGEST_MISMATCH")
        context = packet.get("context")
        if not isinstance(context, list) or not context or any(
                not isinstance(c, dict) or not _text(c.get("path")) for c in context):
            raise ValueError("CALIBRATION_CONTEXT_INVALID")
        paths = {c["path"] for c in context}
        if len(paths) != len(context):
            raise ValueError("CALIBRATION_CONTEXT_INVALID")
        observations = bound.get("observations")
        if not isinstance(observations, list) or not observations:
            raise ValueError("CALIBRATION_TARGET_MAP_INVALID")
        for item in observations:
            if not isinstance(item, dict):
                raise ValueError("CALIBRATION_TARGET_MAP_INVALID")
            key = (item.get("case_id"), item.get("side"))
            if not all(isinstance(x, str) for x in key) or key not in expected or key in targets:
                raise ValueError("CALIBRATION_TARGET_MAP_INVALID")
            c, side = expected[key]
            if (bound.get("repository") != c["repository"] or bound.get("head") != c[side]
                    or item.get("commit_sha") != c[side]
                    or bound.get("merge_base") != baselines["cases"][c["id"]]["merge_base"]
                    or c["path"] not in paths
                    or any(item.get(k) != c[k] for k in ("target", "source", "severity"))):
                raise ValueError("CALIBRATION_TARGET_MAP_INVALID")
            targets[key] = pid
        packets[pid] = (raw_sha, paths)
    if set(targets) != set(expected):
        raise ValueError("CALIBRATION_TARGET_MAP_INCOMPLETE")

    adjudication, adjudication_sha = _read(adjudication_path)
    if adjudication.get("answer_key_sha256") != expected_key_sha256:
        raise ValueError("CALIBRATION_ADJUDICATION_BATCH_MISMATCH")
    reviewer, adjudicator = adjudication.get("reviewer"), adjudication.get("adjudicator")
    if (not _text(reviewer) or not _text(adjudicator)
            or reviewer.strip().casefold() == adjudicator.strip().casefold()):
        raise ValueError("CALIBRATION_IDENTITY_NOT_DISTINCT")
    results = {}
    for pid, (packet_sha, paths) in packets.items():
        path = submissions / f"{pid}.json"
        if not path.exists():
            continue
        result, raw_sha = _read(path)
        if (result.get("packet_id") != pid or result.get("packet_sha256") != packet_sha
                or result.get("reviewer") != reviewer):
            raise ValueError("CALIBRATION_REVIEW_OUTPUT_IDENTITY")
        reviewed = result.get("reviewed_paths")
        if (not isinstance(reviewed, list) or not all(_text(p) for p in reviewed)
                or len(set(reviewed)) != len(reviewed) or not set(reviewed).issubset(paths)
                or type(result.get("completed")) is not bool):
            raise ValueError("CALIBRATION_REVIEW_COVERAGE_INVALID")
        if not _text(result.get("summary")):
            raise ValueError("CALIBRATION_REVIEW_SUMMARY_REQUIRED")
        findings = _index(result.get("findings"), "finding_id", ID)
        for finding in findings.values():
            if (finding.get("severity") not in ("P0", "P1", "P2", "P3")
                    or not _text(finding.get("path")) or finding["path"] not in paths
                    or not _text(finding.get("description")) or not _text(finding.get("evidence"))):
                raise ValueError("CALIBRATION_FINDING_INVALID")
        results[pid] = {"sha256": raw_sha, "complete": result["completed"] and set(reviewed) == paths,
                        "finding_ids": set(findings)}
    # The evaluator must bind every assertion to the actual original submission.
    rows = adjudication.get("observations")
    if not isinstance(rows, list):
        raise ValueError("CALIBRATION_ADJUDICATION_INVALID")
    scored = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("CALIBRATION_ADJUDICATION_INVALID")
        key = (row.get("case_id"), row.get("side"))
        if not all(isinstance(x, str) for x in key) or key not in targets or key in seen:
            raise ValueError("CALIBRATION_ADJUDICATION_TARGET_INVALID")
        seen.add(key)
        pid = targets[key]
        result = results.get(pid)
        if (row.get("packet_id") != pid or result is None or not result["complete"]
                or row.get("review_output_sha256") != result["sha256"]
                or type(row.get("target_detected")) is not bool or not _text(row.get("evidence"))):
            raise ValueError("CALIBRATION_ADJUDICATION_EVIDENCE_INVALID")
        refs = row.get("finding_ids")
        if (not isinstance(refs, list) or not all(isinstance(x, str) for x in refs)
                or len(set(refs)) != len(refs) or not set(refs).issubset(result["finding_ids"])
                or bool(refs) != row["target_detected"]):
            raise ValueError("CALIBRATION_FINDING_REFERENCES_INVALID")
        c, side = expected[key]
        scored.append({"case_id": c["id"], "side": side, "commit_sha": c[side],
                       "target_detected": row["target_detected"], "evidence": row["evidence"]})
    summary = score(corpus, {"schema_version": 1, "corpus_sha256": _digest(corpus),
                            "reviewer": reviewer, "adjudicator": adjudicator, "observations": scored})
    return {**summary, "answer_key_sha256": expected_key_sha256, "adjudication_file_sha256": adjudication_sha,
            "review_packets_expected": len(packets), "review_packets_received": len(results),
            "review_packets_complete": sum(r["complete"] for r in results.values()),
            "review_output_sha256": {pid: r["sha256"] for pid, r in sorted(results.items())},
            "evidence_basis": "digest_bound_claims_not_authenticated_review",
            "qualification_granted": False, "merge_authorized": False}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prepared", type=Path)
    parser.add_argument("submissions", type=Path)
    parser.add_argument("adjudication", type=Path)
    parser.add_argument("--expected-key-sha256", required=True)
    args = parser.parse_args()
    print(json.dumps(calibrate(json.loads(CORPUS.read_text(encoding="utf-8")),
                               json.loads(BASELINES.read_text(encoding="utf-8")),
                               args.prepared, args.submissions, args.adjudication,
                               expected_key_sha256=args.expected_key_sha256), indent=2))


if __name__ == "__main__":
    main()
