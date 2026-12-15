from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from project_orchestrator.iron_god_roadmap_parser import (
    RoadmapParseError,
    parse_roadmap,
)

SEP = "⸻"
EM_DASH = "—"

FAITHFUL_EXCERPT = f"""
28. Project Roadmap

Phase 0 {EM_DASH} Architecture Freeze and Safety Contract

Deliverables

IG-001 {EM_DASH} Document authority hierarchy
IG-002 {EM_DASH} Define SliceSpec schema

Exit criteria

No coding begins until every major state transition and authority boundary is documented.

{SEP}

Phase 9 {EM_DASH} Publication Independence Stress Tests

Scenarios

1. GitHub unavailable for one hour.
2. PR creation denied.

Exit criteria

Independent development continues whenever safety permits.

No verified commit is lost.

{SEP}

Phase 10 {EM_DASH} Controlled Migration

Do not replace the current engine all at once.

Stage A {EM_DASH} Shadow Mode

New Iron God state engine observes current work.

{SEP}
"""


def test_parses_real_document_shape_with_deliverables_and_exit_criteria():
    result = parse_roadmap(FAITHFUL_EXCERPT)
    phase_zero = next(p for p in result.phases if p.phase_number == 0)

    assert phase_zero.title == "Architecture Freeze and Safety Contract"
    assert phase_zero.deliverables == (
        ("IG-001", "Document authority hierarchy"),
        ("IG-002", "Define SliceSpec schema"),
    )
    assert phase_zero.exit_criteria == (
        "No coding begins until every major state transition and authority "
        "boundary is documented."
    )


def test_phase_with_no_deliverables_header_has_empty_deliverables_no_error():
    result = parse_roadmap(FAITHFUL_EXCERPT)
    phase_nine = next(p for p in result.phases if p.phase_number == 9)

    assert phase_nine.deliverables == ()
    assert phase_nine.exit_criteria == (
        "Independent development continues whenever safety permits. "
        "No verified commit is lost."
    )


def test_phase_with_no_exit_criteria_section_is_none_no_error():
    result = parse_roadmap(FAITHFUL_EXCERPT)
    phase_ten = next(p for p in result.phases if p.phase_number == 10)

    assert phase_ten.exit_criteria is None
    assert phase_ten.deliverables == ()


def test_non_phase_blocks_are_skipped():
    result = parse_roadmap(FAITHFUL_EXCERPT)
    assert {p.phase_number for p in result.phases} == {0, 9, 10}


def test_deliverables_header_with_no_recognized_lines_raises():
    text = f"""
Phase 1 {EM_DASH} Broken Phase

Deliverables

nothing here matches the expected pattern

Exit criteria

some criteria

{SEP}
"""
    with pytest.raises(RoadmapParseError):
        parse_roadmap(text)


def test_duplicate_deliverable_id_across_phases_raises():
    text = f"""
Phase 1 {EM_DASH} First

Deliverables

IG-001 {EM_DASH} first description

Exit criteria

criteria one

{SEP}

Phase 2 {EM_DASH} Second

Deliverables

IG-001 {EM_DASH} duplicated description

Exit criteria

criteria two

{SEP}
"""
    with pytest.raises(RoadmapParseError):
        parse_roadmap(text)


def test_duplicate_phase_number_raises():
    text = f"""
Phase 1 {EM_DASH} First

Exit criteria

criteria one

{SEP}

Phase 1 {EM_DASH} First Again

Exit criteria

criteria two

{SEP}
"""
    with pytest.raises(RoadmapParseError):
        parse_roadmap(text)


def test_empty_document_yields_no_phases():
    result = parse_roadmap("")
    assert result.phases == ()


def test_blank_lines_do_not_drop_deliverables():
    result = parse_roadmap(f"""
Phase 1 {EM_DASH} Durable State
Deliverables
IG-010 {EM_DASH} first

IG-011 {EM_DASH} second

Required testing
* crash
Exit criteria
Recovery works.
""")
    assert result.phases[0].deliverables == (("IG-010", "first"), ("IG-011", "second"))
    assert result.phases[0].exit_criteria == "Recovery works."


@pytest.mark.parametrize("bad", [
    "IG-011 - malformed separator",
    "unrecognized work",
    "IG-011 —   ",
    "Deliverables",
])
def test_malformed_row_never_silently_drops_remaining_work(bad):
    with pytest.raises(RoadmapParseError):
        parse_roadmap(f"Phase 1 — State\nDeliverables\nIG-010 — first\n{bad}\nIG-012 — later")


def test_missing_phase_separator_is_ambiguous():
    with pytest.raises(RoadmapParseError, match="multiple phase"):
        parse_roadmap("Phase 1 — First\nPhase 2 — Second")


def test_malformed_phase_header_is_not_ignored():
    with pytest.raises(RoadmapParseError, match="malformed phase"):
        parse_roadmap("Phase 1 - First\nDeliverables\nIG-010 — first")


def test_duplicate_deliverable_within_phase_is_rejected():
    with pytest.raises(RoadmapParseError):
        parse_roadmap("Phase 1 — First\nDeliverables\nIG-010 — first\n\nIG-010 — duplicate")


@pytest.mark.parametrize("tail", [
    "Exit criteria\n",
    "Exit criteria\nDone\nExit criteria\nAgain",
    "Exit criteria\nDone\nIG-011 — misplaced",
])
def test_incomplete_or_ambiguous_sections_refused(tail):
    with pytest.raises(RoadmapParseError):
        parse_roadmap("Phase 1 — First\nDeliverables\nIG-010 — first\n" + tail)


def test_no_declared_section_cannot_hide_milestone():
    with pytest.raises(RoadmapParseError):
        parse_roadmap("Phase 1 — First\nIG-010 — unclassified")


def test_nontext_is_invalid():
    with pytest.raises(RoadmapParseError):
        parse_roadmap(None)


@pytest.mark.parametrize("line_ending", ["\n", "\r\n"])
def test_authoritative_roadmap_inventory(line_ending):
    source = (Path(__file__).parent / "fixtures" / "iron_god_roadmap_section_28.txt").read_text(encoding="utf-8")
    parsed = parse_roadmap(source.replace("\n", line_ending))
    expected = (9, 7, 7, 7, 10, 9, 8, 8, 7, 0, 0)
    assert tuple(p.phase_number for p in parsed.phases) == tuple(range(11))
    assert tuple(len(p.deliverables) for p in parsed.phases) == expected
    ids = tuple(i for p in parsed.phases for i, _ in p.deliverables)
    assert ids == tuple(
        f"IG-{i:03d}" for start, count in zip((1, 10, 20, 30, 40, 50, 60, 70, 80), expected)
        for i in range(start, start + count)
    )
    assert len(ids) == len(set(ids)) == 72
    assert parsed.phases[9].exit_criteria is not None
    assert parsed.phases[10].exit_criteria is None


def test_prose_referencing_phase_and_milestone_is_preserved():
    result = parse_roadmap("Phase 1 — State\nDeliverables\nIG-010 — first\nExit criteria\nPhase 2 can start once IG-010 passes.")
    assert result.phases[0].exit_criteria == "Phase 2 can start once IG-010 passes."


def test_unknown_deliverables_section_boundary_requires_direction():
    with pytest.raises(RoadmapParseError, match="unrecognized deliverable"):
        parse_roadmap("Phase 1 — State\nDeliverables\nIG-010 — first\nAdditional requirements\nproof")


def test_project_source_fixture_digest():
    # Section 28 of the supplied project Roadmap.txt, normalized only
    # for line endings and surrounding whitespace. The checked-in
    # fixture was independently matched against the actual source.
    source = (Path(__file__).parent / "fixtures" / "iron_god_roadmap_section_28.txt").read_text(encoding="utf-8").strip()
    assert hashlib.sha256(source.encode("utf-8")).hexdigest() == (
        "88b4c93e641014d3ed295985c341deac2b88619fd9479897849c5194abfb1b7d"
    )


@pytest.mark.parametrize("line_ending", ["\n", "\r\n"])
def test_roadmap_tabs_trailing_space_and_required_testing_prose(line_ending):
    text = line_ending.join([
        f"\tPhase\t1\t{EM_DASH}\tState  ",
        "\tDeliverables  ",
        f"\tIG-010\t{EM_DASH}\tfirst  ",
        "\tRequired testing  ",
        "Phase 2 can start after IG-010 is verified.",
        "\tExit criteria  ",
        "Phase 2 may consume the verified milestone.  ",
    ])
    result = parse_roadmap(text)
    assert len(result.phases) == 1
    assert result.phases[0].deliverables == (("IG-010", "first"),)
    assert result.phases[0].exit_criteria == "Phase 2 may consume the verified milestone."


@pytest.mark.parametrize("dash", ["\u2013", "-"])
def test_noncanonical_deliverable_dash_is_refused(dash):
    text = f"Phase 1 {EM_DASH} State\nDeliverables\nIG-010 {dash} first"
    with pytest.raises(RoadmapParseError, match="unrecognized deliverable"):
        parse_roadmap(text)


def test_no_deliverables_stress_phase_prose_with_phase_reference():
    text = f"Phase 9 {EM_DASH} Stress\nScenarios\nPhase 8 must already be verified.\nExit criteria\nNo loss."
    result = parse_roadmap(text)
    assert result.phases[0].deliverables == ()
    assert result.phases[0].exit_criteria == "No loss."
