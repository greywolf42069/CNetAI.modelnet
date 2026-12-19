# ModelNet Lane 5 — Epoch Accounting Design

**Status:** DESIGN + PURE PROTOTYPE (2026-12-16). No reward money is live,
nothing here is deployed, and no Stage 0 / freeze surface is touched.
Companion prototype: `protocol/epoch.py`, tests
`protocol/tests/test_epoch.py`. This document designs against SPEC §5.7
(slice/rarity) and §6 (epoch settlement), and takes the §6.7 gate head-on
rather than routing around it.

**Vocabulary** as in SPEC: `LOCKED` = Wolf-locked, must not contradict.
`PROPOSED` = design choice here, needs sim / adversarial review / Wolf lock
before it becomes a constant anywhere immutable. `OPEN` = unsolved, named
honestly.

**Locked inputs this design is built on:**

| Rule | Value |
|---|---|
| Demand = net non-recoverable ETH spent only; refunded principal 0, retroactively; downloads 0 | §5.4 `LOCKED` |
| Σ epoch rewards ≤ alpha × net fees that epoch, alpha ≤ 0.15, global cap | §5.4 `LOCKED` |
| Reserve reward draw = 0 — reserve share 0%, BountyReserve deleted from genesis; no reserve exists to fund rewards | §6.3 amended 2026-12-19 `LOCKED` |
| Rarity/usefulness-weighted verified chunks, not raw capacity | §5.7 adopted |
| Concave per identity past the 7 GiB slice tier | §5.7 adopted |
| Seat multiplier on rarity score, never on capacity; bounded | §5.2/§5.7 |
| No protocol bounty matching; no admin; L1 canonical for value | §0.1 `LOCKED` |

---

## 1. Demand proof from `Sponsored` events

Demand for artifact *A* in epoch *e*, `D(A,e)`, is a pure function of chain
logs. Any node recomputes it from genesis; indexers are a convenience,
never a source (SPEC §4). The prototype's `compute_demand` is that function
over a typed event list:

- `Sponsored(artifactId, sponsor, net, fee, manifestURI)` → demand +=
  **`fee` only**. The fee is gone forever; `net` principal is refundable
  after the 111-day lock and counts 0 whether still escrowed or already
  refunded. Counting escrowed principal would let a sponsor rent demand
  for 111 days and take the money home.
- `Refund(...)` → demand += **0**, explicitly. The event type exists in the
  prototype so a full event stream can be fed in and the zero is a rule,
  not an omission.
- Procurement ETH **actually paid away** to providers for *A* → demand +=
  amount paid. Procurement-clock spread **actually collected** → demand +=
  spread. Ceilings, acceptances, and unspent escrow are not spend and
  count 0.
- Downloads, wantlists, gossip, leaderboard position, seat purchases:
  not input types at all. There is no code path by which they can count.

**Attribution.** Epoch boundaries are Ethereum block numbers pinned in the
settlement constants (SPEC §6.2), never node clocks. An event belongs to
the epoch containing its block. A fee paid in epoch *e* is demand in *e*
even if the artifact is replicated in *e+3*; smoothing across epochs, if
wanted, is a scoring-layer choice (`PROPOSED`, sim) and must not rewrite
the underlying attribution, or recomputation forks. The prototype
enforces this in the types (gate M4): every demand event carries chain
provenance (`tx_hash`, `log_index`, `block_number`, `chain_id`) plus a
typed source binding (`source_contract`, `source_event` signature);
there is no asserted epoch field — `compute_demand`/`net_fees` derive
the epoch from `block_number` (default 50,400-block epochs from genesis
0, `PROPOSED`). Duplicate provenance dedupes (the same event fed twice
counts once); the same log with a different type/payload is a conflict
and rejects. `Sponsored` fees must satisfy the contract rule exactly,
`fee == floor((net+fee)·3/100)` — `Sponsored(net=0, fee=1 ETH)` is
refused, not counted. Procurement principal cannot be reclassified as
spread: `ProcurementSpreadEvent` binds only to the
`ProcurementSpreadCollected` source signature, `ProcurementPaidEvent`
only to `ProcurementPaid`, and a second claim on the same log
conflicts at dedupe. The registry reader (`protocol/registry.py`)
emits the same provenance and names the fields `net_principal_wei`
(refundable, demand 0) and `fee_wei` — there is no ambiguous `amount`
field to wire into demand by mistake — and drops any log whose
emitting `log.address` is not the SponsorshipVault itself, so a
lying RPC's wrong-contract log is never relabeled as vault
provenance. Both `net_fees` **and `compute_demand`** require a **mandatory**,
non-empty `allowed_source_contracts` allowlist (no default-accept;
omitting it is a `TypeError`, `None`/empty/a bare string rejects):
`net_fees` feeds the pool cap, so an invented event from an
unlisted contract must not manufacture alpha denominator, and
demand `D(A,e)` is the allocation-weight input, so an invented
procurement/sponsored event from an unlisted contract must not
manufacture demand weight either (gate G2 — the allowlist was
mandatory on the denominator path and optional on the weight path;
now both mandates are identical). The honest boundary is
unchanged: a forgery *claiming* an allowlisted contract address
still counts until the §8 contract-verification gate; the
allowlist stops unlisted-source invention and integrator
accidents, not a liar who knows the vault address.

**Demand ≠ net fees.** This distinction is load-bearing and the prototype
keeps them as separate functions:

- `D(A,e)` (allocation *weights*, per artifact) includes procurement paid
  away — a sponsor who pays providers has genuinely spent.
- `netFees(e)` (the alpha-cap *denominator*, global) is sponsorship fees +
  collected spread **only**. Procurement principal is excluded. If
  paid-away principal entered the denominator, a wash sponsor could pay
  themselves 1 ETH through procurement and manufacture 0.15 ETH of reward
  headroom against a 0.03 ETH fee — anti-wash (§5) would invert. This is
  the single easiest way to break Lane 5 in implementation, so it has a
  dedicated test (`test_net_fees_excludes_procurement_principal`).

**Double-count check.** A sponsor deposit's fee and later procurement
payment of its principal are disjoint ETH (fee skimmed at deposit,
principal paid away later), so counting both in `D` is counting total
non-recoverable spend once. What must never happen is counting the same
wei as both spread and paid-away, or counting a procurement payment that
is later refunded — the event taxonomy forces the indexer to classify each
flow exactly once, and misclassification is a bundle fraud (§7, §8).

**What "proof" means here.** Off-chain, demand proof is replay: the epoch
bundle (§7) commits to a block range, event count, and a rolling hash of
canonical event tuples; a challenger replays logs from their own node and
compares. On-chain, the settlement contract cannot read historical logs —
that is exactly the §6.7 gate (§8). Until §8's recommendation is built,
demand is *publicly recomputable and challengeable*, not *contract-
verified*, and no document may claim otherwise.

## 2. Scoring: rarity-weighted, concave, seat on rarity

Per payout identity (address), per epoch, prototype `provider_scores`:

```
rarity(provider) = Σ_slices verifiedBytes × scarcity(liveReplicas)
                             × possessionBps × serviceBps
weight(provider) = rarity(provider) × (1 − identityCostBps/10000)
                             × seatMultiplier(provider)
score(component) = concave(Σ weight over the operator component),
                   split pro-rata to its identities
                   (operator_components is MANDATORY and must cover
                   every payout identity; unattributed identities
                   share one component; proportional identity cost
                   deducted before seat/concavity)
```

Order is the design:

1. **Rarity first.** `scarcity = 1/liveReplicas` (`PROPOSED` curve):
   sole copy 1.0, 7th copy (custody threshold) ≈0.143, 500th copy 0.002
   ≈ 0. A 7 GiB slice of sole-copy ranges outscores a 70 GiB mirror of
   500-replica ranges (tested). Exact curve is sim/Wolf-lock; the shape —
   →0 as replicas saturate — is §5.7.
2. **Concavity per operator component, on the aggregate.** Linear to 7 GiB of
   rarity-weighted bytes, then `tier + excess·tier/(excess+tier)`:
   marginal rate 1 at the tier decaying to 0, asymptote 14 GiB-equivalent.
   70 GiB earns <2× the score of 7 GiB (tested). Applied to the component
   total across artifacts and payout identities, so splitting one
   disk across artifacts or payouts does not reset the tier
   (tested). Integer arithmetic only — a `log` curve
   would need a pinned fixed-point specification to stay byte-identical
   across implementations (SPEC §6.3 determinism); the rational curve is
   exactly reproducible in any language. Curve choice `PROPOSED`.
   **Identity splitting is structurally priced (gate H4, fixed).**
   Gross per-payout concavity rewards splitting: 70 GiB under one
   payout scores 14,280,766,259 gross; split as 10 payouts × 7 GiB
   it scores 75,161,927,680 — **5.26×** for identical bytes. The
   first fix, a flat per-identity cost of 6.8e9, priced only that
   measured case and failed at scale (final audit F1): against a
   saturating curve (asymptote 2·tier) a flat toll is re-bought per
   identity, so 140 GiB split 10×14 GiB netted **5.58×** and
   700 GiB split 10×70 GiB netted **9.50×** one identity — while
   the same flat toll zeroed an honest 7 GiB slice at the target
   replication of 7 (rarity ≈1 GiB). The structural fix has two
   mandatory halves. (1) **Operator-component concavity:**
   `operator_components` is a required argument covering every
   payout identity — there is no per-payout default curve to split
   into; identities the observer cannot attribute map to `None`
   and all share one unattributed component. (2) **Proportional
   identity cost:** each identity keeps
   `(10000 − identity_cost_bps)/10000` of its rarity (default cost
   1000 bps = 10%, `PROPOSED`), so the cost scales with the holding
   and any positive-rarity slice scores > 0 (7 GiB at
   `live_replicas=7` included). Proof: with rarities `r_i` summing
   to `R`, seats `s_i ≤ s_max`, cost rate `p`, each split weight
   `w_i = floor(floor(r_i(1−p))·s_i) ≤ r_i(1−p)s_max`, and floors
   are subadditive, so the component total `W = Σw_i` is at most
   the single identity's weight at seat `s_max`; concavity is
   monotone and applied **once** to `W` (pro-rata split, dust
   assigned inside the component), hence split net ≤ single net
   at **any** scale and partition — regression-tested at
   70/140/700 GiB (10× and 100× splits), 7 TiB (14×512 GiB), and
   max seat on every identity. The honest boundary: distinct
   component ids assert the observer measured distinct operators;
   an observer fooled into splitting one operator across components
   re-opens the gain exactly as fooled census diversity does —
   component derivation from observer hints is therefore part of
   the settlement derivation gate (§8), not an optional input.
   The pool caps still bound total extraction (§5) — this was
   share manipulation within the pool, not pool inflation.
3. **Seat multiplier on the rarity score, before concavity.** Bounded
   concave `1 + 0.5·s/(s+1 MNST)`, cap 1.5× (`PROPOSED` curve and cap).
   Because it multiplies rarity-weighted bytes (never raw capacity), a
   max-seat provider with zero rarity (saturated ranges, failed
   challenges) earns exactly zero (tested) — seats amplify useful work,
   they do not rent-seek on capacity. No seat = 1.0×; permissionless
   entry is not negotiable.

Possession and service factors are challenge pass rate (§5.3) and audit
factor (§5.4) in basis points, capped inputs, from public transcripts.

**Slice identity + asserted-input validation (gate H4, fixed).**
`ProviderSlice` range identity (`file_index`, `range_lo`, `range_hi`)
is **required for every slice**: unidentified slices are rejected, so
omitting identity cannot dodge the sole-copy check (the re-audit's
100-unidentified-sole-copy bypass) and identified+unidentified
double-counting is impossible by construction. Scoring rejects:
overlapping ranges for one payout+artifact+file (the same bytes
scoring twice); `verified_bytes` larger than the identified range
(and zero/over-cap verified bytes); non-int / out-of-bound
`live_replicas` (1…1,000,000) and bps factors; file/range bounds
(`file_index < 4096`, `range_hi ≤ 2^22`); and a slice whose asserted
`live_replicas` is below the number of distinct payout identities
claiming an overlapping range in the same scoring set (sole-copy
claimant bound) — N providers cannot each assert sole-copy scarcity
(`live_replicas=1`) for the same range. What validation cannot do:
see claimants omitted from the set, or bind `live_replicas` /
`verified_bytes` / `seat_multiplier_bps` to reality — they remain
caller-asserted ints. Settlement must derive slices from
(censusHash, transcriptsRoot, stake snapshot), not assertions; that
derivation is an epoch-money gate (§8), and census custody feeding it
now requires observer hints + possession transcripts (CENSUS.md H2).

## 3. Allocation under the locked caps

Prototype `allocate`, most restrictive cap wins, floor division
throughout, dust unallocated (stays in pool, never swept to an operator):

```
pool ≤ alpha × netFees(e)              alpha ≤ 0.15   LOCKED
no reserve funding                     reserve share 0%, no reserve contract (2026-12-19) LOCKED
pool ≤ escrowAvailable
pool ≤ settlement contract balance     solvency by construction
payout(p) = floor(poolCap × score(p) / Σ score)
```

Two honest prototype limits: escrow is taken as an aggregate input, where
production must enforce per-artifact escrow balances and per-job ceilings
(SPEC §6.3 caps 2) before aggregation; and `netFees(e)` is taken as an
input, where production must *prove* it — §8. The caps arithmetic itself,
including alpha > 0.15 rejection and the absence of any reserve input,
is tested.

Note the tension the caps create: alpha binds on *total* payout, so early
epochs with small fees have small pools; genesis routes fee flow to
the founder slice and LiquiditySeeder depth, with no reserve share
(ruling 2026-12-19) to top rewards up.
That is the locked design working as intended (payroll cannot outrun
proven demand), and it is why §4's floor case matters.

## 4. Claim path vs L1 gas: the floor case

Pull-claims against a Merkle root (SPEC §6.4): the contract never pushes,
one reverting receiver cannot brick an epoch. The question Lane 5 must
answer with numbers: **does the claim tx eat a 7 GiB slice peer's epoch
reward?** At the floor, yes — by an order of magnitude. Model first,
conclusion after.

**Claim gas model** (prototype `claim_gas_estimate`; component estimates,
`PROPOSED` constants to be replaced by Huff measurements pre-deployment):
21,000 intrinsic + 2,600 cold access + 2,100 cold root SLOAD + 20,000
claimed-bitmap SSTORE (worst case; amortizes across claims sharing a
256-leaf word) + 9,000 value CALL + calldata at 16/byte (proof hashes
included) + hashing/execution allowance. Total ≈ **62.4k gas at 20
leaves, 63.1k at 50, 63.8k at 111** — proof depth is logarithmic and
nearly free; the fixed floor (intrinsic + SSTORE + CALL) is the cost.
No Merkle cleverness removes it.

**Floor scenario:** every seat sponsors gross *S* in the epoch (3% fee),
pool = 0.15 × fees, split equally across as many providers as seats
(equal split is generous to the median peer; rarity weighting makes the
median smaller). Per-provider reward = 0.0045 × *S*, **independent of
seat count** — more seats with proportionally more providers does not fix
the floor; sponsor ETH per provider is the only variable.

| Seats = providers | Sponsor each | Pool (ETH) | Per provider (ETH) | Claim @5 gwei | Claim eats |
|---|---|---|---|---|---|
| 20 | 0.005 (min) | 0.00045 | 0.0000225 | 0.000312 | **1,386%** |
| 50 | 0.005 (min) | 0.001125 | 0.0000225 | 0.000315 | **1,402%** |
| 111 | 0.005 (min) | 0.0024975 | 0.0000225 | 0.000319 | **1,418%** |
| 20 | 0.1 | 0.009 | 0.00045 | 0.000312 | 69% |
| 50 | 0.1 | 0.0225 | 0.00045 | 0.000315 | 70% |
| 111 | 0.1 | 0.04995 | 0.00045 | 0.000319 | 71% |
| 20 | 1.0 | 0.09 | 0.0045 | 0.000312 | 6.9% |
| 50 | 1.0 | 0.225 | 0.0045 | 0.000315 | 7.0% |
| 111 | 1.0 | 0.4995 | 0.0045 | 0.000319 | 7.1% |

At 1 gwei the minimum-sponsorship claim still eats ~280% of reward; at
20 gwei, ~5,600%. Break-even at 5 gwei needs ≈0.071 ETH sponsored per
provider-epoch just for claim = reward, and ≈0.71 ETH per provider-epoch
for the claim to cost ≤10% of reward. Fewer providers than seats helps
linearly (111 seats feeding 20 providers at minimum sponsorship:
0.000125/provider, claim still 255%).

**Design consequences (`PROPOSED`, in priority order):**

1. **Carry-forward balances, not per-epoch claims.** Unclaimed amounts
   roll into the provider's leaf in later epoch bundles until the
   accumulated balance clears an economic threshold (e.g. ≥10× modeled
   claim cost at a pinned reference gas price). Nothing expires, nothing
   is swept; the bundle carries opening balances so the roll-up is
   recomputable and a dropped balance is a fraud proof. This preserves
   indefinite claimability (SPEC §6.4) while making the claim rational.
   Solvency: carried balances are obligations against settlement
   holdings and must be counted in cap 4 every epoch.
2. **Multi-epoch batch claim** as a complement: one tx, *k* proofs,
   shares intrinsic/cold-access. It does not share the per-epoch bitmap
   SSTORE, so it is strictly worse than carry-forward for dust, but
   useful for providers who skipped epochs with real balances.
3. **Anyone-can-claim-to-leaf-address** (already in SPEC §6.4) lets a
   relayer or the provider's next epoch identity pay gas without custody
   risk — but relayer gas is still someone's money; it does not fix the
   floor, it moves it.
4. **Not** an L2 claim path: L1-canonical value is `LOCKED`
   (ECONOMICS §10); L2 front doors may relay, they may not become the
   settlement layer to dodge this arithmetic.
5. Proposer/finalization txs are also fixed L1 costs per epoch; at the
   minimum-sponsorship floor the *entire pool* (0.00045 ETH at 20 seats)
   is ~1.4 claim txs. Epoch cadence (SPEC §6.2, 7 days `PROPOSED`) must
   lengthen or settlement must batch epochs when fees are at the floor —
   liveness delays payment, never redirects it.

## 5. Anti-wash

The wash: sponsor your own artifact, provide it yourself, harvest rewards.
With gross *G*, fee 0.03*G*, capturing the **entire** pool (sole provider,
max seat multiplier, perfect rarity — every advantage):

```
max extraction = alpha × netFees = 0.15 × 0.03G = 0.0045G
wash cost      = fee = 0.03G        (+ gas, bond capital, storage, time)
net            = −0.0255G           before gas
```

Extraction ROI is negative by construction and *scale-invariant*: seat
multiplier and identity splitting only redivide a pool whose total is
capped; neither manufactures headroom. Procurement self-dealing (pay
yourself principal) adds demand weight but zero alpha headroom (§1) —
tested. Reserve-sourced money cannot help the washer at all: no
reserve contract exists (reserve share 0%, ruling 2026-12-19), and
alpha caps total payout
anyway (§3).

Residual wash motives the math does not kill, stated plainly: external
value (leaderboard optics, seat-price speculation, off-protocol bounty
matching by third parties — banned in protocol, unpreventable outside
it), and census manipulation (fake rarity via Sybil replicas discounted
per SPEC §5.5 — if census discounting fails, a washer can aim the capped
pool at themselves more precisely, but the cap still bounds extraction
below fee cost). Anti-wash rests on the cap, not on detecting washers.
The one implementation error that breaks it is §1's denominator error;
guard it with the test, forever.

## 6. Challenge seed: prevrandao analysis

Possession challenges (SPEC §5.3) need leaf sampling unpredictable at
assignment time and unbiasable by the provider, else providers store
nothing and fetch challenged leaves on demand.

**Construction (`PROPOSED`):** slice statements for epoch *e* close at
block *H_close*. Seed material is `block.prevrandao` of a pinned future
block *H_seed > H_close*, bound per assignment:
`SHA256(domain ‖ prevrandao ‖ epochId ‖ artifactId ‖ payoutAddress)`
(prototype `challenge_seed`), sampled by hash-counter rejection sampling
(prototype `challenge_indices` — language-independent and bias-free;
`random.Random` in v0.1 `slices.py` is demo-grade and must not become the
settlement rule, since Mersenne output is not a cross-language spec).
All providers of an artifact are challenged from the same seed block,
simultaneously, with a response window in hours.

**Bias analysis, honest:**

- prevrandao is the RANDAO mix; the proposer of *H_seed* can compute
  their contribution's effect and **withhold the block to reroll** —
  one bit of bias (publish / don't) at the cost of the block reward and
  MEV. A provider who is also that proposer, or bribes them, buys a
  choice between two seeds. Value of that choice: picking the seed under
  which their stored fraction *p* passes sampling — bounded by one
  epoch's assignment reward, which at any sane scale is far below a
  block reward. The attack prices itself out until epoch rewards rival
  block rewards; revisit then.
- Grinding across many blocks is not available: *H_seed* is pinned, not
  chosen by the provider. Combining prevrandao from several spaced
  blocks raises withholding cost multiplicatively and is cheap to add
  (`OPEN` parameter); each added block delays challenge issuance.
- The seed is public once *H_seed* lands, so the response window is the
  on-demand-fetch window. Simultaneous challenges mean a fetch-cheat
  fronting many identities concentrates bandwidth on the honest copies —
  observable evidence (SPEC §5.3) — and sampling *c* leaves makes
  storing fraction *p* pass with probability ≈ *p^c*. Perfect
  proof-of-replication (sealing) remains rejected for v1 on
  home-node-exclusion grounds; residual cheat is priced by bonds and
  sampling rate, not eliminated. Stated, not solved.
- VRF/DKG/committee randomness is rejected: every variant installs a
  key-holder set, i.e. an admin with extra steps (§1.4). prevrandao is
  the only unbiasable-enough source with no operator.

## 7. Epoch bundle format

The bundle is everything needed to recompute the epoch, content-addressed
and committed on-chain at proposal (SPEC §6.5/§6.6). Canonical
deterministic CBOR (same encoding discipline as manifests, §2.1),
`bundleHash = SHA-256(canonicalBytes)`, announced on `/modelnet/1/epoch`,
stored by anyone who wants future epochs challengeable.

| Field | Contents |
|---|---|
| `version` | bundle schema version; unknown major → reject |
| `epochId`, `blockRange` | epoch and [start, end) block numbers |
| `paramsVersion` / `paramsHash` | scoring weights, curves, caps version in force |
| `inputEvents` | per contract: address, block range, event count, rolling hash of canonical event tuples (demand replay, §1) |
| `netFeesAsserted` + source | value, and whether Stage-1-counter-proven or asserted (§8) |
| `capsComputed` | alpha cap, escrow, balance, pool — each cap's arithmetic shown |
| `censusHash` | chunk census snapshot the rarity weights came from |
| `transcriptsRoot` | Merkle root over challenge/audit transcripts (or hashes + fetch pointers) |
| `stakeSnapshotBlock` | block seat multipliers were read at, + mechanism (§8) |
| `carryForward` | opening balances rolled from prior epochs (§4) |
| `payouts` | full sorted list: (payoutAddress, amountWei) |
| `payoutRoot`, `totalPayout` | must match the on-chain proposal exactly |

Data availability: a root whose bundle cannot be fetched must not
finalize (SPEC §6.6). The DA challenge game mechanism is `OPEN` — the
bundle format makes unavailability *detectable*; making it *slashable*
without an admin is unsolved and belongs to the §8 work, not hand-waved
here. Bundle archival is itself a fundable replication job; bundles are
small next to model weights.

**Payout Merkle tree** (prototype `PayoutTree`): leaves sorted by payout
address, duplicate payee rejected (double-count is fraud type (b)),
zero-amount leaves rejected (carry-forward instead), leaf binds
`(epochId, payoutAddress, amountWei)` under a domain separator so proofs
cannot replay across epochs/payees/amounts; positional RFC 6962-split
tree, same shape as chunk trees, different domain. Prototype hash is
SHA-256; the on-chain leaf is `PROPOSED` keccak256(abi.encode(...))
(SPEC §6.4) — `hashlib.sha3_256` is NIST SHA-3, not keccak, so the
prototype deliberately does not fake on-chain leaves. Tree shape and
proof format carry over; leaf hash function is pinned with the Huff
verifier and differential-tested before deployment. Forgery tests cover
amount/payee/epoch/index/proof/root tampering.

## 8. The §6.7 gate: proving netFees and stake on-chain

**The problem, restated plainly.** Cap 1 needs `netFees(e)`, which lives
in Stage 0 event logs. The settlement contract cannot read historical
logs, and Stage 0 exposes no cumulative fee view (`pendingFees()` only).
Seat multipliers need `SeatStaking` balances at a snapshot block; EVM
cannot read historical `balanceOf`. Everything else in §3's caps —
escrow and settlement balance are observable storage.
Until this is solved, alpha is enforced by honest computation + optimistic
challenge, **not** by the contract, and claiming otherwise would be the
kind of false agreement this project exists to refuse.

**Options:**

1. **Assert-and-challenge with MPT proofs.** Proposer asserts
   `netFees(e)`; a challenger disproves with Merkle-Patricia proofs
   against block headers (receipts trie for `Sponsored` logs, state trie
   for staking). Sound and admin-free. Costs: heavy Huff verifier,
   header availability beyond the `BLOCKHASH` window forces a
   permissionless header-checkpoint crank (anyone may checkpoint; a
   checkpoint is verifiable against the parent hash chain, so the crank
   is trusted for liveness only), and fraud-proof txs are large/expensive
   — challenger economics need the proposer bond to cover them.
2. **Checkpoint accumulator over Stage 0 views.** Anyone cranks a Stage 1
   contract to record `pendingFees()` deltas. **Unsound alone:** fees
   claimed between cranks reduce `pendingFees()`, so deltas undercount by
   an amount no one can bound on-chain. It produces a lower bound, not
   `netFees(e)`. Rejected as a proof; usable only as a sanity floor.
3. **Observable-bound + optimistic alpha.** Contract enforces escrow /
   balance caps; alpha is an accounting rule checked by
   challengers recomputing from logs, with fraud proof deferred to (1).
   Honest but weaker: a dishonest proposer who overstates netFees pays
   out up to the observable caps if no challenger acts in the window.
   Security = one honest challenger + bond + window (the optimistic
   shape, SPEC §6.5).
4. **ZK validity proof** over headers/logs/state (and eventually the
   whole scoring function). Cleanest end-state, heaviest lift, prover
   centralization risk while proving is expensive. Stage 2+ path.
5. **Stage-1-native fee counter (new in this design).** The Stage 1
   procurement escrow contract records its *own* cumulative fees in
   storage as they are collected. Epoch fee snapshots are then two
   storage reads of a monotonic counter — provable on-chain by
   construction, no logs, no headers. Alpha headroom is computed **only**
   from Stage-1-generated fees; Stage 0 fees still count toward demand
   *weights* off-chain (§1) but manufacture zero cap headroom until (1)
   or (4) lands. For stake: an opt-in epoch stake-lock wrapper — a
   provider locks MNST into the settlement-side wrapper for the epoch,
   making the balance observable storage with no double-count; providers
   who don't lock earn the 1.0× base. (Checkpointing `balanceOf` at
   epoch start and end and taking the min is **not** sound: the same
   stake can be moved between identities between checkpoints and counted
   twice. `SeatStaking` in genesis is custody-only: no lockup, no drip,
   no oracle, and unstake is immediate. An epoch stake-lock wrapper would
   be a separate opt-in contract; it is `OPEN` and does not exist in
   genesis.)

**Recommendation: 5 + 3 now, 1 as the fraud-proof upgrade, 4 as the
end-state.** Launch epoch settlement with alpha denominated in
Stage-1-provable fees only — a smaller pool, honestly bounded by the
contract — inside the optimistic propose/challenge/finalize shell for
scoring correctness. This unblocks Lane 5's done criterion (Sepolia
end-to-end, floor-case numbers published) without claiming a proof that
doesn't exist, and without any successor election or reserve release —
there is no reserve contract in genesis (Wolf rulings 2026-12-18/19),
so a successor state means new contracts and voluntary migration.
Then build (1) receipts/state-trie fraud proofs to unlock Stage 0 fees
into the denominator; the bundle already carries `netFeesAsserted` +
source so the transition is a params version, not a format break.

**Honest unsolved parts, not to be smoothed over:**

- DA challenge game (§7): detectable ≠ slashable, mechanism `OPEN`.
- Challenger liveness and economics: bond sizing vs fraud-proof gas,
  who watches, what if nobody does — the optimistic assumption, priced
  but not eliminated.
- Census Sybil discounting (SPEC §5.5): rarity weights are only as
  honest as the census; scoring fraud proofs cannot re-run the census
  on-chain.
- Stake-lock wrapper design (separate opt-in contract; `SeatStaking` in genesis is custody-only); seat curve/cap values.
- prevrandao bias bound (§6) holds while epoch rewards ≪ block reward;
  the crossover needs a stated trigger to revisit.
- Per-artifact escrow / per-job ceiling enforcement in allocation
  (prototype aggregates).
- Claim-gas constants are modeled, not measured; Huff claim verifier
  must be differentially tested against this prototype's tree shape.

## 9. What this lane does not claim

No rewards are live, no contract is deployed, alpha is not yet enforced
on-chain, the census does not exist, and the curves marked `PROPOSED`
(scarcity, concavity, seat) are shapes awaiting sim — not constants.
Lane 5's done criterion remains: §6.7 proof path reviewed (this document
is the review input, §8), epoch bundle settles on Sepolia end-to-end,
floor-case gas numbers published (§4, to be re-measured in Huff).
Residents before payroll: this design waits for Lanes 1–4 evidence
before any reward code ships around it.

**Prototype evidence:** `protocol/epoch.py` (demand, net-fees, scoring,
caps, payout tree, challenge sampling, gas model) +
`protocol/tests/test_epoch.py` — allocation sums/caps, wash extraction
negative, procurement self-deal cannot inflate the pool, concavity and
per-identity aggregation, rarity-beats-capacity, seat-on-rarity-never-
capacity, payout proof verify + six forgery rejections, deterministic
challenge sampling, floor-case gas sanity at 20/50/111 seats.

## 10. Real-fee wiring evidence (0.9 prep lane B, 2026-12-18)

The registry reader and the epoch prototype previously met only in
prose. `protocol/epoch_adapter.py` now converts registry records to
typed `SponsoredEvent`s (refusing ambiguous `amount`/`net`/`value`
fields, caller-pinned source allowlist mandatory, no
self-allowlisting), runs `compute_demand` / `net_fees` / `allocate`
end to end, and implements §4 carry-forward as a prototype:
opening + new payout is claimable only at >= 10x modeled claim cost,
below that it rolls forward whole; conservation is exact and alpha
binds each epoch's new pool (claimable may exceed one epoch's cap
only via opening balances already capped in their own epochs).

Measured on the real Sepolia smoke events (vault
`0xC485cF13B19eed31AA9170AAc56F4E2B794c95aD`, blocks 12346477 and
12346493, each net principal 0.0097 ETH / fee 0.0003 ETH, derived
epoch 244 at 50,400-block epochs): demand = netFees = 0.0006 ETH
(principal counts 0), alpha cap = pool = 0.00009 ETH, two equal
7 GiB providers earn 0.000045 ETH each. Modeled claim is 59,524 gas
(0.00029762 ETH at 5 gwei, ~6.6x one payout), so both balances carry;
at that fee rate a provider needs 67 such epochs to clear the
2,976,200,000,000,000 wei (10x claim) threshold. Script:
`epoch_real_fees.py` (live read with pinned block range, recorded
fixture fallback labeled); tests:
`protocol/tests/test_epoch_adapter.py` (offline, fixture-pinned).

RPC finding: open-ended historical `eth_getLogs` (fromBlock..latest)
intermittently fails on the default public RPC ("pruned history
unavailable" / dropped connection); a narrow pinned
fromBlock..toBlock range over the same blocks succeeds.
`registry.read_sponsored_events` therefore accepts `to_block`, and
epoch accounting, which always knows its block range, should pin it.
This changes nothing in §8/§9: alpha is still not contract-enforced,
no rewards are live, and carry-forward parameters (10x, reference
gas price) remain `PROPOSED`.
