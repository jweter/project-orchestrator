"""Validate scoped bytes against a trusted, commit-pinned Git blob manifest."""

import hashlib


def verified_snapshot(
    manifest: dict[str, str], inputs: dict[str, bytes]
) -> dict[str, bytes] | None:
    """Return a detached complete snapshot or fail closed. Caller owns provenance."""
    expected = manifest.copy()
    snapshot = inputs.copy()
    if not expected or expected.keys() != snapshot.keys():
        return None
    # A single pinned Git tree has one storage object format.
    if len({len(value) for value in expected.values() if type(value) is str}) != 1:
        return None
    for name, oid in expected.items():
        data = snapshot[name]
        if type(name) is not str or not name.strip() or type(data) is not bytes:
            return None
        if type(oid) is not str or len(oid) not in (40, 64):
            return None
        digest = hashlib.sha1(usedforsecurity=False) if len(oid) == 40 else hashlib.sha256()
        digest.update(f"blob {len(data)}\0".encode("ascii"))
        digest.update(data)
        if digest.hexdigest() != oid:
            return None
    return snapshot
