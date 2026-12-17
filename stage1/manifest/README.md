# stage1/manifest — manifest & Merkle chunking (SKELETON, no code)

**Status:** stub only. No implementation exists. Design target:
`../SPEC.md` §2.

## Intended responsibility

The bit-exact, decades-stable format layer:

- Canonical manifest encoding (deterministic CBOR, RFC 8949 §4.2 —
  PROPOSED) such that `artifactId = SHA-256(canonicalManifestBytes)`
  matches the Stage 0 escrow key exactly (SPEC §2.1). One legal
  encoding per manifest; no JSON canonicalization ambiguity.
- Manifest schema v1: version, file entries (path, size, 256 KiB leaf
  size, leaf count, per-file Merkle root), optional predecessor /
  publisher signature / display metadata — metadata and provenance
  untrusted and never load-bearing (SPEC §2.2, §2.5).
- Fixed-size 256 KiB leaf chunking, domain-separated leaf/node hashes
  (`SHA-256(0x00||leaf)`, `SHA-256(0x01||l||r)`), RFC 6962 tree
  construction, inclusion proofs (SPEC §2.3–§2.4).
- Verification API used by `../node/` and `../epoch/`: manifest bytes →
  artifactId check; leaf + proof + manifest → accept/reject. Fail
  closed on unknown major version, cap violations (manifest ≤1 MiB,
  ≤10,000 files, path rules), or any hash mismatch.
- Safe reconstruction: path sanitization against traversal/symlink
  attacks when writing artifact files to disk (SPEC §2.2, threat T10).

## Explicit non-goals

No provenance/identity registry, no metadata truth claims, no IPFS CID
compatibility requirement (gateway translation is an adapter concern;
CID digest ≠ domain-separated leaf hash — SPEC §2.3), no compression
or encryption layer in v1 (artifacts are stored as published bytes).

## Planned module boundaries (when built)

```
manifest/
  encode/    canonical CBOR encode/decode, schema validation, caps
  chunk/     leaf splitting, leaf hashing, streaming file ingest
  merkle/    RFC 6962 root + inclusion proof generate/verify
  verify/    manifest/leaf verification entry points for node+epoch
  vectors/   golden test vectors (manifests, roots, proofs) — the
             cross-implementation contract; publish with the spec
```

## Acceptance tests owed before any "works" claim

- Golden vectors reproduced by two independent implementations
  (empty file, 1 leaf, odd leaf counts, 70 GiB-scale leaf counts,
  unicode paths, max-size manifest).
- Fuzz: malformed CBOR, duplicate keys/paths, cap violations,
  traversal paths, proof forgery (duplicate-leaf, cross-file,
  cross-artifact, wrong-length last leaf) — all reject.
- Round-trip: artifact → manifest → artifactId → chunk → verify →
  byte-identical reconstruction.

Nothing here is implemented, deployed, or committed.
