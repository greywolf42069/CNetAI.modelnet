#!/usr/bin/env python3
"""Origin-kill reconstruction, streaming (2.9GB artifact, tight RAM).

Restart verify: every VM-holder leaf file re-verified against its
persisted proof + manifest root, streamed from DiskSliceStore layout.
gshell leaves proof-verified from returned bundle. Origin absent.
Reconstructed weights sha256 must equal pinned LFS sha256.
Note: DiskSliceStore._load loads leaves into RAM; at this artifact
size we stream-verify the same on-disk layout instead (honest limit).
"""
import hashlib, json, sys, tarfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from protocol import merkle
from protocol.manifest import decode_and_validate
from protocol.cbor_det import decode as cbor_decode

BASE = Path(__file__).resolve().parent
INGEST = BASE / "qwen-ingest"
record = json.loads((BASE / "qwen-full" / "ARTIFACT.json").read_text())
aid = record["artifactId"]
assert not (INGEST / "model.safetensors").exists(), "origin still present"
print("origin file absent — origin killed")
manifest = decode_and_validate((BASE / "qwen-full" / "manifest.cbor").read_bytes())
widx = len(manifest["files"]) - 1
w = manifest["files"][widx]
n, g = w["leafCount"], record["gshellLeaves"]
def leafdir_for(i):
    vm_n = n - g; k = 4
    j = min(k - 1, i * k // vm_n) if False else next(j for j in range(k) if j * vm_n // k <= i < (j + 1) * vm_n // k)
    return INGEST / f"holder-vm{j}" / aid / "files" / str(widx) / "leaves"

h = hashlib.sha256(); total = 0
for i in range(n - g):
    leaf = (leafdir_for(i) / f"{i}.leaf").read_bytes()
    proof = cbor_decode((leafdir_for(i) / f"{i}.proof").read_bytes())
    assert merkle.verify_proof(w["merkleRoot"], leaf, i, proof, n), i
    h.update(leaf); total += len(leaf)
print(f"PASS VM holder restart stream-verify {n-g} leaves, 0 quarantined")

with tarfile.open(INGEST / "gshell-slice-return.tar") as tar:
    for i in range(n - g, n):
        leaf = tar.extractfile(f"leaves/{i}.leaf").read()
        raw = tar.extractfile(f"leaves/{i}.proof").read()
        proof = [raw[j:j+32] for j in range(0, len(raw), 32)]
        assert merkle.verify_proof(w["merkleRoot"], leaf, i, proof, n), i
        h.update(leaf); total += len(leaf)
print(f"PASS gshell slice {g} leaves proof-verified")
print(f"reconstructed {total} bytes sha256 {h.hexdigest()}")
assert total == w["size"] and h.hexdigest() == record["weightsLfsSha256"]
print("PASS origin-kill reconstruction byte-identical (LFS sha256 match)")
