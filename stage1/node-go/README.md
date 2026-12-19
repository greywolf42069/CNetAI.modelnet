# stage1/node-go — ModelNet node (go-libp2p, ASSUMED)

**Status:** Lane 3 transport (2026-12-16) + protocol 0.6 lane A
transport store wiring (2026-12-17): persistent slice store wired
into the binary — it ingests, fetches, persists across restarts,
and serves real bytes; `NOT_HAVE` is now the honest answer only
for artifacts/leaves not held. Design:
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

**Claim discipline:** "node builds; two loopback hosts fetch a
whole artifact into persistent stores through verify-before-store,
survive restart, and serve it back; mesh not live." No NAT
traversal between
real machines has been measured — that is the Lane 3 done-criterion
(TRANSPORT.md §5/§7 step 5) and it is still owed. Do not claim
otherwise anywhere public.

## Layout

```
cmd/modelnet-node/     binary: flags (-store/-ingest/-fetch/-oneshot),
                       identity load, host, persistent store sources,
                       publish-held-statements at startup
internal/slicestore/   persistent slice store (== protocol/diskstore.py
                       layout/semantics): manifest validation/build,
                       verify-before-store, restart re-verify +
                       quarantine, quota, ingest, single-peer fetch,
                       have-statement signing from held ranges
internal/identity/     Ed25519 identity, libp2p PeerId derivation, base58btc,
                       seed-file keystore (0600 in 0700 dir, symlink/perms
                       fail-closed, fsynced; optional passphrase encryption)
internal/cbordet/      deterministic CBOR subset (== protocol/cbor_det.py)
internal/statement/    signed provider statement build/verify (§4.1),
                       DHT record keys (§4.2), caps/TTL constants
internal/records/      capped expiring provider-record store (admission),
                       records.DHT interface + in-process LocalDHT stand-in
internal/merkle/       RFC 6962-style proof verification (== protocol/merkle.py)
internal/transport/    protocol IDs, gossip topics, chunk/manifest/have codecs,
                       stream-handler logic, verify-before-store hook
internal/node/         go-libp2p wiring: host, KadDHT, Gossipsub, NAT ladder,
                       merged discovery fallback (discovery.go)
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
  `Build` never mints a statement its own `Verify` rejects:
  sub-second TTLs round up, and out-of-cap TTLs (including
  `math.MaxInt64` duration, which used to wrap the round-up) are
  rejected before any arithmetic.
- **Record store admission** — expiry, stale-seq refusal, per-key
  (64) / per-peer (512) caps, replacement across keys, global
  ident/bucket bounds, bounded seq tombstones (pruned after
  expiry+grace). Full buckets admit by diversity-aware eviction
  (oldest of the most-represented payout/addr-prefix group,
  rate-limited per bucket) so a Sybil flood cannot permanently
  eclipse an honest 65th provider. The same caps run on the kad
  wire path via a capped datastore wrapper (below).
- **Wire codecs** — `/modelnet/chunk/1.0.0`, `/modelnet/manifest/1.0.0`,
  `/modelnet/have/1.0.0` request/response, status codes
  `OK/NOT_HAVE/BUSY/BAD_REQUEST`, chunk/manifest codecs pinned to
  Python vectors; manifest decode enforces `SHA-256(bytes) ==
  artifactId` internally so callers can't forget.
- **Possession challenge** (`/modelnet/challenge/1.0.0`,
  `internal/transport/challenge.go`, 0.9 prep lane A) — seed-bound
  sample (indices derived from the seed, never on the wire), short
  signed window (≤60s), `(seed, nonce)` answered at most once
  (`REPLAY` status), holder signature over the census
  `possession_holder_payload`. Sample/seed/digest/payload are
  byte-identical to `protocol/census.py` (pinned vectors; a Go
  response mints a Python census transcript that
  `transcript_valid` accepts — verified 2026-12-18).
  `Node.ChallengePeer` + `transport.VerifyChallengeResponse` are
  the challenger primitives; seed lifecycle, simultaneous rounds,
  and transcript/census integration remain `observer.py` territory,
  and there is no per-peer challenge byte-rate window yet (egress
  bounded by in-flight shedding, the 64-leaf count cap, and the
  optional serve bucket) — see challenge.go header limits.
- **Verify-before-store hook** — `transport.AdmitChunk` touches the
  `VerifiedStore` only after Merkle proof verification against the
  manifest root (`LeafVerifier` interface for the slice-store lane
  to substitute); `AdmitManifest` likewise hash-gates. Poisoned-leaf
  and wrong-index tests assert the store is never touched.
- **Persistent slice store** (`internal/slicestore`, 0.6 lane A) —
  implements `LeafSource`/`ManifestSource`/`HaveSource` +
  `VerifiedStore`/`ManifestStore`, mirroring
  `protocol/diskstore.py` layout and semantics (a store dir written
  by Python loads in Go and vice versa — verified both ways
  2026-12-17; Go adds only a `have-seq` file Python ignores).
  Manifest validation/build byte-identical to `manifest.py`
  (caps, Windows-reserved/trailing-dot/colon/control-char path
  rules, case/NFC collision aliasing, canonical re-encode check;
  pinned Python vector). Store re-verifies proof + exact leaf
  length itself (defense in depth behind `AdmitChunk`). Restart
  re-validates fail-closed: manifest must hash to its directory
  name or the whole artifact quarantines; leaves trust only a
  re-verifying persisted proof or a complete root-verified hash
  list; corrupt meta recovers from the manifest; symlinks below
  the store root are never followed (leaf/manifest/artifact-dir/
  quarantine-dir cases tested, targets untouched); atomic writes
  (O_EXCL tmp + fsync + rename + fsync dir), unique quarantine
  destinations, 0700/0600 tightening, tmp cleanup, optional disk
  quota refused before mutation (over-quota data still loads and
  serves), artifact-count cap. Leaves read from disk and
  proof-re-verified on every serve (corruption after load →
  `NOT_HAVE` + quarantine); held index is a sparse bitmap, so RAM
  follows leaves held, never manifest-claimed leafCounts.
  `hashes.bin` entries append (36 B) instead of Python's whole-list
  rewrite per leaf — arrival order, both decoders accept it.
  Binary: `-store` (default `~/.modelnet/store`),
  `-store-quota-bytes` (layout inodes charged; admission caps
  files per manifest, default 1024), `-max-serve-bytes-per-sec`
  (chunk-egress token bucket; 0 = unlimited, the default),
  `-ingest <file>` (repeatable, one artifact,
  streamed two-pass), `-fetch <artifactIdHex>` from the first
  `-bootstrap` peer (`-fetch-max-bytes` cap, default 1 GiB;
  resume skips held leaves), `-oneshot`. Held statements publish
  (gossip + DHT, small manifests to DHT) at startup and after
  ingest/fetch; publish failure is logged, never fatal (a first
  node with an empty routing table cannot DHT-publish — expected).
  Have statements sign only ranges whose leaves were re-read and
  proof-verified on disk before signing (verify-on-announce;
  corrupt leaves are dropped from the held index, never claimed;
  subset claim if fragmentation exceeds the 1024-range cap),
  cached per artifact with re-verification at most once a minute
  (no sign/write per `/have` request), seq monotonic across
  restarts via persisted `have-seq`. Two-node loopback test:
  ingest → publish → whole-artifact fetch into the client's
  persistent store → both stores restart → chunk served back,
  reconstruction byte-identical.
- **libp2p host** — TCP + QUIC, Noise XX (`/noise`), yamux
  (`/yamux/1.0.0`), identify + ping (stock), stream handlers for
  the four application protocols (uvarint length-prefixed frames,
  request size caps, mandatory BUSY load shedding: 64 global / 8
  per-peer across all protocols, zero value = default, never
  unlimited). Every stream read/write is deadline-bound and
  ctx-cancellable (handler ctx derives from node lifetime, never
  `context.Background()`); explicit ResourceManager per-peer /
  per-protocol stream+memory limits and a connection-manager
  high-water mark are configured. **Default listen is loopback**
  (`-public-listen` / `-listen` to expose); **mDNS is opt-in**
  (`-mdns`, default off — it auto-connects to LAN peers).
- **Private Kademlia** — stock kad-dht with `ProtocolPrefix
  "/modelnet"` → `/modelnet/kad/1.0.0`, k=20, alpha=3, ModeAuto
  (AutoNAT-driven) or forced server. Provider publish/find and
  small-manifest put/get implement `records.DHT`; store-side
  admission via namespaced record validator (statement
  signature/expiry/key-binding/key-count cap, manifest hash) on
  every PUT_VALUE, plus a capped datastore wrapper enforcing
  per-key/per-peer/global caps with diversity eviction on statement
  values, provider records, and manifest values. Publishing is
  local-peer only (another peer's statement is refused). Record-key
  hex is canonical lowercase only: the validator refuses uppercase
  hex keys, and the datastore bucket-normalizes the hex segment
  (plus peer-segment binding) as defense in depth, so one record
  key cannot split into two cap namespaces. Residual:
  the wrapper recognizes kad-dht's current datastore key shapes; an
  upstream format change degrades caps to validator-only until
  updated (tests pin the shapes).
- **Gossipsub StrictSign** — signed + verified before forwarding,
  64 KiB message cap; `/modelnet/1/have` topic validator verifies
  the statement envelope and that the originator is the statement's
  peer (validate-before-forward, real for this topic), ignores
  exact-envelope replays and stale/equal-seq re-injections, and
  rate-limits accepted messages (30/min/peer, 600/min global,
  bounded state). The per-peer check runs before the global check
  and the global window counts accepted messages only (gate F4):
  one peer flooding past its own limit cannot exhaust the shared
  window with ignored messages and silence honest peers. The node
  subscribes to `/have` at construction and indexes every Accepted
  statement into the capped diversity store (passive discovery
  index); republishing your own envelope bypasses your own replay
  limiter so late-mesh peers still receive it.
- **Merged discovery fallback (GO-2024-3218)** — `FindProviders` /
  `FindProvidersForArtifact` / `FindProvidersForLeaf` merge DHT
  (bounded, default 10s) + gossip index by (peer, artifact),
  highest seq, equal-seq smallest envelope, 64-cap diversity
  round-robin, every leg re-verified + key-claim checked; DHT
  empty/timeout/error/unverifiable falls back to the index
  automatically. Last resort: bounded (fanout 8, max 32)
  diversity-chosen direct `/have` solicitation of known peers,
  answers verified + bound to the queried peer, indexed under the
  same caps, outbound rate-limited. `PublishProviderStatement`
  announces on gossip + DHT; `-no-dht` runs fallback-only.
  Two-node tests: DHT-disabled and DHT-empty discovery via the
  index alone (solicitation off, handler `NOT_HAVE`), solicitation
  with an empty index.
- **NAT ladder config** — AutoNAT (stock client), circuit relay v2
  client + AutoRelay (static relays or default), optional relay
  service with resource fences (reservations/duration/data caps),
  DCUtR hole punching, optional AutoNAT service. Ladder order and
  roles in `internal/node/config.go` (`NATLadder`).
- **Two-node loopback tests** — connect, chunk fetch +
  verify-before-store admit, manifest/have fetch, DHT
  publish/find + manifest value round-trip; discovery fallback
  with DHT disabled/empty and via solicitation.

Stub / not yet / honest gaps:

- **No export/reconstruct command.** `-fetch` fills the slice store;
  nothing materializes the original file back out (manual leaf
  concatenation in numeric order works — see Build / run).
- **Fetch is single-bootstrap-peer.** `-fetch` pulls from the first
  `-bootstrap` peer only; discovery-driven multi-peer piece
  selection (find providers, parallel ranges, peer scoring) is not
  built. The store is single-process (no inter-process locking —
  two nodes must not share one `-store` dir), quota accounting is
  cached after the load scan (external mutation recounted only at
  restart), and there is no encryption at rest for stored bytes.
  A statement spanning >512 record keys (e.g. one range over a
  >512 GiB file) still serves over `/have` but its DHT publish leg
  is refused by the per-peer key cap and logged. Statements
  publish at startup and after ingest/fetch only — no periodic
  republish loop yet, so DHT/gossip records expire (24 h TTL) on a
  long-running node even though `/have` keeps serving fresh ones;
  a node that starts alone gossip-announces only until restart or
  the next ingest/fetch (empty routing table at publish time).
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
- **Free-PeerId flooding is bounded, not solved.** Diversity
  eviction + rate limits bound the eclipse window; an attacker who
  continuously mints identities can still churn buckets slowly.
  Observer-measured diversity hints are the real fix (0.6).
- **`GO-2024-3218` kad-dht censorship residual (no upstream fix).**
  `govulncheck` reports exactly one vulnerability:
  `GO-2024-3218` ("Content Censorship in IPFS via Kademlia DHT
  abuse") in `go-libp2p-kad-dht` v0.43.1, **Fixed in: N/A**. An
  attacker positioning Sybil identities near a record key (or
  eclipsing a routing table) can make provider/value discovery
  for that key unfindable, renewably — a liveness/censorship
  exposure, not integrity: records still cannot be forged
  (validator fail-closed on every PUT, capped datastore with
  diversity eviction, `FindProviders` re-verification + peer/key
  binding, hash-is-truth manifests, private protocol prefix, no
  shipped bootstrap list). Full assessment + mitigations in
  `../TRANSPORT.md` §6. The discovery fallback there (passive
  `/have` index in the capped store, merged DHT+gossip lookup,
  bounded direct `/have` solicitation) is **shipped** (see
  Merged discovery fallback above), satisfying gate §5.5's
  ship-the-fallback alternative to written acceptance. It bounds,
  not eliminates, censorship: providers must gossip or answer
  `/have`, the gossip mesh itself can be eclipsed, and the index
  is a ≤24h freshness cache. Name the residual in release notes
  and never quote discovery as guaranteed.
- **Gossip validators for jobs/epoch/challenges/manifest-announce**
  — payload schemas not pinned yet; size cap + StrictSign only
  (`/have` has replay/rate limiting; other topics get theirs with
  their schemas). Peer scoring (TRANSPORT.md §6) not implemented.
- **`/have` response framing** (`[status, envelope]`) follows the
  manifest pattern; `transport.py` pins the statement format but
  not this envelope — pin it there in the next cross-impl pass.
- **Keystore**: seed file 0600 inside a 0700 parent (both enforced
  fail-closed; symlinks refused at file, parent, and every
  ancestor component — name the real path; perm/owner checked on
  the open fd before reading; creation fsyncs file+dir and
  explicitly chmods created dirs/file 0700/0600, so umask 0777
  cannot brick startup with a 0000 seed). Ancestor TOCTOU:
  openat-style component walk pins each dir by fd
  (`O_PATH|O_DIRECTORY|O_NOFOLLOW` on Linux via `x/sys/unix`,
  `mkdirat` creation, chmod via pinned fd) and all seed ops are
  relative to the pinned parent fd — an ancestor swapped for a
  symlink after the check cannot redirect the seed (regression
  test swaps it mid-operation). Set
  `MODELNET_IDENTITY_PASSPHRASE` (or `-identity-passphrase-env`) for
  encrypted-at-rest (PBKDF2-HMAC-SHA256 600k + AES-256-GCM, `MNID1`
  framing; legacy plaintext migrates in place). Without a
  passphrase the seed is plaintext — disk access is then key access.
  Not the libp2p keystore format.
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

Requires Go ≥ the version in `go.mod` (1.26.12 at v0.6; install
from https://go.dev/dl/ — an older Go with the default
`GOTOOLCHAIN=auto` downloads the `go.mod` toolchain on first use).
Deps: go-libp2p v0.53.0, go-libp2p-kad-dht v0.43.1,
go-libp2p-pubsub v0.19.0, fetched from proxy.golang.org; the first
build downloads ~500 MB of modules and takes a while. Later builds
use the module cache and are fast.

```sh
cd stage1/node-go   # from the repo root
go build ./...
go vet ./...
go test ./...          # 102 tests at v0.6: unit + two-node loopback, ~15 s warm
go build -o modelnet-node ./cmd/modelnet-node
./modelnet-node -help
# first node: ingest a file and keep serving it (Ctrl-C to stop).
# It prints `ingested artifactId: <hex>` and `peer id: 12D3KooW...`,
# plus copy-pasteable listen multiaddrs ending in /p2p/<peerId>.
./modelnet-node \
  -listen /ip4/127.0.0.1/tcp/4001,/ip4/127.0.0.1/udp/4001/quic-v1 \
  -ingest /path/to/model.bin
# second node (own identity/store), fetch from the first.
# -oneshot exits after the fetch; without it the node keeps serving.
./modelnet-node -listen /ip4/127.0.0.1/tcp/4002 \
  -identity ~/.modelnet2/identity.seed -store ~/.modelnet2/store \
  -bootstrap /ip4/127.0.0.1/tcp/4001/p2p/<peerId-from-first-node> \
  -fetch <artifactIdHex-from-first-node> -oneshot
```

A successful fetch prints `fetch <artifactId>: N leaves fetched,
... bytes` and the bytes land in the slice store
(`<store>/<artifactId>/files/0/leaves/<i>.leaf`), **not** as a
reconstructed file: there is no export/reconstruct command yet.
Leaves concatenate in numeric index order (0, 1, 2, ... — a plain
shell glob sorts 0, 1, 10, 11, 2 and silently corrupts the result),
truncated to the file size in the manifest. Re-ingesting the same
file mints a different artifactId (the manifest carries a creation
timestamp), so always copy the id the ingest actually printed.

Identity seed defaults to `~/.modelnet/identity.seed` (created
0600 in a 0700 dir; an existing loose-perm parent is refused —
`chmod 700 ~/.modelnet`). Encrypted at rest:
`MODELNET_IDENTITY_PASSPHRASE=… go run ./cmd/modelnet-node`.
Default listen is loopback; public nodes add `-public-listen`.
Relay service (public nodes only):
`-relay-service -nat-service`. Static relays for AutoRelay:
`-static-relays /ip4/…/tcp/4001/p2p/<relayPeerId>`.

## Next steps (TRANSPORT.md §7)

1. **Wolf: lock node stack** (go-libp2p assumed above).
2. ~~Wire slice store into handlers + `VerifiedStore`~~ — done
   2026-12-17 (0.6 lane A, `internal/slicestore`). Next on this
   lane: discovery-driven multi-peer fetch.
3. Pin `/have` framing + gossip payload schemas in `transport.py`;
   validators + rate limits + scoring for remaining topics.
4. Decide literal-vs-derived keyspace keys; observer-measured
   diversity hints for record admission/census.
5. AutoNAT + relay v2 + DCUtR between two residential NATs; measure
   hole-punch success. **Lane 3 done-criterion.**
6. Bootstrap list format + two independent seed operators before any
   public real-bytes call-to-action.
