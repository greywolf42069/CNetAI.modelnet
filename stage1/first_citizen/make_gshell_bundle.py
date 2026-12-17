#!/usr/bin/env python3
import io, json, sys, tarfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from protocol import merkle
BASE = Path(__file__).resolve().parent
record = json.loads((BASE / "qwen-full" / "ARTIFACT.json").read_text())
g = record["gshellLeaves"]; n = record["files"][-1]["leafCount"]
weights = BASE / "qwen-ingest" / "model.safetensors"
hashes = []
with open(weights, "rb") as f:
    while True:
        leaf = f.read(merkle.LEAF_SIZE)
        if not leaf: break
        hashes.append(merkle.leaf_hash(leaf))
assert merkle.root_from_leaf_hashes(hashes).hex() == record["files"][-1]["merkleRoot"]
bundle = BASE / "qwen-ingest" / "gshell-slice.tar"
with tarfile.open(bundle, "w") as tar:
    tar.add(BASE / "qwen-full" / "manifest.cbor", arcname="manifest.cbor")
    tar.add(BASE / "qwen-full" / "ARTIFACT.json", arcname="ARTIFACT.json")
    with open(weights, "rb") as f:
        f.seek((n - g) * merkle.LEAF_SIZE)
        for i in range(n - g, n):
            leaf = f.read(merkle.LEAF_SIZE)
            info = tarfile.TarInfo(f"leaves/{i}.leaf"); info.size = len(leaf)
            tar.addfile(info, io.BytesIO(leaf))
            proof = b"".join(merkle.generate_proof(hashes, i))
            info = tarfile.TarInfo(f"leaves/{i}.proof"); info.size = len(proof)
            tar.addfile(info, io.BytesIO(proof))
print(bundle, bundle.stat().st_size)
