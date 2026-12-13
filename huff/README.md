# ModelNet Huff contracts

Toolchain: Huff Neo `hnc` 1.7.1 (rev 2fe1d0c9), EVM target `cancun` —
see TOOLCHAIN.md; install via `./setup-toolchain.sh` (idempotent, pinned
URL + sha256). Rebuild any contract with:
`hnc <Contract>.huff -b -e cancun` (creation) / `-r` (runtime).
Local recompile of SeatToken verified byte-identical 2026-12-12.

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

## FeeRouter — second Huff contract, 2026-12-12

Decay split X/(80-X)/20 (X = 40/25/15/10/5 on constructor-pinned
anniversary bounds), MDINU pick 1071 bps of the founder slice to
`mdinuClaimable` (slot 0x03, pull `claimMdinu()`), founder pull-claim,
reserve/staking pushed, staking held in `stakingAccrued` when no
stakers or dust (< 2,592,000 wei), `pendingFees` internal ledger
(slot 0x02, forced ETH inert until `sweepSurplus()`). Storage layout
spec §3.4 (slot 0x00 founderClaimable; 0x01 stakingAccrued |
lastDistribute<<128; 0x02 pendingFees; 0x03 mdinuClaimable) —
note Solidity reference packs differently ("Solidity approximates").
Immutables (founder/reserve/staking/mdinuTreasury/decayBound0-3) are
bytecode constants: constructor validates the 8-word args appended to
creation code and returns MAIN ++ args256 as deployed code; runtime
loads them from the trailer via codecopy. Authored by omp (Devin
SWE-2.1) on Google Cloud Shell over 3 briefs (implement, differential
tests, 2 fix rounds); lane report in REPORT.md.
Local recompile verified byte-identical 2026-12-12.

- Source: `FeeRouter.huff`
  sha256 `49c81548acc7adc02716fd04b6b3f6c564fe74dfce89d966e7322ed8ec2bdf28`
- Creation bytecode: `FeeRouter.creation.bin`, 2374 bytes
  sha256 `c436aa1571891f2afa7d63526eda637ee3efb5a8ab7ec3ebe4a813b2802271f0`
  keccak256 `0x4a6e123fb85b57bf626efc55005e615fb37dfb8a2064d7c87c712ec138515546`
- Runtime template: `FeeRouter.runtime.bin`, 2110 bytes (MAIN only;
  deployed code = template ++ 256-byte immutable trailer = 2366 bytes.
  `hnc -r` refuses ctor-returns-own-bytecode, so the template was
  compiled from a ctor-stripped copy and verified as creation suffix.)
  sha256 `751d4225814435dead29473179b655ca1d3d95950b024518b972d694845b6ff1`
  keccak256 `0x984a3909cf119ae594cf71f3d54b20a5aaf5e46b86f6500ef8fc32394201e4a8`
- Constructor args appended to creation code:
  `abi.encode(founder, reserve, staking, mdinuTreasury, decayBound0..3)`
  (8 words; bounds strictly ascending, bound0 > 0).

Differential tests vs `../ref/reference/FeeRouter.sol`:
`forge test --match-contract FeeRouterDiffTest` — 36/36 pass
(2026-12-12), incl. exact split at every decay tier (100 ETH:
35.716/4.284/40/20 at X=40 … 4.4645/0.5355/75/20 at X=5),
hold/redeliver, dust boundary, claims, forced-ETH sweep, push-failure
rollback, EOA siblings, 6 reentrancy scenarios, malformed calldata,
uint128 truncation/overflow edges, fuzz split+sequence (1000 runs
verified). Same inputs => same success/failure, returndata, logs,
getter state, balances, mock counters; Huff raw slots asserted
against §3.4 layout. Known intentional divergence: revert data
(reference reason strings/panics, Huff empty — except totalStaked /
notifyReward failures, which bubble returndata like the reference).

## SeatAuction — third Huff contract, 2026-12-12

Linear-multiplier VRGDA seat sale: integral pricing over the
piecewise-linear multiplier schedule (floor 0.1x / cap 10x, target
0.222 ETH, emission 5/day, slope 0.02, sensitivity 4e15), inventory =
token balance (742 MNST production allocation), proceeds split
35/35/30-remainder per buy, excess refunded last, strict CEI.
Storage spec §3.2 (slot 0x00 soldWad | startTime<<128; slot 0x01
totalProceeds | buyCount<<128). Immutables (seatToken/vesting/
reserve/seeder/startTime) are a 160-byte bytecode trailer, FeeRouter
convention. Authored by omp (Devin SWE-2.1) on Google Cloud Shell;
two VM recycles mid-lane, state checkpointed in $HOME; fix rounds
driven by forge differential traces (stack-underflow class bugs in
the buy interaction phase). Lane report in REPORT.md.
Local recompile verified byte-identical 2026-12-12.

- Source: `SeatAuction.huff`
  sha256 `e4c98484063045d5740875b5db5f2f575dac4d1cf42e189c03f359afb2fb78ae`
- Creation bytecode: `SeatAuction.creation.bin`, 3120 bytes
  sha256 `52ccce8a6af3e80c0186168e62afdf3abf3be7461b5ab127e18dea55470d5fd1`
  keccak256 `0x8ccbd1e7d8d15914af7b3d45f5411f2974db37c99a6594e131ed7866f89b4c9b`
- Runtime template: `SeatAuction.runtime.bin`, 2961 bytes (MAIN only;
  deployed code = template ++ 160-byte immutable trailer = 3121 bytes)
  sha256 `36fb2e2274a88881736aa7c8d93d50d4a83bb873bc468c846d55482e26a379bf`
  keccak256 `0x8823fc67b2a7b43a4258e2bdc2a9edc468ec4b7757d9a7ba2c56d995c37b94eb`
- Constructor args appended to creation code:
  `abi.encode(seatToken, vesting, reserve, seeder, startTime)`
  (5 words; addresses clean+nonzero, startTime clean uint64).

Differential tests vs `../ref/reference/SeatAuction.sol`:
`forge test --match-contract SeatAuctionDiffTest` — 32/32 pass
(2026-12-12), incl. quote/spot tables across floor/linear/cap
segments, domain edges, buy exact/overpay/dust/drain, hostile-token
matrix (bounded returndata, custody balance-delta), sink failures,
reentrancy, real-SeatToken end-to-end, fuzz quote/buy/sequence
(1000 runs verified). Full huff suite 85/85. Same inputs => same
success/failure, returndata, logs, getter state, balances; Huff raw
slots asserted against §3.2 layout. Known intentional divergence:
revert data (reference reason strings, Huff empty).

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

## BountyReserve — fifth Huff contract, 2026-12-12

ETH bounty reserve with successor mechanism (spec §3.7, locked
constants): receive() ledger, surplus sweep to FeeRouter, successor
election — propose snapshots totalStaked (election cannot be
overwritten until 14d vote + 14d finalize windows expire), vote
weight = staked at vote (one vote per election), finalize in
[voteStart+14d, +28d) with effectiveTally = sum of
min(cast, staked-at-finalize) >= ceil(20% of snapshot), 90-day
timelock, then successor release capped at 2% of window-start
balance per rolling 30d window. High-level staking calls replicate
Solidity semantics: extcodesize==0 reverts, callee revert data
bubbled verbatim, short/dirty uint128 returns revert, extra
returndata ignored (bounded one-word copy except the bubble path).
Storage §3.7 slots 0x00-0x07 as specified. Immutables
(seatStaking/feeRouter) are a 64-byte bytecode trailer. Authored by
omp (Devin SWE-2.1) on Google Cloud Shell, single lane; py-evm
smoke harness 88/88 on gshell. Lane report in REPORT.md.
Local recompile verified byte-identical 2026-12-12.

- Source: `BountyReserve.huff`
  sha256 `6f8788394aca18cb69022fd28c5589f832438ce6f318e608a659331aa9bde310`
- Creation bytecode: `BountyReserve.creation.bin`, 3075 bytes
  sha256 `19fb4ca4d97be2cb1a477d2d4de16252a764d1a8a38daf10b4ef5b891382a05c`
  keccak256 `0x8eeab782abeffff483f50fadab8731240355baf23d2cad76ff7bd34e65efcf83`
- Runtime template: `BountyReserve.runtime.bin`, 2988 bytes
  (MAIN only; deployed = template ++ 64-byte trailer = 3052 bytes)
  sha256 `e88b595cb08f4d79be808c1f890f2e875ce43f8cab6cca2889e770fce2b9cc59`
  keccak256 `0xd1b4411309c30d526a3dd705de6a328149852c3dbcddedbbc153f7d076ac2b76`
- Constructor args appended to creation code:
  `abi.encode(seatStaking, feeRouter)` (clean + nonzero).

Differential tests vs `../ref/reference/BountyReserve.sol`:
`forge test --match-contract BountyReserveDiffTest` — 55/55 pass
(2026-12-12), incl. election happy path, quorum exact/-1wei,
ghost/partial-unstake/restake tally semantics, snapshot denominator,
replacement election, window boundary + mid-window inflow, hostile
staking matrix (bubble data compared), reentrant release bounded by
cap, raw slot 0-7 packing assertions, fuzz election/sequence
(1000 runs verified). Full huff suite 194/194. Known intentional
divergence: revert data (reference reason strings, Huff empty),
except bubbled staking-callee returndata, which matches verbatim.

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
