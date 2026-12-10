"""Collision-resistant product packet names within the existing receipt grammar.

The repository and timestamp remain readable. The nonce sits inside the
existing uppercase/hyphen identity segment, so historical packet validators
and persisted receipts do not need a format migration. Packet names are opaque
identifiers, not chronological sort keys; use recorded event timestamps for
chronological ordering. Allocation is not a
worker lease: the existing serialized dispatcher and atomic Git branch
creation still own provisioning, and the transport ledger owns assignment.
"""

from __future__ import annotations

import os
import re
import secrets
from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path


def allocate_product_packet_id(
    repository: str, *, occupied: Collection[str], packets: Path,
    handbacks: Path, worktrees: Path, now: datetime,
) -> str:
    """Never deliberately reuse an existing packet or orphaned worktree."""
    name = repository.rsplit("/", 1)[-1].upper()
    if not re.fullmatch(r"[A-Z0-9-]+", name) or now.tzinfo is None:
        raise ValueError("PRODUCT_PACKET_IDENTITY_INVALID")
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    for _ in range(8):
        nonce = secrets.token_hex(6).upper()
        candidate = f"PRODUCT-{name}-{nonce}-{stamp}"
        if candidate in occupied or any(
            os.path.lexists(path) for path in (
                packets / f"{candidate}.json", handbacks / f"{candidate}.json",
                worktrees / candidate,
            )
        ):
            continue
        return candidate
    raise RuntimeError("PRODUCT_PACKET_IDENTITY_COLLISION")
