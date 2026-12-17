#!/usr/bin/env python3
"""Qwen2.5-1.5B-Instruct first-citizen ingest + origin-kill demo.

Verify LFS sha256 BEFORE storing any leaf. Build full manifest over
small files + model.safetensors. Slice weights leaves: VM holder
[0, N-GSHELL_LEAVES), gshell holder last GSHELL_LEAVES (disk-tight).
Origin file removed before reconstruction; reconstructed weights
sha256 must equal pinned LFS sha256.
"""
import hashlib, json, os, sys, tarfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from protocol import merkle
from protocol.manifest import build_manifest, encode_manifest, artifact_id
from protocol.diskstore import DiskSliceStore

PINNED_REV = "989aa7980e4cf806f80c7fef2b1adb7bc71aa306"
LFS_SHA = "dd924a11b4c220f385b51ffa522daea7c9f3d850e31b162bb5661df483c6d3ee"
WEIGHTS_SIZE = 3087467144
GSHELL_LEAVES = 512
BASE = Path(__file__).resolve().parent
SMALL = BASE / "rewriter-qwen2.5-1.5b-instruct" / "files"
INGEST = BASE / "qwen-ingest"
WEIGHTS = INGEST / "model.safetensors"

def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def leaves_of(p):
    with open(p, "rb") as f:
        while True:
            leaf = f.read(merkle.LEAF_SIZE)
            if not leaf:
                return
            yield leaf

def main():
    assert WEIGHTS.stat().st_size == WEIGHTS_SIZE, "weights size mismatch"
    digest = sha256_file(WEIGHTS)
    print(f"weights sha256: {digest}")
    assert digest == LFS_SHA, "LFS sha256 MISMATCH — refusing to store any leaf"
    print("PASS LFS sha256 verified before storing any leaf")

    files = []  # (path, abspath)
    for p in sorted(SMALL.iterdir()):
        files.append((p.name, p))
    files.append(("model.safetensors", WEIGHTS))

    entries, leaf_hashes = [], {}
    for name, p in files:
        hashes = [merkle.leaf_hash(l) for l in leaves_of(p)]
        leaf_hashes[name] = hashes
        entries.append({"path": name, "size": p.stat().st_size,
                        "leafCount": len(hashes),
                        "merkleRoot": merkle.root_from_leaf_hashes(hashes)})
    meta = json.dumps({"name": "Qwen/Qwen2.5-1.5B-Instruct", "rev": PINNED_REV,
                       "license": "Apache-2.0", "role": "first-citizen-rewriter",
                       "weightsLfsSha256": LFS_SHA}, sort_keys=True)
    m = build_manifest(entries, metadata=meta, created_at=1766000000)
    mbytes = encode_manifest(m)
    aid = artifact_id(mbytes).hex()
    print(f"artifactId: {aid}")
    widx = len(files) - 1
    n = entries[widx]["leafCount"]
    print(f"weights leaves: {n}, gshell slice: last {GSHELL_LEAVES}, VM slice: 0..{n-GSHELL_LEAVES-1}")

    out = BASE / "qwen-full"
    out.mkdir(exist_ok=True)
    (out / "manifest.cbor").write_bytes(mbytes)
    record = {"artifactId": aid, "pinnedRevision": PINNED_REV, "weightsLfsSha256": LFS_SHA,
              "files": [{**{k: e[k] for k in ("path", "size", "leafCount")},
                         "merkleRoot": e["merkleRoot"].hex()} for e in entries],
              "gshellLeaves": GSHELL_LEAVES, "vmLeaves": n - GSHELL_LEAVES}
    (out / "ARTIFACT.json").write_text(json.dumps(record, indent=2, sort_keys=True))

    # VM holder: all small files + weights leaves [0, n-G)
    vm = DiskSliceStore(str(INGEST / "holder-vm"))
    assert vm.add_manifest(mbytes) == aid
    store = vm.store(aid)
    for fi, (name, p) in enumerate(files):
        hashes = leaf_hashes[name]
        store.store_leaf_hashes(fi, hashes)
        limit = len(hashes) if fi != widx else n - GSHELL_LEAVES
        for i, leaf in enumerate(leaves_of(p)):
            if i >= limit:
                break
            assert store.store_leaf(fi, i, leaf, merkle.generate_proof(hashes, i))
            del store.leaves[fi][i]  # disk-persisted; free RAM (2.9GB artifact)
        print(f"VM holder stored {name}: {limit}/{len(hashes)} leaves")

    # gshell bundle: manifest + last G leaves with proofs
    bundle = INGEST / "gshell-slice.tar"
    hashes = leaf_hashes["model.safetensors"]
    with tarfile.open(bundle, "w") as tar:
        tar.add(out / "manifest.cbor", arcname="manifest.cbor")
        tar.add(out / "ARTIFACT.json", arcname="ARTIFACT.json")
        with open(WEIGHTS, "rb") as f:
            f.seek((n - GSHELL_LEAVES) * merkle.LEAF_SIZE)
            for i in range(n - GSHELL_LEAVES, n):
                leaf = f.read(merkle.LEAF_SIZE)
                info = tarfile.TarInfo(f"leaves/{i}.leaf"); info.size = len(leaf)
                import io; tar.addfile(info, io.BytesIO(leaf))
                proof = b"".join(merkle.generate_proof(hashes, i))
                info = tarfile.TarInfo(f"leaves/{i}.proof"); info.size = len(proof)
                tar.addfile(info, io.BytesIO(proof))
    print(f"gshell bundle: {bundle} {bundle.stat().st_size} bytes")
    print("INGEST_OK", aid)

if __name__ == "__main__":
    main()
