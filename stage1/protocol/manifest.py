"""Manifest schema v1: creation, validation, verification, CLI.

Schema (CBOR map, text keys):
  version: 1 (uint)
  createdAt: uint (unix seconds)
  files: array of maps:
    path: text (posix relative, validated)
    size: uint bytes
    leafSize: uint (must be 262144)
    leafCount: uint
    merkleRoot: bytes (32)
  predecessor: bytes (32) optional
  metadata: text optional

artifactId = SHA256(canonical CBOR bytes of the manifest map).
Caps + path rules are fail-closed: anything outside limits raises/returns error.
"""

import hashlib
import sys
import os

from . import cbor_det
from .merkle import LEAF_SIZE

MAX_FILES = 4096
MAX_FILE_SIZE = 1 << 40          # 1 TiB per file
MAX_TOTAL_SIZE = 1 << 42         # 4 TiB total
MAX_PATH_LEN = 512
MAX_METADATA_LEN = 4096
MAX_MANIFEST_BYTES = 1 << 20     # 1 MiB


class ManifestError(ValueError):
    pass


def validate_path(path: str) -> str:
    if not path or len(path) > MAX_PATH_LEN:
        raise ManifestError(f"bad path length: {path!r}")
    if path.startswith("/") or "\\" in path or "\x00" in path:
        raise ManifestError(f"illegal path characters: {path!r}")
    parts = path.split("/")
    for p in parts:
        if p in ("", ".", ".."):
            raise ManifestError(f"illegal path component in {path!r}")
    return path


def build_manifest(files, predecessor=None, metadata=None, created_at=0) -> dict:
    """files: list of dicts with path,size,leafCount,merkleRoot. Validates fail-closed."""
    if len(files) == 0:
        raise ManifestError("manifest must contain at least one file")
    if len(files) > MAX_FILES:
        raise ManifestError(f"too many files: {len(files)} > {MAX_FILES}")
    total = 0
    seen = set()
    out_files = []
    for f in files:
        path = validate_path(f["path"])
        if path in seen:
            raise ManifestError(f"duplicate path {path!r}")
        seen.add(path)
        size = f["size"]
        if not (0 <= size <= MAX_FILE_SIZE):
            raise ManifestError(f"file size out of range for {path!r}")
        total += size
        if total > MAX_TOTAL_SIZE:
            raise ManifestError("total size cap exceeded")
        leaf_count = f["leafCount"]
        expected = (size + LEAF_SIZE - 1) // LEAF_SIZE if size else 0
        if leaf_count != expected:
            raise ManifestError(
                f"leafCount {leaf_count} != expected {expected} for {path!r}")
        root = f["merkleRoot"]
        if not isinstance(root, bytes) or len(root) != 32:
            raise ManifestError(f"merkleRoot must be 32 bytes for {path!r}")
        out_files.append({
            "path": path,
            "size": size,
            "leafSize": LEAF_SIZE,
            "leafCount": leaf_count,
            "merkleRoot": root,
        })
    m = {"version": 1, "createdAt": int(created_at), "files": out_files}
    if predecessor is not None:
        if not isinstance(predecessor, bytes) or len(predecessor) != 32:
            raise ManifestError("predecessor must be 32 bytes")
        m["predecessor"] = predecessor
    if metadata is not None:
        if len(metadata) > MAX_METADATA_LEN:
            raise ManifestError("metadata too long")
        m["metadata"] = metadata
    return m


def encode_manifest(manifest: dict) -> bytes:
    data = cbor_det.encode(manifest)
    if len(data) > MAX_MANIFEST_BYTES:
        raise ManifestError("manifest exceeds size cap")
    return data


def artifact_id(manifest_bytes: bytes) -> bytes:
    return hashlib.sha256(manifest_bytes).digest()


def decode_and_validate(data: bytes) -> dict:
    if len(data) > MAX_MANIFEST_BYTES:
        raise ManifestError("manifest exceeds size cap")
    try:
        m = cbor_det.decode(data)
    except ValueError as e:
        raise ManifestError(f"invalid CBOR: {e}") from e
    if not isinstance(m, dict) or m.get("version") != 1:
        raise ManifestError("not a schema v1 manifest")
    if not isinstance(m.get("createdAt"), int):
        raise ManifestError("createdAt missing/invalid")
    files = m.get("files")
    if not isinstance(files, list):
        raise ManifestError("files missing/invalid")
    if "predecessor" in m and not isinstance(m["predecessor"], bytes):
        raise ManifestError("predecessor invalid")
    if "metadata" in m and not isinstance(m["metadata"], str):
        raise ManifestError("metadata invalid")
    # Round-trip through build_manifest to re-check all caps/invariants.
    rebuilt = build_manifest(
        files, predecessor=m.get("predecessor"),
        metadata=m.get("metadata"), created_at=m["createdAt"])
    # Determinism check: re-encoding must be byte-identical (fail-closed on
    # non-canonical encodings floating around the network).
    if cbor_det.encode(rebuilt) != data:
        raise ManifestError("non-canonical or non-deterministic manifest encoding")
    return rebuilt


def _cli(argv):
    def fail(msg):
        print(f"error: {msg}", file=sys.stderr)
        return 1

    if len(argv) < 2:
        print("usage: python -m protocol.manifest <create|verify|info> ...",
              file=sys.stderr)
        return 2
    cmd = argv[1]

    if cmd == "create":
        # create <out.mf> <file>...  -- builds manifest over real files on disk
        from .merkle import root_from_leaves
        if len(argv) < 4:
            return fail("create needs output path and at least one input file")
        out_path = argv[2]
        entries = []
        import time
        for fp in argv[3:]:
            with open(fp, "rb") as fh:
                data = fh.read()
            leaves = [data[i:i + LEAF_SIZE]
                      for i in range(0, len(data), LEAF_SIZE)]
            entries.append({
                "path": os.path.basename(fp),
                "size": len(data),
                "leafCount": len(leaves),
                "merkleRoot": root_from_leaves(leaves),
            })
        m = build_manifest(entries, created_at=int(time.time()))
        data = encode_manifest(m)
        with open(out_path, "wb") as fh:
            fh.write(data)
        print(f"artifactId: {artifact_id(data).hex()}")
        print(f"written: {out_path} ({len(data)} bytes)")
        return 0

    if cmd in ("verify", "info"):
        if len(argv) < 3:
            return fail(f"{cmd} needs a manifest path")
        with open(argv[2], "rb") as fh:
            data = fh.read()
        try:
            m = decode_and_validate(data)
        except ManifestError as e:
            return fail(str(e))
        aid = artifact_id(data)
        if cmd == "verify":
            print(f"OK artifactId={aid.hex()}")
            return 0
        print(f"artifactId: {aid.hex()}")
        print(f"version: {m['version']}  createdAt: {m['createdAt']}")
        for f in m["files"]:
            print(f"  {f['path']}  size={f['size']} leaves={f['leafCount']} "
                  f"root={f['merkleRoot'].hex()[:16]}…")
        if "metadata" in m:
            print(f"metadata: {m['metadata']}")
        return 0

    return fail(f"unknown command {cmd!r}")


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
