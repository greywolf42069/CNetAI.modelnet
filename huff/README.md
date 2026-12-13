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

## BountyReserve — fifth Huff contract, 2026-12-12; SR-1..4 hardening 2026-12-13

ETH bounty reserve with successor mechanism (spec §3.7/§6.3):
receive() ledger, surplus sweep to FeeRouter, successor election.
HARDENED 2026-12-13 (SECURITY_REVIEW_DEC13 SR-1..4, reference
5877b5f): proposeSuccessor is payable with an escalating bond
(>= currentBond(): base 0.222 ETH doubling per consecutive
sub-quorum failure, cap 16x, excess refundable via pull claimBond,
trunc128 excess cast replicated) and auto-settles an expired prior
election in-call (sub-quorum dies at vote-window end, bond slashed
to reserve; quorum-met unfinalized bond refundable);
settleExpiredElection() crank; quorum = max(ceil(20% of snapshot),
53.55e18 floor); voteSuccessor writes voteLock packed
amount|unlock (max-merge, unlock = voteStart+28d, enforced by
SeatStaking via lockedWeight) — NO voters array, tally exact,
effectiveTally/finalize make no staking calls; finalize in
[voteStart+14d, +28d), bond refundable, failedElections reset;
sweepSurplus excludes bond + pending-refund obligations; 90-day
timelock, successor release capped at 2% of window-start balance
per rolling 30d window. Events incl. BondSlashed/BondRefundable/
BondClaimed. High-level staking calls (propose totalStaked, vote
staked) replicate Solidity semantics: extcodesize==0 reverts,
callee revert data bubbled verbatim, short/dirty uint128 returns
revert, extra returndata ignored. Storage §3.7 slots 0x00-0x08,
voted base 0x05, bondRefunds base 0x09, voteLock base 0x0A.
Immutables (seatStaking/feeRouter) are a 64-byte bytecode trailer.
Hardening authored by omp (Devin SWE-2.1) on Google Cloud Shell,
single lane; py-evm smoke harness 73/73 on gshell. Lane report in
REPORT.md. Local recompile verified byte-identical 2026-12-13.

- Source: `BountyReserve.huff`
  sha256 `8ba721d4398affb2e97be54ab08ca89be3faeeb8cdd79ce0069c7df12a02cb6b`
- Creation bytecode: `BountyReserve.creation.bin`, 4731 bytes
  sha256 `5bf36c6cf4594afc49610d99edaa5ee297a4bd5478a2c27a80ae61ae4f9875f1`
  keccak256 `0x28c1beecd9b5c56ae3233155ad2c8f5eccac17e39660f81af34e70c16221fc3e`
- Runtime template: `BountyReserve.runtime.bin`, 4644 bytes
  (MAIN only; deployed = template ++ 64-byte trailer = 4708 bytes)
  sha256 `40fc0369fbb391bb1e409a0f042d0ef98afd954d80529cc7fdfccd7b64fbcba8`
  keccak256 `0xec6d6c4cba310b3615dd35a406e0014d570922f93fb5437458b2b5767293b007`
- Constructor args appended to creation code:
  `abi.encode(seatStaking, feeRouter)` (clean + nonzero).

Differential tests vs `../ref/reference/BountyReserve.sol`:
`forge test --match-contract BountyReserveDiffTest` — 77/77 pass
(2026-12-13), incl. pct/floor quorum exact and -1wei, dust-snapshot
rescue, bond gates/excess/trunc128 cast, escalation ladder to 16x
cap + finalize reset, auto-settle displacement (slash + in-call
doubled bond; quorum-met refundable at 28d), settle guards,
claimBond reverting/reentrant proposer, vote-lock max-merge +
expiry reset + unstake-lock simulation via mock staking
(lockedWeight-enforcing unstake), exact tally under post-vote
stake moves, sweep obligations exact-to-the-wei, hostile staking
matrix (bubble data compared; finalize/effectiveTally now succeed
under hostile modes — no staking calls), voters selector removed,
raw slot 0x00-0x08 + mapping-slot packing assertions, fuzz
election/sequence (1000 runs verified). Known intentional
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

## SeatStaking — hardening lane, 2026-12-13

Synthetix reward-per-token accumulator with a 30-day ETH drip (§3.6/§9.7),
hardened 2026-12-13: vote-lock unstake (SR-1) via BountyReserve
`lockedWeight`, drip pause while empty (SR-5), slot 0x06
`totalNotified | totalClaimed<<128` sweep ledger + `sweepSurplus()` to
feeRouter. Immutables (seatToken/feeRouter/minStakeWad/bountyReserve) are a
128-byte bytecode trailer: constructor validates all four words (addresses
clean-160 nonzero, minStakeWad == 0.1e18 exact, callvalue reverts), writes
no storage, returns MAIN ++ args128; circular sibling address resolved at
deploy by CREATE nonce-map prediction. Authored by omp (Devin SWE-2.1);
lane report in REPORT-omp.md.

- Source: `SeatStaking.huff`
  sha256 `6332dcfa79b98cd5fe51589858df77ccb95a412b9b092b541ab5f63fbca0524e`
- Creation bytecode: `SeatStaking.creation.bin`, 6287 bytes
  sha256 `93eb01ddf293eb6ee6202c4d98705ee092bfe530b5c9962aae5afcdd42a2571c`
  keccak256 `0x22ecb8895cd8b513c8d39e9381b0fdc7e65cb926b71c400e2a1c10fd267d9614`
  (sha256 of the hex text file; keccak256 of the decoded binary bytes)
- Runtime bytecode: `SeatStaking.runtime.bin`, 6153 bytes — MAIN template
  (deployed runtime is template ++ 128-byte args trailer; `hnc -r` cannot
  emit it since the constructor returns its own bytecode, so this file is
  the template compiled from a ctor-stripped copy — it is embedded verbatim
  in the creation code at byte offset 134)
  sha256 `61d097b5ce3719adf8dd965a6f75e87cfaecc413fc04b9c84ed89088a8ade796`
  keccak256 `0xc6d0be3c540776a6cf8acd380f05544a23c3019548a3a92329a9fd3bcf29c45e`
- Constructor args appended to creation code:
  `abi.encode(seatToken, feeRouter, minStakeWad, bountyReserve)` — 128
  bytes, minStake LOCKED 0.1e18 (Wolf 2026-12-12): constructor reverts
  (empty data) unless exactly equal, exactly like the reference.

Differential tests vs `../ref/reference/SeatStaking.sol`:
`forge test` — orchestrator-run locally 2026-12-13: **66/66 pass**,
both fuzz suites (op-sequence + single-cycle-exact) at 1000 runs.
Coverage includes the 4-arg constructor matrix, vote-lock (locked /
exact-boundary / excess / unlock timing / check-before-settle, hostile
reserve bubble/short/extra/EOA), drip-pause periodFinish shift and
roll-forward, sweep ledger + sweepSurplus (reverting + reentrant
feeRouter), and the Huff+Huff circular nonce-map integration with
BountyReserve (propose/vote/finalize, lock to voteStart+28d). Local hnc
recompile of creation bytecode verified byte-identical 2026-12-13;
runtime template embedded verbatim in creation at byte offset 134
(6287 = 134 + 6153). py-evm smoke harness 81/81. Same inputs => same
success/failure, returndata, logs, balances. Known intentional
divergence: revert data (reference has reason strings/panics, Huff
reverts empty), EXCEPT bubbled callee revert data which matches
verbatim.
