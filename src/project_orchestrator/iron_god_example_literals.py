"""Safe, non-evaluating argument validation for generated acceptance tests."""

from __future__ import annotations

import ast


def validate_example_argument(node: ast.AST, *, function_name: str) -> None:
    """Accept literals and only three direct built-in nonfinite float constants.

    These are needed for independent NaN/infinity acceptance cases. Never
    evaluate an expression, permit arbitrary constructors, or accept a
    constructor when the imported subject would shadow the builtin.
    """
    if (
        function_name != "float"
        and isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "float"
        and len(node.args) == 1
        and not node.keywords
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
        and node.args[0].value in {"nan", "inf", "-inf"}
    ):
        return
    ast.literal_eval(node)

# Single syntax-identity contract for planning, worker validation and recovery.
# Mapping order and the contents of string literals are deliberately preserved.
MIN_DISTINCT_BUILD_EXAMPLES = 3
MAX_DISTINCT_BUILD_EXAMPLES = 8


def literal_identity(expression: str) -> str:
    return ast.dump(ast.parse(expression.strip(), mode="eval").body, include_attributes=False)


def literal_pair(call: str, expected_expression: str) -> tuple[str, str]:
    return literal_identity(call), literal_identity(expected_expression)


def parse_example_call(expression: str, *, function_name: str | None = None) -> ast.Call:
    """Parse a direct literal call without evaluating code or expanding arguments."""
    tree = ast.parse(expression.strip(), mode="eval").body
    if not isinstance(tree, ast.Call) or not isinstance(tree.func, ast.Name):
        raise ValueError("not a direct function call")
    name = tree.func.id
    if name.startswith("_") or (function_name is not None and name != function_name):
        raise ValueError("not the planned public function")
    keywords = [kw.arg for kw in tree.keywords]
    if None in keywords or len(keywords) != len(set(keywords)):
        raise ValueError("expanded or repeated keyword")
    for arg in [*tree.args, *(kw.value for kw in tree.keywords)]:
        validate_example_argument(arg, function_name=name)
    return tree


def validate_call_binding(call: ast.Call, declared: ast.arguments) -> None:
    """Check required arguments and binding, without evaluating annotations/defaults.

    Preserve the existing bounded fixed-argument policy: no expansion, extra
    positional arguments or arbitrary kwargs, even for variadic signatures.
    """
    positional = [a.arg for a in [*declared.posonlyargs, *declared.args]]
    positional_only = {a.arg for a in declared.posonlyargs}
    keyword_only = {a.arg for a in declared.kwonlyargs}
    required = set(positional[:len(positional) - len(declared.defaults)])
    required.update(a.arg for a, default in zip(declared.kwonlyargs, declared.kw_defaults, strict=True)
                    if default is None)
    keywords = [kw.arg for kw in call.keywords]
    bound_positional = set(positional[:len(call.args)])
    if (len(call.args) > len(positional) or None in keywords
            or len(keywords) != len(set(keywords))
            or any(k in positional_only or k not in set(positional) | keyword_only
                   or k in bound_positional for k in keywords)
            or not required <= bound_positional | set(keywords)):
        raise ValueError("literal call does not bind to signature")

def contradictory_example_calls(rows: list) -> list[str]:
    """Diagnose conflicting literal oracles even when the contract is rejected.

    This reports the original call spelling; no partial contract is admitted.
    """
    seen: dict[str, str] = {}
    conflicts: list[str] = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("call"), str) or "expected" not in row:
            continue
        call = row["call"].strip()
        expression = "planned_function" + call[4:] if call.startswith("{fn}(") else call
        try:
            parse_example_call(expression)
            expected = repr(row["expected"])
            ast.literal_eval(expected)
            key, oracle = literal_pair(expression, expected)
        except (SyntaxError, ValueError, TypeError):
            continue
        if key in seen and seen[key] != oracle and call not in conflicts:
            conflicts.append(call)
        seen.setdefault(key, oracle)
    return conflicts
