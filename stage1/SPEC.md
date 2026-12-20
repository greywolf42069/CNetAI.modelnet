# ModelNet Stage 1 — P2P Node, Manifest, Replication & Epoch Settlement Spec

**Status:** SPEC + v0.6 PROTOTYPE (see [GATES.md](GATES.md) for the
release evidence and current blockers). The Python prototype implements
manifests/CBOR, Merkle, slice storage, possession challenges, census/repair
and epoch accounting prototypes; the Go node implements libp2p transport
and persistent serving, verified on loopback. The HTTP exchange remains a
stub. NAT traversal between real machines is unmeasured; discovery-driven
multi-peer fetch and production settlement/rewards are not live. No
provider is paid by this prototype. Do not infer a live mesh or production
readiness from the presence of code or passing tests.

**Sources of truth read for this spec:**
- `../DECISIONS.md` (Wolf locks through 2026-12-18)
- `../lanes/CONTRACT_SPEC.md`, esp. §2 constants, §5.4 demand accounting,
  §5.5 registry hash floor, §6.3 reserve share 0% / BountyReserve
  deleted (2026-12-18/19 rulings), §8 invariants,
  §11.2/§11.4 century + dead-frontend resilience
- `../ECONOMICS.md`, esp. §4 two clocks, §5 paid demand, §7 immutability /
  staged deployment, §10 L1-canonical + off-chain accounting

**Vocabulary:** `LOCKED` = Wolf-locked Stage 0 constant/rule this spec must
not contradict. `PROPOSED` = a Stage 1 design choice in this document,
not locked, needs Wolf / sim / adversarial review before it becomes a
constant in any immutable contract. `OPEN` = unresolved hard problem,
named honestly rather than hand-waved.

---

## 0. What Stage 1 is, and is not

Stage 0 (launching 2026-12-25) is auction + sponsorship escrow + leaderboard
only. It ships **no registry contract** (`LOCKED`, CONTRACT_SPEC §5.5):
`artifactId` (bytes32 manifest content hash) keys escrow, and
`Sponsored(artifactId, sponsor, net, fee, manifestURI)` events are enough
for any indexer to rebuild the artifact set from genesis logs.

Stage 1 adds the thing Stage 0 money was raised to buy:

1. A permissionless **libp2p node** that discovers peers, announces and
   finds artifacts, and transfers chunks (Gossipsub + Kademlia DHT).
2. A **content-addressed manifest format** whose SHA-256 is exactly the
   Stage 0 `artifactId`, over Merkle-chunked artifact bytes.
3. **Demand-responsive replication**: paid demand (never downloads) drives
   how many verified replicas of an artifact the network pays to maintain,
   bought through an ascending procurement clock (`ECONOMICS.md` §4).
4. **Epoch accounting settled on Ethereum L1 against a Merkle root**, paid
   from Stage 1 procurement escrow and procurement spread — there is
   no reserve contract in genesis (reserve share 0%, BountyReserve
   deleted, Wolf ruling 2026-12-19), so nothing reserve-sourced can
   fund Stage 1 — under the `LOCKED` caps of §5.4 (below).

Stage 1 is **not**: insurance vaults / surge retrieval (Stage 2), a
protocol AMM or swap-fee skim (Stage 3 candidate), a registry with
editorial authority, an identity/KYC system, a content-moderation layer,
or an upgrade of any Stage 0 contract. Each stage is a separate immutable
deployment that reads earlier stages; nothing is upgraded in place
(`ECONOMICS.md` §7). A bug in Stage 1 must not be able to touch Stage 0
escrow, vesting, staking, or LiquiditySeeder depth (no reserve
contract exists in genesis; Wolf ruling 2026-12-19).

### 0.1 Inherited locks (non-negotiable inputs)

| Rule | Value | Source |
|---|---|---|
| Demand = net non-recoverable spend only; refunded principal counts 0, retroactively | — | CONTRACT_SPEC §5.4 `LOCKED` |
| Epoch rewards ≤ alpha × net fees that epoch, **alpha ≤ 0.15**, global (Σ) cap, coupled to the 3% sponsorship fee; neither adjustable independently | alpha ≤ 0.15 | §5.4 `LOCKED` |
| Reserve reward draw | **0** — reserve share is 0% and BountyReserve is deleted from genesis; there are no reserve funds to draw | §6.3 amended 2026-12-19 `LOCKED` |
| Bounty matching | **none** in protocol; off-protocol discretionary promotion only; no code path may assume it | DECISIONS 2026-12-10 `LOCKED` |
| Registry | hash floor only at Stage 0; full registry is a post-launch separate deployment; Stage 0/1 must not pre-commit its address or shape | §5.5 `LOCKED` |
| BountyReserve | Deleted from genesis (reserve share 0%); no voting at all, no successor election, payout address, quorum, proposal bond, timelock, vote-lock, or release path; successor state = new contracts + voluntary citizen migration | §6.3 amended 2026-12-18/19 `LOCKED` |
| Sponsorship | 3% fee non-refundable, 111-day lock then refundable, 0.005 ETH min, 500 ETH cap **per vault** | §2 `LOCKED` |
| Seat economics | MNST supply 1,071; min stake 0.1 MNST; staking reward share 0% (no drip, pure staking earns zero; seat = forum gating + future host-pay multiplier); seat sales 35% founder / 65% remainder LiquiditySeeder; founder fee decay 40/25/15/10/5, depth remainder to LiquiditySeeder, never raisable | §2 amended 2026-12-19 `LOCKED` |
| Settlement layer | Ethereum L1 canonical for everything value-bearing; L2s only as permissionless front doors | ECONOMICS §10 `LOCKED` |
| Admin | **none** — no owner, pause, proxy, or parameter setter in any value-bearing contract | ECONOMICS §7 `LOCKED` |
| Manifest hash | SHA-256 off-chain; on-chain `artifactId` is an opaque bytes32 (crypto-agility off-chain, money on-chain) | CONTRACT_SPEC §11.2 |

Any Stage 1 parameter below marked `PROPOSED` that would touch an
immutable contract must pass the same bar Stage 0 did: Phase-0-style
simulation, adversarial review, differential/fuzz testing, and an explicit
Wolf lock. Spec text is not a lock.

---

## 1. Design principles

1. **Integrity ≠ provenance ≠ authenticity ≠ availability.** A manifest
   hash proves bytes match the hash (integrity). It does not prove who
   published them (provenance), that they are the "real" model
   (authenticity), or that anyone stores them (availability). Stage 1
   pays only for the last one, verifies the first cryptographically, and
   treats the middle two as untrusted, optional, off-chain metadata.
   Conflating them is how registries become censors.
2. **Pay for useful availability, not raw capacity.** Rewards follow
   verified possession + successful service of artifacts with paid
   demand, weighted by scarcity. Storing un-demanded bytes earns nothing.
   This is the anti–"rent a warehouse of junk" rule.
3. **Downloads are free to fake; spend is not.** Every demand input is
   ETH actually, non-recoverably spent (§5.4). Gossip, wantlists, and
   retrieval counts are *hints* for replication placement, never reward
   inputs by themselves.
4. **No admin, anywhere.** No bootstrap authority, no topic owner, no
   epoch accountant with discretion, no pause key. Every privileged-looking
   action (propose epoch root, crank settlement, announce a job) is
   permissionless and either objectively verifiable or bond-backed and
   challengeable. If a function needs a trusted operator, the design is
   wrong, not the operator.
5. **Solvency by construction.** No epoch may promise more than escrow
   actually held; caps are
   checked against balances, not projections. The settlement contract's
   ledger obligations never exceed its ETH holdings (CONTRACT_SPEC
   invariant 10, inherited).
6. **Replaceable everything except hashes and money.** Frontends,
   indexers, bootstrap lists, relays, even the node implementation are
   parasites/symbiotes that can die and be rewritten. The manifest bytes,
   `artifactId`, Stage 0 events, and epoch roots are the durable record.
   If every frontend and every original node dies, this spec + genesis
   logs must be enough to rebuild (CONTRACT_SPEC §11.4).
7. **Fail closed, degrade gracefully.** A node that cannot verify a chunk,
   manifest, receipt, or epoch bundle treats it as absent, never as
   probably-fine. A network partition degrades to "fewer replicas
   observed," never to "pay anyway."

---

## 2. Manifest & chunking (`manifest/`)

### 2.1 Artifact identity

```
artifactId = SHA-256(canonicalManifestBytes)        // exactly 32 bytes
```

This is forced by Stage 0: `artifactId` already keys sponsorship escrow
and `Sponsored` events, and §11.2 already names SHA-256 as the off-chain
manifest hash. Stage 1 therefore does not get to invent a new ID; it must
define canonical manifest bytes such that their SHA-256 is stable across
implementations and decades.

- Canonical encoding: **deterministic CBOR** (RFC 8949 §4.2 core
  deterministic encoding) `PROPOSED`. Rationale: JSON canonicalization
  (key order, number formatting, Unicode normalization, duplicate keys)
  is a century-scale footgun; a binary TLV with one legal encoding per
  value is not. The manifest is machine-read; human display is a frontend
  concern.
- A manifest is **immutable**. A new model version, re-quantization, or
  corrected file set is a new manifest and a new `artifactId`, optionally
  pointing at its predecessor (§2.2). Sponsorship never silently migrates
  between hashes.
- Garbage manifests are allowed and harmless, exactly as garbage
  `artifactId`s are at Stage 0 (§5.1): they cost their sponsor real ETH
  and rank themselves last.

### 2.2 Manifest schema (v1, `PROPOSED` field set)

```
Manifest {
  version:        uint        // = 1 for this spec; unknown major => reject
  createdAt:      uint        // unix seconds, publisher-asserted, untrusted
  files: [ FileEntry ]        // >= 1, sorted by path bytes, no duplicates
  predecessor:    bytes32?    // artifactId this supersedes, untrusted hint
  publisherKey:   bytes?      // optional Ed25519 pubkey, untrusted (see §2.5)
  signature:      bytes?      // optional sig over manifest-without-signature
  metadata:       map?        // untrusted display metadata, size-capped
}
FileEntry {
  path:           text        // relative, UTF-8, no "..", no absolute, no NUL
  size:           uint        // bytes
  leafSize:       uint        // = 262144 (256 KiB) in v1, see §2.3
  leafCount:      uint        // ceil(size / leafSize); 0 iff size == 0
  merkleRoot:     bytes32     // per-file root, §2.4; zero-hash iff empty file
}
```

Rules:

- Total manifest size cap `PROPOSED` 1 MiB; file count cap `PROPOSED`
  10,000; path length cap `PROPOSED` 1,024 bytes. Caps exist so a manifest
  can always be gossiped, stored, and re-verified cheaply forever; a model
  needing more files ships an archive file (`.tar`/`.safetensors` shards
  are already few-and-large).
- `metadata` (name, description, license claim, source URL, base-model
  claim…) is **display-only and untrusted**. Nodes must not make
  replication, reward, or validity decisions from it. Frontends must
  escape it (manifest XSS was already flagged at Stage 0, A046).
- Paths are labels for reconstruction, not a filesystem authority: a node
  writing files to disk must sanitize against traversal/symlink attacks
  regardless of manifest validity (§8).

### 2.3 Chunking

- **Leaf (block) size 256 KiB** `PROPOSED`, fixed-size chunking, last leaf
  of a file may be short. Fixed-size over content-defined chunking:
  deterministic across implementations with zero parameter negotiation,
  O(1) random access to leaf *i* (needed for possession challenges, §5.3),
  and no chunk-boundary grinding attacks. The cost — weaker dedup across
  near-identical model versions — is accepted; model files are mostly
  high-entropy weights where CDC dedup gains are small anyway.
- **Transfer unit** `PROPOSED`: up to 4 consecutive leaves (1 MiB) per
  chunk request, so wire efficiency does not force leaf size up.
  Possession challenges sample single leaves (§5.3), so leaf size is the
  proof-bandwidth unit: 256 KiB per challenge response is tolerable;
  4 MiB would not be.
- Leaf hash (RFC 6962-style domain separation):
  `leafHash = SHA-256(0x00 || leafBytes)`.
  Interior node: `nodeHash = SHA-256(0x01 || left || right)`.
  Domain separation prevents second-preimage confusion between leaves and
  interior nodes.
- A leaf is addressed by `(artifactId, fileIndex, leafIndex)` plus its
  expected `leafHash` from the Merkle path. Stage 1 does **not** require
  IPFS CID compatibility; a gateway adapter may translate
  (`CIDv1(raw, sha2-256)` digest is `SHA-256(leafBytes)`, a different hash
  than the domain-separated `leafHash` — adapters must not conflate them).

### 2.4 Merkle tree construction (must be bit-exact)

Per file, over its ordered `leafHash` list, RFC 6962 §2.1 construction:
for `n > 1` leaves, split at `k` = largest power of two `< n`;
`root = SHA-256(0x01 || MTH(left[0:k]) || MTH(right[k:n]))`.
Single leaf: root = that `leafHash`. Empty file: root = `SHA-256("")`
constant, `leafCount = 0`.

- No leaf duplication to pad odd levels (duplication enables
  duplicate-leaf forgery classes); the RFC 6962 split is the whole rule.
- Inclusion proof for leaf *i*: ordered list of sibling hashes with
  left/right position derivable from `(i, leafCount)`; proof length
  `ceil(log2(leafCount))` hashes (a 70 GiB file at 256 KiB leaves =
  286,720 leaves → 19 hashes ≈ 608 bytes). Verifiers must recompute the
  root and compare to the manifest's `merkleRoot`, and must check
  `leafIndex < leafCount` and leaf length (`leafSize`, except last leaf
  = `size - leafSize*(leafCount-1)`).
- The same construction is reused for epoch payout trees with a different
  hash and domain (§6.4) — deliberately not the same tree, so a proof in
  one can never be replayed in the other.

### 2.5 Provenance (optional, never load-bearing)

A publisher *may* sign a manifest. Nodes *may* display "signed by key X."
Nothing in replication, rewards, or settlement may require, reward, or
penalize a signature. There is no key registry, no revocation authority,
and no identity requirement to publish, sponsor, or provide. The moment
provenance becomes load-bearing, whoever controls it controls the
catalog — the exact failure ModelNet exists to route around.

### 2.6 Manifest distribution

Manifests are small (≤1 MiB cap, typically ≪10 KiB) and are distributed
three ways, any of which suffices: (1) Gossipsub announce (§3.3) carrying
the manifest bytes inline if ≤ `PROPOSED` 64 KiB, else its hash + fetch
pointer; (2) Kademlia provider/value records keyed by `artifactId`
(§3.4); (3) the Stage 0 `manifestURI` from `Sponsored` events, fetched
off-chain and **verified against `artifactId` before any use** — the URI
is a hint, the hash is the truth. A node must never trust manifest bytes
from any source until `SHA-256(bytes) == artifactId`.


---

## 3. Node & network (`node/`)

### 3.1 Stack

- **libp2p** as the networking substrate (`ECONOMICS.md` §2: symbiote on
  libp2p/BitTorrent transport, not a competitor). Reference implementation
  language is `OPEN` (go-libp2p is the most mature; rust-libp2p is the
  main alternative). The wire protocols below are specified so independent
  implementations interoperate; no single implementation is canonical.
- Transports: TCP and QUIC (UDP), Noise or TLS 1.3 security, yamux/mplex
  stream muxing — i.e. stock libp2p, no bespoke transport crypto. Bespoke
  crypto is a century liability; boring, audited primitives are the point.
- NAT traversal: AutoNAT + circuit relay v2 + DCUtR hole-punching, stock
  libp2p. Relays are permissionless and replaceable; relaying earns
  nothing in v1 (paying for relay bandwidth is a Stage 2+ question, and
  an unpaid-but-open relay commons is the BitTorrent-proven default).
- Peer identity: Ed25519 libp2p `PeerId`, generated locally, no
  registration. A provider binds a payout ETH address by a signed
  statement (§5.2); the PeerId itself has no economic meaning and rotating
  it costs nothing except reputation history (§3.5).

### 3.2 Discovery & bootstrap — no admin

- Kademlia DHT (§3.4) + Gossipsub peer exchange + mDNS (LAN) for peer
  discovery.
- Bootstrap is a **convenience, not an authority**: clients ship with a
  default list of bootstrap peers, and any user may replace it wholesale.
  Bootstrap peers cannot censor, rank, or admit anyone; they only answer
  "who else is here." The protocol must remain fully functional if every
  originally-listed bootstrap peer disappears, given any one live peer
  address obtained out-of-band. Multiple independent lists (different
  operators, DNS seeds, hardcoded multiaddrs) are expected; divergence
  between lists is healthy, not a fork.
- There is no network-wide ban list, allowlist, or admin peer. Local
  peer scoring (§3.5) is each node's own decision and does not propagate
  as authority.

### 3.3 Gossipsub topics

Topic names are versioned protocol strings. `PROPOSED` v1 set:

| Topic | Payload | Purpose |
|---|---|---|
| `/modelnet/1/manifest-announce` | manifest bytes (≤64 KiB) or `(artifactId, size, fetch hint)` | new-artifact discovery |
| `/modelnet/1/jobs` | signed replication job announcements & acceptances (§5.1) | procurement clock |
| `/modelnet/1/have` | signed `(artifactId, leafRanges, expiry)` summaries | replica census hints |
| `/modelnet/1/epoch` | epoch bundle announcements `(epochId, bundleHash, payoutRoot)` (§6) | settlement data availability |
| `/modelnet/1/challenges` | challenge/response transcripts (§5.3) | public possession evidence |

Rules for all topics:

- **Strict signed messages** (Gossipsub `StrictSign`): every message is
  signed by its author's PeerId key; unsigned or invalidly-signed
  messages are dropped and scored against the relaying peer.
- **Validate before forward**: a node forwards only messages that pass
  schema, size, expiry, and (where applicable) hash checks — e.g. a
  manifest-announce whose bytes don't hash to the claimed `artifactId`
  is dropped, not relayed. Gossipsub application-specific validation is
  the spam firewall; there is no other.
- Rate limits per peer per topic, message-size caps per topic, and
  expiry timestamps on every payload type (stale jobs/haves/challenges
  are dropped, not stored). Exact numbers `PROPOSED` at implementation,
  tuned by testnet, and **local policy, not consensus** — nodes may be
  stricter than the spec, never required to relay abuse.
- Gossip is **evidence and hints, never truth**: a `have` message does
  not prove possession (§5.3 does), a job announcement does not move
  money (§6 does), an epoch announcement does not finalize a root
  (the settlement contract does).

### 3.4 Kademlia DHT

- DHT key space: `SHA-256(domain || key)` with per-record-type domains,
  e.g. `modelnet/1/provider/artifact`, `modelnet/1/provider/range`,
  `modelnet/1/manifest`. Domain separation prevents cross-type record
  confusion.
- **Provider records** (who claims to serve what):
  - Per-artifact records: "PeerId P serves artifactId A" — for discovery.
  - Per-range records `PROPOSED`: "P serves leaves `[lo, hi)` of file f of
    A" — so a 70 GiB artifact need not be all-or-nothing per provider,
    and partial providers (the common case) are findable. Range
    granularity (whole file vs fixed leaf-count shards) is `OPEN` pending
    testnet measurement; shard size must be a spec constant, not
    negotiated, or records fragment.
  - Records are signed by the provider, carry expiry (`PROPOSED` TTL
    24h, republish before expiry), and are size-capped. DHT nodes enforce
    per-key and per-peer record caps; a peer flooding provider records
    gets its records evicted, not the network's attention.
- **Manifest records**: small manifests may be stored as DHT values keyed
  by `artifactId`; large ones are fetched from providers. Either way,
  hash-verify before use (§2.6).
- Kademlia parameters (bucket size k=20, alpha=3) are stock `PROPOSED`
  defaults. Eclipse/Sybil resistance is §8's problem, not a parameter
  tweak; the DHT is a discovery hint layer, and every byte fetched via
  it is hash-verified, so a poisoned DHT can waste time but cannot
  corrupt data or move money.

### 3.5 Peer scoring & local policy

Gossipsub peer scoring (stock libp2p scoring with ModelNet topic
weights) plus local accounting: invalid messages, failed chunk serves
(wrong bytes, timeouts), and challenge failures lower a peer's local
score; successful verified serves raise it. Scores are **local and
non-transferable** — there is no global reputation token, score oracle,
or slashing-by-reputation. Economic consequences flow only through
§5.3/§6 objective evidence. A node may disconnect, deprioritize, or
refuse any peer for any local reason; that is not censorship of the
network, it is one node choosing its neighbors.

### 3.6 Chunk transfer protocol

Custom libp2p request–response protocol `/modelnet/chunk/1.0.0`
`PROPOSED` (Bitswap compatibility is `OPEN`; Bitswap's CID/block model
does not natively carry Merkle-path proofs, which ModelNet needs on
every transfer):

```
Request  { artifactId, fileIndex, leafStart, leafCount (<=4), wantProof: bool }
Response { leaves: [bytes], proofs: [MerkleProof] }   // or NOT_HAVE / BUSY
```

- Receiver verifies every leaf against the manifest root **before**
  storing, serving, or counting it. Unverified bytes are never relayed.
- `BUSY`/rate-limit responses are first-class: providers shed load
  without penalty; requesters retry elsewhere. No provider owes anyone
  bandwidth — paid availability is proven via §5.3 and paid via §6, and
  a provider that never serves will simply fail retrieval audits (§5.4).
- Wantlist/have exchange for bulk sync may ride Gossipsub `have`
  summaries + direct requests; a full Bitswap-style wantlist protocol is
  an optimization, not a correctness requirement.

---

## 4. Demand signal

Demand for artifact *A* in epoch *e*, `D(A,e)`, counts **only net
non-recoverable ETH spend attributable to A** (`LOCKED` §5.4):

- Sponsorship fees paid (the 3%, gone forever) — from Stage 0
  `Sponsored.fee`, attributed to the epoch in which the fee was paid.
- Procurement spend actually paid away to providers for A (Stage 1, §5)
  and procurement-clock spread actually collected.
- (Stage 2+: insurance premiums, surge retrieval fees.)

Explicitly **zero**: refunded sponsorship principal (retroactively),
currently-escrowed principal, download counts, gossip wantlists,
leaderboard position by itself, seat purchases (not attributable to an
artifact), and any off-protocol payment. Wash/self-sponsorship therefore
costs the fee on every cycle and can extract at most alpha ≤ 0.15 of
net fees back as rewards — extraction ROI negative by construction
(§5.4 sim result; Stage 1 must re-run that sim against its own reward
formula before any constant locks, §9).

Demand is computed from chain events + settlement records, never from
gossip. Any node can recompute `D` from genesis logs; indexers are a
convenience, not a source.

---

## 5. Replication market

### 5.1 Jobs & the procurement clock

Replication is bought, not begged. A **replication job** for artifact A
specifies: `artifactId`, file/leaf range (default: whole artifact),
target replica count increment, epoch(s) of service, and a price ceiling
bounded by funds actually escrowed for A (§6.1). Jobs are announced on
`/modelnet/1/jobs` and/or derived deterministically by any node from
on-chain escrow + observed replica census — job *announcement* is
permissionless and non-authoritative; job *payment* happens only through
epoch settlement against verified service (§5.3–§6).

Price discovery is the **ascending procurement clock** (`ECONOMICS.md`
§4): a job opens at a near-zero bounty rate (ETH per GiB-epoch
`PROPOSED` unit) and rises on a public schedule until providers accept
or the ceiling is reached. The cheapest willing providers reveal
themselves; the protocol never pays more than the ceiling, and unspent
ceiling stays escrowed. Clock parameters (start rate, rise rate, tick
interval) are `PROPOSED`/`OPEN` pending sim — they are market-making
parameters, and getting them wrong either starves replication or
overpays for it. If the clock is implemented off-chain (gossip
acceptances), acceptance races and front-running must be analyzed: an
acceptance is a signed commitment to serve for the epoch at the clock
rate at acceptance time, and payment still requires §5.3 proof, so
winning a race and not serving earns nothing and risks bond (§5.2).

### 5.2 Providers & bonds

- Anyone may provide. No license, identity, minimum hardware, or seat
  required. A provider publishes a signed **provider statement**:
  `(PeerId, payoutAddress, capacityClaim, statementExpiry)` — capacity
  is a claim, verified only by service.
- **Provider bond** `PROPOSED`: providers who accept paid jobs lock an
  ETH bond in the settlement contract, sized proportional to accepted
  job value (ratio `OPEN`, sim-required). The bond exists for exactly
  two objective faults: (a) accepting a job and failing possession
  challenges for it beyond the grace rule (§5.3), (b) double-claiming
  or submitting provably false epoch evidence. Bond is never slashable
  for subjective faults (slow, unpopular, wrong metadata, serving
  disfavored artifacts) — there is no one to judge those, by design.
- **Seat multiplier**: staked MNST (Stage 0 `SeatStaking`) multiplies a
  provider's reward share, per the founding design ("seats earn more for
  the same replication work"). Multiplier curve `PROPOSED`: bounded and
  concave (e.g. `1 + min(cap, f(staked))` with cap `OPEN`), read from a
  snapshot at epoch end. Unbounded linear multiplier = whale capture of
  the reward pool; zero multiplier = seats lose a promised utility.
  The curve is a Wolf-lock parameter after sim, not a spec guess.
  Providers with no seat earn the base rate — permissionless entry is
  not negotiable.

### 5.3 Possession challenges (proof of storage)

Payment requires proof the provider actually held the bytes during the
epoch, not merely claimed to:

- Each epoch, each paid provider–artifact assignment is challenged on
  `c` randomly sampled leaves (`c` `PROPOSED`, sized so that storing a
  fraction `p` of the artifact passes with probability ≈ `p^c` —
  sampling math must be in the sim/implementation, with `c` chosen for
  the targeted cheat-detection rate vs bandwidth).
- Challenge seed derives from data unpredictable at assignment time and
  unbiasable by the provider: `PROPOSED` Ethereum `block.prevrandao` of
  a block after assignment close, combined with `(epochId, artifactId,
  provider)`. Seed derivation is `OPEN` for adversarial review (validator
  bias, withholding, grinding) — a predictable seed lets providers fetch
  only challenged leaves on demand and store nothing.
- Response: the leaf bytes + Merkle inclusion proof against the manifest
  root, within a response window (`PROPOSED` hours, not seconds —
  home providers on residential links are the target supply, and tight
  windows select for datacenters). Transcripts are gossiped
  (`/modelnet/1/challenges`) so epoch accounting (§6) is publicly
  recomputable.
- **On-demand-fetch defense**: a provider storing nothing but fetching
  challenged leaves from other providers within the window is the core
  cheat. Mitigations, layered: unpredictable seed (above), response
  window short enough to make fetch-from-peer unreliable but long
  enough for honest home nodes (tension is real; numbers from testnet),
  challenges issued simultaneously to all providers of an artifact (so
  they cannot all fetch from one honest copy unnoticed — bandwidth
  concentration is observable evidence), and retrieval audits (§5.4).
  Perfect proof-of-replication (Filecoin-style sealing) is explicitly
  **not** adopted in v1: its cost/complexity would exclude the home-node
  supply the network wants. Residual cheat risk is priced by bonds and
  sampling rate, and stated plainly in §8.
- Failure handling: missed/failed challenges reduce that assignment's
  epoch score proportionally; failure beyond a grace threshold
  (`PROPOSED`) forfeits the assignment's epoch pay and exposes bond.
  A provider that goes offline mid-epoch loses pay, not bond, unless it
  accepted a job it then wholly failed — churn is normal, fraud is not.

### 5.4 Retrieval audits (proof of service)

Possession ≠ serving. Epoch score also weights **actual service**:
randomized retrieval audits in which auditors (any node; audit duty is
permissionless and unpaid in v1, or paid a capped slice `OPEN`) request
random leaves from providers and publish signed success/failure
transcripts. Paid retrievals by real users with signed receipts may
count as service evidence, but receipts are Sybil-fakeable, so they are
capped as a score input and never a demand input (§4). Audit sampling
must not be predictable or targetable by providers (same seed problem
as §5.3).

### 5.5 Demand-responsive replica targets

For each artifact, a **target replica count** `R(A)` is computed
deterministically from public inputs so any node derives the same
target: paid demand `D(A)` (§4), escrow remaining for A, artifact size,
and observed live replica census. Shape `PROPOSED`:

```
R(A) = clamp( base + k * log(1 + D(A)/D0),  Rmin, Rmax )   // all params OPEN/sim
```

- Logarithmic in demand: the first ETH of sponsorship buys survival
  (a few replicas of an endangered artifact), the millionth buys
  marginal robustness. Linear targets would let one rich sponsor
  conscript the whole network's storage.
- Scarcity weighting: reward share per replica rises as observed live
  replicas fall below target and falls to ~zero above it — providers
  are paid to be the *missing* copy, not the five-hundredth. This is
  the demand-responsive core: money flows to endangered artifacts
  automatically, with no curator deciding what deserves to survive.
- Census honesty: observed replica count comes from provider records +
  challenge/audit evidence, discounted for Sybil suspicion (many PeerIds,
  one payout address / one IP prefix / correlated failure = discounted
  diversity). Diversity weighting (IP prefix, ASN, geography as
  *observed*, never self-reported) is `PROPOSED` with exact weights
  `OPEN`; it must reward genuine independence without creating a
  location-surveillance requirement — nodes reveal no more than their
  connection already does.
- Hysteresis: targets and scarcity weights move slowly (epoch-scale
  smoothing) so providers are not whipsawed by one epoch's noise, and
  repair (re-replication after churn) is triggered when live replicas
  fall below target for a full epoch, not on every disconnect.
- Endangered-artifact floor: an artifact with any paid demand and
  escrow remaining keeps `Rmin ≥ 1` paid replica target `PROPOSED`
  until escrow exhausts — censorship insurance in embryo (Stage 2
  formalizes it), funded by the sponsor who asked for persistence.

### 5.6 What replication never does

No artifact is ever *required* to be replicated, deleted, or refused by
protocol rule. Providers choose what to store; sponsors choose what to
fund; the protocol only prices verified availability. There is no
takedown function, blocklist topic, or delisting vote — adding one
would require an admin to wield it, and there is no admin (§1.4).


### 5.7 Slice serving — partial replication (adopted 2026-12-14)

> **DON'T HAVE 500GB? SERVE A 7GB SLICE TO PEERS!**
> — adopted by Wolf, 2026-12-14

A provider is never required to hold a whole artifact. The unit of
replication is the **chunk** (256 KiB Merkle leaf, §2.3), and a
**slice** is any set of chunks a provider commits to hold and serve.
Whole-artifact replication is the special case where the slice happens
to be everything. This is the mesh-density rule: a 500 GB model does
not need 500 GB peers, it needs enough 7 GB peers whose slices tile it
with redundancy. Every laptop with a spare corner of disk is supply;
big-hardware providers become one option among many, not the platform's
load-bearing class.

**Slice assignment.**

- A slice is identified by `(artifactId, chunkRangeSet)` where the set
  is expressed as ranges over leaf indices (contiguous runs preferred:
  sequential disk reads, simple proofs). Assignment is **self-selected**
  — no coordinator deals out slices. A provider reads the public chunk
  census (below), picks under-replicated ranges, and publishes a signed
  **slice statement**: `(PeerId, payoutAddress, artifactId, ranges,
  expiry)` extending the §5.2 provider statement.
- **Chunk census**: per-chunk live replica counts are derived by any
  node from slice statements + challenge/audit evidence (§5.3/§5.4),
  discounted for Sybil suspicion exactly as in §5.5. The census is
  gossip-derived and non-authoritative; payment never trusts it
  directly, only the verified transcripts behind it.
- **Deterministic suggestion, not assignment**: clients SHOULD suggest
  slices by rendezvous hashing — `H(artifactId, chunkIndex)` ranked
  against PeerId — biased toward chunks below target, so independent
  small peers naturally spread across the artifact instead of all
  mirroring the same popular head ranges. Suggestion is a default, not
  a rule; any slice that passes challenges is valid supply.
- **Replication target is per chunk**, not per artifact: each chunk
  has target `R(A)` (§5.5) live copies. An artifact is "in custody"
  when its *minimum* chunk replica count reaches the custody threshold
  (7, per the MOST WANTED stamp), not when 7 peers each hold all of
  it. Repair jobs (§5.1) are issued against specific under-target
  ranges; the procurement clock prices a range job per GiB-epoch the
  same as a whole-artifact job.

**Slice size tiers** (`PROPOSED`, defaults not gates — any size ≥ 1
chunk is valid):

| Tier | Size | Who it's for |
|---|---|---|
| Shard | 1 GiB | phones, spare corners, trial peers |
| **Slice** | **7 GiB** | **the entry tier: any laptop** |
| Slab | 64 GiB | home servers, NAS |
| Vault | whole artifact | datacenters, archivists (welcome, not required) |

7 GiB ≈ 28,672 chunks — large enough to matter to a frontier-size
artifact, small enough to be unremarkable on a consumer drive. Client
defaults SHOULD offer the 7 GiB slice first; capacity claims above
that are the provider's choice, never a requirement for earning.

**Possession challenges per slice.** §5.3 applies unchanged with the
sampling domain restricted to the provider's committed ranges:
challenges sample `c` leaves uniformly from the slice, seed derivation
identical, response = leaf + Merkle proof against the artifact root.
Storing a fraction `p` of the *claimed slice* passes with probability
≈ `p^c` — claiming ranges you don't hold is exactly as detectable as
claiming a whole artifact you don't hold. Challenge load scales with
slice count, not slice size, so `c` per slice is `PROPOSED` smaller
than whole-artifact `c` with more slices challenged per epoch;
sampling math goes in the sim. Retrieval audits (§5.4) likewise
request leaves inside the claimed slice only.

**Rewards: rarity and usefulness, not capacity.** Epoch scoring (§6.3)
is amended so a chunk's contribution is weighted by how *missing* it
is, not how big the provider's disk is:

```
chunkWeight(A, i) = scarcity(A, i)          // ->0 at/above per-chunk target R(A),
                                            // rises steeply below it
score(provider)   = Σ over verified chunks held+served of chunkWeight
                    * serviceFactor * seatMultiplier   // §5.4, §5.2
```

- The five-hundredth copy of a popular chunk earns ~nothing; the
  third copy of an endangered chunk earns the rate. A 7 GiB slice of
  rare ranges can out-earn a 500 GB mirror of saturated ones. That is
  the point.
- **Diminishing returns per identity**: score contribution per payout
  address is concave in verified GiB-epochs (`PROPOSED`:
  `log`-shaped past the slice tier, exact curve sim/Wolf-lock). The
  first 7 GiB earns at full rate; the five-hundredth GiB under one
  identity earns a fraction. Splitting across identities is possible
  (see anti-Sybil) but each identity must independently pass
  challenges, serve audits, and post bond for paid jobs — Sybil
  splitting buys back the linear rate only at linear operational cost.
- Seat multiplier (§5.2) stays bounded-concave and multiplies the
  rarity-weighted score; it never multiplies raw capacity.

**Anti-Sybil considerations.**

- Slice serving lowers the honest entry cost, which also lowers the
  Sybil entry cost — stated plainly. Defenses are economic, not
  identity-based (there is no identity layer, by design):
  (a) per-identity diminishing returns make one big honest provider
  and N Sybils earn similarly *only if* the Sybils genuinely store
  and serve distinct verified chunks — at which point they are
  indistinguishable from honest small peers and the mesh is denser
  either way;
  (b) census diversity discounting (§5.5): many PeerIds sharing a
  payout address, IP prefix, ASN, or correlated uptime count as
  fewer independent replicas for scarcity purposes, so fake rarity
  is hard to manufacture;
  (c) bonds (§5.2) scale with accepted job value per identity, so
  splitting jobs across Sybils splits bond capital too;
  (d) on-demand-fetch (§5.3) is the real cheat at slice scale — one
  hidden full copy fronting many slice identities. Simultaneous
  challenges across all providers of an artifact plus audit bandwidth
  concentration remain the mitigations; residual risk priced by
  sampling rate, as in §5.3.
- What slice serving must never become: a minimum-hardware gate in
  reverse. Vault-tier providers are welcome; they simply earn the
  rarity rate like everyone else, with diminishing returns past the
  slice tier. The protocol pays for missing bytes kept alive, not
  for owning the biggest disk in the room.

---

## 6. Epoch accounting & Merkle settlement (`epoch/`)

Per-provider accounting, per-chunk receipts, and reward computation are
off-chain; L1 stores epoch roots, caps, and claims (`ECONOMICS.md` §10).
This section specifies the interface between that off-chain computation
and the money. It is the highest-risk section in Stage 1: every prior
section can be buggy and merely waste bandwidth; a bug here pays the
wrong people irreversibly.

### 6.1 Funding sources (exactly two, no others)

1. **Stage 1 procurement escrow** — new sponsor deposits into a Stage 1
   escrow contract (terms `PROPOSED` to mirror Stage 0: fee, lock,
   refund-after-lock; exact terms are a Wolf lock). Sponsors whose
   Stage 0 111-day locks expire may roll refunded principal in;
   Stage 0 escrow itself is never seized, redirected, or pre-committed
   (CONTRACT_SPEC §5.2 anti-stranding rule). Per-artifact escrow funds
   that artifact's jobs up to its balance; it cannot be spent on other
   artifacts.
2. **Procurement spread** — difference between escrow ceiling and clock
   clearing price (§5.1), retained per `ECONOMICS.md` §4 and routed by
   Stage 1 contract constants (`PROPOSED` split; must not contradict
   Stage 0 fee splits, which govern Stage 0 fee surfaces only).

**Not a funding source: any reserve.** Genesis has no reserve
contract: reserve share is 0% and BountyReserve was deleted (Wolf
rulings 2026-12-18/19 — no voting at all, no successor election,
vote-lock, bond, timelock, or release path). Seat-sale proceeds split
35% founder vesting / 65% remainder LiquiditySeeder and protocol fees
split founder decay / depth remainder, so no stranded treasury exists
to fund Stage 1. Host seeding pay is a later audited stage, funded by
its own sponsor escrow, not by a reserve. A successor state would be
new immutable contracts and voluntary citizen migration.

Not funding sources: MNST issuance (supply fixed, no mint — ever),
protocol bounty matching (banned, §0.1), founder discretion, AMM skim
(Stage 3 candidate), or future fees borrowed against projections.

### 6.2 Epochs

- **Accounting epoch** `PROPOSED` 7 days: service, challenges, and
  audits are scored per epoch; demand `D(A,e)` and net fees are
  attributed per epoch.
- **Reserve release window:** none. There is no reserve contract in
  genesis (reserve share 0%, Wolf ruling 2026-12-19), so Stage 1
  settlement is escrow-funded only and procurement-escrow payouts may
  settle per accounting epoch.
- Epoch boundaries are defined by Ethereum block numbers/timestamps in
  the settlement contract constants, not by any node's clock. Boundary
  parameters, once deployed, are immutable; choosing them is a Wolf lock.
- An epoch with no valid root proposed simply doesn't pay yet; funds
  remain escrowed/released-but-unspent. Liveness failure delays payment,
  it never redirects it.

### 6.3 Reward computation (deterministic, recomputable)

For epoch *e*, the payout set is a deterministic function of public
inputs: Stage 0/1 chain events (demand, fees, escrow, stake snapshot),
job acceptances, challenge transcripts, and audit transcripts. Sketch
(all weights `PROPOSED`, sim-required):

```
score(provider, A) = verifiedPossession(A)          // §5.3 pass rate
                   * serviceFactor(A)               // §5.4 audits, capped receipts
                   * scarcityWeight(A)              // §5.5, ->0 above target
                   * sizeFactor(A)                  // rarity-weighted verified chunks (§5.7):
                                                    // per-chunk scarcity, concave per identity,
                                                    // NOT raw GiB capacity
                   * seatMultiplier(provider)       // §5.2, bounded concave
payout(provider)   = pool(e) * Σ_A score(provider,A) / Σ_all score
```

Hard caps applied after scoring, in order, most restrictive wins:

1. `Σ payouts(e) ≤ alpha * netFees(e)`, alpha ≤ 0.15 (`LOCKED` §5.4),
   where `netFees(e)` = net non-recoverable fees generated in epoch *e*.
2. Per-artifact escrow-sourced portion `≤` that artifact's escrow
   balance; per-job payout `≤` job ceiling. There is no reserve-sourced
   portion: no reserve contract exists (reserve share 0%, ruling 2026-12-19).
3. `Σ payouts(e) ≤` settlement contract ETH balance available for *e*
   (solvency-by-construction; no IOUs).

Rounding: integer wei arithmetic, floor at every division, remainder
stays in pool for next epoch — never minted, never swept to an operator.
Determinism requirement: two honest implementations given the same
public inputs produce byte-identical payout sets. Any input that is not
public and recomputable (a private log, an indexer's say-so, an
operator's spreadsheet) is inadmissible.

### 6.4 Payout Merkle tree & claims

- Leaf: `keccak256(abi.encode(epochId, providerPayoutAddress, amountWei))`
  `PROPOSED`. Keccak/ABI on-chain (EVM-native, cheap to verify in Huff)
  vs SHA-256 off-chain for manifests (§2) — separate trees, separate
  domains, no cross-replay. `epochId` in the leaf prevents cross-epoch
  proof reuse.
- Tree: sorted-pair hashing or positional hashing — one rule, pinned in
  the settlement contract and its published spec before deployment
  (`OPEN` choice, must match Huff verifier exactly; differential tests
  against a reference implementation are mandatory).
- Claim: provider (or anyone, paying only the leaf's address) submits
  `(epochId, amount, proof)`; contract verifies against the finalized
  root, checks the claimed-bitmap/nullifier for `(epochId, leafIndex)`,
  marks claimed, pays. Pull-claims only — the contract never pushes to
  a list, so one reverting receiver cannot brick an epoch (same lesson
  as FeeRouter pull-claims, CONTRACT_SPEC §6.1).
- Unclaimed payouts remain claimable indefinitely `PROPOSED` (no expiry
  sweep to anyone); if a claim window is ever imposed it must be a Wolf
  lock with the remainder returning to pool, never to an operator.

### 6.5 Root proposal, challenge window, finalization — no trusted accountant

Anyone may propose an epoch root. The settlement contract must not
trust the proposer. `PROPOSED` optimistic design:

```
proposeEpoch(epochId, payoutRoot, totalPayout, bundleHash) payable  // bond
  // bundleHash = hash of the full epoch data bundle (§6.6), published via
  // gossip/DHT before or with proposal; root without available data is
  // challengeable on data-availability grounds alone.
challengeEpoch(epochId, fraudProof)   // during window, see below
finalizeEpoch(epochId)                // after window, if unchallenged
claim(epochId, amount, proof)         // §6.4, after finalize
```

- Proposer bond `PROPOSED` (size `OPEN`): slashed if a fraud proof
  succeeds, returned on finalization. Bond makes garbage-root spam
  expensive; permissionless proposal makes accountant capture impossible
  — a censoring proposer is routed around by the next proposer.
- Challenge window `PROPOSED` (days, not hours — challengers are home
  nodes recomputing an epoch, and the window is the security parameter).
- Fraud-proof types the contract can objectively verify `PROPOSED` set:
  (a) cap violation — `totalPayout` exceeds a cap computable from
  on-chain state (§6.3 caps 2–3); (b) duplicate leaf / double-count
  within the bundle; (c) leaf paying an address/amount inconsistent
  with bundle contents (bundle leaf + proof vs root); (d) data
  unavailability — bundle not retrievable under a DA challenge game
  (`OPEN` mechanism); (e) demand/fee misstatement — see §6.7, the hard one.
- What fraud proofs cannot do: re-run the whole scoring function
  on-chain. Scoring correctness rests on (i) public recomputability,
  (ii) at least one honest challenger with the bundle, (iii) bond +
  window. That is the optimistic-rollup trust shape, stated plainly.
  A ZK validity proof of the scoring function is the Stage 2+ upgrade
  path (`OPEN`, not promised); a multisig accountant is **rejected**
  outright — it reintroduces the admin §1.4 forbids.

### 6.6 Epoch data bundle (data availability)

The bundle for epoch *e* contains everything needed to recompute §6.3:
input event ranges (block numbers), job acceptances, challenge/audit
transcripts (or their hashes + where to fetch), stake snapshot block,
scoring parameters version, and the full payout list. It is
content-addressed (SHA-256, manifest-style), announced on
`/modelnet/1/epoch`, stored by providers/auditors who want future
epochs to be challengeable, and its hash is committed on-chain at
proposal. If the bundle cannot be fetched, the root must not finalize —
an unverifiable root is an untrusted root. Long-term bundle archival is
itself a replication job the network can fund (§5); epoch bundles are
small next to model weights.

### 6.7 OPEN hard problem: proving `netFees(e)` and stake snapshots on-chain

Cap 1 (§6.3) needs net fees generated in epoch *e*, which live in Stage 0
event logs (`Sponsored.fee`, FeeRouter distributions). The settlement
contract cannot read historical logs, and Stage 0 exposes no cumulative
fee view (CONTRACT_SPEC §7: `pendingFees()` only). Likewise the seat
multiplier needs `SeatStaking` balances at the snapshot block.

Options, none free — this is a named gate, not a detail:

1. **Assert-and-challenge with state/receipts proofs**: proposer asserts
   `netFees(e)`; challenger disproves via Merkle-Patricia proofs against
   block headers (receipts trie for logs, state trie for staking).
   Sound, but Huff implementation is heavy and header availability /
   `BLOCKHASH` window (256 blocks) forces header checkpointing cranks.
2. **Checkpoint accumulator**: a Stage 1 contract that anyone cranks to
   record fee totals incrementally from… still needs log access it
   doesn't have. Does not solve it alone.
3. **Bound by observable quantities**: cap payouts by escrow and
   settlement balance (both observable) and treat alpha as an accounting rule
   enforced by challengers recomputing from logs off-chain, with fraud
   proof type (e) implemented as (1) or deferred. Weaker on-chain
   guarantee, honest about it.
4. **ZK proof** over headers/logs/state. Cleanest end-state, heaviest lift.

Until one is chosen and proven, Stage 1 must not claim alpha is
"enforced on-chain." It is enforced by construction in honest
computation, bounded by observable caps on-chain, and challengeable
off-chain — and the spec says so.

### 6.8 Settlement contract surface (sketch, `PROPOSED`)

Separate immutable deployment, Huff-first for hot paths (claim
verification) per `ECONOMICS.md` §10, ownerless, no proxy, no pause,
no parameter setters. Sketch only — selectors, storage layout, and
dirty-calldata rules follow CONTRACT_SPEC §7 discipline when built:

```
proposeEpoch / challengeEpoch / finalizeEpoch / claim     // §6.5, §6.4
depositProcurement(artifactId) payable / withdraw...      // §6.1(1), terms TBD
bond() payable / unbond()                                 // §5.2 provider bonds
views: epochRoot, epochTotal, claimed, escrowOf, bondOf
events: EpochProposed, EpochChallenged, EpochFinalized, Claimed, ...
```

Invariant list for the future contract (extending CONTRACT_SPEC §8):
obligations ≤ holdings; Σ claimed(e) ≤ totalPayout(e) ≤ caps (§6.3);
no claim against unfinalized root; no double-claim; no reserve release
path exists (no reserve contract in genesis, ruling 2026-12-19);
funds move only to leaf addresses, bond owners, escrow depositors
(their own), or back to pool — nowhere else, to no operator, ever.

---

## 7. Century / ossification constraints

ModelNet's horizon is 100+ years (Wolf, 2026-12-10: "all this has to
hold up for like 100+ years, don't rush"). Stage 1 inherits Stage 0's
ossification posture and adds its own:

- **Constants, not config**, in anything immutable; parameters that must
  evolve (gossip rate limits, clock tuning, scoring weights) live
  off-chain or in replaceable Stage N+1 deployments, never in setters.
  Scoring-weight changes apply to future epochs only, versioned in the
  bundle (§6.6), and can never rewrite a finalized epoch.
- **Crypto-agility where it can change, rigidity where it can't**:
  manifest/epoch-bundle hashing is off-chain and versioned (`version`
  field, §2.2); a future hash migration creates new artifactIds and
  leaves old ones verifiable by old rules forever. On-chain, `artifactId`
  stays opaque bytes32 and payout leaves stay keccak; changing them
  requires a new immutable settlement contract and voluntary migration.
  There is no on-chain successor election or reserve release path
  (Wolf ruling 2026-12-18), so the century escape hatch is contract
  replacement by citizens, not a privileged upgrade.
- **No exotic opcodes / dependencies** in settlement Huff (CONTRACT_SPEC
  §11.2): no transient-storage or post-Cancun dependencies unless
  load-bearing; SHA-256 precompile use (if any) is ancient and stable.
- **libp2p is replaceable**: wire protocols are versioned strings
  (`/modelnet/1/...`); a future transport (or libp2p's successor) speaks
  `/modelnet/2/...` alongside v1. Peers, topics, and DHT records from
  2026 must be ignorable, not load-bearing, in 2126.
- **Formats outlive implementations**: manifest canonical encoding,
  Merkle construction, epoch bundle schema, and this spec are the
  durable artifacts. Every format decision above favors "one legal
  encoding, recomputable by a stranger" over convenience.
- **State expiry / dormancy**: epoch roots and unclaimed payouts are
  long-lived on-chain state; claim paths must not assume warm storage
  or recent headers (interacts with §6.7 option 1 — another reason it
  needs care).
- **Dead-operator resilience**: if the original team, frontends,
  bootstrap lists, and indexers all vanish, a stranger with genesis
  logs + this spec + any one live peer can rebuild catalog, demand,
  and epoch accounting, and claim payouts. Test this claim on testnet
  by actually doing it (§9), don't just assert it.

## 8. Threat model

Adversary: well-funded, patient, Sybil-unbounded, may run many PeerIds,
stake MNST, sponsor artifacts, propose epoch roots, operate relays/
bootstrap/indexers, and observe all public traffic. Cannot break
SHA-256/keccak/Ed25519, cannot forge Stage 0 state, cannot move funds
except through contract rules. Goal classes: extract rewards > spend,
censor/delist artifacts, corrupt data, drain reserve funds, de-anonymize
participants, kill liveness.

| # | Threat | Mitigation in this spec | Residual |
|---|---|---|---|
| T1 | Wash/self-sponsorship farming rewards | Demand = net spend only; alpha ≤0.15 global cap; no matching (`LOCKED` §5.4) | Cheap leaderboard *influence* accepted (§5.4); extraction ROI negative, re-sim required §9 |
| T2 | Sybil providers (many PeerIds, one disk) | Pay per verified assignment, not per identity; scarcity weight →0 above target; diversity discount (§5.5); bond per job | One disk serving many identities still earns if it truly serves; that's availability, priced by scarcity cap |
| T3 | Store-nothing, fetch-on-challenge | Unpredictable seed, simultaneous challenges, sampling rate, audits, bond (§5.3) | Real residual vs well-connected cheats; no Filecoin sealing in v1 — priced, stated, monitored |
| T4 | Fake demand via fake retrievals/receipts | Receipts capped score input, never demand (§4, §5.4) | Minor score distortion within caps |
| T5 | Eclipse / DHT poisoning | Hash-verify everything; DHT is hints only; multiple bootstrap sources; peer diversity (§3.2–3.4) | Liveness/UX degradation, not corruption or theft |
| T6 | Gossip spam / DoS | StrictSign, validate-before-forward, per-topic caps/rate limits, peer scoring (§3.3) | Bandwidth cost; local policy can tighten |
| T7 | Malicious epoch proposer (inflated/self-dealing root) | Permissionless proposal, bond, challenge window, fraud proofs, DA requirement (§6.5–6.6) | Needs ≥1 honest challenger with bundle; §6.7 fee-proof gap named |
| T8 | Reserve capture / treasury stranding | No reserve exists to capture: BountyReserve deleted, reserve share 0%, no voting, successor election, quorum, bond, timelock, or release path (Wolf rulings 2026-12-18/19); fee flow splits at source to founder slice + LiquiditySeeder depth | No stranded treasury and no drain path exists to capture |
| T9 | Censorship pressure on operators/frontends/bootstrap | No admin to pressure; replaceable frontends/bootstrap/relays; hash-floor catalog rebuildable from logs (§1, §3.2, §7) | Individual operators can still be pressured off; protocol routes around |
| T10 | Manifest/metadata attacks (XSS, path traversal, zip bombs) | Metadata untrusted + escaped; path sanitization; size/count caps (§2.2) | Frontend/implementation bugs; spec'd defenses, test required |
| T11 | Chunk corruption / poisoning | Leaf + Merkle verification before store/serve/count (§3.6) | None known if verification is actually implemented — test it |
| T12 | Provider de-anonymization (IP ↔ payout address) | Payout binding is provider's choice; rotate PeerId/payout; no identity registry; relay/Tor use is local policy `OPEN` guidance | Network-layer observers see IPs; spec must not promise anonymity it doesn't provide |
| T13 | Clock/job front-running, acceptance races | Acceptance = commitment, pay only on proof; ceiling bounded by escrow (§5.1) | Race winners who don't serve earn nothing, risk bond |
| T14 | Validator/seed manipulation (§5.3) | Seed design `OPEN` for adversarial review; prevrandao bias bounded but nonzero | Must be closed before bonds/payouts depend on it |
| T15 | Long-term crypto/format rot | Versioned formats, opaque on-chain IDs, new-contract migration (§7) | Migration is slow by design; that is the trade |
| T16 | Legal/regulatory pressure on the catalog | No delisting function exists to invoke; sponsors/providers act permissionlessly (§5.6) | Participants bear their own legal risk; protocol offers no shield and claims none |

Out of scope for Stage 1: content legality judgments, publisher
identity verification, insurance/surge pricing (Stage 2), and any
promise that replication equals legal safety for anyone.

## 9. Gates before any of this becomes real

In order; none skippable by enthusiasm:

1. **Sim**: extend Phase 0 sim to Stage 1 reward formula — wash ROI at
   alpha 0.15 with seat multiplier + scarcity weights, clock parameters,
   bond ratios, challenge sampling vs cheat rates, multi-decade regimes.
2. **Adversarial review** of this spec (esp. §5.3 seed, §6.5 fraud-proof
   completeness, §6.7 option choice) — same standard as Stage 0 red team.
3. **Testnet node**: two independent implementations or one implementation
   + interop tests against this spec's wire formats; dead-operator rebuild
   drill (§7); home-node bandwidth/CPU measurements for challenge load.
4. **Settlement contract**: reference implementation, Huff hot paths,
   differential fuzz incl. malformed calldata (CONTRACT_SPEC §7 rules),
   invariant suite (§6.8), Sepolia rehearsal. No successor election
   exists (Wolf rulings 2026-12-18/19): there is no reserve contract
   in genesis, so a future settlement contract is a separate immutable
   deployment with no access to Stage 0 funds beyond its own escrow.
5. **Wolf locks**: every `PROPOSED` parameter that becomes immutable
   (epoch length, alpha exact value ≤0.15, multiplier curve, bond ratio,
   challenge window, procurement escrow terms) locked explicitly,
   one decision at a time.

## 10. Open questions (for Wolf / sim / review, not silently decided here)

1. Exact alpha (≤0.15 `LOCKED` ceiling) and whether procurement-escrow
   payouts sit inside or outside the alpha cap — §5.4 says epoch rewards
   globally; escrow-funded pay is sponsor money, but the identity was
   fixed before Stage 1 shape existed. Needs a ruling.
2. Seat multiplier curve + cap; minimum bond ratio; clock parameters.
3. §6.7 option (receipts/state proofs vs bounded-observable vs ZK).
4. Challenge seed construction + response window (T3/T14 tension).
5. Range-record granularity in DHT; Bitswap compat yes/no.
6. Procurement escrow terms (mirror Stage 0 3%/111d, or different?).
7. Audit duty: unpaid commons vs capped paid slice.
8. Reference implementation language (go-libp2p vs rust-libp2p).

*End of spec. Skeleton stubs: `node/README.md`, `manifest/README.md`,
`epoch/README.md`. No implementation exists; nothing here is deployed,
committed, or pushed by virtue of this document.*


## 11. Bandwidth / egress under surge (Virtual Wolf, 2026-12-16)

Storage is not the binding cost in a takedown surge — egress is.
A delisted 500 GB artifact demanded by 1,000 retrievers in 48h is
500 TB of transfer; residential slice peers are upload-asymmetric
and ISP-capped, so the mesh can hold every chunk and still fail
to *serve* at surge rate. Design consequences (PROPOSED):
rewards must price verified bytes served, not only possession;
retrieval audits (§5.4) should sample under load, not idle;
surge pricing (ECONOMICS §3.3) is what pays egress when it is
scarce; slice tiers should state an honest upload expectation.
Do not market custody numbers as availability under surge.

## 12. Key-person succession — §6.1 policy execution

Contracts survive Wolf; off-chain policy execution does not.
The MDINU treasury accumulator pays a hardcoded multisig
(2-of-3, Wolf's devices) — bridging, TWAP/dip-buying, and
disclosure are human policy steps. If Wolf is incapacitated,
ETH accrues claimable on-chain and nothing is lost, but nobody
else can execute the buy policy or speak for the treasury.
Mitigations to decide (Wolf gate): written succession note with
the multisig backups, a named executor with instructions but no
keys, and periodic public disclosure so the position is legible
without him. §6.1 publication itself remains Wolf's gate.
