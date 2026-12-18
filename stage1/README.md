# ModelNet Stage 1 — protocol

**Status (December 17, 2026): v0.6 protocol prototype** (see
[`CHANGELOG.md`](CHANGELOG.md); publish gates in
[`GATES.md`](GATES.md)). Construction of the territory has begun;
it is not a live mesh yet, and it pays no providers.

**Before serving real bytes, read [`PROVIDER_RISK.md`](PROVIDER_RISK.md).**
The registry is permissionless and cannot be censored; what you serve is
your choice and your risk.

## What exists

[`protocol/`](protocol/README.md) — Python 3 standard library only, zero
dependencies, 242 tests:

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
  go/rust-libp2p node must implement byte-identically.
- Persistent on-disk slice store (`protocol/diskstore.py`,
  restart-surviving, fail-closed re-verification), census/repair
  arithmetic (`protocol/census.py`, [`CENSUS.md`](CENSUS.md)), and epoch
  accounting prototype (`protocol/epoch.py`, [`EPOCH.md`](EPOCH.md)) —
  prototypes and arithmetic, no money live.
- [`node-go/`](node-go/README.md) — go-libp2p node with persistent
  slice store (ingest/fetch/serve real bytes; loopback verified,
  NAT unmeasured — measurement attempted, blocked by egress
  proxies, see [`NAT_MEASUREMENT_0.6.md`](NAT_MEASUREMENT_0.6.md)),
  102 Go tests. Not a production node: no NAT traversal between
  real machines yet, and that blocks v0.9.
- [`first_citizen/`](first_citizen/README.md) — Qwen2.5-1.5B first-citizen
  manifest and origin-kill reconstruction tooling.

## Run it

From this directory (`stage1/`), Python 3 standard library only
(developed and tested on Python 3.12; no dependencies to install):

```bash
cd stage1
python3 demo.py                              # kill-the-origin demo
python3 -m unittest discover -s protocol/tests -v   # 242 tests, ~1 min
```

Demo: origin serves a 3 MiB artifact (12 leaves), two nodes each fetch
half as slices, the origin is killed, and a fresh node reconstructs the
artifact byte-identical from the slice holders. Full run instructions,
including the manifest CLI, are in
[`protocol/README.md`](protocol/README.md).

## Honest limits

- HTTP transport is a v0.1 stub. libp2p (Gossipsub + Kademlia DHT) is the
  Stage 1 target; the verify-before-store semantics carry over.
- No encryption at rest, NAT traversal between real machines
  (unmeasured, blocks v0.9), Sybil resistance, or production DoS
  hardening. Chunk serving has BUSY load shedding and an opt-in
  bandwidth cap (`-max-serve-bytes-per-sec`, 0 = unlimited);
  the store has a disk quota (`-store-quota-bytes`). Local/test
  use only.
- No rewards are paid by this code. Slice rarity-weighted rewards and
  procurement are design; census/repair and epoch settlement are
  accounting prototypes with no money live. Serving earns nothing today
  — see [`PROVIDER_RISK.md`](PROVIDER_RISK.md).
- The 3 MiB demo artifact stands in for the 7 GB slice entry tier; same
  code path, scaled down.

Stage 0 (December 25, 2026) remains contracts only: seat auction,
sponsorship escrow, leaderboard. Nothing here changes Stage 0 scope or
implies peers are replicating in production today.
