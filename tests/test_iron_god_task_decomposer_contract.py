"""Regressions for contradictory model-authored directed test contracts."""
import pytest

from project_orchestrator.iron_god_task_decomposer import _opposite_membership_tests


SOURCE = """
def test_without():
    sources = [{"source_id": "s1"}]
    excerpts = [{"excerpt_id": "e1", "source_id": "s1"}]
    result = provenance.build_citation_provenance_index(sources, excerpts)
    assert "citation_provenance" not in result["e1"]

def test_with():
    sources = [{"source_id": "s1"}]
    excerpts = [{"excerpt_id": "e1", "source_id": "s1"}]
    result = provenance.build_citation_provenance_index(sources, excerpts)
    assert "citation_provenance" in result["e1"]
    assert result["e1"]["citation_provenance"] is None
"""


def test_reproduces_identical_setup_opposite_expectations():
    conflicts = _opposite_membership_tests(SOURCE, ["build_citation_provenance_index"])
    assert len(conflicts) == 1
    assert "test_without and test_with" in conflicts[0]


@pytest.mark.parametrize("modified", [
    SOURCE.replace('assert "citation_provenance" in', 'assert "citation_provenance" not in'),
    SOURCE.replace('def test_with():', 'def test_with(fixture):'),
    SOURCE.replace('def test_with():', '@pytest.mark.parametrize("x", [1])\ndef test_with():'),
    SOURCE.replace('assert "citation_provenance" in', 'mutate(result)\n    assert "citation_provenance" in'),
    SOURCE.replace('assert "citation_provenance" in result["e1"]', 'assert "citation_provenance" in result["e2"]'),
    SOURCE.replace('def test_with():\n    sources = [{"source_id": "s1"}]',
                   'def test_with():\n    sources = [{"source_id": "s2"}]'),
])
def test_different_setup_or_noncomparable_test_is_not_guessed(modified):
    assert _opposite_membership_tests(modified, ["build_citation_provenance_index"]) == []


def test_unrelated_target_is_not_flagged():
    assert _opposite_membership_tests(SOURCE, ["other"]) == []
