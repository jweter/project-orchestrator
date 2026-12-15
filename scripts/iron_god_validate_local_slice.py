"""Will the LOCAL builder accept this capability-graph slice?  (offline, deterministic)

When the capable builder's daily budget is spent the engine can still develop code, but only slices the free local model
is measured for: Level 1 (one new pure function with literal acceptance examples) and Level 2 (a directed edit with an
approved test). A slice that does not meet the local contract is not built locally, and the engine's first sign is a
silent hand-off to the capable builder or a rejected plan. This checker runs the same rules the engine applies, before
anything is committed, and says exactly what to fix. See docs/LOCAL_WORK_BACKLOG.md for the authoring contract.

Usage:
    python scripts/iron_god_validate_local_slice.py --graph engineering/capability-graph.json \
        --repository jweter/<name> --slice <slice-id> [--state-root <flow-state dir>]

Exit status 0 = no problems (the route line says whether it is executable now and routes LOCAL), 1 = problems found.
Without ``--state-root`` the measured-capability profile is not consulted and the routing check is skipped with a note.
Supply --baseline-sha from a verified checkout for real-baseline compilation; omitting it is a labelled dry run.
The caller must verify repository and checkout identity; this checker does not establish execution authority.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MAX_TEXT = 1200  # the Canon worker bounds the objective and each acceptance criterion
# What the engine's compiler reports when a graph or slice can never be executed (as opposed to waiting its turn).
AUTHORITY_ERRORS = {"CAPABILITY_GRAPH_INVALID", "SLICE_AUTHORITY_INCOMPLETE", "ALLOWED_PATHS_MISSING"}


def _slice_of(graph: dict[str, Any], slice_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    for capability in graph.get("capabilities", []):
        for candidate in capability.get("slices", []):
            if candidate.get("id") == slice_id:
                return capability, candidate
    return None


def check_slice(graph: dict[str, Any], slice_id: str, repository: str, *, profile: dict[str, Any] | None = None,
                expected_model: str | None = None, max_level: int = 2, skip_route: bool = False,
                baseline_sha: str | None = None) -> dict[str, Any]:
    """Problems that stop the local builder taking the slice, plus non-blocking notes."""
    from project_orchestrator import iron_god_local_drafter as drafter
    from project_orchestrator import iron_god_roadmap_refill as refill
    from project_orchestrator import iron_god_task_decomposer as decomposer

    problems: list[str] = []
    notes: list[str] = []
    if baseline_sha is None:
        baseline = "1" * 40
        notes.append("dry-run placeholder baseline; not exact-head evidence")
    elif (not isinstance(baseline_sha, str)
          or not re.fullmatch(r"[0-9a-f]{40}", baseline_sha)
          or len(set(baseline_sha)) == 1):
        return {"problems": ["baseline_sha must be a non-placeholder lowercase 40-character commit SHA"],
                "notes": [], "executable_now": False}
    else:
        baseline = baseline_sha
        notes.append(f"caller-supplied baseline {baseline}; checkout identity not independently verified")
    found = _slice_of(graph, slice_id)
    if found is None:
        return {"problems": [f"slice {slice_id!r} is not in the graph"], "notes": [], "executable_now": False}
    capability_row, spec = found

    level = spec.get("capability_level")
    if level not in (1, 2):
        problems.append(f"capability_level must be 1 or 2 for the local builder (found {level!r}); anything higher goes to the capable builder")

    for label, text in [("objective", spec.get("objective")), *((f"acceptance[{i}]", a) for i, a in enumerate(spec.get("acceptance") or []))]:
        if not isinstance(text, str) or not text.strip():
            problems.append(f"{label} must be a non-empty string")
        elif len(text) > MAX_TEXT:
            problems.append(f"{label} is {len(text)} characters; the local worker accepts at most {MAX_TEXT}")

    allowed = list(spec.get("allowed_paths") or [])
    forbidden = list(spec.get("forbidden_paths") or [])
    if not allowed:
        problems.append("allowed_paths is empty: the local builder needs to know where the code may go")

    if level == 1:
        objective_text = " ".join(str(spec.get("objective") or "").split())
        if len(objective_text) > drafter.ROADMAP_OBJECTIVE_CHARS:
            problems.append(f"the objective is {len(objective_text)} characters but the local builder is shown only the first "
                            f"{drafter.ROADMAP_OBJECTIVE_CHARS}: state the rule first and move background to the acceptance text "
                            "or the examples' 'why' (a rule the builder never sees is guessed)")
        raw = spec.get("acceptance_examples")
        if not isinstance(raw, list) or not raw:
            problems.append("a Level 1 slice needs acceptance_examples authored by a stronger agent, not left for the 7B to invent "
                            "(its own examples are often contradictory)")
        else:
            usable = drafter.roadmap_examples({"acceptance_examples": raw})
            if len(usable) != len(raw):
                problems.append("every acceptance example needs a '{fn}(...)' call with literal arguments, an 'expected' value that "
                                "is a Python literal, and a non-empty 'why'")
            if len(usable) < drafter.MIN_ROADMAP_EXAMPLES:
                problems.append(f"at least {drafter.MIN_ROADMAP_EXAMPLES} usable acceptance examples are required (found {len(usable)})")
            from project_orchestrator.iron_god_example_literals import contradictory_example_calls

            problems.extend(f"contradictory expected values for {call}" for call in contradictory_example_calls(raw))
            for example in usable:
                if decomposer.PLACEHOLDER_PATH.search(example["call"]):
                    problems.append(f"{example['call']} uses a 'path/to/' placeholder: a pure function cannot be specified against a file that does not exist")
        request_like = {"allowed_paths": allowed, "forbidden_paths": forbidden}
        if decomposer.module_for(request_like, "validator_probe", set(), lambda _p: False) is None:
            problems.append("allowed_paths hold no place for a NEW Python module (needs a code pattern such as 'pkg/**', not only tests/docs/json)")
    elif level == 2:
        if drafter.directed_spec({"directed_edit": spec.get("directed_edit"), "capability_level": 2}) is None:
            problems.append("a Level 2 slice needs a complete directed_edit (module_path, test_path, test_source, targets) with a NEW approved test file "
                            "that fails at the base for the right reason")

    # Ask the engine's compiler about the whole graph first (an invalid graph can never be built), then about this slice's
    # capability on its own: put first in the roadmap so the compiler examines it instead of whatever sits at the head of the
    # line. Authority errors are problems; waiting behind a dependency or an earlier slice is only a note.
    source = "engineering/capability-graph.json"
    # Use the same supplied baseline for both compiler calls; the optional
    # legacy dry run is explicitly labelled and is never exact-head evidence.
    whole = refill.derive(repository, baseline, graph, source, items=[], state={})
    order = list(graph.get("roadmap") or [])
    focused_graph = {**graph, "roadmap": [capability_row["id"], *[c for c in order if c != capability_row["id"]]]}
    focused = refill.derive(repository, baseline, focused_graph, source, items=[], state={})
    seen: set[str] = set()
    for derived_rows in (whole.get("direction_required", []), focused.get("direction_required", [])):
        for row in derived_rows:
            reason = str(row.get("reason"))
            if reason in AUTHORITY_ERRORS and reason not in seen:
                seen.add(reason)
                problems.append(f"the engine rejects this graph or slice: {reason} {str(row.get('evidence'))[:300]}")
    executable_now = any(r.get("slice") == slice_id for r in focused["requests"])
    if not executable_now and not seen:
        waiting = [d.get("reason") for d in focused.get("direction_required", [])]
        notes.append("not next in its capability yet (a dependency or an earlier slice comes first)"
                     + (f"; engine says {waiting}" if waiting else ""))

    if skip_route:
        notes.append("routing check skipped (no measured-capability profile supplied)")
    elif level in (1, 2):
        route = refill.route({"capability_level": level}, profile=profile, max_level=max_level,
                             expected_model=expected_model or refill.DEFAULT_MODEL)
        if route.get("builder") != refill.LOCAL:
            problems.append(f"the engine would route this slice to {route.get('builder')}: {route.get('reason')}")
        else:
            notes.append(f"routes LOCAL ({route.get('reason')})")
    return {"problems": problems, "notes": notes, "executable_now": executable_now}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that a capability-graph slice meets the local builder's contract.")
    parser.add_argument("--graph", required=True, type=Path)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--slice", required=True, dest="slice_id")
    parser.add_argument("--state-root", type=Path, default=None, help="engine flow-state directory (reads the measured model profile)")
    parser.add_argument("--baseline-sha", default=None,
                        help="caller-verified commit SHA; omit for syntax-only dry run")
    args = parser.parse_args(argv)
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str(ROOT))
    from project_orchestrator import iron_god_model_routing as model_routing
    from project_orchestrator import iron_god_roadmap_refill as refill

    graph = json.loads(args.graph.read_text(encoding="utf-8-sig"))
    profile = None
    expected_model = None
    if args.state_root is not None:
        best = model_routing.best_profile(refill.load_profiles(args.state_root))
        profile = best or refill.load_profile(args.state_root)
        expected_model = best["model"] if best else refill.DEFAULT_MODEL
    result = check_slice(graph, args.slice_id, args.repository, profile=profile, expected_model=expected_model,
                         skip_route=args.state_root is None, baseline_sha=args.baseline_sha)
    for note in result["notes"]:
        print(f"note: {note}")
    for problem in result["problems"]:
        print(f"PROBLEM: {problem}")
    print(("PASS" if not result["problems"] else "FAIL") + f" {args.slice_id} (next in its capability: {result['executable_now']})")
    return 0 if not result["problems"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
