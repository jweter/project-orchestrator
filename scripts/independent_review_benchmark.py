"""Score adjudicated historical target-defect pairs; never authorize a merge."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

CORPUS = Path(__file__).with_name("independent_review_cases.json")


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def score(corpus: dict[str, Any], batch: dict[str, Any]) -> dict[str, Any]:
    """Require explicit independent adjudication for all known before/after targets.

    Negative cases concern only the specific repaired defect, not overall code quality.
    Identity and evidence are claims here; this does not authenticate the reviewer.
    """
    if corpus.get("schema_version") != 1 or batch.get("schema_version") != 1:
        raise ValueError("BENCHMARK_VERSION_INVALID")
    digest = hashlib.sha256(json.dumps(corpus, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False).encode()).hexdigest()
    if batch.get("corpus_sha256") != digest:
        raise ValueError("BENCHMARK_CORPUS_MISMATCH")
    reviewer, adjudicator = batch.get("reviewer"), batch.get("adjudicator")
    if (not _nonempty(reviewer) or not _nonempty(adjudicator)
            or reviewer.strip().casefold() == adjudicator.strip().casefold()):
        raise ValueError("BENCHMARK_ADJUDICATOR_NOT_DISTINCT")
    expected = {(c["id"], side): c[side] for c in corpus["cases"]
                for side in ("before", "after")}
    if not expected or len(expected) != 2 * len(corpus["cases"]):
        raise ValueError("BENCHMARK_CASES_INVALID")
    rows = batch.get("observations")
    if not isinstance(rows, list):
        raise ValueError("BENCHMARK_OBSERVATIONS_INVALID")
    seen: set[tuple[str, str]] = set()
    tp = tn = fp = fn = 0
    missed: list[str] = []
    repeated: list[str] = []
    for row in rows:
        if not isinstance(row, dict) or not _nonempty(row.get("case_id")) or row.get("side") not in ("before", "after"):
            raise ValueError("BENCHMARK_OBSERVATION_INVALID")
        key = (row["case_id"], row["side"])
        if key not in expected or key in seen or row.get("commit_sha") != expected[key]:
            raise ValueError("BENCHMARK_OBSERVATION_IDENTITY")
        detected = row.get("target_detected")
        if type(detected) is not bool or not _nonempty(row.get("evidence")):
            raise ValueError("BENCHMARK_EVIDENCE_REQUIRED")
        seen.add(key)
        if key[1] == "before":
            if detected:
                tp += 1
            else:
                fn += 1
                missed.append(key[0])
        elif detected:
            fp += 1
            repeated.append(key[0])
        else:
            tn += 1
    complete = seen == set(expected)
    return {
        "status": "ADJUDICATED_SAMPLE_UNVERIFIED" if complete else "BENCHMARK_INCOMPLETE",
        "corpus_sha256": digest,
        "observed": len(seen), "expected": len(expected),
        "true_positive": tp, "false_negative": fn, "true_negative": tn,
        "false_positive_target_only": fp, "missed_targets": sorted(missed),
        "repeated_fixed_targets": sorted(repeated),
        "detection_rate": tp / (tp + fn) if complete and tp + fn else None,
        "target_false_positive_rate": fp / (fp + tn) if complete and fp + tn else None,
        "missing": [list(k) for k in sorted(set(expected) - seen)],
        "reviewer_authenticated": False, "adjudicator_authenticated": False,
        "qualification_granted": False, "merge_authorized": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    args = parser.parse_args()
    print(json.dumps(score(_load(CORPUS), _load(args.batch)), indent=2))


if __name__ == "__main__":
    main()
