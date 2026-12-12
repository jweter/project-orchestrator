from project_orchestrator.iron_god_main_presence import REASON, already_on_main

IMPL = "knowledge_engine/online_evidence_claim_coverage.py"
TEST = "tests/test_online_evidence_claim_coverage.py"


def _request(*paths):
    return {"allowed_paths": list(paths)}


def test_slice_with_impl_and_test_on_main_is_superseded():
    got = already_on_main(_request(IMPL, TEST), {IMPL, TEST}.__contains__)
    assert got is not None and got[0] == REASON
    assert IMPL in got[1] and TEST in got[1]


def test_missing_implementation_is_not_superseded():
    assert already_on_main(_request(IMPL, TEST), {TEST}.__contains__) is None


def test_implementation_without_a_test_on_main_is_not_superseded():
    assert already_on_main(_request(IMPL, TEST), {IMPL}.__contains__) is None
    assert already_on_main(_request(IMPL), {IMPL}.__contains__) is None


def test_globs_docs_and_unsafe_paths_never_count_as_evidence():
    everything = lambda path: True  # noqa: E731
    assert already_on_main(_request("knowledge_engine/*.py", "tests/test_*.py"), everything) is None
    assert already_on_main(_request("docs/plan.md", TEST), everything) is None
    assert already_on_main(_request("../escape.py", TEST), everything) is None
    assert already_on_main(_request("/abs/mod.py", TEST), everything) is None
    # A glob entry beside a concrete pair is ignored, not trusted.
    assert already_on_main(_request(IMPL, TEST, "tests/fixtures/**"), {IMPL, TEST}.__contains__)


def test_tree_lookup_failure_is_unknown_not_present():
    def broken(path):
        raise OSError("tree unreadable")

    assert already_on_main(_request(IMPL, TEST), broken) is None


def test_malformed_request_is_not_superseded():
    assert already_on_main({}, lambda p: True) is None
    assert already_on_main({"allowed_paths": None}, lambda p: True) is None
    assert already_on_main({"allowed_paths": [3, None]}, lambda p: True) is None
