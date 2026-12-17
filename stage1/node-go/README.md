# stage1/node-go — ModelNet node skeleton (go-libp2p, ASSUMED)

**Status:** skeleton, Lane 3 transport (2026-12-16). Design:
`../TRANSPORT.md`. Record formats: `../protocol/transport.py`
(Python prototype, byte-pinned by cross-implementation test vectors
here). Stage 0 contracts / freeze path: untouched.

> **⚠️ Stack call pending Wolf.** The node language is still OPEN
> (SPEC §3.1 / §10.8: go-libp2p vs rust-libp2p). This skeleton
> **assumes go-libp2p** per TRANSPORT.md §1 ("most mature stack:
> relay v2, DCUtR, AutoNAT, kad-dht all production") and §7 step 1.
> Nothing here locks that call: the stdlib core packages
> (`identity`, `cbordet`, `statement`, `records`, `merkle`,
> `transport`) are stack-neutral and byte-identical to the Python
> prototype either way; only `internal/node` + `cmd/` would be
> rewritten if Wolf picks Rust.

**Claim discipline:** "node skeleton builds; two loopback hosts
exchange a verified chunk; mesh not live." No NAT traversal between
real machines has been measured — that is the Lane 3 done-criterion
(TRANSPORT.md §5/§7 step 5) and it is still owed. Do not claim
otherwise anywhere public.

## Layout

```
cmd/modelnet-node/     binary: flags, identity load, host, NOT_HAVE sources
internal/identity/     Ed25519 identity, libp2p PeerId derivation, base58btc,
                       seed-file keystore (0600; skeleton-grade, see below)
internal/cbordet/      deterministic CBOR subset (== protocol/cbor_det.py)
internal/statement/    signed provider statement build/verify (§4.1),
                       DHT record keys (§4.2), caps/TTL constants
internal/records/      capped expiring provider-record store (admission),
                       records.DHT interface + in-process LocalDHT stand-in
internal/merkle/       RFC 6962-style proof verification (== protocol/merkle.py)
internal/transport/    protocol IDs, gossip topics, chunk/manifest/have codecs,
                       stream-handler logic, verify-before-store hook
internal/node/         go-libp2p wiring: host, KadDHT, Gossipsub, NAT ladder
```

## What's real vs stub

Real (implemented + tested):

- **Identity** — Ed25519, PeerId = identity multihash of protobuf
  pubkey, base58btc `12D3KooW…`; cross-checked against go-libp2p's
  own derivation at startup (mismatch = fatal) and against a
  `transport.py` vector.
- **Provider statements** — build/verify byte-identical to
  `transport.py` (deterministic CBOR, domain-separated Ed25519,
  peer↔pub binding, ranges/addrs/expiry schema, fail-closed).
  Go-built envelope == Python-built envelope for the pinned vector.
- **Record store admission** — expiry, stale-seq refusal, per-key
  (64) / per-peer (512) caps, replacement across keys. (Local store;
  see wire-path cap gap below.)
- **Wire codecs** — `/modelnet/chunk/1.0.0`, `/modelnet/manifest/1.0.0`,
  `/modelnet/have/1.0.0` request/response, status codes
  `OK/NOT_HAVE/BUSY/BAD_REQUEST`, chunk/manifest codecs pinned to
  Python vectors; manifest decode enforces `SHA-256(bytes) ==
  artifactId` internally so callers can't forget.
- **Verify-before-store hook** — `transport.AdmitChunk` touches the
  `VerifiedStore` only after Merkle proof verification against the
  manifest root (`LeafVerifier` interface for the slice-store lane
  to substitute); `AdmitManifest` likewise hash-gates. Poisoned-leaf
  and wrong-index tests assert the store is never touched.
- **libp2p host** — TCP + QUIC, Noise XX (`/noise`), yamux
  (`/yamux/1.0.0`), identify + ping (stock), mDNS (LAN), stream
  handlers for the three application protocols (uvarint
  length-prefixed frames, request size caps, BUSY load shedding).
- **Private Kademlia** — stock kad-dht with `ProtocolPrefix
  "/modelnet"` → `/modelnet/kad/1.0.0`, k=20, alpha=3, ModeAuto
  (AutoNAT-driven) or forced server. Provider publish/find and
  small-manifest put/get implement `records.DHT`; store-side
  admission via namespaced record validator (statement
  signature/expiry/key-binding, manifest hash) on every PUT_VALUE.
- **Gossipsub StrictSign** — signed + verified before forwarding,
  64 KiB message cap; `/modelnet/1/have` topic validator verifies
  the statement envelope and that the originator is the statement's
  peer (validate-before-forward, real for this topic).
- **NAT ladder config** — AutoNAT (stock client), circuit relay v2
  client + AutoRelay (static relays or default), optional relay
  service with resource fences (reservations/duration/data caps),
  DCUtR hole punching, optional AutoNAT service. Ladder order and
  roles in `internal/node/config.go` (`NATLadder`).
- **Two-node loopback test** — connect, chunk fetch +
  verify-before-store admit, manifest/have fetch, DHT
  publish/find + manifest value round-trip.

Stub / not yet / honest gaps:

- **No slice store wired.** The binary serves `NOT_HAVE` for
  everything (`emptySources` in `main.go`). Persistence is the
  diskstore lane's; handlers take source interfaces for it.
- **NAT traversal unmeasured.** Relay/DCUtR/AutoNAT are configured,
  not proven. No two-residential-NAT hole-punch measurement, no
  relay reservation exercised against a public relay. Lane 3
  done-criterion still owed.
- **DHT key mapping is a skeleton decision.** Stock kad-dht
  re-hashes keys into its keyspace, so §4.2 keys are
  domain-separated pre-images: provider records keyed by
  `CIDv1(raw, sha2-256(§4.2 key))`, statement bytes as values under
  `/modelnet/stmt/<hex key>/<peerId>`, manifests under
  `/modelnet/manifest/<hex artifactId>`. Literal keyspace placement
  would need a custom provider store — flag for design review.
- **Per-key/per-peer caps not enforced on the wire path.** The
  validator enforces signature/expiry/schema/key-binding store-side;
  caps need a datastore wrapper around the stock kad record store.
  `records.Store` enforces caps locally (client cache / future
  custom store).
- **Gossip validators for jobs/epoch/challenges/manifest-announce**
  — payload schemas not pinned yet; size cap + StrictSign only.
  Per-topic rate limits and peer scoring (TRANSPORT.md §6) not
  implemented.
- **`/have` response framing** (`[status, envelope]`) follows the
  manifest pattern; `transport.py` pins the statement format but
  not this envelope — pin it there in the next cross-impl pass.
- **Keystore is a raw seed file** (0600, refuses loose perms).
  Encrypted-at-rest / libp2p keystore format is an open item.
- **No shipped bootstrap list** (deliberate): operators pass
  `-bootstrap` explicitly until two independent seed operators
  exist (TRANSPORT.md §7 step 6). Bootstrap is convenience, not
  authority (SPEC §3.2).
- **AutoRelay peer source** is static-relays only (go-libp2p
  panics on AutoRelay with no peer source); DHT/gossip-fed relay
  discovery is a follow-up. Without static relays the relay client
  can still dial relay multiaddrs from provider statements. `EnableAutoNAT`
  config flag is not wired to an opt-out (AutoNAT client is stock
  host behavior).
- Provider/job/epoch/challenge logic (SPEC §5) is not here at all.

## Build / run

Requires Go ≥ the version in `go.mod` (1.26.6; deps: go-libp2p
v0.53.0, go-libp2p-kad-dht v0.43.1, go-libp2p-pubsub v0.19.0 —
fetched from proxy.golang.org; first build downloads ~500 MB of
modules and is slow on this VM). In this workspace the toolchain
lives off-PATH at `~/workspace/tools/go-sdk` (go1.25.0; with the
default `GOTOOLCHAIN=auto` it fetched go1.26.6 on first build —
verified 2026-12-16: `go build`, `go vet`, `go test ./...` all
pass, plus a binary smoke run):

```sh
export PATH=$HOME/workspace/tools/go-sdk/bin:$PATH
cd stage1/node-go
go build ./...
go vet ./...
go test ./...          # unit + two-node loopback; DHT test retries ~20s max
go run ./cmd/modelnet-node -help
go run ./cmd/modelnet-node \
  -listen /ip4/127.0.0.1/tcp/4001,/ip4/127.0.0.1/udp/4001/quic-v1
# second node, bootstrapped from the first's printed listen addr:
go run ./cmd/modelnet-node -listen /ip4/127.0.0.1/tcp/4002 \
  -bootstrap /ip4/127.0.0.1/tcp/4001/p2p/<peerId-from-first-node>
```

Identity seed defaults to `~/.modelnet/identity.seed` (created
0600). Relay service (public nodes only):
`-relay-service -nat-service`. Static relays for AutoRelay:
`-static-relays /ip4/…/tcp/4001/p2p/<relayPeerId>`.

## Next steps (TRANSPORT.md §7)

1. **Wolf: lock node stack** (go-libp2p assumed above).
2. Wire slice store (diskstore lane) into handlers + `VerifiedStore`;
   two-node local chunk fetch against persistent store.
3. Pin `/have` framing + gossip payload schemas in `transport.py`;
   validators + rate limits + scoring for remaining topics.
4. DHT caps via datastore wrapper; decide literal-vs-derived keyspace
   keys.
5. AutoNAT + relay v2 + DCUtR between two residential NATs; measure
   hole-punch success. **Lane 3 done-criterion.**
6. Bootstrap list format + two independent seed operators before any
   public real-bytes call-to-action.
