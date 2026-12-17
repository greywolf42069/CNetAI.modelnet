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
import unicodedata

from . import cbor_det
from .merkle import LEAF_SIZE, EMPTY_ROOT

MAX_FILES = 4096
MAX_FILE_SIZE = 1 << 40          # 1 TiB per file
MAX_TOTAL_SIZE = 1 << 42         # 4 TiB total
MAX_PATH_LEN = 512
MAX_METADATA_LEN = 4096  # bytes of UTF-8, not characters
MAX_MANIFEST_BYTES = 1 << 20     # 1 MiB


class ManifestError(ValueError):
    pass


# Windows device names: reserved as a whole component, with or without an
# extension ("CON", "con.txt", "dir/AUX.tar.gz" are all unusable on Windows).
_WINDOWS_RESERVED = (
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"com{i}" for i in range(10)}
    | {f"lpt{i}" for i in range(10)}
)


def _is_int(value) -> bool:
    """True for a genuine int — bool is an int subclass but never a
    valid manifest integer field."""
    return isinstance(value, int) and not isinstance(value, bool)


def _path_collision_key(path: str) -> str:
    """Key under which aliasing filesystems see ``path``.

    Case-insensitive filesystems (Windows/macOS default) alias paths
    differing only by case, and normalization-insensitive ones
    (macOS APFS/HFS+) alias canonically-equivalent spellings — NFC
    ``café`` vs NFD ``cafe\\u0301``. Casefolding can itself introduce
    decomposed sequences, so normalize again after folding.
    """
    return unicodedata.normalize(
        "NFC", unicodedata.normalize("NFC", path).casefold())


def validate_path(path: str) -> str:
    if not isinstance(path, str) or not path or len(path) > MAX_PATH_LEN:
        raise ManifestError("bad path type/length")
    try:
        path.encode("utf-8")
    except UnicodeEncodeError as e:
        raise ManifestError("path is not valid UTF-8 text") from e
    # ":" is never a plain filename character on Windows: "a:b" is an
    # alternate data stream of "a", "C:file" is drive-relative — both
    # alias a different file than the manifest names.
    if path.startswith("/") or "\\" in path or ":" in path:
        raise ManifestError(f"illegal path characters: {path!r}")
    # Control characters (C0, DEL, C1 — category Cc) never belong in a path
    # that a reconstruction lane will join onto a filesystem.
    if any(unicodedata.category(c) == "Cc" for c in path):
        raise ManifestError(f"control character in path: {path!r}")
    parts = path.split("/")
    for p in parts:
        if p in ("", ".", ".."):
            raise ManifestError(f"illegal path component in {path!r}")
        # Windows strips trailing dots/spaces per component, so "file." and
        # "file " silently alias "file" there.
        if p.endswith((".", " ")):
            raise ManifestError(
                f"path component ends in dot/space in {path!r}")
        if p.split(".", 1)[0].casefold() in _WINDOWS_RESERVED:
            raise ManifestError(
                f"Windows reserved name in path {path!r}")
    return path


def expected_leaf_length(size: int, leaf_count: int, index: int) -> int:
    """Exact byte length of leaf ``index`` for a manifest file entry.

    Every leaf except the last is a full LEAF_SIZE; the last holds the
    remainder (1..LEAF_SIZE). A leaf of any other length disagrees with the
    manifest ``size`` at reconstruction time, however valid its proof is
    against a tree built over short leaves.
    """
    if not _is_int(size) or not 0 <= size <= MAX_FILE_SIZE:
        raise ManifestError("file size out of range")
    expected = (size + LEAF_SIZE - 1) // LEAF_SIZE if size else 0
    if not _is_int(leaf_count) or leaf_count != expected:
        raise ManifestError("leafCount inconsistent with file size")
    if not _is_int(index) or not 0 <= index < leaf_count:
        raise ManifestError("leaf index out of range")
    if index < leaf_count - 1:
        return LEAF_SIZE
    return size - (leaf_count - 1) * LEAF_SIZE


def build_manifest(files, predecessor=None, metadata=None, created_at=0) -> dict:
    """files: list of dicts with path,size,leafCount,merkleRoot. Validates fail-closed.

    Hostile-input contract: every malformed shape/type raises
    ManifestError — never a raw KeyError/TypeError escaping to callers
    that catch the documented error type.
    """
    if not _is_int(created_at) or not 0 <= created_at < 1 << 64:
        raise ManifestError("createdAt must be a uint64")
    if not isinstance(files, (list, tuple)):
        raise ManifestError("files must be a list of file entries")
    if len(files) == 0:
        raise ManifestError("manifest must contain at least one file")
    if len(files) > MAX_FILES:
        raise ManifestError(f"too many files: {len(files)} > {MAX_FILES}")
    total = 0
    seen_files = set()   # collision keys of full paths
    seen_dirs = set()    # collision keys of ancestor directory paths
    out_files = []
    for f in files:
        if not isinstance(f, dict):
            raise ManifestError("file entry must be a map")
        for key in ("path", "size", "leafCount", "merkleRoot"):
            if key not in f:
                raise ManifestError(f"file entry missing {key!r}")
        path = validate_path(f["path"])
        # A file cannot share a name (under case/normalization aliasing)
        # with another file or with a directory another file lives under.
        folded = _path_collision_key(path)
        parts = path.split("/")
        ancestors = [_path_collision_key("/".join(parts[:i]))
                     for i in range(1, len(parts))]
        if folded in seen_files or folded in seen_dirs:
            raise ManifestError(f"duplicate path {path!r}")
        if any(a in seen_files for a in ancestors):
            raise ManifestError(
                f"path {path!r} lives under a file path")
        seen_files.add(folded)
        seen_dirs.update(ancestors)
        size = f["size"]
        if not _is_int(size) or not 0 <= size <= MAX_FILE_SIZE:
            raise ManifestError(f"file size out of range for {path!r}")
        total += size
        if total > MAX_TOTAL_SIZE:
            raise ManifestError("total size cap exceeded")
        leaf_count = f["leafCount"]
        expected = (size + LEAF_SIZE - 1) // LEAF_SIZE if size else 0
        if not _is_int(leaf_count) or leaf_count != expected:
            raise ManifestError(
                f"leafCount != expected {expected} for {path!r}")
        root = f["merkleRoot"]
        if not isinstance(root, bytes) or len(root) != 32:
            raise ManifestError(f"merkleRoot must be 32 bytes for {path!r}")
        if size == 0 and root != EMPTY_ROOT:
            raise ManifestError(
                f"empty file merkleRoot must be EMPTY_ROOT for {path!r}")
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
        if not isinstance(metadata, str):
            raise ManifestError("metadata must be text")
        try:
            metadata_bytes = len(metadata.encode("utf-8"))
        except UnicodeEncodeError as e:
            raise ManifestError("metadata is not valid UTF-8 text") from e
        if metadata_bytes > MAX_METADATA_LEN:
            raise ManifestError("metadata too long")
        m["metadata"] = metadata
    return m


def encode_manifest(manifest: dict) -> bytes:
    try:
        data = cbor_det.encode(manifest)
    except (ValueError, TypeError, RecursionError) as e:
        # Unsupported types, lone surrogates, negative/huge ints, and
        # self-referential or pathologically nested structures all
        # surface as the documented error type.
        raise ManifestError(f"manifest not encodable: {e}") from e
    if len(data) > MAX_MANIFEST_BYTES:
        raise ManifestError("manifest exceeds size cap")
    return data


def artifact_id(manifest_bytes: bytes) -> bytes:
    if not isinstance(manifest_bytes, (bytes, bytearray, memoryview)):
        raise ManifestError("manifest bytes must be bytes")
    return hashlib.sha256(bytes(manifest_bytes)).digest()


def decode_and_validate(data: bytes) -> dict:
    if not isinstance(data, bytes):
        raise ManifestError("manifest must be bytes")
    if len(data) > MAX_MANIFEST_BYTES:
        raise ManifestError("manifest exceeds size cap")
    try:
        m = cbor_det.decode(data)
    except ValueError as e:
        raise ManifestError(f"invalid CBOR: {e}") from e
    if not isinstance(m, dict) or not _is_int(m.get("version")) \
            or m["version"] != 1:
        raise ManifestError("not a schema v1 manifest")
    if not _is_int(m.get("createdAt")):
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
