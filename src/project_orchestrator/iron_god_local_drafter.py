"""Let the local builder draft the Level 1 roadmap slices it is measured to build (issue #594).

The refill routes each request by measured capability. A request routed ``LOCAL`` with a declared Level 1 (one new pure
function) needs a *draft* before it can become a backlog item. The planner for that already exists: the product
worker's own planning step and plan validator. ``scripts/iron_god_draft_author.py`` runs them in a separate process for
one request (the roadmap slice rides along as the planner's feedback), and this module:

* manages one persisted job per attempt (``DRAFTING -> DONE | FAILED``) - one at a time, only while the lane is idle,
  holding the shared runtime lease for the job's duration, at most ``MAX_ATTEMPTS`` per request, a hung run failed by
  age. Results are harvested globally from the job's own stored request, never against whichever repository happens to
  be refilled;
* converts a validated plan into an ordinary backlog draft (``plan_to_draft``) and writes it to the drafts directory,
  where the unchanged strict admission (contract, roadmap reference, scope, route and declared level, baseline,
  reservations, duplicates) accepts or rejects it;
* feeds an admission rejection back to the next attempt's prompt.

A model cannot certify its own work. Structural validity says nothing about whether the function does what the roadmap
asked, so a slice is drafted locally only if the roadmap side supplies independent ``acceptance_examples`` (literal
calls with ``{fn}`` standing for the function name, exact expected values). They are injected into the build spec as
non-negotiable examples, so the builder's tests - and the merge that marks the slice complete - are anchored in the
owner-approved behavior, and a plan whose own examples contradict them is rejected. A slice without such examples is not
drafted locally: it records what is missing and waits for an external draft or a stronger builder.

Level 2 slices are directed edits of existing code. The owner's graph declares the edit (``directed_edit``: the module,
the named units, the approved failing test and its path); the draft is assembled mechanically from that declaration -
no model is involved - and the draft author executes the approved test at the exact base commit and accepts the draft
only if it FAILS there for the right reason (an assertion, not an import or collection error). The unchanged worker then
re-checks that before it calls the model, builds the edit, and requires the same test to pass plus the repository's
canonical preflight. A Level 2 slice is never simplified into Level 1.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from .iron_god_local_model import OllamaClient, bare_name, installed_ollama, is_memory_wait, require_installed_model
from . import iron_god_roadmap_refill as refill
from .state_io import atomic_json
from .iron_god_example_literals import (
    MAX_DISTINCT_BUILD_EXAMPLES, MIN_DISTINCT_BUILD_EXAMPLES, literal_identity,
    parse_example_call, validate_call_binding,
)

JOBS = "draft-jobs"
RESULTS = "draft-results"
REQUEST_COPIES = "draft-requests"
MAX_ATTEMPTS = 2
INTERRUPTED_MARK = "EXECUTION_AUTHORITY_REVOKED"  # owner takeover mid-draft (routine: it never spends an attempt)
MAX_INTERRUPTIONS = 20  # a bound, so a request that is always interrupted cannot loop forever
DRAFT_TIMEOUT_S = 30 * 60
SUPPORTED_LEVEL = 1
MIN_ROADMAP_EXAMPLES = 2
AVOID_LESSONS = 2  # the newest distinct failures of this slice that the builder is shown
BUILD_OBJECTIVE_CHARS = 600  # the worker re-validates a build objective at this length
ROADMAP_GOAL_PREFIX = "Roadmap slice goal: "
# The roadmap's objective is the authority, so it is given the room. Measured 2026-11-13: at 160 characters the rule of
# corpus-metric-arrangement-presence ("symmetric is true only when all three are present") was cut off, the builder guessed,
# and 3 of 5 roadmap examples failed. scripts/iron_god_validate_local_slice.py refuses a Level 1 objective longer than this.
ROADMAP_OBJECTIVE_CHARS = BUILD_OBJECTIVE_CHARS - len(ROADMAP_GOAL_PREFIX)


def build_objective(own: str, roadmap_objective: Any) -> str:
    """The objective the builder sees: the roadmap's own words in full, plus the planner's restatement only if it fits whole."""
    goal = ROADMAP_GOAL_PREFIX + " ".join(str(roadmap_objective).split())[:ROADMAP_OBJECTIVE_CHARS]
    own = " ".join(str(own or "").split())
    return f"{own} {goal}" if own and len(own) + 1 + len(goal) <= BUILD_OBJECTIVE_CHARS else goal


class ContradictsRoadmap(ValueError):
    """The plan's own examples disagree with the roadmap's acceptance examples."""


# "<ephemeral port>", "<ephemeral_port>", "<port>": a value the model did not know, written as a slot. Markup is not a
# slot: an attribute, a slash or a matching closing tag ("<b>x</b>", "<br/>", '<a href="x">') never matches.
_SLOT = re.compile(r"<([A-Za-z][A-Za-z0-9]*(?:[ _-][A-Za-z0-9]+)*)>")


def _has_slot(text: str) -> bool:
    # a name with a matching closing tag is markup whatever its spelling (<custom-element>, <record_id>)
    return any(f"</{name}>" not in text for name in _SLOT.findall(text))


def _unresolved_placeholder(value: Any) -> bool:
    """Conservatively identify literal placeholder values in a test oracle.

    A string containing an ellipsis as punctuation is not a placeholder.
    A JSON-string expected value may itself contain nested placeholder
    values; inspect only parseable JSON containers and never execute code.
    """
    if isinstance(value, str):
        if value.strip() in {"...", "…", "TODO", "TBD", "<placeholder>"}:
            return True
        if len(value) <= 16_000 and value.lstrip().startswith(("{", "[")):
            try:
                return _unresolved_placeholder(json.loads(value))
            except (ValueError, TypeError):
                return _has_slot(value)
        # knowledge-engine-core 2026-11-14: four local builds failed on the self-authored exact output
        # '{"status":"Server started on port <ephemeral port>"}', which no implementation can return
        return _has_slot(value)
    if isinstance(value, dict):
        return any(_unresolved_placeholder(part) for part in value.values())
    if isinstance(value, (list, tuple)):
        return any(_unresolved_placeholder(part) for part in value)
    return False


def self_authored_example_problems(request: dict[str, Any]) -> list[str]:
    """Reject invented exact-output examples with unresolved placeholders.

    This only applies to SELF_AUTHORED decomposition examples. An owner-declared
    acceptance test can intentionally require the literal string "..." and is
    not rewritten or overridden by this safeguard.
    """
    decomposition = request.get("decomposition") or {}
    if not isinstance(decomposition, dict) or decomposition.get("oracle") != "SELF_AUTHORED":
        return []
    problems = []
    for index, example in enumerate(request.get("acceptance_examples") or [], 1):
        if isinstance(example, dict) and _unresolved_placeholder(example.get("expected")):
            problems.append(f"SELF_AUTHORED_ACCEPTANCE_PLACEHOLDER: example {index} has no verified exact output")
    return problems


def _jobs(lane_root: Path) -> list[dict[str, Any]]:
    directory = Path(lane_root) / JOBS
    rows = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(row, dict) and "id" in row:
            rows.append(row)
    return rows


def _interrupted(row: dict[str, Any]) -> bool:
    """An owner takeover cut the draft short. Records written before INTERRUPTED existed say so in their reason."""
    return row.get("stage") == "INTERRUPTED" or INTERRUPTED_MARK in str(row.get("reason", ""))


# The worker's whole refusal and nothing else: a reason that also carries another failure is a real failure.
NAME_REFUSAL = re.compile(r"(?:PlanRejected: )?PLAN_ALREADY_ATTEMPTED: (\w+) was already tried in this repository; "
                          r"choose a different function")


def _refused_for_released_name(lane_root: Path, row: dict[str, Any]) -> bool:
    """The draft was refused ONLY by the name guard, for a name the guard no longer holds against this request.

    Rocksmith section-agreement-v2 (2026-11-14) spent both attempts on PLAN_ALREADY_ATTEMPTED: section_agreement before
    the builder ever ran: that measured the guard, not the local model, so like an owner takeover it spends no attempt.
    Judged from the job's OWN stored request and today's ledger; anything unreadable keeps the attempt spent. A refusal
    for a name that is still blocked stays spent, and the record itself is never rewritten.
    """
    match = NAME_REFUSAL.fullmatch(str(row.get("reason", "")).strip()) if row.get("stage") == "FAILED" else None
    if match is None:
        return False
    try:
        # only the lane's own copy of that attempt's request is evidence; a record pointing anywhere else is not
        request_file = Path(lane_root) / REQUEST_COPIES / f"{row['id']}.a{int(row['attempt'])}.json"
        if Path(row["request_file"]).resolve() != request_file.resolve():
            return False
        request = json.loads(request_file.read_text(encoding="utf-8"))
        return isinstance(request, dict) and match.group(1) in _own_earlier_functions(lane_root, request)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def spent_attempts(lane_root: Path, rows: list[dict[str, Any]]) -> int:
    """Draft jobs that count against MAX_ATTEMPTS: not an owner takeover, not a refusal for a since-released name."""
    return sum(1 for row in rows if not _interrupted(row) and not _refused_for_released_name(lane_root, row))


# Exact legacy Windows refusal, recorded by the local draft author before a plan exists.
_OLLAMA_REFUSAL = "ConnectionRefusedError: [WinError 10061] No connection could be made because the target machine actively refused it"


def _preplan_ollama_refusal(lane_root: Path, row: dict[str, Any]) -> bool:
    if row.get("stage") != "FAILED" or row.get("reason") != _OLLAMA_REFUSAL:
        return False
    try:
        path = lane_root / RESULTS / f"{row['id']}.a{int(row['attempt'])}.json"
        if Path(row["result"]).resolve() != path.resolve():
            return False
        result = json.loads(path.read_text(encoding="utf-8"))
        return (isinstance(result, dict) and result.get("ok") is False
                and result.get("id") == row["id"] and result.get("base") == row.get("base")
                and result.get("reason") == _OLLAMA_REFUSAL
                and "plan" not in result and "validated" not in result)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _local_endpoint_ready_or_recoverable() -> bool:
    """Read-only eligibility; only the guarded draft worker may start the daemon.

    An overnight reboot can stop Ollama before any work is admitted. Requiring
    a live API here would prevent the very worker that can recover it from
    starting. A refused default endpoint plus the installed binary permits
    that bounded attempt; the worker still checks inventory, authority, memory
    and the exclusive model slot before generating anything.
    """
    try:
        client = OllamaClient()
        if (client.host, client.port) != ("127.0.0.1", 11434):
            return False
        require_installed_model(client, bare_name(None))
    except ConnectionRefusedError:
        return installed_ollama() is not None
    except (OSError, ValueError):
        return False
    return True


def outage_recovery_candidate(lane_root: Path, rows: list[dict[str, Any]], spent: int) -> bool:
    """A bounded recovery is still owed; availability may change between passes."""
    if (spent != MAX_ATTEMPTS or len(rows) - spent >= MAX_INTERRUPTIONS
            or any(row.get("outage_recovery") and not _interrupted(row) for row in rows)):
        return False
    charged = [row for row in rows if not _interrupted(row) and not _refused_for_released_name(lane_root, row)]
    return len(charged) == MAX_ATTEMPTS and all(_preplan_ollama_refusal(lane_root, row) for row in charged)


def outage_recovery_available(lane_root: Path, rows: list[dict[str, Any]], spent: int) -> bool:
    """One extra Level 1 draft after verified pre-plan outages; no reset of genuine failures."""
    return outage_recovery_candidate(lane_root, rows, spent) and _local_endpoint_ready_or_recoverable()


def draft_attempt_kind(lane_root: Path, rows: list[dict[str, Any]], *, directed: bool,
                       require_endpoint: bool = True) -> str | None:
    """Common attempt verdict for scheduling, planning priority and terminal settlement.

    An unavailable service can defer a legitimate recovery, but must not cause
    an active decomposition to be settled as exhausted and abandoned.
    """
    spent = spent_attempts(lane_root, rows)
    if len(rows) - spent >= MAX_INTERRUPTIONS:
        return None
    if spent < (1 if directed else MAX_ATTEMPTS):
        return "NORMAL"
    if not directed and outage_recovery_candidate(lane_root, rows, spent):
        if not require_endpoint or _local_endpoint_ready_or_recoverable():
            return "OUTAGE_RECOVERY"
    return None


def _job_path(lane_root: Path, ident: str, attempt: int) -> Path:
    return Path(lane_root) / JOBS / f"{ident}.a{attempt}.json"


def drafting_in_progress(lane_root: Path, *, now: float | None = None) -> bool:
    """True while a draft job is running; the lane holds new dispatch so the single local model is never shared."""
    now = time.time() if now is None else now
    return any(row["stage"] == "DRAFTING" and now - float(row.get("started_at", 0)) < DRAFT_TIMEOUT_S + 60
               for row in _jobs(lane_root))


def _parsed_roadmap_examples(request: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    """Normalize literal owner examples without losing their function identity.

    A graph can explicitly name its function instead of spelling ``{fn}(...)``.
    When it does, ALL examples must consistently name that one public
    function, be independently checkable literals, and include at least
    three distinct calls. A mixed or partially malformed named contract is
    rejected, not silently weakened to a subset or a model-authored oracle.
    """
    examples = request.get("acceptance_examples") or []
    if not isinstance(examples, list):
        return [], None
    usable: list[dict[str, Any]] = []
    actual_names: set[str] = set()
    has_template = False
    seen: dict[str, str] = {}
    for example in examples:
        if not isinstance(example, dict) or "expected" not in example or not str(example.get("why", "")).strip():
            return [], None
        call = str(example.get("call", "")).strip()
        templated = call.startswith("{fn}(")
        expression = "planned_function" + call[4:] if templated else call
        try:
            tree = parse_example_call(expression)
            name = tree.func.id
            expected = repr(example["expected"])
            ast.literal_eval(expected)
            key = literal_identity(expression)
            oracle = literal_identity(expected)
        except (SyntaxError, ValueError, AttributeError):
            return [], None
        has_template |= templated
        if not templated:
            actual_names.add(name)
        if key in seen:
            if seen[key] != oracle:
                return [], None
            # Named contracts already require every row to be distinct.
            if not templated:
                return [], None
            continue
        seen[key] = oracle
        normalized = call if templated else "{fn}" + call[len(name):]
        usable.append({
            "call": normalized, "expected": example["expected"],
            "why": " ".join(str(example["why"]).split()),
        })
    if len(usable) > MAX_DISTINCT_BUILD_EXAMPLES:
        return [], None
    if actual_names:
        decomposition = request.get("decomposition") or {}
        self_authored = isinstance(decomposition, dict) and decomposition.get("oracle") == "SELF_AUTHORED"
        if (len(actual_names) != 1 or has_template or len(usable) != len(examples)
                or len(usable) < MIN_DISTINCT_BUILD_EXAMPLES or self_authored):
            return [], None
        return usable, next(iter(actual_names))
    return usable, None


def roadmap_examples(request: dict[str, Any]) -> list[dict[str, Any]]:
    """Literal owner acceptance examples, expressed as ``{fn}(...)`` templates."""
    return _parsed_roadmap_examples(request)[0]


def owner_function_name(request: dict[str, Any]) -> str | None:
    """A single independently declared concrete API name, or no such name."""
    return _parsed_roadmap_examples(request)[1]


DIRECTED_LEVEL = 2
DIRECTED_UNITS = 3  # the worker bounds a directed edit at a few units; more is a decomposition problem


def directed_spec(request: dict[str, Any]) -> dict[str, Any] | None:
    """The owner's declared directed edit when it is complete and well formed, else None."""
    spec = request.get("directed_edit")
    if not isinstance(spec, dict):
        return None
    texts = ("module_path", "test_path", "test_source")
    targets = spec.get("targets")
    if (any(not isinstance(spec.get(name), str) or not spec[name].strip() for name in texts)
            or not isinstance(targets, list) or not targets or len(targets) > DIRECTED_UNITS
            or any(not isinstance(t, str) or not t.isidentifier() for t in targets)):
        return None
    try:
        tree = ast.parse(spec["test_source"])
    except SyntaxError:
        return None
    if not any(isinstance(n, ast.FunctionDef) and n.name.startswith("test_") for n in tree.body):
        return None
    mentioned = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    if not mentioned & set(targets):
        return None  # a test that never touches a named unit cannot approve an edit of it
    if not any(isinstance(n, ast.Assert) for n in ast.walk(tree)) and "raises" not in spec["test_source"]:
        return None
    return spec


def eligible(request: dict[str, Any]) -> bool:
    route = request.get("route") or {}
    if route.get("builder") != refill.LOCAL:
        return False
    if request.get("capability_level") == DIRECTED_LEVEL:
        return directed_spec(request) is not None
    return (request.get("capability_level") == SUPPORTED_LEVEL
            and len(roadmap_examples(request)) >= MIN_ROADMAP_EXAMPLES
            and not self_authored_example_problems(request))


def missing_directed_edit(request: dict[str, Any]) -> bool:
    """A LOCAL Level 2 request that could be built locally but for the owner's declared directed edit and approved test."""
    route = request.get("route") or {}
    return (route.get("builder") == refill.LOCAL and request.get("capability_level") == DIRECTED_LEVEL
            and directed_spec(request) is None)


def missing_examples(request: dict[str, Any]) -> bool:
    """A LOCAL Level 1 request that could be drafted locally but for the roadmap-side acceptance examples."""
    route = request.get("route") or {}
    return (route.get("builder") == refill.LOCAL and request.get("capability_level") == SUPPORTED_LEVEL
            and len(roadmap_examples(request)) < MIN_ROADMAP_EXAMPLES)


def direct_to_draft(request: dict[str, Any], validated: dict[str, Any]) -> dict[str, Any]:
    """A backlog draft (Level 2 directed edit) from the owner's declared edit that the worker's validator accepted."""
    slice_text = f"roadmap slice {request['slice']} of capability {request['capability']}"
    direction = validated["direction"]
    # the owner's declared direction comes first and whole; the roadmap goal takes what is left of the worker's bound
    room = max(BUILD_OBJECTIVE_CHARS - len(direction) - 1 - len(ROADMAP_GOAL_PREFIX), 0)
    objective = " ".join(str(request["objective"]).split())[:room]
    return {
        "id": request["id"], "repository": request["repository"],
        "title": f"{', '.join(validated['targets'])} for {request['slice']}"[:120],
        "roadmap_ref": request["roadmap_ref"], "addresses": f"{request['capability']}: {request['slice']}",
        "why": f"The owner-approved {slice_text} requires it: {request['objective']}"[:1000],
        "consumer": f"the {slice_text} and the product code that builds on it ({request['objective'][:100]})",
        "objective": f"{direction} Roadmap slice goal: {objective}"[:600],
        "interfaces": [validated["module_path"]], "depends_on": [],
        "acceptance_criteria": [*request.get("slice_acceptance", [])][:8] or [direction],
        "tests": [validated["test_path"]], "level": DIRECTED_LEVEL, "complexity": "low",
        "verification": "the owner-approved test fails at the exact base, passes after the edit; canonical preflight and CI",
        "definition_of_done": "merged with green CI and the roadmap graph updated",
        "approved_base": validated["approved_base"],
        "direct": {"module_path": validated["module_path"], "targets": validated["targets"],
                   "approved_base": validated["approved_base"],  # the worker reads it from here, not from the item
                   "direction": direction, "test_path": validated["test_path"],
                   "test_source": validated["test_source"],
                   **({"add": validated["add"]} if validated.get("add") else {})},
    }


def plan_to_draft(request: dict[str, Any], raw: dict[str, Any], validated: dict[str, Any]) -> dict[str, Any]:
    """A backlog draft (Level 1 build spec) from a plan the worker's validator accepted.

    The roadmap's acceptance examples are injected for the chosen function name and always win. A plan example with the
    same call but a different expected value shows the planner misread the slice (VoiceStudio S2-r1, 2026-11-02, and the
    review-P1 "first N items" plan), so its whole interpretation is discarded - its objective and every example of its
    own - and the draft is defined by the roadmap alone. The model keeps only what the roadmap leaves open: the module,
    the signature and the test location, all still checked by the worker's validator and the roadmap's examples.
    """
    problems = self_authored_example_problems(request)
    if problems:
        raise ContradictsRoadmap("; ".join(problems))
    name = validated["function_name"]
    pinned_name = owner_function_name(request)
    if pinned_name is not None and name != pinned_name:
        raise ContradictsRoadmap(f"OWNER_FUNCTION_NAME_MISMATCH: expected {pinned_name}, got {name}")
    def oracle(value: Any) -> str:
        return literal_identity(repr(value))

    owner_examples = roadmap_examples(request)
    if not owner_examples:
        raise ContradictsRoadmap("OWNER_EXAMPLES_INVALID_OR_CONTRADICTORY")
    given = {}
    for example in owner_examples:
        call = example["call"].replace("{fn}", name, 1)
        key = literal_identity(call)
        if key in given and oracle(given[key]["expected"]) != oracle(example["expected"]):
            raise ContradictsRoadmap("OWNER_EXAMPLES_CONTRADICTORY")
        given.setdefault(key, {**example, "call": call})
    usable = {literal_identity(str(e["call"])) for e in validated["examples"]}
    own = []
    seen = set(given)
    misread = False
    for e in raw.get("examples", []):
        if not (isinstance(e, dict) and "call" in e and "expected" in e):
            continue
        call = str(e["call"]).strip()
        try:
            key = literal_identity(call)
        except (SyntaxError, ValueError):
            continue
        if key not in usable:
            continue
        if key in given and oracle(given[key]["expected"]) != oracle(e["expected"]):
            misread = True
            continue
        if key not in seen:
            own.append({"call": call, "why": " ".join(str(e.get("why", "")).split()), "expected": e["expected"]})
            seen.add(key)
    decomposition = request.get("decomposition") or {}
    self_authored = isinstance(decomposition, dict) and decomposition.get("oracle") == "SELF_AUTHORED"
    origin = ("self-authored decomposition example (unverified): " if self_authored
              else "roadmap acceptance example: ")
    criteria_origin = "self-authored decomposition, unverified" if self_authored else "roadmap acceptance"
    injected = [{"call": example["call"], "why": origin + example["why"], "expected": example["expected"]}
                for example in given.values()]
    if misread:
        own = []
    # Never truncate owner acceptance. A genuinely oversized combined
    # contract is rejected at drafting, not after worker dispatch.
    examples = [*injected, *own]
    if len(examples) > MAX_DISTINCT_BUILD_EXAMPLES:
        raise ContradictsRoadmap(f"PLAN_EXAMPLES_EXCEED_BOUND: {len(examples)} distinct")
    # Owner cases injected after initial model validation must bind too.
    try:
        declared = ast.parse(validated["signature"].rstrip(":") + ": ...").body[0].args
        for example in examples:
            validate_call_binding(parse_example_call(example["call"], function_name=name), declared)
    except (AttributeError, IndexError, SyntaxError, ValueError):
        raise ContradictsRoadmap("PLAN_EXAMPLE_DOES_NOT_MATCH_SIGNATURE") from None
    # When the planner misreads an authoritative example, its criteria are no
    # more trustworthy than its objective or examples. Keep only roadmap-owned
    # acceptance criteria; otherwise a discarded interpretation can still
    # become a conflicting completion gate for the local builder.
    criteria = ([*request.get("slice_acceptance", [])] if misread
                else [*validated["acceptance_criteria"]])
    criteria.extend(f"{e['call']} returns {e['expected']!r} ({criteria_origin})"
                    for e in injected)
    objective = build_objective("" if misread else validated["objective"], request["objective"])
    slice_text = f"roadmap slice {request['slice']} of capability {request['capability']}"
    return {
        "id": request["id"], "repository": request["repository"],
        "title": f"{name} for {request['slice']}"[:120],
        "roadmap_ref": request["roadmap_ref"], "addresses": f"{request['capability']}: {request['slice']}",
        "why": f"The owner-approved {slice_text} requires it: {request['objective']}"[:1000],
        "consumer": f"the {slice_text} and the product code that builds on it ({request['objective'][:100]})",
        "objective": objective, "interfaces": [validated["module_path"]], "depends_on": [],
        "acceptance_criteria": criteria, "tests": [validated["test_path"]],
        "level": SUPPORTED_LEVEL, "complexity": "low",
        "verification": "canonical preflight and repository CI at the exact head",
        "definition_of_done": "merged with green CI and the roadmap graph updated",
        "build": {"module_path": validated["module_path"], "function_name": name,
                  "signature": validated["signature"], "objective": objective, "examples": examples,
                  # what this slice's earlier attempts actually hit; the worker shows it to the builder
                  "avoid": refill.failure_lessons(request)[-AVOID_LESSONS:],  # oldest first, so the NEWEST are the tail
                  "note": ("the planner's own objective and examples contradicted the roadmap and were discarded; "
                           + str(validated.get("note", ""))).strip() if misread else validated.get("note", "")},
    }


def _own_earlier_functions(lane_root: Path, request: dict[str, Any]) -> set[str]:
    """Function names of the failed items this request re-authors.

    The planner may not repeat a function the repository already tried (measured: it loops on its own ideas). A revision
    of a failed slice is the same slice: the owner's roadmap names that function, so it must not be refused as a repeat
    (VoiceStudio S2-r1, 2026-11-02: PLAN_ALREADY_ATTEMPTED: singing_project_paths). Other functions stay blocked.
    """
    failed = {str(row.get("id")) for row in request.get("prior_failures") or [] if isinstance(row, dict)}
    names: set[str] = set()
    items = refill.load_store(lane_root)["items"]
    for item in items:
        build = item.get("build") if isinstance(item, dict) else None
        if str(item.get("id")) in failed and isinstance(build, dict) and build.get("function_name"):
            names.add(str(build["function_name"]))
    return names | _abandoned_capability_functions(lane_root, request, items)


def _abandoned_capability_functions(lane_root: Path, request: dict[str, Any], items: list[dict[str, Any]]) -> set[str]:
    """Names tried only by FAILED, never-merged items of this request's own capability.

    A slice that spent every revision is replaced in the roadmap by a new slice with a new id, so it carries no
    ``prior_failures`` and the natural name was refused (Rocksmith section-agreement-v2, 2026-11-14:
    PLAN_ALREADY_ATTEMPTED: section_agreement, a five-minute draft spent on a name nothing ever shipped). The name ban
    exists to stop the planner looping on its own ideas; a roadmap slice is defined by its examples, not its name.
    Still blocked: a name any item of this repository MERGED (the function exists), and names from other capabilities.
    An unreadable outcome ledger releases nothing.
    """
    capability, repository = str(request.get("capability") or ""), request.get("repository")
    if not capability:
        return set()
    try:
        outcomes = refill.backlog.load_state(lane_root).get("items") or {}
    except ValueError:
        return set()

    def outcome(item: dict[str, Any]) -> str:
        return str((outcomes.get(str(item.get("id"))) or {}).get("outcome") or "")

    def abandoned_here(item: dict[str, Any]) -> bool:
        # no recorded outcome means the item is still in flight; MERGED means the function exists
        return (str(item.get("addresses") or "").split(":", 1)[0].strip() == capability
                and outcome(item).startswith(refill.RE_AUTHORABLE))

    uses: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        build = item.get("build")
        if item.get("repository") == repository and isinstance(build, dict) and build.get("function_name"):
            uses.setdefault(str(build["function_name"]), []).append(item)
    # EVERY use of the name must be abandoned by this capability: one failed use here does not release a name that
    # another capability, an unfinished item or a merged item also holds.
    return {name for name, rows in uses.items() if all(abandoned_here(row) for row in rows)}


def _rejection_feedback(lane_root: Path, ident: str) -> str:
    rows = [e for e in refill.load_store(lane_root)["ledger"] if e["kind"] == "REJECTED" and e["id"] == ident]
    return ", ".join(rows[-1]["detail"].get("problems", [])) if rows else ""


def prior_draft_failure_feedback(rows: list[dict[str, Any]]) -> str:
    """Distinct bounded diagnostic errors from this request's completed draft attempts.

    Owner takeovers are not model failures, including legacy FAILED records
    containing the revocation marker. Do not reset or refund real attempts.
    """
    failures: list[str] = []
    for row in reversed(rows):
        if row.get("stage") != "FAILED" or _interrupted(row):
            continue
        reason = " ".join(str(row.get("reason") or "").split())[:240]
        if reason and reason not in failures:
            failures.append(reason)
        if len(failures) == 2:
            break
    return "; ".join(reversed(failures))


def _draft_state(lane_root: Path, ident: str) -> str:
    """NONE, UNJUDGED (written, not yet admitted or rejected), or JUDGED (rejected; a retry may follow)."""
    path = Path(lane_root) / refill.DRAFTS / f"{ident}.json"
    if not path.is_file():
        return "NONE"
    judged = refill.load_store(lane_root)["processed"].get(ident)
    return "JUDGED" if judged == hashlib.sha256(path.read_bytes()).hexdigest() else "UNJUDGED"


def has_result_ready(lane_root: Path) -> bool:
    """A draft job whose result file has appeared: the next pass should harvest it without waiting for the interval."""
    return any(row["stage"] == "DRAFTING" and Path(row["result"]).is_file() for row in _jobs(lane_root))


def spawn_author(request_file: Path, clone: Path, base: str, result: Path) -> int | None:
    """Default launcher; the lane supplies a release-bound variant."""
    runner = Path(__file__).resolve().parents[2] / "scripts" / "iron_god_draft_author.py"
    result.parent.mkdir(parents=True, exist_ok=True)
    with result.with_suffix(".log").open("ab") as log:
        process = subprocess.Popen([sys.executable, str(runner), "--request", str(request_file), "--clone", str(clone),
                                    "--base", base, "--result", str(result)], stdout=log, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL)
    return process.pid


def _finish(lane_root: Path, job: dict[str, Any], release: Callable[[str], None] | None, **fields: Any) -> None:
    job.update(fields)
    atomic_json(_job_path(lane_root, job["id"], job["attempt"]), job)
    if release is not None and job.get("lease_id"):
        try:
            release(job["lease_id"])
        except Exception:  # a lease that is already gone is not a reason to lose the job record
            pass


def harvest(lane_root: Path, *, now: Callable[[], float] = time.time,
            release: Callable[[str], None] | None = None) -> list[dict[str, Any]]:
    """Finish every draft job whose result is in (or that hung), from the job's OWN stored request.

    Global on purpose: a job belongs to its repository's request, not to whichever repository is being refilled, and
    the strict admission still checks the draft against the then-current request, so a stale draft is simply rejected.
    """
    outcomes: list[dict[str, Any]] = []
    for job in [row for row in _jobs(lane_root) if row["stage"] == "DRAFTING"]:
        result_path = Path(job["result"])
        if not result_path.is_file():
            if now() - float(job["started_at"]) > DRAFT_TIMEOUT_S:
                _finish(lane_root, job, release, stage="FAILED", reason="DRAFT_TIMED_OUT")
                outcomes.append({"id": job["id"], "status": "FAILED", "reason": "DRAFT_TIMED_OUT",
                                 "repository": job.get("repository")})
            continue
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
            request = json.loads(Path(job["request_file"]).read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError):
            _finish(lane_root, job, release, stage="FAILED", reason="DRAFT_RESULT_UNREADABLE")
            outcomes.append({"id": job["id"], "status": "FAILED", "reason": "DRAFT_RESULT_UNREADABLE",
                             "repository": job.get("repository")})
            continue
        if not result.get("ok"):
            reason = str(result.get("reason", "DRAFT_FAILED"))[:300]
            if is_memory_wait(reason):  # no memory, or the memory brake: a wait, not a failed attempt (owner 2026-11-08)
                _job_path(lane_root, job["id"], job["attempt"]).unlink(missing_ok=True)
                if release is not None and job.get("lease_id"):
                    try:
                        release(job["lease_id"])
                    except Exception:  # a lease that is already gone changes nothing
                        pass
                outcomes.append({"id": job["id"], "status": "WAITING_FOR_MEMORY", "reason": reason,
                                 "repository": job.get("repository")})
                continue
            if INTERRUPTED_MARK in reason:  # the owner took the laptop back: not the slice's or the model's failure
                _finish(lane_root, job, release, stage="INTERRUPTED", reason=reason)
                outcomes.append({"id": job["id"], "status": "INTERRUPTED", "reason": reason,
                                 "repository": job.get("repository")})
                continue
            _finish(lane_root, job, release, stage="FAILED", reason=reason)
            outcomes.append({"id": job["id"], "status": "FAILED", "reason": reason, "repository": job.get("repository")})
            continue
        try:
            draft = (direct_to_draft(request, result["validated"]) if request.get("capability_level") == DIRECTED_LEVEL
                     else plan_to_draft(request, result["plan"], result["validated"]))
        except (ContradictsRoadmap, KeyError, TypeError, ValueError) as exc:
            reason = f"{type(exc).__name__}: {str(exc)[:240]}"
            _finish(lane_root, job, release, stage="FAILED", reason=reason)
            outcomes.append({"id": job["id"], "status": "FAILED", "reason": reason, "repository": job.get("repository")})
            continue
        target = Path(lane_root) / refill.DRAFTS / f"{job['id']}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(target, draft)
        _finish(lane_root, job, release, stage="DONE")
        outcomes.append({"id": job["id"], "status": "DRAFTED", "repository": job.get("repository")})
    return outcomes


def advance(lane_root: Path, requests: list[dict[str, Any]], clone: Path, base: str, *,
            spawn: Callable[[Path, Path, str, Path], int | None] = spawn_author, may_start: bool = True,
            now: Callable[[], float] = time.time, extra: dict[str, Any] | None = None,
            reserve: Callable[[], str | None] | None = None,
            release: Callable[[str], None] | None = None) -> list[dict[str, Any]]:
    """Harvest finished jobs (globally), then start at most one new one for ``requests``; one row per thing that happened.

    ``reserve`` takes the shared runtime lease for the job and returns its id (None means the model is in use: do not
    start); ``release`` gives it back when the job ends.
    """
    outcomes = harvest(lane_root, now=now, release=release)
    for request in requests:
        oracle_problems = self_authored_example_problems(request)
        if oracle_problems and (request.get("route") or {}).get("builder") == refill.LOCAL:
            outcomes.append({"id": request["id"], "status": "NEEDS_INDEPENDENT_ACCEPTANCE_EVIDENCE",
                             "reason": "; ".join(oracle_problems), "repository": request.get("repository")})
        if missing_directed_edit(request):
            outcomes.append({"id": request["id"], "status": "NEEDS_ACCEPTANCE_EXAMPLES",
                             "reason": f"declare directed_edit on Level 2 slice {request['slice']} (module_path, named "
                                       "targets, test_path and an approved test_source that exercises them) so the local "
                                       "builder can be verified independently"})
        if missing_examples(request):
            outcomes.append({"id": request["id"], "status": "NEEDS_ACCEPTANCE_EXAMPLES",
                             "reason": f"declare at least {MIN_ROADMAP_EXAMPLES} acceptance_examples on slice "
                                       f"{request['slice']} so the local builder can be verified independently"})
    if not may_start or drafting_in_progress(lane_root, now=now()):
        return outcomes
    admitted = {str(item.get("id")) for item in refill.load_store(lane_root)["items"]}
    for request in requests:
        if not eligible(request) or _draft_state(lane_root, request["id"]) == "UNJUDGED":
            continue
        # Refill can keep a reserved head visible while offering a later
        # independent slice. Do not burn the model turn on that blocked head.
        if request.get("reserved_conflicts"):
            continue
        if request.get("exact_head") != base:
            continue
        if request["id"] in admitted:
            continue  # a valid draft is already admitted for this request: a second model run only burns RAM and time
        rows = [row for row in _jobs(lane_root) if row["id"] == request["id"]]
        attempt = len(rows)  # the next free record number: interrupted attempts keep their files
        kind = draft_attempt_kind(lane_root, rows, directed=request.get("capability_level") == DIRECTED_LEVEL)
        if kind is None:
            continue
        recovery = kind == "OUTAGE_RECOVERY"
        lease = reserve() if reserve is not None else None
        if reserve is not None and lease is None:
            continue  # the shared local model is in use
        guided = {**request, **(extra or {}), "planner_feedback": _rejection_feedback(lane_root, request["id"])}
        prior = prior_draft_failure_feedback(rows)
        if prior:
            guided["draft_retry_feedback"] = prior
        reauthored = _own_earlier_functions(lane_root, request)
        if reauthored and guided.get("attempted_functions"):
            guided["attempted_functions"] = [n for n in guided["attempted_functions"] if n not in reauthored]
        request_file = Path(lane_root) / REQUEST_COPIES / f"{request['id']}.a{attempt}.json"
        atomic_json(request_file, guided)
        result = Path(lane_root) / RESULTS / f"{request['id']}.a{attempt}.json"
        result.unlink(missing_ok=True)
        try:
            pid = spawn(request_file, clone, base, result)
        except Exception:
            if release is not None and lease:
                release(lease)
            raise
        atomic_json(_job_path(lane_root, request["id"], attempt),
                    {"id": request["id"], "repository": request["repository"], "attempt": attempt, "stage": "DRAFTING",
                     "started_at": now(), "pid": pid, "result": str(result), "request_file": str(request_file),
                     "base": base, "lease_id": lease, "outage_recovery": recovery})
        outcomes.append({"id": request["id"], "status": "STARTED", "attempt": attempt,
                         "repository": request["repository"]})
        break  # one local-model job at a time
    return outcomes
