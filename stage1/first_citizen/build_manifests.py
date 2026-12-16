#!/usr/bin/env python3
"""Build the two Lane-2 first-citizen candidate manifests (2026-12-16).

(a) poster-vibevoice-7b/manifest.cbor — METADATA-ONLY. Covers METADATA.json
    only. No weights downloaded, none hosted. Weights root TBD at ingest.
(b) rewriter-qwen2.5-1.5b-instruct/manifest.cbor — PARTIAL BYTES. Covers
    FILELIST.json + files/* (config/tokenizer/license/README, ~11.5 MB real
    bytes from the pinned HF revision). model.safetensors (3.09 GB) is NOT
    included; it is pinned in FILELIST.json by size + LFS sha256.

createdAt is pinned so artifactIds are reproducible from the same inputs.
Run from stage1/:  python3 first_citizen/build_manifests.py
"""
import hashlib
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from protocol import merkle
from protocol.manifest import (build_manifest, encode_manifest, artifact_id,
                               decode_and_validate)

CREATED_AT = 1766000000  # pinned for reproducibility
HERE = os.path.dirname(os.path.abspath(__file__))


def entry(manifest_path, disk_path):
    with open(disk_path, "rb") as fh:
        data = fh.read()
    leaves = [data[i:i + merkle.LEAF_SIZE]
              for i in range(0, len(data), merkle.LEAF_SIZE)]
    return {
        "path": manifest_path,
        "size": len(data),
        "leafCount": len(leaves),
        "merkleRoot": merkle.root_from_leaves(leaves),
    }, hashlib.sha256(data).hexdigest()


def build(name, entries, metadata, out_dir):
    m = build_manifest(entries, metadata=metadata, created_at=CREATED_AT)
    mbytes = encode_manifest(m)
    decode_and_validate(mbytes)  # fail-closed self-check
    out = os.path.join(out_dir, "manifest.cbor")
    with open(out, "wb") as fh:
        fh.write(mbytes)
    aid = artifact_id(mbytes).hex()
    print(f"{name}: artifactId={aid}")
    print(f"  manifest {out} ({len(mbytes)} bytes), createdAt={CREATED_AT}")
    for e in entries:
        print(f"  {e['path']} size={e['size']} leaves={e['leafCount']} "
              f"root={e['merkleRoot'].hex()}")
    return aid


def main():
    # (a) delisted poster, metadata-only
    pdir = os.path.join(HERE, "poster-vibevoice-7b")
    e, sha = entry("METADATA.json", os.path.join(pdir, "METADATA.json"))
    print(f"poster METADATA.json sha256={sha}")
    build("poster-vibevoice-7b (METADATA-ONLY, no weights)", [e],
          "METADATA-ONLY first-citizen candidate: VibeVoice-Large 7B (MIT, "
          "delisted poster). No weights included or hosted; weights "
          "merkleRoot TBD at ingest. Lane2 prep 2026-12-16.",
          pdir)

    # (b) rewriter-class, partial bytes (small files only)
    rdir = os.path.join(HERE, "rewriter-qwen2.5-1.5b-instruct")
    entries = []
    e, sha = entry("FILELIST.json", os.path.join(rdir, "FILELIST.json"))
    entries.append(e)
    print(f"rewriter FILELIST.json sha256={sha}")
    files_dir = os.path.join(rdir, "files")
    for fn in sorted(os.listdir(files_dir)):
        e, sha = entry(f"files/{fn}", os.path.join(files_dir, fn))
        entries.append(e)
        print(f"rewriter files/{fn} sha256={sha}")
    build("rewriter-qwen2.5-1.5b-instruct (PARTIAL: no weights)", entries,
          "PARTIAL-BYTES first-citizen candidate: Qwen/Qwen2.5-1.5B-Instruct "
          "rev 989aa798 (Apache-2.0). Config/tokenizer/license bytes "
          "included; model.safetensors NOT included, pinned by size+LFS "
          "sha256 in FILELIST.json. Lane2 prep 2026-12-16.",
          rdir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
