# Protocol publish gates — 0.3 / 0.6 / 0.9 / 1.0

Claim discipline: a version number is a claim about evidence, not a
date. No gate is skipped, and no gate is declared on the strength of
work that is merely configured, simulated, or loopback-verified when
the criterion says *measured*. Each increment ships only after an
adversarial audit of the increment, a Virtual Wolf review, and a
changelog entry stating residuals honestly — fixed, or named as
blocking the next gate. Stage 0 (contracts, genesis December 25,
2026) is a separate track; nothing here changes its scope, and no
protocol version pays providers until the 1.0 settlement criteria
below are met.

## v0.3 — prototype territory (shipped 2026-12-16)

Requirements, all met at tag time:

- Manifest/Merkle/slice core: deterministic CBOR manifests
  (`artifactId = SHA-256(canonical bytes)`), RFC 6962 Merkle trees
  over 256 KiB leaves, slice store with possession challenges,
  verify-before-store chunk exchange.
- Census + repair prototype (Sybil sqrt discount), epoch accounting
  design + prototype (no money live).
- go-libp2p node skeleton: identity, private Kademlia, Gossipsub
  StrictSign, NAT ladder *configured* (loopback verified only).
- Qwen2.5-1.5B first-citizen manifest.
- Gate audit + Virtual Wolf review; residuals fixed, none accepted
  silently (see [`CHANGELOG.md`](CHANGELOG.md) v0.3 entry).

## v0.6 — persistent serving node (this release, 2026-12-17)

Requirements:

- Persistent slice store wired into the Go node: ingest, fetch,
  restart-surviving storage, fail-closed re-verification on load,
  quarantine of corrupt data, serving real bytes over the chunk /
  manifest / have protocols (two-node loopback fetch proven).
- Provider-risk disclosure published ([`PROVIDER_RISK.md`](PROVIDER_RISK.md))
  before anyone is invited to serve real bytes, including operator
  hygiene the code actually supports: disk quota
  (`-store-quota-bytes`, layout inodes charged) and a chunk-serving
  bandwidth cap (`-max-serve-bytes-per-sec`, token bucket;
  0 = unlimited, the documented default).
- Stranger test: a fresh reader can build, run the demo, and run
  both test suites from the READMEs alone; version and test counts
  in the READMEs match reality.
- NAT two-machine measurement *attempted and evidenced*, whatever
  the outcome. **Outcome for 0.6: blocked, NAT unmeasured.** Both
  available machines sit behind egress proxies that kill raw
  libp2p TCP; relay/DCUtR are configured but were not exercised
  end-to-end. Evidence: [`NAT_MEASUREMENT_0.6.md`](NAT_MEASUREMENT_0.6.md).
  This does not block 0.6 — it blocks 0.9 (below), and no document
  may claim NAT traversal works until it is measured.
- Audit findings on the serving path fixed, not accepted: quota
  accounting covers metadata/layout inodes and admission caps
  files per manifest; serve/quarantine never follow symlinked
  directory components or move files outside the store root;
  have-statements verify claimed leaves before signing; proof
  generation is build-once, not per-leaf quadratic.
- Test suites green: Python prototype and Go node (counts in
  [`CHANGELOG.md`](CHANGELOG.md)).

Explicitly not claimed at 0.6: a live mesh, NAT traversal between
real machines, multi-peer discovery-driven fetch (fetch is
single-bootstrap-peer), rewards, or production readiness.

## v0.9 — measured network (blocked)

**NAT measurement blocks 0.9.** All of the following are required;
the first is currently unmet and is the named blocker:

- **NAT traversal measured between real machines** on separate
  networks: at minimum a circuit-relay v2 reservation through a
  public relay plus a DCUtR hole-punch upgrade (or a documented
  failure mode with relayed transfer carrying real chunk traffic),
  between two residential-grade connections — not loopback, not
  one cloud box dialing itself. Evidence recorded like
  `NAT_MEASUREMENT_0.6.md`, with the unblock paths there exhausted
  or superseded.
- Discovery-driven multi-peer fetch: provider lookup (DHT + gossip
  + solicitation) feeding piece selection across peers, surviving
  any single bootstrap disappearing; no shipped default bootstrap
  is authoritative.
- Two independent operators running seed/relay nodes, so the
  network survives the founders' machines going away.
- Home-node bandwidth/CPU measurements under challenge and serving
  load, with the bandwidth cap and quota defaults set from those
  measurements rather than guessed.
- Dead-operator rebuild drill: a fresh node reconstructs a held
  artifact from slice holders after the origin and one provider
  are killed, timed and recorded.
- Audit + Virtual Wolf gate review of the increment, residuals
  fixed or named as 1.0 blockers.

## v1.0 — real (not scheduled)

Everything in 0.9, plus the SPEC §9 gates, in order, none skippable
by enthusiasm:

1. **Sim**: Stage 1 reward formula simulated to the SPEC §9
   standard (wash ROI, challenge sampling vs cheat rates,
   multi-decade regimes).
2. **Adversarial review** of the spec and implementation to the
   Stage 0 red-team standard.
3. **Testnet node**: two independent implementations, or one
   implementation plus interop tests against the wire formats;
   stack call (go-libp2p vs rust-libp2p) locked by then, not
   assumed.
4. **Settlement contract**: reference implementation, differential
   fuzzing, Sepolia rehearsal. No successor election exists (Wolf
   rulings 2026-12-18/19): there is no reserve contract in genesis
   (reserve share 0%), so a future settlement contract is a separate
   immutable deployment with no access to Stage 0 funds beyond its
   own escrow.
5. **Parameter locks**: every `PROPOSED` parameter that becomes
   immutable is locked explicitly, one decision at a time.
6. **Operator tooling honest enough for PROVIDER_RISK.md's
   checklist**: inspect what you hold, cap disk and bandwidth,
   stop serving and delete everything — each tested, not promised.

Until every box above is checked with evidence, the honest claim
remains: prototype protocol, serving code that works on loopback,
NAT unmeasured, rewards not live.
