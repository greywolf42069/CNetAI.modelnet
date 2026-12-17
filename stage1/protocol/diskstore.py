"""DiskSliceStore: on-disk persistent slice store (verify-before-store).

Keying: artifactIds are lowercase hex strings everywhere in this API
(64 hex chars = 32 bytes). Bytes ids are never accepted; convert with
``.hex()`` at the boundary. Directory names are the hex artifactId.

Layout under the data dir:

    <data_dir>/
      <artifactIdHex>/
        manifest.cbor          canonical manifest bytes (artifactId = sha256)
        files/
          <fileIndex>/
            meta.json          {"leafCount": n, "merkleRoot": hex}
            hashes.bin         entries of (4-byte BE index || 32-byte hash),
                               sorted by index; may be partial
            leaves/
              <leafIndex>.leaf  raw leaf bytes (<= 256 KiB)
              <leafIndex>.proof CBOR list of 32-byte sibling hashes —
                                the inclusion proof the leaf was verified
                                with at store time
        quarantine/            corrupt files moved aside here, never served

Writes are atomic: tmp file in the same directory + fsync(file) +
os.replace + fsync(directory). Stray *.tmp files are removed/ignored
on load.

Restart survival: a new DiskSliceStore on the same data dir re-validates
everything fail-closed, verifying every leaf against the manifest root:
  - manifest bytes must decode_and_validate and sha256 to the directory
    name, else the whole artifact directory is quarantined;
  - a leaf is trusted when its persisted proof re-verifies against the
    manifest root (proof-verify is root verification: the leaf hash is
    recomputed from the leaf bytes, never trusted from disk);
  - without a valid proof, a leaf is trusted only when the hash list is
    complete AND root-verified (root_from_leaf_hashes == merkleRoot) AND
    its entry matches the recomputed leaf hash. Partial/absent hash lists
    never verify anything — they are self-asserted;
  - a leaf with neither a valid proof nor a complete root-verified hash
    entry is quarantined — never served. A corrupt proof file quarantines
    the leaf unless the complete-hash path verifies it;
  - a complete hash list whose root mismatches the manifest is dropped.

load_report counts what happened during the scan, e.g.:
  {"manifests": 1, "manifests_dropped": 0, "files": 1,
   "leaves_loaded": 6, "leaves_quarantined": 1, "hashes_dropped": 0,
   "tmp_cleaned": 0}

Honest limits: single-process use; no inter-process locking. Hash lists
are persisted in full per file. No encryption at rest.
"""

import json
import os
import shutil
from pathlib import Path

from . import merkle
from .cbor_det import encode as cbor_encode, decode as cbor_decode
from .manifest import decode_and_validate, artifact_id, ManifestError
from .merkle import LEAF_SIZE
from .slices import SliceStore

_HEXLEN = 64
_HASH_ENTRY = 4 + 32  # uint32 BE index + 32-byte hash


def validate_artifact_id(aid: str) -> str:
    if (not isinstance(aid, str) or len(aid) != _HEXLEN
            or aid != aid.lower()
            or any(c not in "0123456789abcdef" for c in aid)):
        raise ValueError(f"artifactId must be 64 lowercase hex chars: {aid!r}")
    return aid


def _fsync_dir(path: Path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path: Path, data: bytes):
    """Write tmp in same dir, fsync file, os.replace, fsync dir."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(path.parent)


def _encode_hashes(entries: dict) -> bytes:
    out = bytearray()
    for idx in sorted(entries):
        out += idx.to_bytes(4, "big") + entries[idx]
    return bytes(out)


def _decode_hashes(data: bytes) -> dict:
    if len(data) % _HASH_ENTRY:
        raise ValueError("hash list length not a multiple of entry size")
    entries = {}
    for off in range(0, len(data), _HASH_ENTRY):
        idx = int.from_bytes(data[off:off + 4], "big")
        h = data[off + 4:off + _HASH_ENTRY]
        if idx in entries:
            raise ValueError("duplicate hash index")
        entries[idx] = h
    return entries


def _decode_proof(data: bytes):
    """Strict proof decode: CBOR list of 32-byte sibling hashes."""
    obj = cbor_decode(data)
    if not isinstance(obj, list):
        raise ValueError("proof is not a list")
    if len(obj) > 64:  # log2 depth bound; anything longer is garbage
        raise ValueError("proof too long")
    if not all(isinstance(h, bytes) and len(h) == 32 for h in obj):
        raise ValueError("proof entries must be 32-byte hashes")
    return obj


def _strict_index(name: str) -> int:
    if not name or not name.isdigit() or (len(name) > 1 and name[0] == "0"):
        raise ValueError(f"bad index name {name!r}")
    return int(name)


class DiskSliceStore:
    """Persistent multi-artifact slice store rooted at a data directory."""

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._artifacts = {}   # aidhex -> _ArtifactDiskStore
        self._manifest_bytes = {}
        self.load_report = {
            "manifests": 0, "manifests_dropped": 0, "files": 0,
            "files_dropped": 0, "leaves_loaded": 0,
            "leaves_quarantined": 0, "hashes_dropped": 0, "tmp_cleaned": 0,
        }
        self._scan()

    # -- public API ----------------------------------------------------------

    def add_manifest(self, manifest_bytes: bytes) -> str:
        """Validate + persist a manifest; returns artifactId hex. Idempotent."""
        m = decode_and_validate(manifest_bytes)   # raises ManifestError
        aid = artifact_id(manifest_bytes).hex()
        if aid in self._artifacts:
            return aid
        adir = self.data_dir / aid
        adir.mkdir(parents=True, exist_ok=True)
        atomic_write(adir / "manifest.cbor", manifest_bytes)
        store = _ArtifactDiskStore(self, adir, aid, m)
        for fi, f in enumerate(m["files"]):
            store._register_and_persist(fi, f["leafCount"], f["merkleRoot"])
        self._artifacts[aid] = store
        self._manifest_bytes[aid] = manifest_bytes
        self.load_report["manifests"] += 1
        return aid

    def artifact_ids(self):
        return sorted(self._artifacts)

    def store(self, aid: str):
        """Per-artifact SliceStore (disk-backed) or None if unknown."""
        validate_artifact_id(aid)
        return self._artifacts.get(aid)

    def manifest(self, aid: str):
        validate_artifact_id(aid)
        st = self._artifacts.get(aid)
        return st.manifest if st else None

    def manifest_bytes(self, aid: str):
        validate_artifact_id(aid)
        return self._manifest_bytes.get(aid)

    # -- load path -----------------------------------------------------------

    def _quarantine(self, path: Path, aid_dir: Path):
        qdir = aid_dir / "quarantine"
        qdir.mkdir(exist_ok=True)
        n = 0
        while True:
            dest = qdir / f"{path.name}.{n}"
            if not dest.exists():
                break
            n += 1
        try:
            os.replace(path, dest)
            _fsync_dir(qdir)
        except OSError:
            try:
                path.unlink()
            except OSError:
                pass

    def _scan(self):
        for entry in sorted(self.data_dir.iterdir()):
            if entry.name.endswith(".tmp"):
                try:
                    entry.unlink()
                    self.load_report["tmp_cleaned"] += 1
                except OSError:
                    pass
                continue
            if not entry.is_dir():
                continue
            try:
                validate_artifact_id(entry.name)
            except ValueError:
                continue  # foreign dirs (not artifacts) are left alone
            self._load_artifact(entry)

    def _load_artifact(self, adir: Path):
        aid = adir.name
        # stray tmp files inside artifact dirs
        for tmp in adir.rglob("*.tmp"):
            try:
                tmp.unlink()
                self.load_report["tmp_cleaned"] += 1
            except OSError:
                pass
        mpath = adir / "manifest.cbor"
        try:
            mbytes = mpath.read_bytes()
            m = decode_and_validate(mbytes)
            if artifact_id(mbytes).hex() != aid:
                raise ManifestError("artifactId does not match directory name")
        except (ManifestError, OSError, ValueError):
            # fail-closed: whole artifact directory is untrustworthy as named
            self.load_report["manifests_dropped"] += 1
            qparent = self.data_dir / "quarantined-artifacts"
            qparent.mkdir(exist_ok=True)
            try:
                os.replace(adir, qparent / aid)
                _fsync_dir(self.data_dir)
            except OSError:
                shutil.rmtree(adir, ignore_errors=True)
            return
        store = _ArtifactDiskStore(self, adir, aid, m)
        ok = True
        for fi, f in enumerate(m["files"]):
            if not store._load_file(fi, f["leafCount"], f["merkleRoot"]):
                ok = False
        if not ok:
            # per-file failures already quarantined/dropped fail-closed;
            # artifact remains with whatever verified cleanly
            pass
        self._artifacts[aid] = store
        self._manifest_bytes[aid] = mbytes
        self.load_report["manifests"] += 1


class _ArtifactDiskStore(SliceStore):
    """SliceStore subclass persisting every mutation under one artifact dir."""

    def __init__(self, manager: DiskSliceStore, adir: Path, aid: str, manifest):
        super().__init__()
        self.manager = manager
        self.dir = adir
        self.aid = aid
        self.manifest = manifest

    # -- helpers ---------------------------------------------------------------

    def _file_dir(self, file_index: int) -> Path:
        return self.dir / "files" / str(file_index)

    def _check_indices(self, file_index, index=None):
        if not isinstance(file_index, int) or file_index not in self.roots:
            return False
        if index is None:
            return True
        _, leaf_count = self.roots[file_index]
        return isinstance(index, int) and 0 <= index < leaf_count

    def _register_and_persist(self, file_index, leaf_count, root):
        self.register_file(file_index, leaf_count, root)
        fdir = self._file_dir(file_index)
        (fdir / "leaves").mkdir(parents=True, exist_ok=True)
        meta = {"leafCount": leaf_count, "merkleRoot": root.hex()}
        atomic_write(fdir / "meta.json",
                     json.dumps(meta, sort_keys=True).encode())
        if not (fdir / "hashes.bin").exists():
            atomic_write(fdir / "hashes.bin", b"")

    def _persist_hashes(self, file_index):
        fdir = self._file_dir(file_index)
        atomic_write(fdir / "hashes.bin",
                     _encode_hashes(self.leaf_hashes[file_index]))

    # -- mutating API (verify-before-store, then persist) ----------------------

    def store_leaf(self, file_index, index, leaf, proof) -> bool:
        if not self._check_indices(file_index, index):
            return False
        if not isinstance(leaf, bytes) or len(leaf) > LEAF_SIZE:
            return False
        known_hash = self.leaf_hashes.get(file_index, {}).get(index)
        if not super().store_leaf(file_index, index, leaf, proof):
            return False
        fdir = self._file_dir(file_index)
        try:
            # proof first: an orphaned proof is harmless on load, a leaf
            # without its proof may become unverifiable
            atomic_write(fdir / "leaves" / f"{index}.proof",
                         cbor_encode(list(proof)))
            atomic_write(fdir / "leaves" / f"{index}.leaf", leaf)
            # Only re-persist hash list when this leaf's hash is new;
            # pre-registered full lists would otherwise make ingest
            # O(n^2) in hash-file writes (found at 11,778-leaf scale).
            if known_hash != self.leaf_hashes[file_index].get(index):
                self._persist_hashes(file_index)
        except OSError:
            # fail-closed: unpersisted state must not be served after restart;
            # keep memory consistent by dropping the in-memory copy too
            del self.leaves[file_index][index]
            try:
                (fdir / "leaves" / f"{index}.proof").unlink()
            except OSError:
                pass
            return False
        return True

    def store_leaf_hashes(self, file_index, hashes) -> bool:
        """Persist hash entries. If the list is complete (len == leafCount),
        the root is verified first; mismatch refuses fail-closed."""
        if not self._check_indices(file_index):
            return False
        _, leaf_count = self.roots[file_index]
        hashes = list(hashes)
        if len(hashes) > leaf_count:
            return False
        if not all(isinstance(h, bytes) and len(h) == 32 for h in hashes):
            return False
        if len(hashes) == leaf_count:
            if merkle.root_from_leaf_hashes(hashes) != self.roots[file_index][0]:
                return False  # fail-closed: refuse inconsistent hash list
        entries = dict(enumerate(hashes))
        self.leaf_hashes[file_index].update(entries)
        self._persist_hashes(file_index)
        return True

    # -- load path -------------------------------------------------------------

    def _load_file(self, file_index, leaf_count, root) -> bool:
        """Load one file dir fail-closed. Returns True if clean."""
        rep = self.manager.load_report
        rep["files"] += 1
        self.register_file(file_index, leaf_count, root)
        fdir = self._file_dir(file_index)
        if not fdir.is_dir():
            return True  # nothing held for this file yet
        # meta cross-check
        try:
            meta = json.loads((fdir / "meta.json").read_bytes())
            if (meta.get("leafCount") != leaf_count
                    or meta.get("merkleRoot") != root.hex()):
                raise ValueError("meta mismatch")
        except (OSError, ValueError):
            rep["files_dropped"] += 1
            self._drop_file_dir(fdir)
            return False
        # hash list
        hashes = {}
        try:
            raw = (fdir / "hashes.bin").read_bytes()
            hashes = _decode_hashes(raw)
            if any(i >= leaf_count for i in hashes):
                raise ValueError("hash index out of range")
        except FileNotFoundError:
            hashes = {}
        except (OSError, ValueError):
            rep["hashes_dropped"] += 1
            hashes = {}
            # entries unverifiable -> treat as absent; leaves will quarantine
        complete = len(hashes) == leaf_count
        if complete and merkle.root_from_leaf_hashes(
                [hashes[i] for i in range(leaf_count)]) != root:
            # corrupt hash list: drop it; it can verify nothing
            rep["hashes_dropped"] += 1
            hashes = {}
            complete = False
        # partial hash lists are self-asserted: they verify NOTHING on load
        complete_root_verified = complete and len(hashes) == leaf_count
        # leaves: verify against the manifest root, fail-closed per leaf.
        # Trust rule: valid persisted proof, or (fallback) an entry in a
        # complete root-verified hash list matching the recomputed leaf hash.
        leaves_dir = fdir / "leaves"
        if leaves_dir.is_dir():
            for lf in sorted(leaves_dir.iterdir()):
                if not lf.name.endswith(".leaf"):
                    continue
                stem = lf.name[:-len(".leaf")]
                try:
                    idx = _strict_index(stem)
                except ValueError:
                    self.manager._quarantine(lf, self.dir)
                    rep["leaves_quarantined"] += 1
                    continue
                try:
                    data = lf.read_bytes()
                except OSError:
                    self.manager._quarantine(lf, self.dir)
                    rep["leaves_quarantined"] += 1
                    continue
                if len(data) > LEAF_SIZE or idx >= leaf_count:
                    self.manager._quarantine(lf, self.dir)
                    rep["leaves_quarantined"] += 1
                    continue
                verified = False
                pf = leaves_dir / f"{idx}.proof"
                try:
                    proof = _decode_proof(pf.read_bytes())
                except (OSError, ValueError):
                    proof = None  # missing/corrupt: fall through to hash path
                if proof is not None:
                    verified = merkle.verify_proof(root, data, idx, proof,
                                                   leaf_count)
                if not verified and complete_root_verified:
                    verified = (idx in hashes
                                and hashes[idx] == merkle.leaf_hash(data))
                if not verified:
                    # never serve: no valid proof and no complete
                    # root-verified hash entry attesting these exact bytes
                    self.manager._quarantine(lf, self.dir)
                    rep["leaves_quarantined"] += 1
                    try:
                        pf.unlink()
                    except OSError:
                        pass
                    continue
                self.leaves[file_index][idx] = data
                rep["leaves_loaded"] += 1
        self.leaf_hashes[file_index] = dict(hashes)
        return True

    def _drop_file_dir(self, fdir: Path):
        qdir = self.dir / "quarantine"
        qdir.mkdir(exist_ok=True)
        try:
            os.replace(fdir, qdir / fdir.name)
        except OSError:
            shutil.rmtree(fdir, ignore_errors=True)
