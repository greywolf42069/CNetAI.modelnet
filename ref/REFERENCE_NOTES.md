# ModelNet Reference Lane — notes + status (2026-12-12, ~02:00 CST resume)

Working dir `~/modelnet-ref`. Deliverables per `BRIEF.md`. No git push,
no external contact. Inputs in `inputs/` are authoritative data.

## Verification honesty statement (read first)

**UPDATE 2026-12-19 (genesis splits ruling; supersedes the 2026-12-18
endowment step): NO voting at all, and BountyReserve is deleted from
genesis entirely: reserve share 0%, no reserve contract, nothing
stranded. Staking reward share is 0%: SeatStaking is 2-arg
`(seatToken, minStakeWad)`, plain custody stake/unstake with no
reward accumulator, drip, claim, or ETH path; a staked seat is forum
gating plus a future host-pay multiplier (host pay is a later audited
stage, not genesis). SeatAuction proceeds split 35% FounderVesting /
65% remainder LiquiditySeeder. FeeRouter splits founder decay
40/25/15/10/5 (MDINU 10.71% of the founder slice) with the
(100 - X)% depth remainder pushed to LiquiditySeeder. Entries below
retain earlier history where dated; the wiring, constants, and design
sections are updated to the Dec 19 surface.**

**UPDATE 2026-12-12 (adversary executable lane): A131-A160 executable,
59 new tests (Attacks2 47 + Attacks2Seeder 12 mock-Uniswap), full suite
78/78 PASS. Nine reference bugs found by honest failures and fixed
(BUG-1..9, see test/Attacks2.t.sol header + CONTRACT_SPEC changelog):
seeder fake-pair brick, vesting release reentrancy double-count, dust
distribute brick, election overwrite/key collision, quote wrap,
balance-delta custody, returndata bomb, dirty-calldata lengths, decay
bounds order. A144 first-staker backlog quantified in ADVERSARY_SUITE.**

**UPDATE 2026-12-12 (Dec 12 lane): Foundry 1.10.1 installed locally
(~/workspace/tools/foundry), the then-live 8 contracts + harness COMPILE
(historical draft set; BountyReserve since deleted, genesis set is 6 Huff
+ Solidity seeder), Gate0 8/8 PASS, invariants 12/12 PASS (128k calls),
attack tests A121-A130
10/10 PASS.** Compile fixes: seeder interfaces hoisted out of contract,
duplicate interface renames, mulDiv corrupted line restored to OZ form,
FeeRouter decayBounds array-immutable -> 4 immutables. INV3/INV7 first
failures were ghost-accounting formulation bugs, not contract bugs.
MDINU treasury split integrated (10.71% of founder slice; slot 0x02 in the Dec 19 layout).
Original statement below preserved for history: Foundry was NOT
installed on the gshell box; nothing had been compiled then. Contract
correctness tonight rests on: careful spec-conformant writing, cross-file
review of constructor/API consistency (done, fixes applied), and the
pure-python executable checks below. The python checker IS run and its
output IS real (verbatim tail at bottom). Claims of "tests pass" would be
fabrication; none are made.

## Status checklist

| # | Deliverable | Status | File / lines |
|---|---|---|---|
| 1 | REFERENCE_NOTES.md (this file) | DONE | REFERENCE_NOTES.md |
| 2 | SeatAuction.sol (§4 VRGDA integral) | DONE | reference/SeatAuction.sol — 417 |
| 3 | SeatToken.sol (§3.1/§7 plain ERC-20) | DONE | reference/SeatToken.sol — 186 |
| 4 | FeeRouter.sol (§6.1 decay split) | DONE | reference/FeeRouter.sol — 212 |
| 5 | SponsorshipVault.sol (§5) | DONE | reference/SponsorshipVault.sol — 211 |
| 6 | FounderVesting.sol (§6.2) | DONE | reference/FounderVesting.sol — 163 |
| 7 | SeatStaking.sol (§3.6 custody-only, 0% staking share) | DONE | reference/SeatStaking.sol |
| 8 | BountyReserve.sol | DELETED 2026-12-19 (reserve share 0%, no voting) | — |
| 9 | LiquiditySeeder.sol (§3.8) | DONE | reference/LiquiditySeeder.sol — 400 |
| 10 | test harness (Gate0 + Invariants + Dec 19 regressions) | DONE: compiled and passing (see final test run) | test/Gate0.t.sol, test/Invariants.t.sol |
| 11 | tools/check_integral.py + run | DONE — **OVERALL: PASS**, exit 0, 268/268 checks | tools/check_integral.py — 181 |

## What the python verification actually proved

1. `tools/check_integral.py` — Fraction-exact closed form vs float
   trapezoid numerical integration over the full scenario matrix
   (T ∈ {0,10,100,1000} × 6 s0 positions × q ∈ {1e-9 … 964}): **all 268
   checks PASS**. First seat at T=0 costs exactly 1.002×p0
   (222444000000000000 wei — A036 no-genesis-discount confirmed). Full
   supply cost at T=0: 626.6154 ETH; century-drought (T=182500): floor-bound
   21.4008 ETH, matching hand calculation 964×0.222×0.1.
2. **Dimensional bug found and fixed during review** (the real catch of
   the night): `SeatAuction._costWad` originally divided the wad²-units
   integral by 1e18 only once — cost was 1e18× too high. Fixed to a
   two-step conversion `ceil(integ·P0/1e36)`, then refined to an exact
   remainder-carrying composition (see the long comment in `_costWad`).
3. Solidity-emulation cross-check (exact transcription of `_costWad`'s
   integer arithmetic — truncating signed division, ceil divisions,
   remainder carry — in python) vs Fraction-exact cost over 5000 random
   integer-wad inputs incl. century scale (T up to 200,000 seats):
   **error ∈ {0,+1} wei, never negative** (round-up doctrine holds; the
   only positive errors are the inherent 1-wei ceil quantization).
   Overflow bounds verified numerically: worst correction numerator
   ≈ 194 bits, worst conversion intermediate ≈ 131 bits — all fit int256/
   uint256 with huge margin, matching the §4.4 header analysis.
   NOTE: the emulation harness is a throwaway (not checked in); the
   durable artifact is check_integral.py. The fuzz lane should port the
   emulation into the differential test corpus.

## Cross-contract review fixes applied (post-agent integration)

- **FounderVesting had no `receive()`** — the auction pushes 35% ETH to it
  per buy; every buy would have reverted. Added `receive() external payable`
  with the §3.5 derived-totals rationale documented.
- `test/Gate0.t.sol`: vesting constructor updated to the 4-arg form
  `(beneficiary, seatToken, startTime, duration)`; A001 manual integral
  fixed to wad² dimensions (was mixing scales, and one ordering bug
  `a/2*len/W*(…)` would have truncated to 0); `staking.stakedOf` →
  `staked` in Invariants.t.sol.
- Known REMAINING test-harness gaps (documented in-file, owned by the
  fuzz lane): brittle nonce precomputation wiring in `deployAll()`;
  `BountyReserve` is deleted (no deploy step); `SeatStaking` is 2-arg
  `(seatToken, minStakeWad)` with no fee/reward wiring;
  LiquiditySeeder ctor is 5-arg
  (token, auction, factory, router, weth — extension documented in-file);
  seeder is a placeholder address in Gate0 (its tests don't touch it).

## Constructor wiring convention (as-built — authoritative for deploy scripts)

```
SeatToken(address auction, address vesting, address seeder, uint256 seederCarveWad)
SeatAuction(address seatToken, address vesting, address seeder, uint64 startTime)
SponsorshipVault(address feeRouter, uint256 escrowCapWei)
FeeRouter(address founder, address seeder, address mdinuTreasury, uint64[4] decayBounds)
FounderVesting(address beneficiary, address seatToken, uint64 startTime, uint64 vestingDurationSeconds)
SeatStaking(address seatToken, uint256 minStakeWad)
LiquiditySeeder(address seatToken, address seatAuction, address uniswapFactory, address uniswapRouter, address weth)
```
Circular deploy deps (token↔auction, auction↔seeder) must be broken with
precomputed CREATE/CREATE2 addresses in the ceremony script.

## Locked constants inventory (Wolf 2026-12-12 — constructors enforce equality)

| Item | Where | Locked value |
|---|---|---|
| Seeder carve | SeatToken ctor `seederCarveWad` == SEEDER_CARVE | 222e18 (auction inventory 742e18) |
| Vesting duration | FounderVesting ctor == VESTING_DURATION | 78,883,200 s calendar-exact (fully vested 2029-06-25) |
| Escrow cap | SponsorshipVault ctor == ESCROW_CAP | 500 ETH per vault (aggregate TVL unlimited) |
| Min stake | SeatStaking ctor == MIN_STAKE | 0.1e18 (0.1 MNST) |
| BountyReserve | Deleted from genesis; reserve share 0%, no voting at all (Wolf rulings 2026-12-18/19) | test/Successor.t.sol (absence regressions) |
| Registry | hash floor Stage 0 (spec §5.5), full registry post-launch | — |
| Founder multisig address | FeeRouter/FounderVesting ctor — pinned at deploy | 0xF00D in tests |
| Decay boundary timestamps | FeeRouter ctor `uint64[4]`, pinned at deploy | 1861380000/1955988000/2113840800/2587140000 (Dec-25 18:00 UTC anniversaries 2028/2031/2036/2051) |
| Launch timestamp | SeatAuction/FounderVesting ctor `startTime` | 1798221600 (2026-12-25 18:00 UTC / 12:00 CST) |

## Design decisions/deviations documented in code (pointers)

- LiquiditySeeder: lazy `pendingSeat` init (= balanceOf at first use) —
  sound because the carve is the only MNST ever sent there pre-seed;
  router/WETH ctor args beyond the wiring convention (UniV2 is ERC20/ERC20);
  5% deviation check applies on `addLiquidity` only while the auction has
  inventory (post-sellout the pool price IS the market); seed ratio free
  by construction (no pool exists yet) and set from the marginal price.
  After the 222-seat carve is exhausted (`pendingSeat == 0`, terminal),
  permissionless `buybackBurn()` spends only the `pendingEth` ledger
  (1% of pair WETH reserve per call, pool spot within +/-5% of
  `referencePrice`, minOut >= 95% of the in-contract reserve quote, MNST
  sent to 0x...dEaD, ledger debited before the router call). Forced ETH
  stays inert; no sweep-to-FeeRouter loop exists. While the carve lasts,
  depth ETH pairs into burned LP; after it is exhausted, depth ETH buys
  back and burns MNST. Pre-seed ETH joins `pendingEth` as before.
- FeeRouter: founder decay slice is pull-claimable (MDINU 10.71% of
  that slice likewise); the (100 - X)% depth remainder is pushed to
  LiquiditySeeder on distribute; reserve and staking shares are 0%;
  sweep = surplus joins pendingFees (it IS the router).
- FounderVesting: pure-sink balance-derived totals per §3.5 — the one
  documented exception to the no-balance accounting rule.
- SeatStaking: custody only. No reward accumulator, drip, claim, or
  ETH path; staked/totalStaked exist for forum gating and future
  host-pay multiplier snapshots. Host pay ships later after audit.
- SponsorshipVault: fee rounds DOWN, net = remainder (fee+net ≡ msg.value
  exactly); whole-position re-lock on top-up (disclosed, §5.2).

## check_integral.py output (verbatim tail; full run: 268 PASS lines, 0 FAIL)

```
PASS  T=0: full-supply cost = 626.6154 ETH (bounds [21.40, 2,140.08] ETH)
PASS  T=10: full-supply cost = 618.0551 ETH (bounds [21.40, 2,140.08] ETH)
PASS  T=100: full-supply cost = 541.0122 ETH (bounds [21.40, 2,140.08] ETH)
PASS  T=1000: full-supply cost = 37.2609 ETH (bounds [21.40, 2,140.08] ETH)

OVERALL: PASS
```
exit code 0. Run by the lane itself on this box, 2026-12-12 ~02:30 CST.

## Owed to the Dec 14–18 fuzz lane

1. Compile everything (forge install) — expect minor surface fixes; the
   wiring/values are correct, nonce precomputation in tests is brittle.
2. Port the integer-emulation harness into the differential corpus and
   pin the exact remainder-carrying conversion as the normative rounding
   spec for the Huff build (Huff must match `_costWad` bit-for-bit).
3. Huff-side: A055 malformed-calldata corpus, A057 field-isolation raw-slot
   fuzz, t=+100y invariant runs — TODO markers are in the test files.
4. Fix Gate0/Invariants constructor-call mismatches noted above when the
   real deploy script lands.
