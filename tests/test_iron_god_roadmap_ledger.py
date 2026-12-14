"""Regression: numbered engineering ledger totals match the recorded rows."""
import re
from pathlib import Path


def test_roadmap_ledger_counts_and_pending_evidence():
    ledger = (Path(__file__).resolve().parents[1] / "docs" /
              "IRON_GOD_ROADMAP_PROGRESS.md").read_text(encoding="utf-8")
    # Phase 0 and phases 4-8 use one table row per numbered milestone.
    rows = re.findall(r"^\| IG-(\d{3}) \| \[([x ])\] ([^|]+)\|", ledger, re.M)
    assert len(rows) == 51
    assert len({ig for ig, _, _ in rows}) == len(rows)
    # Phase 1-3 carry 21 historically qualified IDs in grouped bullet rows.
    done = 21 + sum(mark == "x" for _, mark, _ in rows)
    total = 21 + len(rows)
    match = re.search(r"(\d+)/(\d+) tracked numbered milestones \(([\d.]+)%\)", ledger)
    assert match is not None
    assert (int(match[1]), int(match[2])) == (done, total)
    assert float(match[3]) == round(100 * done / total, 1)
    for ig, mark, note in rows:
        if "exact-head full preflight not established" in note:
            assert mark == " ", ig
