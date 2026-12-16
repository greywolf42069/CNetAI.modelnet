# ModelNet Stage 1 — protocol

**Status (December 16, 2026): v0.1 prototype shipped.** Construction of
the territory has begun; it is not a live mesh yet.

## What exists

[`protocol/`](protocol/README.md) — Python 3 standard library only, zero
dependencies, 58 tests:

- Deterministic CBOR manifests; `artifactId = SHA-256(canonical bytes)`.
- RFC 6962 Merkle trees over 256 KiB leaves, inclusion proofs.
- Slice store: nodes hold leaf ranges; only proof-verified leaves are
  admitted; possession challenges sample within the claimed slice and
  unheld-range claims fail.
- Peer chunk exchange with verify-before-store semantics.
- Read-only registry reads (`eth_getLogs`) from the Sepolia
  SponsorshipVault, decoding `Sponsored` events into an artifact-hash
  floor list.
- Transport record formats ([`TRANSPORT.md`](TRANSPORT.md) design +
  `protocol/transport.py`): Ed25519 peer identity with libp2p-compatible
  PeerIds, signed provider/slice statements, Kademlia provider-record
  keying (artifact + 1 GiB range shards) with a capped expiring record
  store, and `/modelnet/chunk/1.0.0` wire codecs — the formats a
  go/rust-libp2p node must implement byte-identically. Not yet a running
  libp2p node: no Noise/DHT RPC/NAT traversal between real machines.

Demo: `python3 demo.py` — origin serves a 3 MiB artifact (12 leaves),
two nodes each fetch half as slices, the origin is killed, and a fresh
node reconstructs the artifact byte-identical from the slice holders.

## Honest limits

- HTTP transport is a v0.1 stub. libp2p (Gossipsub + Kademlia DHT) is the
  Stage 1 target; the verify-before-store semantics carry over.
- No encryption, peer authentication, NAT traversal, rate limiting,
  Sybil resistance, or DoS hardening. Local/test use only.
- No rewards are paid by this code. Slice rarity-weighted rewards,
  procurement clock, census/repair, and epoch settlement are design,
  not implementation.
- The 3 MiB demo artifact stands in for the 7 GB slice entry tier; same
  code path, scaled down.

Stage 0 (December 25, 2026) remains contracts only: seat auction,
sponsorship escrow, leaderboard. Nothing here changes Stage 0 scope or
implies peers are replicating in production today.
