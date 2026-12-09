"""Independent, read-only acceptance preparation for externally merged Python slices.

Use the original committed roadmap, never a model's later rewritten examples.
A successful audit is not a release of a reservation or production authority.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

from .iron_god_roadmap_refill import _matches, item_id

GRAPH = "engineering/capability-graph.json"
SHA = re.compile(r"[0-9a-f]{40}")
PATH = re.compile(r"(?:[A-Za-z_][A-Za-z0-9_]*/)*[A-Za-z_][A-Za-z0-9_]*[.]py")


class AcceptanceRefused(ValueError):
    pass


def _require(ok: bool, reason: str) -> None:
    if not ok:
        raise AcceptanceRefused(reason)


def _object(raw: str) -> dict[str, Any]:
    def unique(pairs):
        out = {}
        for key, value in pairs:
            _require(key not in out, "DUPLICATE_GRAPH_KEY")
            out[key] = value
        return out
    data = json.loads(raw, object_pairs_hook=unique)
    _require(isinstance(data, dict), "GRAPH_INVALID")
    return data


def _slice(graph: dict[str, Any], capability: str, ident: str) -> dict[str, Any]:
    caps = [c for c in graph["capabilities"] if c["id"] == capability]
    _require(len(caps) == 1, "CAPABILITY_IDENTITY_MISMATCH")
    rows = [r for r in caps[0]["slices"] if r["id"] == ident]
    _require(len(rows) == 1, "SLICE_IDENTITY_MISMATCH")
    return {k: v for k, v in rows[0].items() if k not in {"state", "verification"}}


def _literal(node: ast.AST) -> Any:
    # ast.literal_eval alone also accepts set(); restrict to plain data syntax.
    if any(isinstance(n, (ast.Call, ast.Name, ast.Attribute, ast.Starred, ast.Set))
           for n in ast.walk(node)):
        raise AcceptanceRefused("NONLITERAL_ACCEPTANCE_ARGUMENT")
    try:
        value = ast.literal_eval(node)
        # JSON roundtrip excludes bytes, complex, nonfinite values and other unusual data.
        json.dumps(value, allow_nan=False)
    except (ValueError, SyntaxError, TypeError, OverflowError) as exc:
        raise AcceptanceRefused("NONLITERAL_ACCEPTANCE_ARGUMENT") from exc
    return value


def render_owner_tests(contract: dict[str, Any], *, function: str, module: str) -> str:
    _require(isinstance(function, str) and function.isidentifier() and not function.startswith("_"),
             "INVALID_FUNCTION")
    _require(isinstance(module, str) and PATH.fullmatch(module) is not None, "INVALID_MODULE")
    import_path = module.removeprefix("src/").removesuffix(".py").replace("/", ".")
    examples = contract.get("acceptance_examples")
    _require(isinstance(examples, list) and 3 <= len(examples) <= 100, "OWNER_EXAMPLES_MISSING")
    lines = [f"from {import_path} import {function}"]
    seen = set()
    for index, example in enumerate(examples, 1):
        _require(isinstance(example, dict) and "expected" in example and bool(example.get("why")),
                 "OWNER_EXAMPLE_MALFORMED")
        call = example.get("call")
        _require(isinstance(call, str) and len(call) <= 16000, "OWNER_EXAMPLE_MALFORMED")
        if call.startswith("{fn}("):
            call = function + call[4:]
        try:
            expr = ast.parse(call, mode="eval").body
        except SyntaxError as exc:
            raise AcceptanceRefused("OWNER_EXAMPLE_MALFORMED") from exc
        _require(isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)
                 and expr.func.id == function and all(k.arg is not None for k in expr.keywords),
                 "OWNER_EXAMPLE_FUNCTION_MISMATCH")
        args = [_literal(arg) for arg in expr.args]
        kwargs = {k.arg: _literal(k.value) for k in expr.keywords}
        _require(len(kwargs) == len(expr.keywords), "DUPLICATE_KEYWORD")
        key = repr((args, sorted(kwargs.items())))
        _require(key not in seen, "DUPLICATE_OWNER_EXAMPLE")
        seen.add(key)
        expected = example["expected"]
        _require(len(repr(expected)) <= 16000, "OWNER_EXAMPLE_TOO_LARGE")
        try:
            json.dumps(expected, allow_nan=False)
        except (ValueError, TypeError) as exc:
            raise AcceptanceRefused("OWNER_EXPECTED_NOT_LITERAL") from exc
        op = "is" if expected is None or type(expected) is bool else "=="
        lines += ["", f"def test_owner_example_{index}():",
                  f"    assert {function}(*{args!r}, **{kwargs!r}) {op} {expected!r}"]
    return "\n".join(lines) + "\n"


def prepare(packet: dict[str, Any], handback: dict[str, Any], original: dict[str, Any],
            merged: dict[str, Any], changed_paths: list[str]) -> dict[str, Any]:
    spec = packet.get("slice") or {}
    ref = str(spec.get("roadmap_ref") or "")
    match = re.fullmatch(re.escape(GRAPH) + r"#([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", ref)
    _require(match is not None and spec.get("level") == 1, "UNSUPPORTED_ROADMAP_CONTRACT")
    capability, ident = match.groups()
    _require(spec.get("id") == item_id(packet["repository"], capability, ident), "PACKET_SLICE_MISMATCH")
    contract = _slice(original, capability, ident)
    _require(contract == _slice(merged, capability, ident), "OWNER_CONTRACT_CHANGED")
    _require(contract.get("capability_level") == 1, "UNSUPPORTED_ROADMAP_CONTRACT")
    plan = handback["plan"]
    build = spec.get("build") or {}
    function, module, test = (plan.get(k) for k in ("function_name", "module_path", "test_path"))
    _require(function == build.get("function_name") and module == build.get("module_path"),
             "PACKET_PLAN_MISMATCH")
    _require(all(isinstance(p, str) and PATH.fullmatch(p) for p in (module, test))
             and module != test, "INVALID_MODULE_OR_TEST")
    _require(set(changed_paths) == {module, test}, "MERGE_DIFF_OUTSIDE_EXACT_SLICE")
    allowed, forbidden = contract.get("allowed_paths"), contract.get("forbidden_paths")
    _require(isinstance(allowed, list) and bool(allowed) and all(isinstance(p, str) for p in allowed)
             and isinstance(forbidden, list) and all(isinstance(p, str) for p in forbidden),
             "OWNER_SCOPE_MISSING")
    _require(all(_matches(p, allowed) and not _matches(p, forbidden) for p in changed_paths),
             "MERGE_DIFF_OUTSIDE_OWNER_SCOPE")
    source = render_owner_tests(contract, function=function, module=module)
    digest = hashlib.sha256(json.dumps(contract, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    return {"slice_id": spec["id"], "contract_sha256": digest, "test_source": source,
            "example_count": len(contract["acceptance_examples"]), "module": module, "test": test}


def _git(checkout: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(checkout), *args], capture_output=True, text=True,
                            encoding="utf-8", errors="strict", timeout=60, check=True)
    return result.stdout.strip()


def audit(checkout: Path, packet: dict[str, Any], handback: dict[str, Any],
          publication: dict[str, Any], *, current_main_sha: str | None = None) -> dict[str, Any]:
    """Prepare tests from exact commit objects. Never modify Git or the live lane.

    For native recovery require the fresh main checkout, not only the historical
    squash. A caller must separately establish remote freshness.
    """
    external = publication.get("external_merge_observed") or {}
    base, head, merge = packet.get("base_sha"), external.get("head_sha"), external.get("merge_sha")
    _require(all(isinstance(s, str) and SHA.fullmatch(s) and s != "0"*40 for s in (base, head, merge))
             and head != publication.get("head_sha"), "CHANGED_HEAD_REQUIRED")
    repo = packet["repository"]
    _require(publication.get("repository") == repo and handback.get("repository") == repo
             and handback.get("packet_id") == packet["packet_id"]
             and handback.get("head_sha") == publication.get("head_sha"),
             "PACKET_PUBLICATION_MISMATCH")
    _require(_git(checkout, "remote", "get-url", "origin") in
             (f"https://github.com/{repo}.git", f"https://github.com/{repo}"), "REPOSITORY_MISMATCH")
    target = merge if current_main_sha is None else current_main_sha
    _require(isinstance(target, str) and SHA.fullmatch(target) is not None and target != "0"*40,
             "INVALID_CURRENT_MAIN")
    _require(Path(_git(checkout, "rev-parse", "--show-toplevel")).resolve() == checkout.resolve()
             and _git(checkout, "rev-parse", "HEAD") == target
             and not _git(checkout, "status", "--porcelain", "--untracked-files=all"),
             "CHECKOUT_NOT_CLEAN_EXACT_TARGET")
    _git(checkout, "merge-base", "--is-ancestor", base, merge)
    parent = _git(checkout, "rev-list", "--parents", "-n", "1", merge).split()
    _require(len(parent) == 2 and parent[0] == merge, "SQUASH_PARENT_UNVERIFIED")
    changed = _git(checkout, "diff", "--name-only", "--no-renames", parent[1], merge).splitlines()
    result = prepare(packet, handback, _object(_git(checkout, "show", f"{base}:{GRAPH}")),
                     _object(_git(checkout, "show", f"{merge}:{GRAPH}")), changed)
    _require(not _git(checkout, "diff", "--name-only", head, merge, "--", result["module"], result["test"]),
             "MERGED_SLICE_DIFFERS_FROM_REVIEWED_HEAD")
    if current_main_sha is not None:
        _git(checkout, "merge-base", "--is-ancestor", merge, target)
        _require(not _git(checkout, "diff", "--name-only", merge, target, "--", result["module"], result["test"]),
                 "CURRENT_MAIN_SLICE_CHANGED")
        current = prepare(packet, handback, _object(_git(checkout, "show", f"{base}:{GRAPH}")),
                          _object(_git(checkout, "show", f"{target}:{GRAPH}")), changed)
        _require(current == result, "CURRENT_MAIN_CONTRACT_CHANGED")
    return {**result, "packet_id": packet["packet_id"], "repository": repo, "base_sha": base,
            "verified_checkout_sha": target, "current_main_sha": current_main_sha,
            "reviewed_head_sha": head, "merge_sha": merge, "merge_parent": parent[1],
            "status": "INDEPENDENT_OWNER_TESTS_PREPARED", "authority_mutated": False,
            "reservation_released": False, "native_preflight_verified": False,
            "remote_review_verified": False}

def _strict_pass(result: dict[str, Any]) -> bool:
    return (isinstance(result, dict) and result.get("ok") is True
            and type(result.get("returncode")) is int and result["returncode"] == 0
            and not result.get("baseline_match"))


class NativeCheckRefused(AcceptanceRefused):
    """Failure-only diagnostic; never an acceptance receipt."""

    def __init__(self, reason: str, result: Any):
        super().__init__(reason)
        record = result if isinstance(result, dict) else {}
        rc = record.get("returncode")
        command = record.get("command")
        output = "\n".join(str(record.get(key) or "")[:16000]
                           for key in ("failure_diagnostic", "output_tail"))
        # Extract bounded identifiers only; no arbitrary stdout, parameter values,
        # exception messages, environment variables or credentials in this report.
        markers = ("ModuleNotFoundError", "ImportError", "AssertionError",
                   "PermissionError", "TimeoutError", "FileNotFoundError",
                   "MemoryError", "SyntaxError", "OSError", "WinError")
        self.diagnostic = {
            "reason": reason,
            "returncode": rc if type(rc) is int else None,
            "baseline_match": record.get("baseline_match") is True,
            "command_kind": ("canonical_preflight" if command == "python engineering/preflight.py"
                             else "environment_preparation" if command == "prepare repository environment"
                             else "dependency_probe" if command == "probe Core fixture dependency"
                             else "pytest" if isinstance(command, str) and command.startswith("python -m pytest ")
                             else "unknown"),
            "environment_blocked": record.get("environment") in ("FAILED", "DEPENDENCY_BLOCKED"),
            "failure_types": [marker for marker in markers
                              if re.search(r"\b" + marker + r"\b", output)],
            "failed_tests": list(dict.fromkeys(re.findall(
                r"(?m)^FAILED\s+((?:tests|tools)/[A-Za-z0-9_/.-]+[.]py(?:::[A-Za-z_][A-Za-z0-9_]*){0,3})",
                output)))[:12],
        }


def verify_native(checkout: Path, scratch: Path, packet: dict[str, Any], handback: dict[str, Any],
                  publication: dict[str, Any], *, main_head: Callable[[str], str],
                  check: Callable[[], None], targeted: Callable[..., dict[str, Any]],
                  preflight: Callable[..., dict[str, Any]]) -> dict[str, Any]:
    """Run independent owner tests and canonical preflight on the fresh exact main.

    Call through the existing native worker environment, authority and resource
    fence. This returns evidence only; the supervisor still owns remote review
    verification and the matching reservation compare-and-set.
    """
    check()
    current = main_head(packet["repository"])
    initial = audit(checkout, packet, handback, publication, current_main_sha=current)
    source = initial["test_source"]
    scratch = scratch.resolve(strict=True)
    checkout = checkout.resolve(strict=True)
    _require(scratch != checkout and checkout not in scratch.parents,
             "VERIFICATION_SCRATCH_INSIDE_CHECKOUT")
    with tempfile.TemporaryDirectory(prefix="external-acceptance-", dir=scratch) as temp:
        test = Path(temp) / "test_independent_owner_contract.py"
        test.write_text(source, encoding="utf-8", newline="\n")
        check()
        repo_result = targeted(checkout, initial["test"], check, 600)
        if not _strict_pass(repo_result):
            raise NativeCheckRefused("REPOSITORY_TARGETED_TESTS_FAILED", repo_result)
        check()
        owner_result = targeted(checkout, str(test), check, 600)
        summary = str(owner_result.get("output_tail") or "")
        passed = re.findall(r"\b(\d+) passed\b", summary)
        if not (_strict_pass(owner_result) and passed == [str(initial["example_count"])]
                and not re.search(r"\b\d+ (?:skipped|xfailed|xpassed|failed|errors?|deselected)\b", summary)
                and test.read_text(encoding="utf-8") == source):
            raise NativeCheckRefused("INDEPENDENT_OWNER_TESTS_FAILED_OR_INCOMPLETE", owner_result)
        check()
        native = preflight(checkout, check, 7200)
        if not (_strict_pass(native) and native.get("command") == "python engineering/preflight.py"):
            raise NativeCheckRefused("EXACT_CURRENT_MAIN_PREFLIGHT_FAILED", native)
        check()
        _require(main_head(packet["repository"]) == current, "CURRENT_MAIN_MOVED_DURING_VERIFICATION")
        _require(audit(checkout, packet, handback, publication, current_main_sha=current) == initial,
                 "VERIFICATION_EVIDENCE_CHANGED")
        _require(test.read_text(encoding="utf-8") == source, "OWNER_TEST_SOURCE_CHANGED")
    return {**{key: value for key, value in initial.items() if key != "test_source"},
            "status": "NATIVE_ACCEPTANCE_VERIFIED", "native_preflight_verified": True,
            "owner_test_source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "repository_targeted_verified": True, "owner_examples_verified": initial["example_count"],
            "native_returncode": 0, "remote_review_verified": False}

def binding(packet: dict[str, Any], handback: dict[str, Any], publication: dict[str, Any]) -> str:
    """Bind the immutable recovery inputs; polling metadata is deliberately excluded."""
    data = [packet, handback, publication.get("repository"), publication.get("pr"),
            publication.get("head_sha"), publication.get("external_merge_observed")]
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def receipt_path(lane, packet_id: str) -> Path:
    _require(re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", packet_id) is not None,
             "INVALID_PACKET_ID")
    return lane.reports / f"{packet_id}-external-native-acceptance.json"


def make_receipt(evidence: dict[str, Any], packet: dict[str, Any], handback: dict[str, Any],
                 publication: dict[str, Any], *, release_sha: str, generation: int,
                 supervisor_id: str, now: str) -> dict[str, Any]:
    return {**evidence, "schema_version": 1, "input_sha256": binding(packet, handback, publication),
            "release_sha": release_sha, "owner_generation": generation,
            "supervisor_instance_id": supervisor_id, "verified_at_utc": now}
