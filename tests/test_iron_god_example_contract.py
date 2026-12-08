import ast

import pytest

from project_orchestrator import iron_god_example_literals as literal
from project_orchestrator import iron_god_local_drafter as drafter


@pytest.mark.parametrize("call", ["f(a=1, b=2, c=3)", "f(1, b=2)", "f(1, 2, b=3, c=4)",
                                  "f(1, 2, c=3, surprise=4)", "f(1, 2, 3, c=4)"])
def test_bad_binding_rejected_without_executing_defaults(call):
    args = ast.parse("def f(a, /, b=explode(), *, c): ...").body[0].args
    with pytest.raises(ValueError):
        literal.validate_call_binding(literal.parse_example_call(call), args)


def test_valid_fixed_binding_and_nonfinite_argument():
    args = ast.parse("def f(a, /, b=explode(), *, c): ...").body[0].args
    literal.validate_call_binding(literal.parse_example_call("f(float('nan'), c=1)"), args)
    literal.validate_call_binding(literal.parse_example_call("f(1, b=2, c=3)"), args)


@pytest.mark.parametrize("call", ["f(**{})", "f(*[1])", "f(x=1, x=2)", "f(os.getcwd())"])
def test_expansion_and_unsafe_arguments_are_rejected(call):
    with pytest.raises(ValueError):
        literal.parse_example_call(call)


def test_identity_preserves_mapping_order_and_literal_whitespace():
    assert literal.literal_pair("f('x')", "'a'") == literal.literal_pair('f("x")', '"a"')
    assert literal.literal_identity("f('a b')") != literal.literal_identity("f('a  b')")
    assert literal.literal_identity("f({'x': 1, 'y': 2})") != literal.literal_identity("f({'y': 2, 'x': 1})")


@pytest.mark.parametrize("fault", ["contradictory", "duplicate_only", "malformed", "too_many"])
def test_bad_owner_contract_never_reaches_model(fault):
    examples = [{"call": "{fn}(1)", "why": "first", "expected": 1},
                {"call": "{fn}(2)", "why": "second", "expected": 2}]
    if fault == "contradictory":
        examples += [{"call": "{fn}( 1 )", "why": "conflict", "expected": 2}]
    elif fault == "duplicate_only":
        examples[1] = {**examples[0], "call": "{fn}( 1 )"}
    elif fault == "malformed":
        examples += [{"call": "{fn}(os.getcwd())", "why": "bad", "expected": 3}]
    else:
        examples += [{"call": f"{{fn}}({i})", "why": "additional", "expected": i} for i in range(3, 10)]
    request = {"capability_level": 1, "route": {"builder": "LOCAL"}, "acceptance_examples": examples}
    assert not drafter.eligible(request)

def test_conflict_diagnostics_preserve_original_spelling_after_fail_closed_rejection():
    rows = [{"call": "{fn}(' x ')", "expected": 1, "why": "first"},
            {"call": '{fn}(" x ")', "expected": 2, "why": "conflict"},
            {"call": "{fn}('  x  ')", "expected": 3, "why": "distinct"}]
    assert literal.contradictory_example_calls(rows) == ['{fn}(" x ")']
    assert drafter.roadmap_examples({"acceptance_examples": rows}) == []
