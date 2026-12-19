# ModelNet Huff contracts

Toolchain: Huff Neo `hnc` 1.7.1 (rev 2fe1d0c9), EVM target `cancun` —
see TOOLCHAIN.md; install via `./setup-toolchain.sh` (idempotent, pinned
URL + sha256). Rebuild any contract with:
`hnc <Contract>.huff -b -e cancun` (creation) / `-r` (runtime).
Local recompile of SeatToken verified byte-identical 2026-12-12.
Genesis set after Wolf rulings 2026-12-18/19 is six Huff contracts
(SeatToken, FeeRouter, SeatAuction, SponsorshipEscrow,
FounderVesting, SeatStaking) plus Solidity LiquiditySeeder;
BountyReserve is deleted. Differential suite 2026-12-19: 180/180
pass (172 genesis + 8 BbsBoard prototype). Per-contract counts in
older sections below are dated lane results.

## SeatToken (MNST) — first Huff contract, 2026-12-12

Chosen first: smallest risk surface (no external calls, no ETH, fixed
supply) while proving constructor args, mappings, events, dispatcher.
FeeRouter (immutables, packing, external pushes) is next.
Authored by omp (Devin SWE-2.1) on Google Cloud Shell over 4 differential
fix rounds; lane report in REPORT.md.

- Source: `SeatToken.huff`
  sha256 `6e3609e5ec8b810f0b0211006e047549cbd01e512d9427fcc6cfa1415092d3d9`
- Creation bytecode: `SeatToken.creation.bin`, 1406 bytes
  sha256 `e5cb139c9e7edfee8c476f17a241d1ce450ad375a917a5976c41defd986881f4`
  keccak256 `0xa275e0a9cc00fa7f3566b88953c063bc349efd371cb2b3421ccdba41ac6e426d`
  (sha256 of the hex text file; keccak256 of the decoded binary bytes)
- Runtime bytecode: `SeatToken.runtime.bin`, 1028 bytes (unchanged: the
  carve lock is constructor-only)
  sha256 `d232c80fdad086b5a45eab75d6f3ee9fd7c94504887b427da3f0d06b7e523441`
  keccak256 `0x95104c65a4fa7661391201918f007bd51645d55aa33f33cbbe131e5d332950a6`
- Constructor args appended to creation code:
  `abi.encode(auction, vesting, seeder, seederCarveWad)` — carve LOCKED
  222e18 (Wolf 2026-12-12): constructor reverts (empty data) iff
  `seederCarveWad != 222e18`, exactly like the reference. Choice documented
  in the ctor header comment: spec sec.3.1 does not mandate baking, but the
  reference keeps the 4-arg constructor + equality guard, so Huff mirrors
  it with SEEDER_CARVE baked as a bytecode constant. Allocations are then
  constant: auction 742e18 / vesting 107e18 / seeder 222e18.

Differential tests vs `../ref/reference/SeatToken.sol`:
`forge test` in this directory (forge 1.10.1, solc 0.8.26) — 17/17 pass
after the carve-lock update (full huff suite 53/53 incl. FeeRouter 36/36;
fuzz op-sequences + ctor carve at 1000 runs verified 2026-12-12).
Same inputs => same success/failure, returndata, logs, balances,
allowances. Known intentional divergence: revert data (reference has
reason strings, Huff reverts empty). Allowance slot follows spec §3.1
literal formula (owner outer), differing from Solidity nested layout.

## FeeRouter — second Huff contract, 2026-12-12; genesis splits 2026-12-19

Decay split founder X% / depth (100-X)% remainder (X = 40/25/15/10/5
on constructor-pinned Dec-25 anniversary bounds, never raisable),
MDINU pick 1071 bps (10.71%) of the founder slice to `mdinuClaimable`
(slot 0x02, pull `claimMdinu()`), founder remainder pull-claimable
(`founderClaimable`, slot 0x00 low128 with `lastDistribute` above it),
depth remainder pushed to LiquiditySeeder `receive()` on every
`distribute()` crank. LiquiditySeeder pairs depth ETH with the
222-seat carve into burned LP while the carve lasts; after it is
exhausted, permissionless `buybackBurn()` swaps the pending ETH ledger
for MNST and sends it to the burn address (bounded, no admin).
Reserve share 0% and staking reward share 0%
(Wolf rulings 2026-12-18/19: no voting at all, BountyReserve deleted,
pure staking earns zero); there is no reserve/staking immutable, no
`stakingAccrued` ledger, and no hold/dust delivery path. `pendingFees`
is the internal ledger (slot 0x01, forced ETH inert until
`sweepSurplus()` joins it to the next split). Exactness:
founderGross + depth == pendingFees to the wei, depth absorbs
rounding dust. Immutables (founder/seeder/mdinuTreasury/decayBound0-3)
are bytecode constants: constructor validates the 7-word args appended
to creation code and returns MAIN ++ args224 as deployed code; runtime
loads them from the trailer via codecopy.

- Source: `FeeRouter.huff`
  sha256 `24d84e363e3b6d4b20f7c278416755f77895e0e244e7f01ca858239a41a671f1`
- Creation bytecode: `FeeRouter.creation.bin`, 1873 bytes
  sha256 `a4e94c4a338a5eb1b1e560a78e1c024631a906d7b5ca302c240887cac09df960`
  keccak256 `0xb5fc66988720061db4f7648db85a5616955d6aabed59ed015f57846a019e6764`
  (sha256 of the hex text file; keccak256 of the decoded binary bytes)
- Runtime template: `FeeRouter.runtime.bin`, 1634 bytes
  (MAIN only; deployed code = template ++ 224-byte immutable trailer = 1858 bytes. `hnc -r` refuses ctor-returns-own-bytecode, so the template is verified as the exact creation suffix)
  sha256 `6edbc1d02a637eeea802e11ccdeb5c94ae1d852d859195c44d7a286fdacd0371`
  keccak256 `0xcff3fd058144e33644eefbdd454dda5b1a897e96a4c9f7d6271469e85adb253a`
- Constructor args appended to creation code:
  `abi.encode(founder, seeder, mdinuTreasury, decayBound0..3)`
  (7 words; addresses clean+nonzero, bounds strictly ascending,
  bound0 > 0).

Differential tests vs `../ref/reference/FeeRouter.sol`:
`forge test --match-contract FeeRouterDiffTest` - 13/13 pass
(2026-12-19), incl. ctor validation (zero, dirty high bits, bound
ordering, callvalue), receive/calldata discipline, founderSharePct
boundaries, exact founder + MDINU + depth split at every decay tier
(100 ETH: 35.716 / 4.284 / 60 at X=40 through 4.4645 / 0.5355 / 95 at
X=5), forced-ETH sweep, claim ledgers, reverting targets, seeder push
rollback, reentrancy scenarios, EOA receivers, fuzz distribute. Same
inputs => same success/failure, returndata, logs, getter state, balances,
mock counters; Huff raw slots asserted against the layout above. Known
intentional divergence: revert data (reference reason strings, Huff empty).

## SeatAuction — third Huff contract, 2026-12-12; genesis splits 2026-12-19

Linear-multiplier VRGDA seat sale: integral pricing over the
piecewise-linear multiplier schedule (floor 0.1x / cap 10x, target
0.222 ETH, emission 5/day, slope 0.02, sensitivity 4e15), inventory =
token balance (742 MNST production allocation), proceeds split per
buy 35% FounderVesting / 65% remainder LiquiditySeeder (remainder
absorbs rounding dust; reserve share 0%, BountyReserve deleted;
Wolf ruling 2026-12-19), excess refunded last, strict CEI.
Storage spec §3.2 (slot 0x00 soldWad | startTime<<128; slot 0x01
totalProceeds | buyCount<<128). Immutables (seatToken/vesting/
seeder/startTime) are a 128-byte bytecode trailer, FeeRouter
convention.

- Source: `SeatAuction.huff`
  sha256 `8b64a460993bb918577bddee086b22ad995b623bc9f51ce0ed345e75d0de82f7`
- Creation bytecode: `SeatAuction.creation.bin`, 2979 bytes
  sha256 `d4c294805479f09abc8dde0f8dc7ebada894468737db043443cc6021ca81df20`
  keccak256 `0x3e58b69a7f2992a010c01dd9fb663e56a93725b137c9e648f54f222a47a93ebd`
  (sha256 of the hex text file; keccak256 of the decoded binary bytes)
- Runtime template: `SeatAuction.runtime.bin`, 2842 bytes
  (MAIN only; deployed code = template ++ 128-byte immutable trailer = 2970 bytes)
  sha256 `5be5ebebfc0b424de43f37d5ac2c079f23f00424ba0b0040ddf1e34ee3b6bca0`
  keccak256 `0xa0c373cdc8ea957c746098013550ecd6c07620a82066e4bf9085bbd2cb615e0a`
- Constructor args appended to creation code:
  `abi.encode(seatToken, vesting, seeder, startTime)`
  (4 words; addresses clean+nonzero, startTime clean uint64).

Differential tests vs `../ref/reference/SeatAuction.sol`:
`forge test --match-contract SeatAuctionDiffTest` - 13/13 pass
(2026-12-19), incl. ctor validation, spot/quote match, buy 35/65
exact split, refund and exact value, buy guards, reverting sinks,
reverting refund receiver, refund reentrancy, hostile-token matrix
(transfer/balanceOf modes, bounded returndata, custody balance-delta),
fuzz quote/buy with the 35/65-remainder split asserted to the wei
across floor/linear/cap segments. Same inputs => same success/failure,
returndata, logs, getter state, balances; Huff raw slots asserted
against §3.2 layout. Known intentional divergence: revert data
(reference reason strings, Huff empty).

## SponsorshipEscrow — fourth Huff contract, 2026-12-12

Permissionless sponsorship escrow (reference: `SponsorshipVault.sol`;
Huff deliverable named SponsorshipEscrow, ABI identical): 3% fee to
FeeRouter in the same tx, net escrowed per (sponsor, artifactId),
111-day whole-position re-lock on top-up, 0.005 ETH minimum, 500 ETH
escrow cap per vault (constructor-enforced equality with the locked
constant), withdraw-all after unlock, forced-ETH surplus sweep to
FeeRouter (event after the call; sweep has no calldata-length check
in the reference and the Huff replicates that asymmetry).
Storage spec §3.3 (slot 0x00 totalEscrow | totalFeesPaid<<128;
artifact/position nested-hash mapping slots). Immutables
(feeRouter/escrowCap) are a 64-byte bytecode trailer. Authored by
omp (Devin SWE-2.1) on Google Cloud Shell, single lane; py-evm
smoke harness 72/72 on gshell. Lane report in REPORT.md.
Local recompile verified byte-identical 2026-12-12.

- Source: `SponsorshipEscrow.huff`
  sha256 `9be8b3f4124f3c1822926ff3e23b27f6c168e8480a094b63e2ca1411404fedcb`
- Creation bytecode: `SponsorshipEscrow.creation.bin`, 1614 bytes
  sha256 `1db1a76b1ec23642aed99c1619189f6778e6a1e1098c9e3656d198141a22fc77`
  keccak256 `0x13ea55ac3f5cfdc0d3168810151c334f802faec95312234473e0a7da199b33f2`
- Runtime template: `SponsorshipEscrow.runtime.bin`, 1523 bytes
  (MAIN only; deployed = template ++ 64-byte trailer = 1587 bytes)
  sha256 `56231f33fa16b5470578e4bc72d548a06bb2bbf02f947041393ebe7ce757af1f`
  keccak256 `0xe00a66c1d6654552d85a821a7ee98bb73a2bcdaa4cab65b033a4cde680203729`
- Constructor args appended to creation code:
  `abi.encode(feeRouter, escrowCapWei)` (escrowCapWei == 500 ether).

Differential tests vs `../ref/reference/SponsorshipVault.sol`:
`forge test --match-contract SponsorshipEscrowDiffTest` — 54/54 pass
(2026-12-12), incl. canonical-calldata matrix (offset/length/dirty
padding), exact-cap fill, top-up re-lock, reentrant withdraw,
sweep asymmetry + event-after-call observer, malformed calldata,
fuzz sponsor/sequence (1000 runs verified). Full huff suite 139/139.
Known intentional divergence: revert data (reference strings, Huff
empty).

## BountyReserve: deleted from genesis, 2026-12-19

There is no BountyReserve contract. Wolf ruling 2026-12-18 removed
voting at all, and the 2026-12-19 genesis splits ruling deleted the
reserve itself: reserve share 0% of seat-sale proceeds and protocol
fees, no endowment, no stranded treasury. The former source,
bytecode, and differential test were removed with it; seat-sale
proceeds now split 35% FounderVesting / 65% remainder
LiquiditySeeder and FeeRouter depth remainder goes to
LiquiditySeeder (pairing into burned LP while the 222-seat carve
lasts, then permissionless buyback-burn after exhaustion). The genesis Huff set is the other six contracts in
this file (BbsBoard remains an undeployed prototype).

## FounderVesting — sixth Huff contract, 2026-12-13

Linear founder vesting (107 MNST + any ETH) from auction start, no
cliff, duration LOCKED calendar-exact 78,883,200s (fully vested
2029-06-25; constructor rejects any other duration word). Totals
derived (balance + released), never stored — forced ETH/token
donations vest on the same schedule (pure-sink exception, spec §3.5).
release() is permissionless, pays only the hardcoded beneficiary,
effects + Released event first, then SEAT transfer before ETH send
(BUG-9 adversary fix: ETH-first double-counted totalSeatReceived in
the beneficiary callback; seat-first reentrant release computes 0/0).
Storage spec §3.5 (slot 0x00 ethReleased | seatReleased<<128; slot
0x01 startTime uint64, written by constructor). Immutables
(beneficiary/seatToken/startTime/vestingDuration) are a 128-byte
bytecode trailer. Authored by omp (Devin SWE-2.1) on Google Cloud
Shell, single lane; one VM recycle + one silent process death
mid-lane, $HOME checkpoints survived; py-evm smoke harness caught 6
real Huff bugs pre-forge (inverted lt/gt checks, VESTED branch
condition consumption, custody underflow check, ETH-send call arg
order, pay subtraction order). Lane report in REPORT.md.
Local recompile verified byte-identical 2026-12-13.

- Source: `FounderVesting.huff`
  sha256 `4cbde0b18e704bd70c918653aab1f8dd50b87008387ccc6052e2c2b132520c1b`
- Creation bytecode: `FounderVesting.creation.bin`, 2169 bytes
  sha256 `6e8b5d03f7af148eb7d7c46490dab1cf27ac26b37a28778dbdcc61bdeb0c3044`
  keccak256 `0xab12c530adf2bef952ca68313375699e3ab62267346baa69f117f3f99c817a3d`
- Runtime template: `FounderVesting.runtime.bin`, 2043 bytes
  (MAIN only; deployed = template ++ 128-byte trailer = 2171 bytes)
  sha256 `a110039e22ab796c79de8f4d33ad2fab5fe0c7785be634b756de514522a7af81`
  keccak256 `0xfcd1ba4b1f663061142f252d869f37fbbb521bf390e46fa9f07fd512ac8ca2f5`
- Constructor args appended to creation code:
  `abi.encode(beneficiary, seatToken, startTime, vestingDurationSeconds)`
  (beneficiary/seatToken clean+nonzero, startTime clean uint64,
  vestingDurationSeconds == 78883200 exactly).

Differential tests vs `../ref/reference/FounderVesting.sol`:
`forge test --match-contract FounderVestingDiffTest` — 44/44 pass
(2026-12-13), incl. ctor matrix, vesting curve exactness
(half = 53.5/107 MNST exact), BUG-9 reentrant beneficiary, hostile
token matrix (bubble data compared), truncation-cast >2^128 path,
mul/add overflow edges, malformed calldata, raw slot assertions,
fuzz op-sequence + single-release (1000 runs verified). Full huff
suite 238/238. Known intentional divergence: revert data (reference
reason strings/panics, Huff empty), except bubbled token-callee
returndata, which matches verbatim.

## SeatStaking — hardening lane, 2026-12-13; custody-only 2026-12-19

Plain custody stake/unstake and nothing else (Wolf rulings
2026-12-18/19): locking MNST alone earns zero. There is no reward
accumulator, no drip, no claim, no ETH path, no voting, and no
BountyReserve (deleted from genesis). The contract remains only for
forum gating and future host-pay multiplier accounting (staked
balances and totalStaked snapshots); host payroll is not in genesis
and ships later after audit as its own stage. No lockup of any kind:
unstake never consults any oracle. Storage: slot 0x00 `totalStaked`
uint128; mapping `staked` at keccak256(addr, 0x01) -> uint128.
Immutables (seatToken/minStakeWad) are a 64-byte bytecode trailer:
constructor validates both words (seatToken clean-160 nonzero,
minStakeWad == 0.1e18 exact, callvalue reverts), writes no storage,
returns MAIN ++ args64.

- Source: `SeatStaking.huff`
  sha256 `531f19765a3d8910981cf12c0640c3ea8780b571e45e661c81910713a38b466b`
- Creation bytecode: `SeatStaking.creation.bin`, 1483 bytes
  sha256 `57ed499200056c432bdf94e4355dda85cc8b6755608ae8d9c3fe202b2c276901`
  keccak256 `0xb746414c6f421011736c58ca04cca27f4f42e78682c57d8e2d579d1bc0ab633e`
  (sha256 of the hex text file; keccak256 of the decoded binary bytes)
- Runtime template: `SeatStaking.runtime.bin`, 1393 bytes
  (MAIN template; deployed runtime is template ++ 64-byte args trailer = 1457 bytes; `hnc -r` cannot emit it since the constructor returns its own bytecode, so this file is the template verified as the exact creation suffix)
  sha256 `b7966c59bf4e27baff1ec4dcf5e58a6df86b1206c2f6b6b87e4635599ef93497`
  keccak256 `0x861f6eed1241c2f2be06c83c18f0449f4b75820ef6c0a2fb73a7f82febd4cbcf`
- Constructor args appended to creation code:
  `abi.encode(seatToken, minStakeWad)` — 64 bytes, minStake LOCKED
  0.1e18 (Wolf 2026-12-12): constructor reverts (empty data) unless
  exactly equal, exactly like the reference.

Differential tests vs `../ref/reference/SeatStaking.sol`:
`forge test --match-contract SeatStakingDiffTest` — 31/31 pass
(2026-12-19) — covers the 2-arg
constructor matrix, stake/unstake custody and balance-delta checks,
min-stake and uint128 edges, canonical calldata, hostile-token
matrix, fuzz op-sequences, and explicit regressions that no reward,
drip, claim, voting, or reserve surface exists. Same inputs => same
success/failure, returndata, logs, balances. Known intentional
divergence: revert data (reference has reason strings/panics, Huff
reverts empty).
