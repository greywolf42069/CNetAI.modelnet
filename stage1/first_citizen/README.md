# First citizen prep (Lane 2, 2026-12-16)

Two candidate manifests prepared; the pick is the founder's. Selection
scoring lives in the private lanes doc; this directory is the public-safe
evidence: manifests, metadata, build script, cross-machine demo tool.

## (a) Delisted poster — METADATA-ONLY
`poster-vibevoice-7b/` — VibeVoice-Large 7B TTS (MIT; Microsoft pulled the
7B weights + inference code 2025-09-05, 1.5B stayed official).
- artifactId `0bfaf0be45796cf3157e3656f8edb15191321df950cdac534411a3dfd86e8315`
- Manifest covers `METADATA.json` only (1,542 B). **No weights downloaded,
  none hosted.** Weights merkleRoot is TBD at ingest.

## (b) Rewriter-class — PARTIAL BYTES
`rewriter-qwen2.5-1.5b-instruct/` — Qwen/Qwen2.5-1.5B-Instruct (Apache-2.0,
1.54B, 32k ctx), pinned HF revision
`989aa7980e4cf806f80c7fef2b1adb7bc71aa306`.
- artifactId `8cb95cbf36eed21d4582db633b0398a17a666e8305e1f2572a1613967c41af55`
- Manifest covers `FILELIST.json` + `files/*` (LICENSE, README, config,
  generation_config, merges.txt, tokenizer.json, tokenizer_config,
  vocab.json — 11,504,784 real bytes, sizes matching the HF API listing).
- `model.safetensors` (3,087,467,144 B) is **not included**; pinned in
  FILELIST.json by size + LFS sha256
  `dd924a11b4c220f385b51ffa522daea7c9f3d850e31b162bb5661df483c6d3ee`.
  Full artifact (3.10 GB) fits one 7 GiB custody slice; its manifest gets
  a new artifactId at ingest.

Rebuild/verify (createdAt pinned, reproducible):
```bash
cd stage1
python3 first_citizen/build_manifests.py
python3 -m protocol.manifest verify first_citizen/poster-vibevoice-7b/manifest.cbor
python3 -m protocol.manifest verify first_citizen/rewriter-qwen2.5-1.5b-instruct/manifest.cbor
```

## Cross-machine kill-the-origin demo — PASS (2026-12-16)
Scaled artifact (4 MiB, 16 leaves) via `xdemo.py`; every role is a
separate process, state only in `DiskSliceStore`. Origin + holder B
(leaves 0–7) on machine 1; holder C (leaves 8–15) on machine 2
(Google Cloud Shell, state checkpointed in `$HOME/modelnet-xdemo/`).

```
origin aid=77c2e087cb906218f290216f3980a9445b29534b6cdcd927978b304d79d9841c leaves=16
  sha256=113b5db2595cc73ceddc514535788730425783abb312b8582b3bbd6a4e3b9889
holderB imported 8 leaves (all proof-verified) held=[(0, 8)]
holderC (gshell) imported 8 leaves (all proof-verified) held=[(8, 16)]
restart load_report both holders: leaves_loaded=8 leaves_quarantined=0
ORIGIN KILLED (datadir + full bundle deleted on both machines)
holderB restart -> export 8 leaves; courier to gshell
holderC import 8 leaves (all proof-verified) held=[(0, 16)]
reconstruct (gshell): 4194304 bytes
  sha256=113b5db2595cc73ceddc514535788730425783abb312b8582b3bbd6a4e3b9889
  == origin sha256  PASS byte-identical
negative control: 1-bit-tampered leaf bundle rejected on import
  (AssertionError: leaf 0 failed verify-before-store)
```

Honest label: bundles moved by operator courier (scp). That is **not**
libp2p/NAT traversal (Lane 3). Proven here: manifest identity,
verify-before-store import, split custody across two real machines,
origin deletion, restart re-verification on both holders, byte-identical
reconstruction on the non-origin machine. Integrity never depended on
the courier.
