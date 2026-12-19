# ModelNet Economics — The Symbiote Design

**Status:** Approved by Wolf, 2026-12-10; genesis splits amended by Wolf
rulings 2026-12-18 (no voting at all) and 2026-12-19 (reserve share 0%,
staking reward share 0%, depth remainder to LiquiditySeeder). Living
design document; where older text conflicts with those rulings, the
rulings and the deployed bytecode constants govern.
**Companion to:** README.md (founding thesis). This document answers the
question the thesis leaves open: who funds the epoch reward budget?

## 1. The core realization

Downloads fund nothing. Model files are free everywhere — Hugging Face,
magnets, mirrors. Nobody pays for bytes they can get free.

What people *do* pay for, in every grey market that has ever existed:

1. **Scarcity** — a limited asset other people want.
2. **Attention** — moving their thing up the board.
3. **Panic** — the moment their access is about to disappear.
4. **Speculation** — exposure to a narrative before it prices in.

ModelNet is funded by all four, in that order. Replication is what the
money *buys*; it is not what the money *comes from*.

## 2. Symbiote, not competitor

ModelNet does not replace any incumbent. It feeds on hosts and gives back
the one thing none of them provide — guaranteed persistence:

| Host | What ModelNet takes | What it gives back |
|---|---|---|
| Hugging Face / model hubs | Catalog, metadata, provenance seed | Persistence beyond any single platform's policy |
| libp2p / BitTorrent | Transport, peer discovery, chunk transfer | Economic reason for peers to stay online |
| Ethereum | Settlement, escrow, wei accounting | A real application demanding blockspace |
| Existing AMMs (Uniswap et al.) | Liquidity, price discovery | Volume, fees, a new asset class to trade |

A competitor has to win. A symbiote only needs the host alive.

## 3. The four funding engines

### 3.1 Genesis Replicator seats — speculators fund development

A fixed supply of transferable seats. Each seat carries:

- Forum gating when staked (SeatStaking records staked balances only).
- A future host-pay multiplier on seeding work (Stage 1, audited,
  not in genesis): hosts are paid for seeding, and a staked seat
  multiplies that pay. Pure staking by itself earns zero: there is
  no staking fee share, no drip, and no ETH distribution to seat
  holders in genesis.
- Priority in replication-job allocation (Stage 1 design, not in genesis).

Seats are sold by **VRGDA** (variable-rate gradual Dutch auction) on a
target emission schedule (5/day until supply exhausts):

- Price decays continuously while unsold.
- Every purchase pushes the price up along the curve.
- Ahead of schedule = expensive. Behind schedule = cheap. The market
  paces itself; there is no presale, no allocation list, no launch sniping.

This is a perpetual reverse Dutch auction for transferable citizenship.
Early believers fund the build because the seat is a tradeable asset,
not a donation.

**Seat-sale proceeds split (immutable constants):**

| Destination | Share | Mechanics |
|---|---|---|
| Founder / development | 35% | To FounderVesting, 30-month linear time-vesting, no discretionary release |
| LiquiditySeeder | 65% remainder | Remainder after the founder slice (absorbs rounding dust); pairs with the 222-seat carve into the ETH/seat pool, LP tokens burned; after the carve is exhausted, buyback-burns MNST |
| Bounty reserve | 0% | Deleted from genesis (Wolf ruling 2026-12-19). No reserve contract exists, so no reserve funds can strand |

**Depth mechanism.** Seat-sale proceeds (65% remainder) and protocol-fee
depth shares ((100 - X)% remainder) both flow to LiquiditySeeder via its
pendingEth ledger. While the 222-seat carve lasts, they pair with it into
burned LP through seed() and addLiquidity(). After the carve is exhausted
(pendingSeat == 0, terminal), those incoming ETH buy back and burn MNST
instead of pairing into LP. buybackBurn() is permissionless, spends at
most 1% of the pair WETH reserve per call, requires the pool spot to sit
within +/-5% of referencePrice, sets minOut at 95% of the in-contract
reserve quote, debits only the pendingEth ledger before the swap, sends
the bought MNST to 0x...dEaD, and reverts cleanly when unseeded, while
pendingSeat > 0, when the pendingEth ledger is empty, or when the pool
is missing, empty, or outside the band. Forced ETH is inert. Founder no
longer skims swept residue (the 35% founder seat-sale share and the fee
decay schedule are unchanged).

**Founder seat allocation:** 10% of seat supply, vested on the same
30-month linear schedule. Skin in the game, visible on-chain, no dump.

### 3.2 Sponsorship vaults — attention funds replication

Every artifact can have a sponsorship vault. Depositing ETH to pin a model
is simultaneously:

- A replication bounty (the money pays providers),
- A demand signal (the model rises on the public *most-endangered* leaderboard),
- A signal (the deposit is public; communities rally around it).

People pay to move their model up the board the same way they pay to move
a ticker. The deposit is the marketing. The leaderboard is the attention
surface, and it works before the P2P layer exists. Stage 0 holds the
escrow only; provider payouts and host seeding pay are audited Stage 1
stages, not genesis.

### 3.3 Censorship insurance — panic pays the premium

The highest-margin product. A publisher or community pays a recurring
premium into an artifact vault. If the model is delisted, region-locked,
or identity-gated on its home platform, the vault pays out automatically
to providers who spin up verified replicas.

When a takedown actually happens, retrieval enters **surge pricing**:
demand is inelastic, the artifact is scarce, and nobody negotiates the fee.
Extraction happens at the moment of maximum desperation — the oldest rule
in grey markets.

### 3.4 AMM fee flywheel — traders fund it forever

Seat shares trade in an ETH/seat AMM pool. Protocol fee flow splits
between the decaying founder slice and LiquiditySeeder market depth;
sponsorship escrow funds replication bounties. Bounties replicate more
models. More models, more attention, more volume, more fees.

The flywheel runs on other people's speculation, not on emissions. There
is no proprietary token: the seat is transferable citizenship, protocol
fees split between hardcoded founder decay and LiquiditySeeder market
depth, and all accounting is in wei, per the founding thesis.

## 4. Two clocks, and we sit in the middle

- **Selling seats:** Dutch clock. Price descends until a buyer takes it.
- **Buying replication:** ascending procurement clock. A replication job
  opens at a near-zero bounty and rises until a provider accepts. The
  cheapest willing provider reveals themselves; the protocol never
  overpays for storage.

The spread between what sponsors/insurance vaults deposit and what the
procurement clock actually pays providers is protocol revenue. Two clocks,
spread captured on both sides. This is market making, applied to model
persistence.

## 5. Demand signal = ETH spent

The thesis's reward formula uses demand `D_i`. Downloads are free to fake;
wash demand would farm scarcity rewards. So:

**`D_i` counts only paid demand** — sponsorship deposits, insurance
premiums, paid priority retrievals, and seat-market activity attributable
to the artifact.

Faking demand now costs real ETH, and the fees on that ETH split
between the founder slice and market depth (LiquiditySeeder). The
attack funds the defense. Hypothesis H7 (Sybils cannot
cheaply extract rewards) becomes an accounting identity instead of a hope:
extracting X in rewards requires spending a comparable amount into the
system first.

## 6. Founder economics — baked in, not bolted on

Profit for the builders is a protocol constant, not a governance decision
and not something a future committee can vote away:

**All protocol fees split immutably (FeeRouter, Wolf rulings
2026-12-18/19):**

| Recipient | Share of protocol fees |
|---|---|
| Founder fee address (hardcoded at deploy) | X%, decaying 40 / 25 / 15 / 10 / 5 on pinned Dec-25 anniversary bounds, never raisable. 10.71% of this founder slice is diverted at source to the MDINU treasury accumulator; the founder keeps the rest |
| LiquiditySeeder (market depth) | (100 - X)% remainder, pushed on every distribute crank; pairs into burned LP while the seat carve lasts, then buyback-burns MNST |
| Bounty reserve | 0% - BountyReserve is deleted from genesis; there is no reserve contract, so no reserve funds can strand |
| Seat holders / staking | 0% - pure staking earns zero. A staked seat is forum gating plus a future multiplier on host seeding pay (Stage 1, audited, not genesis) |

**No voting at all (Wolf ruling 2026-12-18).** There is no successor
election, quorum, proposal bond, timelock, vote-lock, or treasury
release path anywhere in genesis, because there is no treasury to
capture: every wei of fee flow is split at source between the founder
slice and market depth. A successor state, if ever needed, means new
immutable contracts and voluntary citizen migration.

**Fee surfaces:**

| Surface | Fee |
|---|---|
| AMM swap fee skim | None Stage 0 (vanilla Uniswap V2, no skim); later-stage design only |
| Sponsorship deposit | **3%** (Stage 0, locked — `FEE_NUMERATOR = 3`, 111-day lock, 0.005 ETH min) |
| Insurance premium | 10% (Stage 2 design, not in Stage 0 code) |
| Procurement-clock spread | Protocol keeps the spread (see §4) |
| Surge retrieval | 10% of surge price (Stage 2 design, not in Stage 0 code) |

Reconciled 2026-12-16 against contracts/constants: the sponsorship
fee is 3%, not the 5% in earlier drafts of this table. The 3% fee
is a coupled invariant with reward alpha ≤ 0.15.

Plus the 35% vested development allocation and 10% vested founder seats
from §3.1. The founder gets paid when the network gets used, in ETH,
forever, with no admin key required to collect and no way for anyone —
including the founder — to change the split.

## 7. Immutability as the moat

Every contract is deployed ownerless:

- **No admin key.** No pause, no upgrade proxy, no parameter setters.
- **Constants, not config.** Fee splits, vesting schedules, auction curve,
  and the founder fee address are compile-time constants.
- **Liquidity burned.** The seeded AMM LP tokens are destroyed at launch;
  the pool can never be rugged by anyone, including us.
- **Permissionless frontends.** Anyone can run an indexer, leaderboard,
  or gateway. The protocol is the contracts plus the gossip network;
  every interface is replaceable.
- **Automatic safety, not discretionary safety.** Because there is no
  god-mode rescue, solvency must be mathematical: per-epoch bounty caps
  bounded by escrow balance (there is no reserve contract in genesis),
  insurance payouts bounded by vault balance, procurement clock ceiling
  bounded by the sponsoring deposit. The system
  cannot promise more than it holds — the same solvency-governor principle
  as the ONION design.

Immutability costs more effort up front: the math has to be right before
deployment, because there is no patch. That cost is the moat. A mutable
competitor can be pressured, captured, or shut down. An immutable one
just runs.

**Staged deployment to manage the no-patch risk:**

1. **Stage 0 — Auction + escrow only.** VRGDA seat sale, sponsorship
   vaults, leaderboard. Small surface, heavily tested, caps on total
   value. Proves demand with money, not tweets.
2. **Stage 1 — Procurement clock.** Replication jobs, provider bonds,
   Merkle possession challenges. Procurement escrow pays providers; the
   host seeding pay ships here as its own audited stage (not genesis);
   there is no reserve to release (reserve share 0%, ruling 2026-12-19).
3. **Stage 2 — Insurance vaults + surge retrieval.** Only once
   replication is provably real.
4. **Stage 3 — Full fee flywheel.** AMM skim routing under the same
   founder-decay / depth-remainder split; still no reserve share and
   no staking distribution.

Each stage is a separate immutable deployment. Later stages read earlier
ones; nothing is ever upgraded in place. A bug in a later stage cannot
touch funds locked in an earlier one.

## 8. What this changes in the thesis

- §6 reward formula: `D_i` redefined as paid demand (§5 above).
- §8 ETH-native economics: funding sources are now concrete — seat
  auction, sponsorship, insurance, AMM fees — instead of a list of
  possibilities.
- §11 roadmap: Phase 0 simulation must now include the seat auction curve,
  wash-demand cost analysis, and insurance-vault solvency under correlated
  takedowns (many models delisted at once is the stress case).
- New hypothesis **H9:** Speculative seat demand can fund development and
  initial market depth (65% remainder to LiquiditySeeder; pairs into burned
  LP while the 222-seat carve lasts, then buyback-burns MNST) without a
  proprietary token or external capital.
- New hypothesis **H10:** Censorship-insurance premiums are a sustainable
  revenue surface — communities will pay recurring ETH to guarantee
  persistence of models they depend on.

## 9. Open parameters for Wolf

1. ~~Seat supply and emission rate~~ - **Decided 2026-12-10/12:** 1,071 seats at 5/day (VRGDA target anchor 0.222 ETH).
2. ~~Founder fee share~~ — **Decided 2026-12-19:** founder decay
   40/25/15/10/5 with the (100 - X)% remainder to LiquiditySeeder depth;
   reserve share 0% and staking reward share 0%.
3. ~~Vesting length for founder allocation/seats~~: **Decided 2026-12-12, 30-month calendar-exact linear vest** (78,883,200 s).
4. ~~L1 vs L2~~ — **Decided 2026-12-10: Ethereum L1 is canonical for
   everything value-bearing** (seat auction, vaults, insurance, fee
   routing, AMM). Rationale in §10.

## 10. L1 canonical, Huff-first (decided 2026-12-10)

Ethereum L1 is the settlement layer for everything that holds or moves
value. No L2 dependency. Reasons:

1. **Immutability is the product.** An L2 contract inherits a sequencer,
   a bridge, an upgrade council, and an escape-hatch delay. Every one of
   those is a party that can be pressured — exactly what §7 exists to
   eliminate. "Immutable" on an L2 is a weaker claim, and the claim is
   the moat.
2. **Huff makes L1 cheap where it matters.** The hot paths — VRGDA price
   computation, fee-split routing, procurement-clock acceptance,
   possession-challenge verification — are arithmetic and dispatch, not
   storage. Written in Huff they are tiny bytecode: cheap to deploy,
   minimal execution gas per call. Solidity-compiled equivalents carry
   dispatcher and safety-check overhead on every interaction, forever.
   On an immutable contract, that overhead is permanent; Huff removes it
   permanently.
3. **Liquidity lives on L1.** The ETH/seat AMM needs the deepest pool and
   the most composability (lending against seats, LP strategies, index
   inclusion). That gravity is on mainnet.
4. **Credibility of the auction.** A perpetual auction asking strangers
   to fund development must be beyond reproach. L1 + verified Huff
   bytecode + burned LP is the strongest possible signal.

**The honest limit:** Huff optimizes execution and deployment. It does
not make storage writes or calldata cheap, and it does not repeal L1
base-fee congestion. So the architecture keeps storage-heavy work off
the hot path by design:

- Per-provider accounting, per-chunk receipts, and epoch reward
  calculation happen **off-chain**, settled on L1 against a Merkle root
  per epoch (already the thesis design, §5.6/§8 of README).
- On-chain state is minimal: seat ownership, vault balances, clock
  state, epoch roots, fee accumulators. Packed storage, few slots,
  written rarely.
- Small sponsorship deposits are the one place L1 gas can bite; mitigate
  with a minimum deposit and batched leaderboard updates. The
  leaderboard is an indexer concern, not a contract concern.
- L2s remain welcome as **permissionless front doors** — anyone can
  deploy an L2 intake contract that batches deposits and bridges to the
  canonical L1 vaults. The protocol never depends on them; they compete
  to serve it. Symbiote logic applied to chains themselves.

Net: L1 for money, Huff for the hot paths, off-chain for accounting,
L2s as optional parasites. Ethereum is cheap to operate when the
contracts are written like they have to live forever — because these do.

## 11. Build lane

- **No GPT lane on this project.** Development runs through omp with
  Devin SWE-2.1 as both driver and advisor (four-eyes loop: Wolf
  decides, Lotus drives, agent builds, advisor watches).
- Huff-first for value-bearing contracts, consistent with SolverNet's
  ADR-0005 discipline: opcode-level auditability, no storage/log/external
  opcodes beyond what the design explicitly requires.
- Phase 0 economic simulation precedes contract work, per README §11.
