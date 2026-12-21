"""Validate scoped bytes against a trusted, commit-pinned Git blob manifest."""

import hashlib


def verified_snapshot(
    manifest: dict[str, str], inputs: dict[str, bytes]
) -> dict[str, bytes] | None:
    """Return a detached complete snapshot or fail closed. Caller owns provenance."""
    expected = manifest.copy()
    snapshot = inputs.copy()
    if any(type(key) is not str for key in snapshot):
        return None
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


def snapshot_from_tree(
    records: bytes, inputs: dict[str, bytes]
) -> dict[str, bytes] | None:
    """Consume scoped git ls-tree -z output from a caller-pinned commit."""
    if not records.endswith(b"\0"):
        return None
    manifest: dict[str, str] = {}
    for record in records[:-1].split(b"\0"):
        header, sep, raw = record.partition(b"\t")
        fields = header.split(b" ")
        if not sep or len(fields) != 3 or fields[1] != b"blob":
            return None
        if fields[0] not in (b"100644", b"100755"):
            return None
        try:
            name = raw.decode("utf-8")
            oid = fields[2].decode("ascii")
        except UnicodeDecodeError:
            return None
        if name in manifest or any(p in ("", ".", "..") for p in name.split("/")):
            return None
        manifest[name] = oid
    return verified_snapshot(manifest, inputs)
