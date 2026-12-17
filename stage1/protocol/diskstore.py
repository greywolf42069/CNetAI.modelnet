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
              <leafIndex>.leaf  raw leaf bytes (exact manifest length)
              <leafIndex>.proof CBOR list of 32-byte sibling hashes —
                                the inclusion proof the leaf was verified
                                with at store time
        quarantine/            corrupt files moved aside here, never served
      quarantined-artifacts/   whole artifact dirs that failed validation

Writes are atomic: uniquely-named tmp file opened O_EXCL in the same
directory + fsync(file) + os.replace + fsync(directory). Stray *.tmp files
are removed/ignored on load.

Restart survival: a new DiskSliceStore on the same data dir re-validates
everything fail-closed, verifying every leaf against the manifest root:
  - manifest bytes must decode_and_validate and sha256 to the directory
    name, else the whole artifact directory is quarantined;
  - a leaf is trusted when its persisted proof re-verifies against the
    manifest root (proof-verify is root verification: the leaf hash is
    recomputed from the leaf bytes, never trusted from disk). Verified
    proofs are read back into the serving path: a partial holder that
    restarts can serve (chunk + possession challenge) every leaf it
    provably holds via its stored proof, with no complete hash list;
  - without a valid proof, a leaf is trusted only when the hash list is
    complete AND root-verified (root_from_leaf_hashes == merkleRoot) AND
    its entry matches the recomputed leaf hash. Partial/absent hash lists
    never verify anything — they are self-asserted;
  - a leaf with neither a valid proof nor a complete root-verified hash
    entry is quarantined — never served. A corrupt proof file quarantines
    the leaf unless the complete-hash path verifies it (in which case a
    fresh proof is generated from the hash list and persisted);
  - a complete hash list whose root mismatches the manifest is dropped;
  - meta.json is redundant with the manifest: a corrupt, missing, or
    mismatched meta is quarantined and rewritten from the manifest —
    verified leaves are never dropped over it;
  - leaf length must equal the exact length the manifest position
    implies (full LEAF_SIZE except a possibly-short last leaf), at store
    time and on load, however valid the proof.

Local-FS hardening: directories are 0700, files 0600 (tightened on load
for pre-existing trees). Symlinks inside the data dir are never followed
for reads, writes, or quarantine destinations — a symlinked leaf, meta,
hash list, file dir, or quarantine dir is refused/quarantined as a link,
its target untouched. Quarantine destinations are unique (name, name.1,
name.2, ...): repeat quarantine never overwrites or deletes earlier
evidence, and a failed quarantine move leaves the evidence in place
unserved rather than deleting it.

Disk quota: ``DiskSliceStore(dir, disk_quota_bytes=N)`` caps the total
stored file bytes under the data dir (quarantine included; transient tmp
files excluded). Writes that would exceed it are refused fail-closed
before any mutation: store_leaf/store_leaf_hashes return False,
add_manifest raises DiskQuotaExceeded. Existing data over quota still
loads and serves; only growth is refused. ``None`` (default) is
unlimited. Invalid quota values raise ValueError at construction.

Honest limits: single-process use; no inter-process locking, and quota
accounting is cached after the load scan (external mutation of the data
dir is recounted only at restart). Hash lists are persisted in full per
file. No encryption at rest.
"""

import json
import os
import secrets
import stat
from pathlib import Path

from . import merkle
from .cbor_det import encode as cbor_encode, decode as cbor_decode
from .manifest import (decode_and_validate, artifact_id, ManifestError,
                       expected_leaf_length, MAX_MANIFEST_BYTES)
from .merkle import LEAF_SIZE
from .slices import SliceStore

_HEXLEN = 64
_HASH_ENTRY = 4 + 32  # uint32 BE index + 32-byte hash
_MAX_PROOF_SIBLINGS = 64
_MAX_PROOF_BYTES = _MAX_PROOF_SIBLINGS * 33 + 64
_MAX_META_BYTES = 64 * 1024
_DIR_MODE = 0o700
_FILE_MODE = 0o600
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class DiskQuotaExceeded(OSError):
    """A write would exceed the configured disk quota; nothing was stored."""


def validate_artifact_id(aid: str) -> str:
    if (not isinstance(aid, str) or len(aid) != _HEXLEN
            or aid != aid.lower()
            or any(c not in "0123456789abcdef" for c in aid)):
        raise ValueError(f"artifactId must be 64 lowercase hex chars: {aid!r}")
    return aid


def _fsync_dir(path: Path):
    fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _is_symlink(path: Path) -> bool:
    return os.path.islink(path)


def _lexists(path: Path) -> bool:
    return os.path.lexists(path)


def atomic_write(path: Path, data: bytes):
    """Write tmp in same dir, fsync file, os.replace, fsync dir.

    The tmp name is random and opened O_CREAT|O_EXCL|O_NOFOLLOW at 0600,
    so a pre-planted tmp file or symlink is never followed or truncated.
    A symlinked target or parent directory is refused outright.
    """
    parent = path.parent
    if _is_symlink(parent) or not parent.is_dir():
        raise OSError(f"refusing write through non-directory/symlink: {parent}")
    if _is_symlink(path):
        raise OSError(f"refusing write through symlink: {path}")
    if _lexists(path) and not path.is_file():
        raise OSError(f"refusing write over non-regular file: {path}")
    tmp = None
    fd = None
    for _ in range(64):
        candidate = parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
        try:
            fd = os.open(candidate,
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW,
                         _FILE_MODE)
            tmp = candidate
            break
        except FileExistsError:
            continue
    if tmp is None:
        raise OSError(f"could not allocate unique tmp file in {parent}")
    try:
        os.fchmod(fd, _FILE_MODE)  # defeat umask
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
        os.close(fd)
        fd = None
        # Re-check the target right before the rename: os.replace would
        # replace a symlink itself (not follow it), but refuse anyway so
        # a swapped-in link is never silently clobbered.
        if _is_symlink(path):
            raise OSError(f"refusing write through symlink: {path}")
        os.replace(tmp, path)
        tmp = None
        _fsync_dir(parent)
    finally:
        if fd is not None:
            os.close(fd)
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass


def _read_regular(path: Path, max_bytes: int) -> bytes:
    """Read a regular file, refusing symlinks and oversize files.

    Raises OSError (FileNotFoundError included) or ValueError (oversize).
    """
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise OSError(f"not a regular file (symlink refused): {path}")
    if st.st_size > max_bytes:
        raise ValueError(f"file too large: {path} ({st.st_size} > {max_bytes})")
    fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_size > max_bytes:
            raise ValueError(f"file changed/too large: {path}")
        chunks = []
        remaining = max_bytes + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        raise ValueError(f"file too large: {path}")
    return data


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
    if len(obj) > _MAX_PROOF_SIBLINGS:
        raise ValueError("proof too long")
    if not all(isinstance(h, bytes) and len(h) == 32 for h in obj):
        raise ValueError("proof entries must be 32-byte hashes")
    return obj


def _valid_proof_shape(proof) -> bool:
    return (isinstance(proof, (list, tuple))
            and len(proof) <= _MAX_PROOF_SIBLINGS
            and all(isinstance(h, bytes) and len(h) == 32 for h in proof))


def _strict_index(name: str) -> int:
    if not name or not name.isdigit() or (len(name) > 1 and name[0] == "0"):
        raise ValueError(f"bad index name {name!r}")
    return int(name)


class DiskSliceStore:
    """Persistent multi-artifact slice store rooted at a data directory."""

    def __init__(self, data_dir, disk_quota_bytes=None):
        if disk_quota_bytes is not None:
            if (not isinstance(disk_quota_bytes, int)
                    or isinstance(disk_quota_bytes, bool)
                    or disk_quota_bytes <= 0):
                raise ValueError(
                    "disk_quota_bytes must be a positive int or None: "
                    f"{disk_quota_bytes!r}")
        self.disk_quota_bytes = disk_quota_bytes
        self.data_dir = Path(data_dir)
        if _lexists(self.data_dir) and not self.data_dir.is_dir():
            raise OSError(f"data dir is not a directory: {self.data_dir}")
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=_DIR_MODE)
        if not _is_symlink(self.data_dir):
            # The root path itself is the operator's choice (it may be a
            # symlinked mount); everything below it is ours to fence.
            try:
                os.chmod(self.data_dir, _DIR_MODE)
            except OSError:
                pass
        self._artifacts = {}   # aidhex -> _ArtifactDiskStore
        self._manifest_bytes = {}
        self._usage_bytes = None  # counted after the load scan
        self.load_report = {
            "manifests": 0, "manifests_dropped": 0, "files": 0,
            "files_dropped": 0, "leaves_loaded": 0,
            "leaves_quarantined": 0, "hashes_dropped": 0, "tmp_cleaned": 0,
            "meta_recovered": 0, "symlinks_refused": 0,
        }
        # Count before the scan so load-time rewrites (meta recovery,
        # proof regeneration) are quota-checked too; recount after for
        # exactness (tmp cleanup shrinks the tree during the scan).
        self._usage_bytes = self._count_usage()
        self._scan()
        self._usage_bytes = self._count_usage()

    @property
    def disk_usage_bytes(self) -> int:
        """Stored file bytes under the data dir (cached; see module doc)."""
        return self._usage_bytes

    # -- public API ----------------------------------------------------------

    def add_manifest(self, manifest_bytes: bytes) -> str:
        """Validate + persist a manifest; returns artifactId hex. Idempotent.

        Raises ManifestError on an invalid manifest, DiskQuotaExceeded if
        persisting it would exceed the disk quota (nothing is written),
        OSError on symlink/filesystem refusal.
        """
        m = decode_and_validate(manifest_bytes)   # raises ManifestError
        aid = artifact_id(manifest_bytes).hex()
        if aid in self._artifacts:
            return aid
        adir = self.data_dir / aid
        if _lexists(adir):
            if _is_symlink(adir) or not adir.is_dir():
                self.load_report["symlinks_refused"] += _is_symlink(adir)
                raise OSError(f"refusing artifact path (symlink/non-dir): {adir}")
            if any(adir.iterdir()):
                # Unknown non-empty dir under this artifactId: never
                # overwrite evidence the load scan did not admit.
                raise FileExistsError(
                    f"artifact dir exists but was not admitted: {adir}")
        # Quota preflight over everything add_manifest persists, before
        # any mutation: manifest + per-file meta.json + empty hashes.bin.
        delta = self._write_delta(adir / "manifest.cbor",
                                  len(manifest_bytes))
        for fi, f in enumerate(m["files"]):
            fdir = adir / "files" / str(fi)
            delta += self._write_delta(fdir / "meta.json",
                                       len(_meta_bytes(f)))
            delta += self._write_delta(fdir / "hashes.bin", 0)
        if not self._quota_allows(delta):
            raise DiskQuotaExceeded(
                f"manifest {aid} would exceed disk quota "
                f"({self._usage_bytes} + {delta} > {self.disk_quota_bytes})")
        self._ensure_dir(adir)
        self._atomic_write(adir / "manifest.cbor", manifest_bytes)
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

    # -- filesystem fences -----------------------------------------------------

    def _check_components(self, path: Path):
        """Refuse if any component of path below data_dir is a symlink."""
        try:
            rel = path.relative_to(self.data_dir)
        except ValueError:
            raise OSError(f"path escapes data dir: {path}")
        cur = self.data_dir
        for part in rel.parts:
            cur = cur / part
            if _is_symlink(cur):
                self.load_report["symlinks_refused"] += 1
                raise OSError(f"refusing symlink component: {cur}")

    def _ensure_dir(self, path: Path) -> Path:
        """Create path (and parents below data_dir) as 0700 dirs.

        Refuses symlinked or non-directory components.
        """
        self._check_components(path)
        rel = path.relative_to(self.data_dir)
        cur = self.data_dir
        for part in rel.parts:
            cur = cur / part
            if _lexists(cur):
                if _is_symlink(cur) or not cur.is_dir():
                    raise OSError(f"refusing non-directory component: {cur}")
            else:
                os.mkdir(cur, _DIR_MODE)
            try:
                os.chmod(cur, _DIR_MODE)
            except OSError:
                pass
        return path

    def _write_delta(self, path: Path, new_len: int) -> int:
        """Stored-bytes delta of replacing path with new_len bytes."""
        try:
            st = os.lstat(path)
        except OSError:
            return new_len
        if stat.S_ISREG(st.st_mode):
            return new_len - st.st_size
        return new_len

    def _quota_allows(self, delta: int) -> bool:
        if self.disk_quota_bytes is None or self._usage_bytes is None:
            return True
        return self._usage_bytes + delta <= self.disk_quota_bytes

    def _atomic_write(self, path: Path, data: bytes):
        """Quota-accounted atomic_write fenced to the data dir."""
        self._check_components(path.parent)
        delta = self._write_delta(path, len(data))
        try:
            atomic_write(path, data)
        except OSError:
            # A failed write may still have replaced the target (e.g.
            # directory fsync failure): recount rather than guess.
            if self._usage_bytes is not None:
                self._usage_bytes = self._count_usage()
            raise
        if self._usage_bytes is not None:
            self._usage_bytes += delta

    def _count_usage(self) -> int:
        total = 0
        stack = [self.data_dir]
        while stack:
            cur = stack.pop()
            try:
                entries = list(os.scandir(cur))
            except OSError:
                continue
            for entry in entries:
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(st.st_mode):
                    stack.append(Path(entry.path))
                elif stat.S_ISREG(st.st_mode):
                    total += st.st_size
        return total

    def _unique_quarantine_dest(self, qdir: Path, name: str, is_dir: bool):
        """Reserve a unique quarantine destination (name, name.1, ...).

        The reservation itself (mkdir / O_EXCL create) is what makes the
        name unique — an earlier quarantined item is never overwritten.
        Returns the reserved path, or None if none could be reserved.
        """
        for n in range(100000):
            dest = qdir / (name if n == 0 else f"{name}.{n}")
            try:
                if is_dir:
                    os.mkdir(dest, _DIR_MODE)
                else:
                    fd = os.open(dest,
                                 os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                 | _O_NOFOLLOW, _FILE_MODE)
                    os.close(fd)
                return dest
            except FileExistsError:
                continue
            except OSError:
                return None
        return None

    def _quarantine(self, path: Path, aid_dir: Path) -> bool:
        """Move path into aid_dir/quarantine under a unique name.

        Never follows a symlinked quarantine dir, never overwrites or
        deletes earlier evidence: if the move cannot happen, the item
        stays where it is (unserved) and False is returned.
        """
        return self._quarantine_into(path, aid_dir / "quarantine")

    def _quarantine_into(self, path: Path, qdir: Path) -> bool:
        if not _lexists(path):
            return False
        try:
            self._ensure_dir(qdir)
        except OSError:
            return False
        try:
            is_dir = stat.S_ISDIR(os.lstat(path).st_mode)
        except OSError:
            return False
        dest = self._unique_quarantine_dest(qdir, path.name, is_dir)
        if dest is None:
            return False
        try:
            os.replace(path, dest)
        except OSError:
            # Remove only our own empty reservation; evidence stays put.
            try:
                if is_dir:
                    dest.rmdir()
                else:
                    dest.unlink()
            except OSError:
                pass
            return False
        for d in (qdir, path.parent):
            try:
                _fsync_dir(d)
            except OSError:
                pass
        return True

    # -- load path -----------------------------------------------------------

    def _clean_tmp_tree(self, root: Path):
        stack = [root]
        while stack:
            cur = stack.pop()
            try:
                entries = list(os.scandir(cur))
            except OSError:
                continue
            for entry in entries:
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(st.st_mode):
                    stack.append(Path(entry.path))
                elif entry.name.endswith(".tmp"):
                    try:
                        os.unlink(entry.path)
                        self.load_report["tmp_cleaned"] += 1
                    except OSError:
                        pass

    def _tighten_tree(self, root: Path):
        """0700 dirs / 0600 files for a pre-existing tree; links untouched."""
        stack = [root]
        while stack:
            cur = stack.pop()
            try:
                os.chmod(cur, _DIR_MODE)
            except OSError:
                pass
            try:
                entries = list(os.scandir(cur))
            except OSError:
                continue
            for entry in entries:
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(st.st_mode):
                    stack.append(Path(entry.path))
                elif stat.S_ISREG(st.st_mode):
                    try:
                        os.chmod(entry.path, _FILE_MODE)
                    except OSError:
                        pass

    def _scan(self):
        for entry in sorted(os.scandir(self.data_dir),
                            key=lambda e: e.name):
            path = Path(entry.path)
            if entry.name.endswith(".tmp") and not entry.is_dir(
                    follow_symlinks=False):
                try:
                    path.unlink()
                    self.load_report["tmp_cleaned"] += 1
                except OSError:
                    pass
                continue
            try:
                validate_artifact_id(entry.name)
            except ValueError:
                continue  # foreign dirs (not artifacts) are left alone
            if entry.is_symlink():
                # Never follow a symlinked artifact dir into service.
                self.load_report["symlinks_refused"] += 1
                self.load_report["manifests_dropped"] += 1
                continue
            if not entry.is_dir(follow_symlinks=False):
                continue
            self._load_artifact(path)

    def _load_artifact(self, adir: Path):
        aid = adir.name
        self._clean_tmp_tree(adir)
        self._tighten_tree(adir)
        mpath = adir / "manifest.cbor"
        try:
            mbytes = _read_regular(mpath, MAX_MANIFEST_BYTES)
            m = decode_and_validate(mbytes)
            if artifact_id(mbytes).hex() != aid:
                raise ManifestError("artifactId does not match directory name")
        except (ManifestError, OSError, ValueError):
            # Fail-closed: whole artifact directory is untrustworthy as
            # named. Quarantine under a unique name — a repeat quarantine
            # of the same artifactId never destroys the earlier evidence,
            # and a failed move leaves the dir in place unserved.
            if _is_symlink(mpath):
                self.load_report["symlinks_refused"] += 1
            self.load_report["manifests_dropped"] += 1
            self._quarantine_into(adir,
                                  self.data_dir / "quarantined-artifacts")
            return
        store = _ArtifactDiskStore(self, adir, aid, m)
        for fi, f in enumerate(m["files"]):
            store._load_file(fi, f["leafCount"], f["merkleRoot"], f["size"])
        self._artifacts[aid] = store
        self._manifest_bytes[aid] = mbytes
        self.load_report["manifests"] += 1


def _meta_bytes(file_entry) -> bytes:
    meta = {"leafCount": file_entry["leafCount"],
            "merkleRoot": file_entry["merkleRoot"].hex()}
    return json.dumps(meta, sort_keys=True).encode()


class _ArtifactDiskStore(SliceStore):
    """SliceStore subclass persisting every mutation under one artifact dir."""

    def __init__(self, manager: DiskSliceStore, adir: Path, aid: str, manifest):
        super().__init__()
        self.manager = manager
        self.dir = adir
        self.aid = aid
        self.manifest = manifest
        self._file_sizes = {fi: f["size"]
                            for fi, f in enumerate(manifest["files"])}
        # Verified inclusion proofs, read back from disk on load and
        # recorded at store time: fileIndex -> leafIndex -> [sibling hashes].
        # This is the serving path for a partial holder without a complete
        # hash list (make_proof below).
        self._proofs = {}

    # -- helpers ---------------------------------------------------------------

    def _file_dir(self, file_index: int) -> Path:
        return self.dir / "files" / str(file_index)

    def _check_indices(self, file_index, index=None):
        if (not isinstance(file_index, int)
                or isinstance(file_index, bool)
                or file_index not in self.roots):
            return False
        if index is None:
            return True
        _, leaf_count = self.roots[file_index]
        return (isinstance(index, int) and not isinstance(index, bool)
                and 0 <= index < leaf_count)

    def _expected_len(self, file_index, index) -> int:
        _, leaf_count = self.roots[file_index]
        return expected_leaf_length(self._file_sizes[file_index],
                                    leaf_count, index)

    def _register_and_persist(self, file_index, leaf_count, root):
        self.register_file(file_index, leaf_count, root)
        self._proofs.setdefault(file_index, {})
        fdir = self._file_dir(file_index)
        self.manager._ensure_dir(fdir / "leaves")
        meta = {"leafCount": leaf_count, "merkleRoot": root.hex()}
        self.manager._atomic_write(
            fdir / "meta.json",
            json.dumps(meta, sort_keys=True).encode())
        if not _lexists(fdir / "hashes.bin"):
            self.manager._atomic_write(fdir / "hashes.bin", b"")

    def _persist_hashes(self, file_index, entries=None):
        if entries is None:
            entries = self.leaf_hashes[file_index]
        self.manager._atomic_write(self._file_dir(file_index) / "hashes.bin",
                                   _encode_hashes(entries))

    # -- serving path ----------------------------------------------------------

    def make_proof(self, file_index, index):
        """Proof for a held leaf: stored verified proof first, else the
        complete-hash-list construction. A partial holder that restarted
        serves provably held leaves via the persisted proof alone."""
        proof = self._proofs.get(file_index, {}).get(index)
        if proof is not None and self.has_leaf(file_index, index):
            root, leaf_count = self.roots[file_index]
            if merkle.verify_proof(root, self.leaves[file_index][index],
                                   index, proof, leaf_count):
                return list(proof)
            # Stale/corrupt in-memory proof: fall through to hash list.
        return super().make_proof(file_index, index)

    # -- mutating API (verify-before-store, then persist) ----------------------

    def store_leaf(self, file_index, index, leaf, proof) -> bool:
        if not self._check_indices(file_index, index):
            return False
        if not isinstance(leaf, bytes) or not _valid_proof_shape(proof):
            return False
        # Leaf length must match the manifest position exactly, however
        # valid the proof: a short "full" leaf breaks reconstruction size.
        if len(leaf) != self._expected_len(file_index, index):
            return False
        root, leaf_count = self.roots[file_index]
        if not merkle.verify_proof(root, leaf, index, proof, leaf_count):
            return False
        fdir = self._file_dir(file_index)
        leaf_path = fdir / "leaves" / f"{index}.leaf"
        proof_path = fdir / "leaves" / f"{index}.proof"
        proof_bytes = cbor_encode(list(proof))
        # Hash list is re-persisted only when this leaf's hash is new;
        # pre-registered full lists would otherwise make ingest O(n^2)
        # in hash-file writes (found at 11,778-leaf scale).
        entries = dict(self.leaf_hashes.get(file_index, {}))
        hash_is_new = entries.get(index) != merkle.leaf_hash(leaf)
        if hash_is_new:
            entries[index] = merkle.leaf_hash(leaf)
        # Preflight fences + quota before any mutation, fail-closed.
        try:
            self.manager._check_components(fdir / "leaves")
            if _is_symlink(leaf_path) or _is_symlink(proof_path):
                self.manager.load_report["symlinks_refused"] += 1
                return False
            if hash_is_new and _is_symlink(fdir / "hashes.bin"):
                self.manager.load_report["symlinks_refused"] += 1
                return False
        except OSError:
            return False
        delta = (self.manager._write_delta(proof_path, len(proof_bytes))
                 + self.manager._write_delta(leaf_path, len(leaf)))
        if hash_is_new:
            delta += self.manager._write_delta(
                fdir / "hashes.bin", len(_encode_hashes(entries)))
        if not self.manager._quota_allows(delta):
            return False
        prev_leaf = self.leaves[file_index].get(index)
        prev_proof = self._proofs.get(file_index, {}).get(index)
        try:
            self.manager._ensure_dir(fdir / "leaves")
            # Proof first: an orphaned proof is harmless on load, a leaf
            # without its proof may become unverifiable.
            self.manager._atomic_write(proof_path, proof_bytes)
            self.manager._atomic_write(leaf_path, leaf)
            if hash_is_new:
                self._persist_hashes(file_index, entries)
        except OSError:
            # Fail-closed: restore prior in-memory state; whatever reached
            # disk re-verifies (or quarantines) on next load.
            if prev_leaf is None:
                self.leaves[file_index].pop(index, None)
            else:
                self.leaves[file_index][index] = prev_leaf
            if prev_proof is None:
                self._proofs.setdefault(file_index, {}).pop(index, None)
            else:
                self._proofs[file_index][index] = prev_proof
            return False
        self.leaves[file_index][index] = leaf
        self.leaf_hashes[file_index] = entries
        self._proofs.setdefault(file_index, {})[index] = list(proof)
        return True

    def store_leaf_hashes(self, file_index, hashes) -> bool:
        """Persist hash entries. If the list is complete (len == leafCount),
        the root is verified first; mismatch refuses fail-closed."""
        if not self._check_indices(file_index):
            return False
        _, leaf_count = self.roots[file_index]
        try:
            hashes = list(hashes)
        except TypeError:
            return False
        if len(hashes) > leaf_count:
            return False
        if not all(isinstance(h, bytes) and len(h) == 32 for h in hashes):
            return False
        if len(hashes) == leaf_count and leaf_count > 0:
            if merkle.root_from_leaf_hashes(hashes) != self.roots[file_index][0]:
                return False  # fail-closed: refuse inconsistent hash list
        entries = dict(self.leaf_hashes.get(file_index, {}))
        entries.update(enumerate(hashes))
        fdir = self._file_dir(file_index)
        try:
            self.manager._check_components(fdir)
            if _is_symlink(fdir / "hashes.bin"):
                self.manager.load_report["symlinks_refused"] += 1
                return False
        except OSError:
            return False
        delta = self.manager._write_delta(
            fdir / "hashes.bin", len(_encode_hashes(entries)))
        if not self.manager._quota_allows(delta):
            return False
        try:
            self.manager._ensure_dir(fdir / "leaves")
            self._persist_hashes(file_index, entries)
        except OSError:
            return False  # memory unchanged: persist-then-commit
        self.leaf_hashes[file_index] = entries
        return True

    # -- load path -------------------------------------------------------------

    def _recover_meta(self, fdir: Path, leaf_count, root):
        """meta.json is redundant with the manifest: quarantine a corrupt /
        mismatched / symlinked meta and rewrite it from the manifest.
        Best-effort — recovery failure never drops verified leaves."""
        rep = self.manager.load_report
        meta_path = fdir / "meta.json"
        ok = False
        if _lexists(meta_path) and not _is_symlink(meta_path):
            try:
                meta = json.loads(_read_regular(meta_path, _MAX_META_BYTES))
                ok = (isinstance(meta, dict)
                      and meta.get("leafCount") == leaf_count
                      and meta.get("merkleRoot") == root.hex())
            except (OSError, ValueError):
                ok = False
        if ok:
            return
        rep["meta_recovered"] += 1
        if _is_symlink(meta_path):
            rep["symlinks_refused"] += 1
        if _lexists(meta_path):
            # Preserve the bad meta as evidence. If it cannot be moved
            # (e.g. symlinked quarantine dir), leave it untouched and
            # serve from the manifest rather than overwriting evidence.
            if not self.manager._quarantine(meta_path, self.dir):
                return
        data = json.dumps({"leafCount": leaf_count,
                           "merkleRoot": root.hex()},
                          sort_keys=True).encode()
        if not self.manager._quota_allows(
                self.manager._write_delta(meta_path, len(data))):
            return  # over quota: serve from manifest, skip the rewrite
        try:
            self.manager._atomic_write(meta_path, data)
        except OSError:
            pass

    def _load_file(self, file_index, leaf_count, root, size) -> bool:
        """Load one file dir fail-closed. Returns True if clean."""
        rep = self.manager.load_report
        rep["files"] += 1
        self.register_file(file_index, leaf_count, root)
        self._proofs.setdefault(file_index, {})
        fdir = self._file_dir(file_index)
        # Symlinked files/ or file dir: never follow into service.
        for component in (self.dir / "files", fdir):
            if _is_symlink(component):
                rep["symlinks_refused"] += 1
                rep["files_dropped"] += 1
                return False
        if not _lexists(fdir):
            # Nothing held yet; materialize the layout so later stores work.
            try:
                self.manager._ensure_dir(fdir / "leaves")
                self._recover_meta(fdir, leaf_count, root)
                if not _lexists(fdir / "hashes.bin"):
                    self.manager._atomic_write(fdir / "hashes.bin", b"")
            except OSError:
                pass
            return True
        if not fdir.is_dir():
            rep["files_dropped"] += 1
            return False
        # Meta cross-check with recovery from the manifest (never a drop).
        self._recover_meta(fdir, leaf_count, root)
        # Hash list.
        hashes = {}
        hashes_path = fdir / "hashes.bin"
        if _is_symlink(hashes_path):
            rep["symlinks_refused"] += 1
            rep["hashes_dropped"] += 1
            self.manager._quarantine(hashes_path, self.dir)
        elif _lexists(hashes_path):
            try:
                raw = _read_regular(hashes_path, leaf_count * _HASH_ENTRY)
                hashes = _decode_hashes(raw)
                if any(i >= leaf_count for i in hashes):
                    raise ValueError("hash index out of range")
            except (OSError, ValueError):
                rep["hashes_dropped"] += 1
                hashes = {}
                self.manager._quarantine(hashes_path, self.dir)
        complete = len(hashes) == leaf_count and leaf_count > 0
        if complete and merkle.root_from_leaf_hashes(
                [hashes[i] for i in range(leaf_count)]) != root:
            # Corrupt hash list: drop it; it can verify nothing.
            rep["hashes_dropped"] += 1
            hashes = {}
            complete = False
            self.manager._quarantine(hashes_path, self.dir)
        # Partial hash lists are self-asserted: they verify NOTHING on load.
        complete_root_verified = complete
        # Leaves: verify against the manifest root, fail-closed per leaf.
        leaves_dir = fdir / "leaves"
        if _is_symlink(leaves_dir):
            rep["symlinks_refused"] += 1
            rep["files_dropped"] += 1
            self.leaf_hashes[file_index] = dict(hashes)
            return False
        if not _lexists(leaves_dir):
            try:
                self.manager._ensure_dir(leaves_dir)
            except OSError:
                pass
            self.leaf_hashes[file_index] = dict(hashes)
            return True
        if leaves_dir.is_dir():
            for entry in sorted(os.scandir(leaves_dir),
                                key=lambda e: e.name):
                if not entry.name.endswith(".leaf"):
                    continue
                lf = Path(entry.path)
                stem = entry.name[:-len(".leaf")]
                try:
                    idx = _strict_index(stem)
                    if idx >= leaf_count:
                        raise ValueError("leaf index out of range")
                except ValueError:
                    self._quarantine_leaf(lf, leaves_dir, stem)
                    rep["leaves_quarantined"] += 1
                    continue
                if entry.is_symlink():
                    rep["symlinks_refused"] += 1
                    self._quarantine_leaf(lf, leaves_dir, stem)
                    rep["leaves_quarantined"] += 1
                    continue
                try:
                    data = _read_regular(lf, LEAF_SIZE)
                except (OSError, ValueError):
                    self._quarantine_leaf(lf, leaves_dir, stem)
                    rep["leaves_quarantined"] += 1
                    continue
                if len(data) != expected_leaf_length(size, leaf_count, idx):
                    # Wrong length for its manifest position, proof or not.
                    self._quarantine_leaf(lf, leaves_dir, stem)
                    rep["leaves_quarantined"] += 1
                    continue
                pf = leaves_dir / f"{idx}.proof"
                proof = None
                proof_bad = False
                if _is_symlink(pf):
                    rep["symlinks_refused"] += 1
                    proof_bad = True
                elif _lexists(pf):
                    try:
                        proof = _decode_proof(
                            _read_regular(pf, _MAX_PROOF_BYTES))
                    except (OSError, ValueError):
                        proof = None
                        proof_bad = True
                verified = False
                if proof is not None:
                    verified = merkle.verify_proof(root, data, idx, proof,
                                                   leaf_count)
                    if not verified:
                        proof_bad = True
                if not verified and complete_root_verified:
                    verified = (idx in hashes
                                and hashes[idx] == merkle.leaf_hash(data))
                if not verified:
                    # Never serve: no valid proof and no complete
                    # root-verified hash entry attesting these exact bytes.
                    self._quarantine_leaf(lf, leaves_dir, stem)
                    rep["leaves_quarantined"] += 1
                    continue
                self.leaves[file_index][idx] = data
                hashes[idx] = merkle.leaf_hash(data)
                rep["leaves_loaded"] += 1
                if proof is not None and not proof_bad:
                    # Read the persisted proof back into the serving path.
                    self._proofs[file_index][idx] = list(proof)
                elif complete_root_verified:
                    # Verified via hash list; (re)generate + persist the
                    # proof so the leaf stays servable if the hash list
                    # is later lost. Best-effort under quota/symlink fences.
                    generated = merkle.generate_proof(
                        [hashes[i] for i in range(leaf_count)], idx) \
                        if len(hashes) >= leaf_count else None
                    if generated is not None:
                        self._proofs[file_index][idx] = list(generated)
                        self._persist_proof_best_effort(
                            pf, generated, proof_bad)
        self.leaf_hashes[file_index] = dict(hashes)
        return True

    def _persist_proof_best_effort(self, pf: Path, proof, replace_bad: bool):
        data = cbor_encode(list(proof))
        if _lexists(pf) and (replace_bad or _is_symlink(pf)):
            if not self.manager._quarantine(pf, self.dir):
                return  # bad proof stays; generated proof serves from RAM
        if not self.manager._quota_allows(
                self.manager._write_delta(pf, len(data))):
            return
        try:
            self.manager._atomic_write(pf, data)
        except OSError:
            pass

    def _quarantine_leaf(self, lf: Path, leaves_dir: Path, stem: str):
        """Quarantine a leaf and its proof file (both are evidence)."""
        self.manager._quarantine(lf, self.dir)
        pf = leaves_dir / f"{stem}.proof"
        if _lexists(pf):
            self.manager._quarantine(pf, self.dir)
