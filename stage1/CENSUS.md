# ModelNet Stage 1 — Census + Repair Design (Lane 4)

**Status:** DESIGN + arithmetic prototype (2026-12-16).
`protocol/census.py` implements and tests the census/repair math in
dependency-free Python; `protocol/tests/test_census.py` checks it against
ground truth in a controlled swarm (18 tests).

**What does not exist yet:** a live census. No gossip collection, no DHT
crawl, no job announcement on `/modelnet/1/jobs`, no escrow, no bond, no
payment. The inputs are provider statements as pinned by Lane 3
(`protocol/transport.py`) — signed *claims*, not proof of possession.
Claim discipline: "census arithmetic matches ground truth in a controlled
swarm; a simulated repair job fills an under-replicated range," never
"the network maintains 7 replicas," until a real artifact's census is
taken over real peers and a real repair fills a real range (the Lane 4
done-criterion, PROTOCOL_ROADMAP). Stage 0 contracts and frontend are
untouched; this is Stage 1 construction, off the freeze path.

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
| **effective** | holders grouped into diversity components (§2); a component of *n* contributes √*n* | custody, under-replication, rarity, repair sizing |
| **rarity** | `((target − effective)/target)²`, 0 at/above target, 1 at zero | §5.7 chunkWeight shape; repair priority; Lane 5 scoring input |

Custody is SPEC §5.7's definition with the discount applied: an artifact
is in custody when its **minimum per-chunk effective count** reaches the
target (default **7**). There is deliberately no raw-custody predicate in
the API — seven PeerIds on one subnet are raw 7, effective √7 ≈ 2.65,
and not custody. That case is a test, not a hope.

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

## 2. Sybil discount: the diversity heuristic, in full

Two holders of a chunk are linked into one diversity component if they
share **any** of:

1. **Payout address** (non-empty). One operator collecting for many
   PeerIds is the cheapest Sybil tell; SPEC §5.5 names it first.
2. **Public IPv4 /24 or IPv6 /64** from a *direct* multiaddr in the
   statement. One rack / one VPS subnet fronting many PeerIds.
3. **An observer-supplied operator hint** (`operator_hints`: ASN,
   correlated-uptime cluster, …). Hints come from the observer, never
   from the statement — self-reported diversity is worthless
   (SPEC §5.5: "as observed, never self-reported").

Deliberately **not** linking:

- **Relay addresses** (`/p2p-circuit`): the IP is the relay's, shared by
  unrelated NATed peers by design. Counting it would punish exactly the
  home-node supply §5.7 exists to recruit.
- **Private / loopback / link-local / CGNAT addresses**: `192.168.1.0/24`
  is a million households, not one operator.
- **Absence of evidence**: a peer with no payout and no direct address
  counts a full 1.0. Known bypass, §6.

A component of *n* contributes **√n** (`PROPOSED` exponent): 1→1.0,
2→1.41, 4→2.0, 7→2.65, 49→7.0. Concave, so splitting one operator into
more PeerIds buys ever less census, but never zero — a genuinely large
honest operator (university, co-op, archive) still counts for something.
Linkage is transitive (union-find): sharing a payout with A and a /24
with B merges all three. That can over-merge honest peers who share a
/24 with a Sybil farm; the discount is a scarcity-pricing input, not an
accusation, and over-merging errs toward buying more repair, not toward
false custody.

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
u     = H("modelnet/1/rendezvous" ‖ peerId ‖ artifactId ‖ file ‖ blockLo)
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
- askers sharing a diversity component (payout / /24 / operator hint)
  count once — a repair "filled" by one operator wearing seven PeerIds
  is not filled, and the simulation refuses to call it filled.

`apply_simulated_repair` folds acceptances back into a fresh census so
"the repair job filled the range" is a checkable statement (min effective
count reaches target, under-replication empties), which the test suite
asserts end-to-end.

## 6. Honest limits

- **Claims, not custody.** The census counts signed statements. A peer
  can claim ranges it does not hold at zero cost until §5.3 possession
  challenges and bonds exist (Lane 5). Payment must never trust this
  census directly — only the verified transcripts behind it (SPEC §5.7).
- **The discount is only as good as observed hints.** Statement addrs are
  self-reported in this prototype; a Sybil that omits payout, advertises
  no direct address (relay-only), and rotates residential IPs dodges the
  discount entirely and counts 1.0 per PeerId. Closing that needs
  observer-side data from a live transport — observed connection address,
  ASN, uptime correlation — which Lane 3's node will have and this
  prototype does not. `operator_hints` is the seam where that data plugs
  in. Until then the discount catches lazy Sybils, not determined ones,
  and custody numbers must be read that way.
- **Reachability is not counted.** A replica nobody can fetch from
  (relay-only, churning) is weaker custody than a direct one
  (TRANSPORT.md §5). The census does not yet weight by reachability
  class; that needs live observation too.
- **Local view, not global truth.** A partitioned or eclipsed node sees
  a smaller swarm and derives more repair — degradation is toward
  over-buying, never false custody — but two nodes *will* disagree on
  the census, and job derivation inherits that disagreement. Epoch
  settlement (Lane 5) must define which census, if any, is canonical;
  this module deliberately does not.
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
