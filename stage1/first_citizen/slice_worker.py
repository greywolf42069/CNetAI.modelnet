#!/usr/bin/env python3
"""Store weights leaves [start,end) into a DiskSliceStore holder.
Usage: slice_worker.py <holderdir> <start> <end> [small]
Hashes recomputed streaming from origin (verified sha upstream)."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from protocol import merkle
from protocol.diskstore import DiskSliceStore
BASE = Path(__file__).resolve().parent
holder, start, end = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
small = len(sys.argv) > 4
mbytes = (BASE / "qwen-full" / "manifest.cbor").read_bytes()
weights = BASE / "qwen-ingest" / "model.safetensors"
hashes = []
with open(weights, "rb") as f:
    while True:
        leaf = f.read(merkle.LEAF_SIZE)
        if not leaf: break
        hashes.append(merkle.leaf_hash(leaf))
vm = DiskSliceStore(holder)
aid = vm.add_manifest(mbytes)
store = vm.store(aid)
widx = 8
store.store_leaf_hashes(widx, hashes)
if small:
    smalldir = BASE / "rewriter-qwen2.5-1.5b-instruct" / "files"
    for fi, p in enumerate(sorted(smalldir.iterdir())):
        data = p.read_bytes()
        leaves = [data[i:i+merkle.LEAF_SIZE] for i in range(0, len(data), merkle.LEAF_SIZE)] or []
        hs = [merkle.leaf_hash(l) for l in leaves]
        store.store_leaf_hashes(fi, hs)
        for i, leaf in enumerate(leaves):
            assert store.store_leaf(fi, i, leaf, merkle.generate_proof(hs, i))
            del store.leaves[fi][i]
with open(weights, "rb") as f:
    f.seek(start * merkle.LEAF_SIZE)
    for i in range(start, end):
        leaf = f.read(merkle.LEAF_SIZE)
        assert store.store_leaf(widx, i, leaf, merkle.generate_proof(hashes, i)), i
        del store.leaves[widx][i]
print(f"WORKER_OK {holder} {start} {end}", flush=True)
