"""Same-tick identity protection without changing legacy recovery grammar."""

import re
from datetime import UTC, datetime

import pytest

from project_orchestrator import iron_god_packet_identity as identity

NOW = datetime(2026, 12, 10, 17, 32, 0, tzinfo=UTC)
STAMP = "20261210T173200Z"
LEGACY_GRAMMAR = re.compile(r"PRODUCT-[A-Z0-9-]+-\d{8}T\d{6}Z")


def issue(tmp_path, occupied=()):
    return identity.allocate_product_packet_id(
        "jweter/knowledge-engine-ai", occupied=occupied,
        packets=tmp_path / "packets", handbacks=tmp_path / "handbacks",
        worktrees=tmp_path / "worktrees", now=NOW,
    )


def test_twenty_worker_packets_have_unique_legacy_compatible_names(tmp_path, monkeypatch):
    numbers = iter(f"{i:012x}" for i in range(20))
    monkeypatch.setattr(identity.secrets, "token_hex", lambda _: next(numbers))
    ids = [issue(tmp_path) for _ in range(20)]
    assert len(set(ids)) == 20
    assert all(LEGACY_GRAMMAR.fullmatch(pid) for pid in ids)
    assert all(pid.endswith(STAMP) for pid in ids)
    assert all(pid.startswith("PRODUCT-KNOWLEDGE-ENGINE-AI-") for pid in ids)


@pytest.mark.parametrize("source", ["ledger", "packet", "handback", "worktree"])
def test_existing_evidence_is_never_reused(tmp_path, monkeypatch, source):
    prior = "PRODUCT-KNOWLEDGE-ENGINE-AI-000000000000-" + STAMP
    occupied = [prior] if source == "ledger" else []
    if source in {"packet", "handback"}:
        folder = tmp_path / (source + "s")
        folder.mkdir()
        (folder / f"{prior}.json").write_text("preserve", encoding="utf-8")
    elif source == "worktree":
        (tmp_path / "worktrees" / prior).mkdir(parents=True)
    numbers = iter(["0" * 12, "1" * 12])
    monkeypatch.setattr(identity.secrets, "token_hex", lambda _: next(numbers))
    assert issue(tmp_path, occupied) == "PRODUCT-KNOWLEDGE-ENGINE-AI-111111111111-" + STAMP
    if source in {"packet", "handback"}:
        assert (tmp_path / (source + "s") / f"{prior}.json").read_text(encoding="utf-8") == "preserve"


def test_persistent_collision_stops_before_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(identity.secrets, "token_hex", lambda _: "0" * 12)
    prior = "PRODUCT-KNOWLEDGE-ENGINE-AI-000000000000-" + STAMP
    with pytest.raises(RuntimeError, match="PRODUCT_PACKET_IDENTITY_COLLISION"):
        issue(tmp_path, [prior])
