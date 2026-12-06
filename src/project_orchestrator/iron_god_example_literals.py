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
