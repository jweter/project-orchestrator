"""Run the autonomous portfolio merger once.

``--dry-run`` only reads GitHub and prints what the merger would do (no promotion, merge or ledger write); it is safe to
run at any time. A live pass changes GitHub, so it runs only while owner control is AUTHORIZED, exactly like the
independent PR controller, and writes durable evidence under ``<state-root>/portfolio-merger/``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_repo_root = Path(__file__).resolve().parents[1]
for _root in (str(_repo_root), str(_repo_root / "src")):
    if _root not in sys.path:
        sys.path.insert(0, _root)

from project_orchestrator import iron_god_portfolio_merger as portfolio_merger  # noqa: E402
from project_orchestrator.human_ownership import owner_control_status  # noqa: E402
from project_orchestrator import merge_train, merge_train_executor, merge_train_github, merge_train_priority  # noqa: E402


def run(state_root: Path | None, dry_run: bool) -> tuple[int, dict]:
    if not dry_run:
        if state_root is None:
            return 2, {"status": "STATE_ROOT_REQUIRED", "acted": False}
        status = owner_control_status(state_root)
        if status != "AUTHORIZED":
            return 2, {"status": status, "acted": False}
    def guard() -> str | None:  # re-checked before every promotion and merge, like the controller's per-command veto
        if dry_run or state_root is None:
            return None
        status = owner_control_status(state_root)
        return None if status == "AUTHORIZED" else status

    rows = portfolio_merger.cycle(state_root or Path("."), dry_run=dry_run, guard=guard)
    failed = [r for r in rows if r.get("decision") in {"REPOSITORY_QUERY_FAILED", "PR_PROCESSING_FAILED", "MERGE_FAILED"}]
    return (1 if failed else 0), {"status": "DRY_RUN" if dry_run else "RECONCILED", "acted": not dry_run, "rows": rows}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-root", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--stack-frontier", metavar="REPOSITORY", help="Read-only dependency frontier; never merge")
    parser.add_argument("--stage-stack-candidate", nargs=4,
                        metavar=("REPOSITORY", "BARE_CHECKOUT", "PARENT", "CHILD"),
                        help="Stage a local candidate only; no GitHub mutation")
    parser.add_argument("--observe-stack-publication", nargs=3,
                        metavar=("REPOSITORY", "PARENT", "CHILD"),
                        help="Read live publication identities; never write")
    parser.add_argument("--stack-priority", metavar="REPOSITORY", help="Read-only downstream dependency impact ranking")
    args = parser.parse_args()
    if args.stack_priority:
        from dataclasses import asdict

        if args.stack_frontier or args.stage_stack_candidate or args.observe_stack_publication:
            parser.error("choose exactly one stack operation")
        if args.stack_priority not in portfolio_merger.PORTFOLIO_REPOS:
            parser.error("repository outside authorized portfolio")
        try:
            rows = merge_train_priority.rank(merge_train.observe(args.stack_priority))
        except Exception as exc:
            print(json.dumps({"status": "OBSERVATION_BLOCKED", "acted": False,
                              "error_class": type(exc).__name__}))
            return 2
        print(json.dumps({"status": "OBSERVED", "acted": False,
                          "rows": [asdict(row) for row in rows]}, indent=2))
        return 0
    if args.observe_stack_publication:
        from dataclasses import asdict

        if args.stack_frontier or args.stage_stack_candidate:
            parser.error("choose exactly one stack operation")
        repository, parent, child = args.observe_stack_publication
        try:
            snapshot = merge_train_github.GitHubStackObserver().stable_snapshot(
                repository, int(parent), int(child),
            )
        except Exception as exc:
            print(json.dumps({"status": "OBSERVATION_BLOCKED", "acted": False,
                              "error_class": type(exc).__name__}))
            return 2
        print(json.dumps({"status": "OBSERVED", "acted": False,
                          "snapshot": asdict(snapshot)}, indent=2))
        return 0
    if args.stage_stack_candidate:
        from dataclasses import asdict

        repository, checkout, parent, child = args.stage_stack_candidate
        if args.dry_run or args.stack_frontier or args.state_root is None:
            parser.error("candidate staging requires state root and cannot be combined with observation")
        if repository not in portfolio_merger.PORTFOLIO_REPOS:
            parser.error("repository outside authorized portfolio")
        state_root = args.state_root.resolve()
        try:
            result = merge_train_executor.stage_observed(
                repository, Path(checkout).resolve(), int(parent), int(child),
                guard=lambda: owner_control_status(state_root) == "AUTHORIZED",
            )
        except Exception as exc:
            print(json.dumps({"status": "STAGING_BLOCKED", "acted": False,
                              "error_class": type(exc).__name__}))
            return 2
        print(json.dumps({"status": result.status, "acted": False,
                          "local_staged": True, "candidate": asdict(result)}, indent=2))
        return 0
    if args.stack_frontier:
        from dataclasses import asdict

        rows = merge_train.observe(args.stack_frontier)
        print(json.dumps({"status": "OBSERVED", "acted": False, "rows": [asdict(row) for row in rows]}, indent=2))
        return 0
    code, payload = run(args.state_root.resolve() if args.state_root else None, args.dry_run)
    print(json.dumps(payload, indent=2, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
