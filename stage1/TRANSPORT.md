# ModelNet Stage 1 — Transport Design (libp2p minimum viable)

**Status:** DESIGN + record-format prototype (2026-12-16). This document
specifies the Stage 1 transport and pins the wire/record formats that
independent implementations must agree on. `protocol/transport.py`
implements and tests those formats (peer identity, signed provider
statements, provider-record keying/store, chunk/manifest codecs,
verify-before-store admission) in dependency-free Python.

**What does not exist yet:** a running libp2p node. No Noise handshake, no
DHT RPC, no NAT traversal has been exercised between real machines. Claim
discipline: "transport formats pinned and tested," never "mesh live,"
until two real machines behind real NATs exchange a verified chunk
(the Lane 3 done-criterion). Stage 0 contracts are untouched by anything
here; transport is Stage 1 construction.

Basis: SPEC §3 (node & network), §3.4 (Kademlia), §3.6 (chunk transfer),
§5.2/§5.7 (provider/slice statements). Parameters marked `PROPOSED` are
design choices awaiting testnet measurement, not locks.

---

## 1. Stack: stock libp2p, no bespoke crypto

| Layer | Choice | Notes |
|---|---|---|
| Identity | Ed25519 keypair, libp2p `PeerId` | Generated locally, no registration. PeerId = identity multihash of the protobuf-encoded pubkey (36 bytes, inlined), base58btc `12D3KooW…`. |
| Transports | TCP + QUIC (UDP) | QUIC preferred for hole punching; TCP fallback. WebSocket/WebTransport later for browser peers, not v1. |
| Security | Noise (`/noise`, XX handshake) | TLS 1.3 (`/tls/1.0.0`) acceptable alternative; both stock. Noise authenticates the remote PeerId — a connection *is* proof of key possession. |
| Muxing | yamux (`/yamux/1.0.0`) | Over TCP; QUIC muxes natively. mplex legacy only. |
| Identify | `/ipfs/id/1.0.0` + push | Learn listen addrs, protocols, observed addr (feeds AutoNAT). |
| Ping | `/ipfs/ping/1.0.0` | Liveness/RTT for peer scoring and relay health. |
| Discovery | Kademlia DHT (`/modelnet/kad/1.0.0`), mDNS (LAN), Gossipsub peer exchange | Private DHT protocol ID: ModelNet records never pollute (or depend on) the IPFS DHT. |
| Pub/sub | Gossipsub, strict signing | Topics per SPEC §3.3; validate-before-forward. |
| NAT | AutoNAT + circuit relay v2 + DCUtR | §5 below. |

**Implementation language is still OPEN** (SPEC §3.1): go-libp2p is the
most mature stack (relay v2, DCUtR, AutoNAT, kad-dht all production);
rust-libp2p is the alternative. py-libp2p is immature and is **not** the
node implementation — the Python prototype exists to pin record formats
and test vectors language-neutrally, so whichever stack builds the node,
records are byte-identical. Its pure-Python Ed25519 is RFC 8032-correct
(verified against the RFC test vector; signatures byte-identical to
OpenSSL) but not constant-time: prototype/vector use only. A production
node uses its libp2p stack's audited crypto; signatures cross-verify.

## 2. Peer identity & payout binding

- One Ed25519 identity per node; rotating it is free and loses only
  reputation history (SPEC §3.1). No identity registry, no KYC.
- A provider binds an ETH payout address by including it in its signed
  provider statement (§4). The binding is a claim by the PeerId key;
  epoch settlement pays the address in the statement that was live for
  the challenged assignment. Key compromise = payout redirection for
  future statements, so statements are short-lived (≤24 h) and `seq`
  is monotonic per (peer, artifact): a newer statement replaces older
  ones everywhere, and stale-`seq` records are refused by stores.

## 3. Application protocols

All payloads deterministic CBOR (RFC 8949 core deterministic, the same
subset as manifests), framed by libp2p stream varint length-prefixing.
Every protocol is request/response on its own stream; `NOT_HAVE` and
`BUSY` are first-class honest answers, not errors (SPEC §3.6).

| Protocol ID | Request | Response | v0.1 HTTP stub equivalent |
|---|---|---|---|
| `/modelnet/chunk/1.0.0` | `[artifactId, fileIndex, leafStart, leafCount≤4, wantProof]` | `[status, [leaf…], [[siblingHash…]…]]` | `GET /chunk/<id>/<file>/<leaf>` |
| `/modelnet/manifest/1.0.0` | `[artifactId]` | `[status, manifestBytes]` | `GET /manifest/<id>` |
| `/modelnet/have/1.0.0` | `[artifactId]` | signed provider statement (§4) for that artifact, or `NOT_HAVE` | `GET /have`, `POST /announce` |
| `/modelnet/kad/1.0.0` | stock kad-dht RPC (`FIND_NODE`, `GET_PROVIDERS`, `ADD_PROVIDER`, `PUT_VALUE`/`GET_VALUE` for small manifests) | — | none (explicit peer list) |

Status codes: `0 OK`, `1 NOT_HAVE`, `2 BUSY`, `3 BAD_REQUEST`.

Rules that carry over unchanged from v0.1:

- **Verify-before-store.** A receiver admits a leaf to its slice store
  only after the Merkle inclusion proof verifies against the manifest
  root (SPEC §3.6). Unverified bytes are never stored, served, counted,
  or relayed. Transport authentication (Noise/PeerId) proves *who sent
  it*; the Merkle proof proves *it is the right bytes*. Neither
  substitutes for the other, and integrity never depends on trusting
  the sender — a poisoned DHT or a lying provider wastes time, it
  cannot corrupt data.
- **Manifest hash is truth.** Manifest bytes from any source (DHT value,
  peer fetch, `manifestURI`) are used only after
  `SHA-256(bytes) == artifactId` (SPEC §2.6).
- **Transfer unit ≤ 4 leaves** (1 MiB) per chunk request (SPEC §2.3);
  bulk sync pipelines requests across streams/peers.
- Leaf-hash lists (v0.1 `/hashes`) have no v1 protocol: proofs ride with
  chunks, and a partial holder serves proofs from its persisted proof
  data. If hash-list exchange proves necessary at scale it gets its own
  versioned protocol ID, not a silent extension.

Gossipsub topics (SPEC §3.3, unchanged): `/modelnet/1/manifest-announce`,
`/modelnet/1/jobs`, `/modelnet/1/have`, `/modelnet/1/epoch`,
`/modelnet/1/challenges`. StrictSign + validate-before-forward; the
`/modelnet/1/have` payload is the signed provider statement of §4, so a
gossip hint and a DHT record are the same verifiable object.

## 4. Provider records: signed statements + Kademlia keying

### 4.1 Signed provider statement (the record value)

One record serves as SPEC §5.2 provider statement, §5.7 slice statement,
DHT provider record value, and `/have` census hint:

```
statement = {                      // deterministic CBOR map
  "v":        1,
  "peer":     bytes,               // libp2p PeerId (multihash bytes)
  "pub":      bytes32,             // Ed25519 pubkey; MUST derive "peer"
  "payout":   bytes20 | b"",       // ETH payout claim, may be empty
  "artifact": bytes32,             // artifactId
  "ranges":   [[file, lo, hi]…],   // leaf ranges [lo,hi), sorted, disjoint
  "addrs":    [text…],             // multiaddrs incl. relay addrs (hints)
  "issued":   uint, "expires": uint,   // unix seconds, window ≤ 24 h
  "seq":      uint                 // monotonic per (peer, artifact)
}
envelope  = [1, statementBytes, signature]        // CBOR
signature = Ed25519(peerKey, "modelnet/1/provider-statement\0"
                             || statementBytes)
```

- Verifiers check the signature over the statement bytes **as received**
  (never re-encode), the `peer`↔`pub` derivation, schema, range sanity,
  and expiry, and refuse on any failure (fail-closed admission).
- Caps `PROPOSED`: ≤1024 ranges, ≤16 addrs, ≤64 KiB envelope, TTL ≤24 h
  (republish before expiry; a provider that stops republishing ages out
  of discovery within a day — churn is normal, not punished).
- Range bounds (gate H3, both implementations): `file < 4096` and
  `hi ≤ 2^22` leaves, mirroring the manifest caps (4096 files, 1 TiB
  per file at 256 KiB leaves) — a range must name a file and leaves
  that could exist. Key count is computed arithmetically and a
  statement spanning more shard keys than the per-peer cap (512) is
  refused by counting, never by materializing keys; file/shard indices
  therefore cannot overflow or truncate into another record's key.
- CBOR decoding is canonical-only in both implementations (gate M1):
  nesting ≤64, overlong heads and non-canonical map-key order refused,
  hostile input raises the typed decode error — one value, one byte
  form, so a statement cannot verify under two encodings.
- A statement is a **claim**, not proof of possession. Possession is
  proven by challenges (SPEC §5.3); census counts discount statements
  accordingly (SPEC §5.5). Signing a false statement costs nothing
  cryptographically — it costs challenge failures, score, and bond.

### 4.2 DHT keys

```
artifact key = SHA-256("modelnet/1/provider/artifact" || artifactId)
range key    = SHA-256("modelnet/1/provider/range"    || artifactId
                       || fileIndex u32be || shardIndex u32be)
shardIndex   = leafIndex // 4096        // 4096 × 256 KiB = 1 GiB shards
```

- A statement is published (`ADD_PROVIDER`-style) under its artifact key
  and under every range-shard key its ranges overlap. A fetcher needing
  leaf *i* does **one** DHT lookup on the range key instead of scanning
  every provider of a 500 GB artifact; a census taker uses the artifact
  key. Shard size is a spec constant (not negotiated) or records
  fragment — 1 GiB `PROPOSED`, revisable only by protocol version bump
  with measurement evidence.
- Small manifests (≤64 KiB `PROPOSED`) may also be stored as DHT values
  under `SHA-256("modelnet/1/manifest" || artifactId)`; hash-verify
  before use regardless of source.
- Kademlia parameters stock `PROPOSED`: k=20, alpha=3, node ID =
  `SHA-256(PeerId)` (libp2p kad-dht convention). Records replicate to
  the k closest peers to the key.
- **Store-side admission** (what a DHT node enforces locally; local
  policy, not consensus): signature/expiry/seq verification as above,
  per-key cap (64 `PROPOSED`) and per-peer cap (512 keys `PROPOSED`,
  checked arithmetically before any key is materialized) —
  a flooding peer's records are refused/evicted, the network's
  attention is not consumed. Expired records are pruned, never served.
  Seq discipline (gate M2): stale seq refused; **equal seq admitted
  only if byte-identical** to the held envelope (idempotent re-put) —
  a captured earlier equal-seq statement cannot roll a record back,
  and DHT value selection breaks equal-seq ties by envelope bytes,
  never arrival order.

`protocol/transport.py` implements §4.1–4.2 exactly (statement
build/verify, key derivation, capped expiring record store, closest-peer
keyspace math) with tests. What remains for the node implementation is
the kad-dht RPC plumbing that moves these records between machines.

## 5. NAT crossing: concrete plan

Most slice providers are home laptops behind NAT — the supply the
protocol is designed for (SPEC §5.7). NAT traversal is therefore a
correctness feature, not an optimization. Stock libp2p machinery, in
fallback order; every step is permissionless and replaceable, relays
earn nothing in v1 (SPEC §3.1).

1. **Direct.** Publicly reachable peers (VPS, port-forwarded, IPv6)
   advertise listen multiaddrs via identify + DHT peer records.
   Dial direct first, always.
2. **AutoNAT** (`/libp2p/autonat/1.0.0`): a node asks peers to dial it
   back to learn whether it is publicly reachable, and whether its
   observed address is stable. Reachable → advertise direct addrs.
   Unreachable → steps 3–4. AutoNAT verdicts also gate relay *service*:
   only publicly reachable nodes should offer relay reservations.
3. **Circuit relay v2** (`/libp2p/circuit/relay/0.2.0/hop|stop`): a
   NATed node reserves a slot on a public relay and advertises a relay
   multiaddr (`…/p2p/<relay>/p2p-circuit/p2p/<self>`) in its provider
   statements and DHT records. The relayed connection is end-to-end
   Noise-encrypted between the two peers; the relay sees ciphertext and
   metadata (who/when/how much), never chunk plaintext, and cannot forge
   chunks (Merkle verification) or impersonate a PeerId (Noise).
   Relay abuse limits are stock relay v2 resource limits `PROPOSED`:
   per-reservation duration/data caps, reservation count caps, and
   rate limits — a relay is a commons, and commons get fences, not
   owners. Anyone may run a relay; bootstrap lists may suggest some;
   no relay is authoritative and losing any relay loses only its
   current reservations.
4. **DCUtR hole punching** (`/libp2p/dcutr`): once two NATed peers have
   a relayed connection, they coordinate via DCUtR to simultaneously
   dial each other's observed addresses (QUIC/UDP preferred) and
   upgrade to a direct connection, dropping the relay. This is the
   steady state for home↔home chunk transfer; the relay is a
   rendezvous, not a data path.
5. **Relayed transfer fallback.** If hole punching fails (symmetric NAT,
   CGNAT with port randomization, UDP blocked), transfer proceeds over
   the relayed connection within relay data caps — slower and capped,
   but functional. Fetchers prefer direct/DCUtR providers for bulk
   ranges and treat relay-only providers as valid-but-last-resort
   supply; census/repair (Lane 4) should count reachability class,
   because a replica nobody can fetch from is weaker custody.
6. **No-traversal fallback (dev only).** The v0.1 HTTP stub remains for
   local/test networks. It is not a production fallback: no encryption,
   no peer authentication, no NAT traversal, and it must never be
   advertised in provider statements.

Bootstrap: shipped default lists (multiple independent operators, DNS
seeds, hardcoded multiaddrs) are convenience, not authority (SPEC §3.2).
Any one live peer address obtained out-of-band must suffice to join;
the network must survive every originally-listed bootstrap disappearing.

**Honest limits of the NAT plan:** DCUtR success rates on real
residential NATs are unmeasured for this network — the Lane 3
done-criterion (two real machines, NAT-crossed, verified chunk) is the
measurement, and it has not happened yet. Symmetric-NAT/CGNAT peers may
be relay-dependent indefinitely; relay capacity is an unpaid commons in
v1 and could be the binding constraint before storage is. Relay
metadata exposure is real even though payloads are encrypted.

## 6. Security & abuse notes

- **Eclipse/Sybil on the DHT** can hide providers or flood lookups; it
  cannot corrupt bytes or move money (verify-before-store, §3).
  Mitigations are stock kad-dht hardening (disjoint lookup paths,
  peer diversity) plus census diversity discounting (SPEC §5.5).
- **Statement spam** is bounded by store caps, expiry, and signature
  cost; **gossip spam** by StrictSign, validate-before-forward, and
  per-topic rate limits (SPEC §3.3).
- **Chunk-serving DoS**: `BUSY` shedding, per-peer stream/rate limits
  (local policy). No provider owes bandwidth; paid availability is
  proven by challenges/audits, not by serving strangers on demand.
- **Peer scoring** is local and non-transferable (SPEC §3.5): invalid
  records, bad chunks, and failed challenges lower local score;
  nothing propagates as authority.

## 7. What ships next (node implementation checklist)

1. Pick node stack (go-libp2p default assumption).
2. Node skeleton: identity keystore, TCP+QUIC, Noise, yamux, identify,
   ping, mDNS; two-node local chunk fetch over `/modelnet/chunk/1.0.0`
   with verify-before-store against the persistent slice store.
3. Kad-dht (`/modelnet/kad/1.0.0`) publishing/looking up §4 records
   byte-identically to `transport.py` vectors; cross-implementation
   record test (Python-built statement verified by the node and back).
4. Gossipsub topics with validate-before-forward; `/have` = §4 statement.
5. AutoNAT + relay v2 (client + optional service) + DCUtR; measure
   hole-punch success between two residential NATs. **This is the
   Lane 3 done-criterion.**
6. Bootstrap list format + at least two independent seed operators
   before any public real-bytes call-to-action (with the provider-risk
   page, Lane 6).

Until step 5 is demonstrated, every public claim stays at
"construction begun; transport formats pinned; mesh not live."
