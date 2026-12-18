# ModelNet Stage 1 — Census + Repair Design (Lane 4)

**Status:** DESIGN + arithmetic prototype (2026-12-16; v0.3 gate fixes
H1/H5 applied 2026-12-16; H2 custody-evidence fix applied 2026-12-16;
FINAL2 gate G1 + transcript LOWs applied 2026-12-16; FINAL3 gate
H3-1 bare-string dispatch fix applied 2026-12-16; FINAL4 gate
H4-1 bare-token allowlist fix applied 2026-12-16) **+ live
observer/challenger (protocol 0.6 lane C, 2026-12-17) + v0.6 audit
fixes H1/H2/H3/M3/L1/L2 (2026-12-17)**.
`protocol/census.py` implements and tests the census/repair math in
dependency-free Python; `protocol/tests/test_census.py` checks it against
ground truth in a controlled swarm (43 tests).
`protocol/observer.py` now feeds it live evidence over the HTTP peer
stub (`protocol/tests/test_observer.py`, 30 tests): socket-measured
observed IPs, signed-statement ingestion, and fresh seed-bound
possession challenges (`POST /challenge` in `protocol/peer.py`)
minting response-carrying transcripts. A two-node localhost demo
reaches `in_custody(target=1)` for an honest holder — under an
explicit, default-off `local_test_mode` (loopback IPs mint no
diversity key in production posture; see §6). No census over real
peers on real addresses has been taken yet.

> **CUSTODY EVIDENCE (gate H2, fixed).** Diversity comes **only** from
> observer-measured hints (observed connection address / ASN / operator
> cluster). Self-reported statement addresses and payout addresses
> **never** create diversity — fabricated distinct /24s and payout
> rotation are free and count for nothing. A holder counts toward
> `in_custody()` only with **both** a real observer diversity key
> (no hint, a private-IP hint, a relay hint, a DNS-only or
> private-IP + DNS hint, or a special-use-IP hint count for
> nothing — absence of diversity evidence is not perfect
> diversity, and fabricated diversity counts for nothing) **and** a
> fresh **holder-bound** possession transcript (v0.6 audit H1):
> the holder's own signature + challenger nonce + signed issue
> window carried in the transcript and re-verified by the census
> under the PeerId, with `verified_at` inside that window, **plus**
> the sampled leaf+proof responses re-verified against the file
> root with `responses_digest` recomputed over them, or a
> challenger attestation signed by an allowlisted key. Knowing the
> epoch seed and the public leaves forges nothing without each
> holder's key — seven never-challenged identities fail custody
> even with the seed known (regression probe in `test_census.py`).
> The seed is not public API and is revealable only after the
> round's transcripts expire; transcript TTL is capped at
> 15 minutes. A transcript minted with an arbitrary digest and no
> challenge ever run fails, as do seven empty or fabricated
> identities. The claims-only arithmetic predicate survives under the
> honest name `arithmetic_in_custody()` for simulation/repair sizing;
> it is not custody evidence and must not be quoted as such. The live
> observer/challenger feeding real hints and transcripts now exists
> (`protocol/observer.py`, 0.6 lane C) over the HTTP stub; its honest
> limits are §6.

**What exists now (0.6 lane C):** a live observer/challenger over the
HTTP peer stub. `Observer.census_round(endpoints, manifest_bytes)`
fetches each peer's signed provider statement
(`GET /statement/<artifactId>`), records the remote IP from the socket
that served it (never statement addrs, payout, `/have`, or forwarding
headers — self-reported data mints nothing), challenges every claimed
range (`POST /challenge`: seed + distinct sampled indices + nonce +
short issue window; leaf+proof responses signed by the holder
identity over the bound digest), verifies proofs against the
manifest root, and returns census-ready inputs with
per-endpoint/range failures named, never silently dropped.
Challenges for the whole round are issued **simultaneously** —
bounded parallelism (`max_parallel`, default 32), one shared seed
window (10s default, 60s hard cap; measured honest localhost
challenge ≈40ms at the default 8-leaf sample, ≈190ms at the
64-leaf wire maximum, so 10s is ~50–250× headroom locally and
~1.6 Mbit/s for the default sample on a slow link) — so one stored
copy cannot serially serve seven identities across successive
windows (H2). Every observer fetch carries a total wall-clock
deadline per endpoint covering DNS, connect, TLS handshake,
request send, status line, headers, chunk framing, and body:
the raw deadline reader re-arms every recv to the remaining
budget, DNS resolves on a deadline-joined thread, and a watchdog
shutdown()s the socket at the deadline, so header/body slow-drip
is killed at the deadline, never extended by per-read timeouts
(M3/F1; response head capped at 64 KiB). `census_round` phases
additionally wait only their deadline budget plus 5s grace —
futures still running are abandoned and named as failures, never
pinning the round. The response parser is fail-closed and named:
exactly three ASCII status digits, Content-Length/chunk-size
digit counts bounded before conversion, IDNA/punycode host
encoding for DNS/SNI/Host, and encode/getpeername/wrap_socket
failures wrapped as observer errors; per-peer exceptions of any
type are caught into round failures, so one bad peer never aborts
a round (final F1). `/challenge`
itself is DoS-bounded (H3/F5/F6): duplicate indices and count >
range size refused, per-IP request rate limit (120/min/IP),
per-IP + global concurrency caps (8/16), response size bound,
and charged response BYTES on a sliding minute — **8 MiB/min
per source IP and 64 MiB/min global by default**, reserved as an
upper-bound estimate before proof generation, settled to the
exact encoded length, refunded on failure, refused 429 with the
replay key unburned (the request rate alone allowed
120 × 16 MiB ≈ 1.9 GiB/min/IP). 8 MiB/min admits three full
default-sample challenges (8 leaves = 2 MiB) per minute per
challenger IP; a single challenge over ~31 full leaves, or an
observer challenging many ranges of one peer in a round, needs
the operator to raise `challenge_bytes_per_ip_per_minute`
explicitly — that is the stated tradeoff, not a silent dial.
The replay registry has per-IP caps, expired eviction, and fair
eviction at the global cap so one attacker cannot lock honest
challengers out; registry accounting (peer and challenger) is
heap/counter based, amortized O(log n) per operation with no
full-registry scan per challenge. Seed discipline: the
challenger's epoch seed is fresh CSPRNG material per round —
`census_round` claims one seed generation (rotating first if the
current seed already served a round or any assignment), pins it
for the round, and retires it at round end, so a second round
always runs under a fresh seed — secret until issuance,
single-use per assignment, never publishable before transcript
expiry, and a successful reveal forces retirement: no assignment
is ever issued under a revealed seed, and in-flight assignments
block reveal until their potential transcript expiry (F4).
Pruning retired generations leaves a reveal-not-before tombstone
per seed hash, and inputs whose generation record is gone fall
back to measured_at + max holder window + max transcript TTL, so
pruning never makes a seed revealable early (final F4).
Explicit zero/weak or reused seed material is refused (L2) — a
public/predictable seed would let a peer pre-store exactly the
sampled leaves. Replay is refused at the peer (a
(seed, nonce) pair is answered once), at the challenger (accepted
transcripts are registered; re-presentation fails), and by transcript
expiry/seed binding in the census. A duplicate PeerId measured at
multiple endpoints with conflicting diversity loses its hint (copied
statement / relay shape).

**What does not exist yet:** a census over real peers on real
addresses, gossip collection, a DHT crawl, job announcement on
`/modelnet/1/jobs`, escrow, bond, or payment. Peer discovery is still
"the caller hands the observer endpoints." Claim discipline: "census
arithmetic matches ground truth in a controlled swarm; a live
observer/challenger over localhost mints transcripts the census
accepts (custody at target=1 under explicit local_test_mode, since
loopback mints no production diversity key); a simulated repair job
fills an under-replicated range," never "the network maintains 7
replicas," until a real artifact's census is taken over real peers
and a real repair fills a real range (the Lane 4 done-criterion,
PROTOCOL_ROADMAP). Stage 0 contracts and frontend are untouched; this
is Stage 1 construction, off the freeze path.

Basis: SPEC §5.1 (jobs + procurement clock), §5.5 (demand-responsive
targets, census honesty), §5.7 (slice serving, per-chunk target, custody
threshold 7, rendezvous suggestion, rarity weighting). Parameters marked
`PROPOSED` are design choices awaiting sim/testnet, not locks.

---

## 1. Three counts, never conflated

For every chunk (256 KiB Merkle leaf) of every file, the census derives:

| Count | Definition | Used for |
|---|---|---|
| **raw** | distinct PeerIds claiming the chunk | ground-truth checking; Sybil-inflated, so never a custody input |
| **effective** | holders grouped into diversity components by observer-measured hints only (§2); a component of *n* contributes √*n* | under-replication, rarity, repair sizing; custody input only over transcript-verified holders |
| **rarity** | `((target − effective)/target)²`, 0 at/above target, 1 at zero | §5.7 chunkWeight shape; repair priority; Lane 5 scoring input |

The custody *predicate* is SPEC §5.7's definition with the discount
applied **and** possession evidence required: `in_custody(target, now)`
is true when every chunk's effective count **over holders carrying a
fresh, seed-bound possession transcript** reaches the target (default
**7**), with diversity from observer-measured hints only. Seven
PeerIds observed on one subnet are raw 7, verified-effective √7 ≈ 2.65,
and not custody; seven fabricated identities with no transcripts are
not custody however diverse they claim to be. Both are tests, not
hopes. `arithmetic_in_custody()` is the claims-only version (minimum
per-chunk effective count over claims + observer hints) for
simulation/repair sizing — deliberately named so it cannot be mistaken
for evidence. There is no raw-custody predicate.

Representation is constant-holder **segments** per file (sweep line over
statement ranges), so census size scales with statement count, not
artifact size. Per-leaf arrays materialize only on request (tests, small
files).

Input hygiene, all fail-closed or explicitly counted:

- Statements enter via `census_from_envelopes` (each signature/expiry
  verified by transport.py; refusals counted in `Census.rejected`, never
  silently counted) or `census_from_store` (a `ProviderRecordStore`
  local view) or `census_from_statements` (pre-verified dicts; caller
  owns verification).
- One statement per peer wins — highest `seq`, then latest expiry — so a
  peer re-announcing narrower ranges does not leave its old wider claim
  counted. Foreign-artifact statements are ignored; ranges are clipped
  to the manifest's leaf counts (claiming leaves past end-of-file counts
  for nothing); expired statements are excluded when `now` is given.

## 2. Sybil discount: observer-measured diversity only

Each holder's diversity keys come **exclusively** from hints the
observer measured (`operator_hints`: `ObserverHint` with observed
connection address, ASN, and/or operator/uptime cluster). The holder
joins **exactly one** component — the one named by its highest-priority
observer key that at least one other holder shares (operator > ASN >
observed /24 or /64; a key nobody else shares links nothing).
**DNS never creates a diversity key** (gate G1).

**Self-reported data creates no diversity (gate H2).** The statement's
addr list and payout address are ignored for diversity, in full:
fabricated distinct /24s are free, payout rotation is free, and
claiming a victim's payout must not link anyone to the victim.
`diversity_keys()` accepts the statement for call-site compatibility
and deliberately ignores it.

**Canonical observed-address parsing.** The observer's address string
is normalized or rejected as a hint by a strict parser
(`transport.canonical_observed_addr_key`): protocol names case-fold
(`/IP4/…` = `/ip4/…`), leading-zero octets normalize decimally
(`045` = `45`), components may be reordered (`/tcp/4001/ip4/…` finds
the IP), IPv6 case/compression normalizes and IPv4-mapped v6 folds to
v4. **A key is minted only from a globally routable unicast IP**
(`is_global`, IANA special-registry, *plus* explicit special-use
denies — Python's `is_global` alone is true for ORCHIDv2, SRv6 SIDs,
site-local, multicast, and v4 anycast specials). **DNS components
are validated but never key** (gate G1): a hostname is not an
observer-measured connection address and distinct subdomains are
free, so DNS-only hints and private/CGNAT-IP + DNS hints yield no
key (the private hint cannot be laundered by appending a hostname);
a global IP + DNS keys on the IP alone. Embedding prefixes (NAT64
`64:ff9b::/96`, 6to4 `2002::/16`, Teredo `2001::/32`) are unwrapped:
the embedded IPv4 must itself be globally routable (Teredo: both
server and client fields) and the key is the embedded /24, so
embedding a private address mints nothing; local-use NAT64
`64:ff9b:1::/48` mints nothing (its embedded format is not stated
by the address). Rejected as hints (no key, never a half-parse):
relay addresses (`/p2p-circuit` anywhere — the IP is the relay's),
private/loopback/link-local/CGNAT space, benchmarking
(`198.18.0.0/15`, `2001:2::/48`), `192.0.0.0/24` and the anycast
specials, ORCHID, discard (`100::/64`), SRv6 (`5f00::/16`),
site-local, documentation, multicast, reserved space, unknown
protocols, missing/empty components, bad ports, zone ids,
whitespace. Format variants of one observed /24 therefore link; they
cannot dodge the discount.

**Bare-string hint dispatch (gates H3-1/H4-1).** Dispatch is an
allowlist, not a denylist: a hint passed as a bare string (or as an
element of a list/tuple/set of hints) classifies as an operator
cluster / ASN id **only** if it is a bare token matching
`^[A-Za-z0-9][A-Za-z0-9_-]*$` (`one-operator`, `AS64500`). Every
other string always routes to the strict canonical parser above,
fail-closed, and is never reclassified as an operator cluster id:
addr-shaped strings in any alphabet (`192.168.1.5/dns/node1.example.com`,
`node1.example.com`, `dns/node1.example.com/tcp/4001`,
`198.18.1.5/tcp/4001`, and their unicode-dot/fullwidth variants such
as `node1。example。com`), whitespace/zero-width-only strings,
whitespace anywhere, and empty strings all yield no key, exactly as
their leading-slash / `ObserverHint(observed_addr=…)` forms do.
Non-string scalars (bytes, int, …) are not a documented hint shape
and yield no key. An operator id outside the bare-token shape must
be passed via the explicit `operator` field, not as a bare string.
The honest boundary: a single-label token (`node1`) is
indistinguishable from an operator id and remains a caller
assertion, like distinct operator/ASN strings generally.

**Anti-bridging (gate H1).** Linkage is deliberately *not* transitive
union-find: each holder joins one component, so no holder can merge
two other holders' components. (Under the old self-reported scheme one
attacker statement listing addrs inside seven honest /24s collapsed
effective 7.0 → √8; now those addrs create no keys at all.) The cost,
stated plainly: genuine chain linkage (A shares ASN with B, B shares
/24 with C) is discounted less than transitive closure would.

**Possession transcripts.** Diversity alone is not custody, and a
bare transcript assertion is not possession: `in_custody()` counts a
holder only with (a) a non-empty observer diversity key — absent,
private-IP, relay, DNS-only / private-IP + DNS, and special-use-IP
hints produce no key and the holder counts for nothing, however
genuine its transcript — and (b) fresh **holder-bound** possession
transcript(s): challenge seed bound to (epoch seed material,
artifact, peer, file, range, count) with length-prefixed fields,
`MIN_CHALLENGE_COUNT` (3) ≤ `challenge_count` ≤ range size with
distinct sampled indices, within TTL (≤ 15 min, default and cap),
whose ranges **union-cover** the chunk's segment (L1: split-range
challenges count together; a gap does not), carrying the holder's
signature + challenger nonce + signed issue window (≤ 60s) with
`verified_at` inside that window, re-verified by the census under
the key the PeerId derives from (H1) — **and** either carrying
the sampled `(leaf_index, leaf, proof)` responses — which the
census re-derives the distinct sample for
(`census.sampled_leaf_indices`), re-verifies against the
caller-supplied file root, and recomputes `responses_digest`
over, so a forged/arbitrary digest fails — or
carrying a challenger attestation (Ed25519 signature over the
canonical transcript payload including the digest) from a key on
the caller's `trusted_challengers` allowlist. **Self-attestation
counts for nothing**: the attester must not be the holder
(challenger PeerId/pubkey ≠ holder peer, enforced at mint and at
verify), even if the holder's key is allowlisted. If both paths
are present, both must verify. Stale, future, below-floor-count,
self-attested, mis-bound (other peer/range/epoch-seed),
unauthenticated, **unholder-signed or wrong-key-signed**,
`verified_at`-outside-the-signed-window, over-long-TTL, or
unverifiable-without-root/allowlist transcripts count for
nothing; no transcripts / no epoch seed / no `now` fails closed.
The builder likewise refuses to mint a bare-digest,
below-floor-count, self-attested, or unholder-bound transcript —
seed knowledge plus public leaves cannot mint custody for a peer
whose key the minter does not hold. The epoch seed itself is
never public API (`Challenger`/`CensusInputs` expose only a
fingerprint) and is revealable only after the round's transcripts
expire; explicit zero/weak/periodic/sequential or reused seed
material is refused at issuance (L2).

A component of *n* contributes **√n** (`PROPOSED` exponent): 1→1.0,
2→1.41, 4→2.0, 7→2.65, 49→7.0. Concave, so splitting one operator into
more PeerIds buys ever less census, but never zero — a genuinely large
honest operator (university, co-op, archive) still counts for something.
The discount is a scarcity-pricing input, not an accusation.

## 3. Under-replication detection

`Census.under_replicated(target=7)` returns merged contiguous runs whose
effective count is below target, rarest first, each with min raw/effective,
`copies_needed = ceil(target − min_effective)`, total chunk-deficit, and
mean rarity. Hysteresis (SPEC §5.5: repair triggers on a full epoch below
target, not every disconnect) is a *caller* policy — this module reports
the instantaneous census honestly and lets the epoch loop decide when to
act. Nothing here smooths, so nothing here can hide a dying artifact
behind a moving average.

## 4. Rendezvous-hash slice suggestion

SPEC §5.7: suggestion, not assignment — any slice passing challenges is
valid supply. The artifact is divided into blocks (default 1024 chunks =
256 MiB; a 7 GiB slice is 28 blocks). Each block scores by weighted
rendezvous hashing against the peer:

```
u     = H("modelnet/1/rendezvous" ‖ len‖peerId ‖ len‖artifactId ‖ file ‖ blockLo)
score = −ln(u) / (1 + 9 · blockRarity)        # lower wins; PROPOSED bias
```

Without a census the weight is 1 and independent small peers spread
uniformly instead of mirroring the popular head. With a census,
under-replicated blocks are strongly preferred, but *which* rare block a
peer takes still depends on its own hash — a swarm of newcomers answering
the same census does not pile onto one range. Picks merge into contiguous
ranges and fill the peer's capacity exactly.

Measured in tests (200 simulated joiners, 64 blocks): no census → 60/64
blocks covered, worst block takes 9/200 peers. Half the artifact
saturated, half empty, census supplied → 180/200 suggestions land in the
empty half, spread over all 32 of its blocks.

## 5. Repair jobs + procurement clock

`generate_repair_jobs` derives jobs deterministically from a census —
two nodes with the same census and epoch derive byte-identical job IDs
(content hash), so announcement can stay permissionless and
non-authoritative (SPEC §5.1). Jobs:

- split at holder-count boundaries *and* a size cap (default 4096 chunks
  = 1 GiB = one transport shard), so a half-dead/half-thin run buys 7
  copies for the dead half and 5 for the thin half, never 7 for both;
- carry `copies_needed` (additional *independent* copies to reach
  target), existing holders, rarity, epoch(s) of service, and clock
  parameters;
- sort rarest-first. `plan_repair(budget=…)` funds in that order while
  worst-case ceiling cost fits the escrow budget and **defers** the rest
  by name — over-budget repair is reported, never silently dropped.

The clock is a pure function (SPEC §5.1 ascending procurement clock):
integer rates (read: wei per GiB-epoch when Lane 5 wires money; no float
money anywhere), geometric rise per tick (`PROPOSED` +10%/tick), strictly
increasing — a stalled clock would starve repair silently, so every tick
rises by ≥1 — capped at the ceiling. Defaults (start 1, ceiling 1024)
are placeholders so the schedule shape is testable: 63 ticks to ceiling.
They are market-making parameters pending sim, not economics to ship.

`simulate_clock(job, asks)` models willing providers revealing a
reservation price: at each tick, askers whose price the rate has reached
accept, cheapest first, until `copies_needed` is filled or the ceiling
ends the schedule unfilled. Each acceptor is paid the rate at *its*
acceptance tick (early cheap acceptors are not repriced up). Two
exclusions are structural, not simulated politeness:

- existing holders of the range cannot sell back a copy already counted;
- askers sharing an observer-measured diversity component (observed
  /24 / ASN / operator hint; self-reported payout/addrs never count)
  count once — a repair "filled" by one operator wearing seven PeerIds
  is not filled, and the simulation refuses to call it filled;
- duplicate asks from the **same PeerId** count once (gate H5) — one
  PeerId wearing seven ask rows is one copy; its cheapest ask is the
  one considered.

`apply_simulated_repair` folds acceptances back into a fresh census so
"the repair job filled the range" is a checkable statement (min effective
count reaches target, under-replication empties), which the test suite
asserts end-to-end.

## 6. Honest limits

- **Evidence inputs exist live, over the HTTP stub only.** The census
  *requires* observer-measured hints and possession transcripts for
  custody, and `protocol/observer.py` (0.6 lane C) now feeds both from
  live peers: socket-measured IPs and §5.3-style challenges minting
  response-carrying transcripts. Honest bounds: (a) loopback/private
  endpoints mint no diversity key, so localhost custody is reachable
  only under the explicit, default-off `local_test_mode` (per-endpoint
  operator hint, loopback only) and is test evidence, never production
  custody — any local process can mint endpoints; (b) no ASN/operator
  clustering is measured yet, only the observed IP; (c) peer discovery
  is caller-supplied endpoints, no gossip/DHT crawl; (d) possession is
  proven at challenge instant from the challenged endpoint —
  fetch-on-demand inside the response window and verbatim relay of a
  copied signed statement are bounded, **not eliminated**, and the
  residual is stated plainly (H2): the default sample is 8 leaves
  (2 MiB) per identity, so seven identities answering
  simultaneously inside the 10s window need only ~14 MiB of
  aggregate serving — roughly 11 Mbit/s from one well-connected
  copy, or a fast fetch of the sampled leaves from elsewhere in
  the swarm. Simultaneity + the 10s window raise the bar from
  "one copy, serially, at leisure" to "one copy with real
  bandwidth, right now"; they do not prove seven stored copies.
  Larger samples, shorter windows, and repeated unpredictable
  challenges over time are the storage proof, and custody claims
  must be read that way. Rounds with more challenge tasks than
  `max_parallel` (default 32) queue the excess past the shared
  window and record named failures rather than extending it —
  split large rounds knowingly, since splitting re-opens serial
  serving across rounds. Ranges smaller than
  `MIN_CHALLENGE_COUNT` leaves cannot mint transcripts at all
  (count is capped by range size), so a segment held only in
  sub-3-leaf claims cannot reach custody. Duplicate-PeerId hint
  withholding and relay-IP diversity crediting bound the relay
  shape the same way: bounded, not eliminated. Until a census is taken
  over real peers on globally-routable addresses, `in_custody()` will
  (correctly) return False for every real artifact in production
  posture. Payment must never trust the arithmetic census directly,
  only verified transcripts behind it (SPEC §5.7).
- **Arithmetic counts remain claim-shaped.** Without observer hints,
  every claimant is a singleton component: fabricated holders inflate
  the arithmetic effective count, suppress repair jobs, and deflate
  rarity. That is exactly why the arithmetic predicate is named as
  such and custody requires evidence. Conversely, an observer who
  *withholds* hints for honest holders overstates their diversity in
  the arithmetic — hints are only as honest as the observer, and two
  observers will disagree (local view, below).
- **Transcript trust boundary.** Response-carrying transcripts are
  re-verified by the census itself (holder signature under the
  PeerId, sample, proofs, digest), so no challenger trust is
  needed on that path — and no seed secrecy either, after the
  fact: a revealed-after-expiry seed plus public leaves still
  cannot forge a holder signature. Seed secrecy before issuance
  remains load-bearing against pre-storing the sample. Attestation-path
  transcripts trust the allowlisted challenger key to have verified
  responses before signing; a compromised or lazy allowlisted
  challenger defeats that path, which is why the allowlist is an
  explicit caller input with no default. Settlement should still
  commit transcripts in the epoch bundle (transcriptsRoot) so
  issuance is auditable.
- **Reachability is not counted.** A replica nobody can fetch from
  (relay-only, churning) is weaker custody than a direct one
  (TRANSPORT.md §5). The census does not yet weight by reachability
  class; that needs live observation too.
- **Local view, not global truth.** A partitioned or eclipsed node sees
  a smaller swarm and derives more repair — partition alone degrades
  toward over-buying (Sybil claims are the false-custody vector, above)
  — but two nodes *will* disagree on the census, and job derivation
  inherits that disagreement. Epoch settlement (Lane 5) must define
  which census, if any, is canonical; this module deliberately does not.
- **Simulated acceptance is not an acceptance protocol.** No races, no
  front-running, no signed commitments, no bond, no proof the acceptor
  fetched or holds a single byte. SPEC §5.1 requires that analysis
  before real money rides the clock; `simulate_clock` exists to test
  pricing arithmetic, not to pre-answer it.
- **Parameters are un-simulated.** √n exponent, rarity quadratic, 9×
  rendezvous bias, clock start/ceiling/rise, 1 GiB job cap: all
  `PROPOSED`, chosen for shape (concave, steep-near-zero, strictly
  ascending), not fitted to any market. Getting them wrong starves
  replication or overpays for it (SPEC §5.1) — sim before locks.
- **No demand input.** Target is a parameter (default 7), not yet
  `R(A)` from paid demand and escrow (SPEC §5.5). Wiring demand in is
  Lane 5's economy work; Lane 4's job is counting honestly at whatever
  target it is handed.
