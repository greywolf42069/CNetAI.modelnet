# stage1/node — libp2p node (SKELETON, no code)

**Status:** stub only. No implementation exists. Design target:
`../SPEC.md` §3 (network), §5 (replication market participation).

## Intended responsibility

A permissionless libp2p node that:

- Discovers peers via Kademlia DHT, Gossipsub peer exchange, and mDNS,
  bootstrapping from a replaceable, non-authoritative peer list
  (SPEC §3.2 — no admin, no allowlist, functional if every default
  bootstrap peer vanishes).
- Subscribes to `/modelnet/1/{manifest-announce,jobs,have,epoch,challenges}`
  Gossipsub topics with strict signed messages and
  validate-before-forward (SPEC §3.3).
- Publishes/looks up signed, expiring Kademlia provider records
  (per-artifact and per-range) and manifest records, treating the DHT
  as hints only — every fetched byte is hash-verified (SPEC §3.4).
- Serves and fetches chunks over `/modelnet/chunk/1.0.0`
  request–response, verifying leaf + Merkle proof before storing,
  serving, or counting anything (SPEC §3.6).
- Optionally acts as a provider: signed provider statement binding
  PeerId → payout address, job acceptance, possession-challenge and
  retrieval-audit responses (SPEC §5.2–§5.4).
- Applies local peer scoring and rate limits; scores are local policy,
  never global reputation (SPEC §3.5).

## Explicit non-goals

No registry/editorial authority, no content moderation or delisting,
no identity/KYC, no custody of funds (bonds/claims go through the
settlement contract, `../epoch/`), no bespoke transport crypto
(stock libp2p Noise/TLS + TCP/QUIC only).

## Planned module boundaries (when built)

```
node/
  identity/    PeerId key handling, provider statement signing
  discovery/   bootstrap, Kademlia records, peer exchange
  gossip/      topic schemas, validation, rate limits, scoring hooks
  transfer/    chunk request–response, want/have, load shedding
  provider/    job acceptance, challenge/audit responders, census
  store/       verified leaf storage (only verified bytes, ever)
```

## Acceptance tests owed before any "works" claim

- Two-node and multi-node testnet: discovery with default bootstrap
  removed; manifest announce → fetch → verify round-trip.
- Poisoned-DHT / invalid-gossip fuzz: corrupt bytes never stored or
  relayed; spam peers scored down locally.
- NAT traversal (relay + DCUtR) from a residential connection.
- Challenge load measurement on home hardware/bandwidth (SPEC §9.3).
- Dead-operator drill: rebuild catalog/demand from genesis logs +
  SPEC.md with no original infrastructure (SPEC §7).

Language (go-libp2p vs rust-libp2p) is OPEN (SPEC §10.8). Nothing here
is implemented, deployed, or committed.
