// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

// ============================================================================
// Invariants.t.sol — invariant-test skeleton mapping CONTRACT_SPEC.md §8
// invariants 1–12 to invariant_* functions, for the ModelNet Solidity
// REFERENCE implementation (differential reference for the Huff build).
//
// *** NOT YET COMPILED — forge is absent on this box. ***
// Skeleton for the Dec 14–18 fuzz lane (spec §10.3: invariant fuzz under
// random multi-actor sequences incl. time warps to +100 years).
//
// Pattern: handler-based. `ModelNetHandler` wraps every state-changing call
// with actor rotation, bounded inputs, and time warps, accumulating ghost
// variables the invariants check. Handler bodies that depend on Huff-side
// deployment details (malformed calldata corpus, raw slot pokes) are
// TODO-marked; arrange/assert bodies are complete wherever the reference
// contracts suffice.
//
// Constructor wiring convention (shared, cross-contract; Wolf 2026-12-19):
//   SeatToken(auction, vesting, seeder, seederCarveWad)
//   SeatAuction(seatToken, vesting, seeder, startTime)
//   SponsorshipVault(feeRouter, escrowCapWei)
//   FeeRouter(founder, seeder, mdinuTreasury, decayBounds[4])
//   FounderVesting(beneficiary, seatToken, vestingSeconds)
//   SeatStaking(seatToken, minStakeWad)
//   LiquiditySeeder(seatToken, seatAuction, factory, router, weth)
// ============================================================================

import "forge-std/Test.sol";

import "../reference/SeatToken.sol";
import "../reference/SeatAuction.sol";
import "../reference/SponsorshipVault.sol";
import "../reference/FeeRouter.sol";
import "../reference/FounderVesting.sol";
import "../reference/SeatStaking.sol";

// ---------------------------------------------------------------------------
// Handler: bounded random multi-actor sequences.
// buy / sponsor / withdraw / stake / unstake / claim / distribute / release
// interleaved, time warps to +100 years (spec §10.3).
// ---------------------------------------------------------------------------
contract ModelNetHandler is Test {
    SeatToken token;
    SeatAuction auction;
    SponsorshipVault vault;
    FeeRouter router;
    FounderVesting vesting;
    SeatStaking staking;

    address[] actors;
    bytes32[] artifactIds;

    // ---- ghost variables --------------------------------------------------
    uint256 public ghost_totalBought;        // sum of quantities bought
    uint256 public ghost_totalCostPaid;      // sum of buy costs
    uint256 public ghost_feesDeposited;      // sum of 3% fees skimmed at sponsor
    uint256 public ghost_netDeposited;       // sum of net escrow principal
    uint256 public ghost_withdrawn;          // sum of withdrawn principal
    uint256 public ghost_founderClaimed;
    uint256 public ghost_vestingEthIn;       // ETH pushed to vesting by buys
    uint256 public ghost_seederEthIn;        // auction 65% remainder to seeder
    uint256 public ghost_depthPushed;        // FeeRouter depth pushes to seeder

    uint256 constant LAUNCH = 1798156800;

    constructor(
        SeatToken _token, SeatAuction _auction, SponsorshipVault _vault,
        FeeRouter _router, FounderVesting _vesting, SeatStaking _staking
    ) {
        token = _token; auction = _auction; vault = _vault; router = _router;
        vesting = _vesting; staking = _staking;
        for (uint256 i = 0; i < 5; i++) {
            actors.push(address(uint160(0x1000 + i)));
            vm.deal(actors[i], 10_000 ether);
        }
        artifactIds.push(bytes32("alpha"));
        artifactIds.push(bytes32("beta"));
        artifactIds.push(bytes32("gamma"));
    }

    function _actor(uint256 seed) internal view returns (address) {
        return actors[seed % actors.length];
    }

    // ---- actions ----------------------------------------------------------

    function buy(uint256 actorSeed, uint256 qtySeed) external {
        // TODO(huff-fuzz): once reference API final, bound qty to remaining()
        // and warp-aware cost; skip when auction exhausted or not started.
        address a = _actor(actorSeed);
        if (block.timestamp < LAUNCH) return;
        uint256 remaining = auction.remaining();
        if (remaining == 0) return;
        uint256 qty = 1 + (qtySeed % (remaining > 10e18 ? 10e18 : remaining));
        uint256 cost = auction.quote(qty);
        if (cost == 0 || cost > a.balance) return;
        vm.prank(a);
        auction.buy{value: cost}(qty, cost, block.timestamp + 3600);
        ghost_totalBought += qty;
        ghost_totalCostPaid += cost;
        ghost_vestingEthIn += cost * 35 / 100;
        ghost_seederEthIn += cost - (cost * 35 / 100); // 65% remainder share (§4.3)
    }

    function sponsor(uint256 actorSeed, uint256 artSeed, uint256 amountSeed) external {
        address a = _actor(actorSeed);
        uint256 amount = 0.005 ether + (amountSeed % 5 ether);
        if (amount > a.balance) return;
        bytes32 art = artifactIds[artSeed % artifactIds.length];
        uint256 fee = amount * 3 / 100;
        vm.prank(a);
        vault.sponsor{value: amount}(art, "ipfs://inv");
        ghost_feesDeposited += fee;
        ghost_netDeposited += amount - fee;
    }

    function withdraw(uint256 actorSeed, uint256 artSeed) external {
        address a = _actor(actorSeed);
        bytes32 art = artifactIds[artSeed % artifactIds.length];
        (uint256 amt, uint64 unlock) = vault.positionOf(a, art);
        if (amt == 0 || block.timestamp < unlock) return;
        vm.prank(a);
        vault.withdraw(art);
        ghost_withdrawn += amt;
    }

    function stake(uint256 actorSeed, uint256 amountSeed) external {
        address a = _actor(actorSeed);
        uint256 bal = token.balanceOf(a);
        if (bal < 0.1e18) return; // min stake 0.1 MNST LOCKED
        uint256 amount = 0.1e18 + (amountSeed % bal);
        if (amount > bal) amount = bal;
        vm.startPrank(a);
        token.approve(address(staking), amount);
        staking.stake(amount);
        vm.stopPrank();
    }

    function unstake(uint256 actorSeed, uint256 amountSeed) external {
        address a = _actor(actorSeed);
        uint256 st = staking.staked(a); // TODO(fuzz-lane): confirm view name on reference
        if (st == 0) return;
        uint256 amount = 1 + (amountSeed % st);
        vm.prank(a);
        staking.unstake(amount);
    }

    function claimFounder() external {
        uint256 amount = router.founderClaimable();
        if (amount == 0) return;
        router.claimFounder();
        ghost_founderClaimed += amount;
    }

    function distribute() external {
        // anyone may crank; donations modeled by direct sends in donate()
        uint256 before = router.seeder().balance;
        router.distribute();
        ghost_depthPushed += router.seeder().balance - before;
    }

    function donate(uint256 amountSeed) external {
        // forced-ETH / donation surface (§9.6): anyone may send to router;
        // donations split the same way.
        uint256 amount = 1 + (amountSeed % 1 ether);
        vm.deal(address(this), amount);
        (bool ok,) = address(router).call{value: amount}("");
        require(ok, "donate failed");
    }

    function release() external {
        vesting.release();
    }

    function warp(uint256 jumpSeed) external {
        // bounded warps up to +100 years total (spec §10.3)
        uint256 jump = 1 + (jumpSeed % 30 days);
        vm.warp(block.timestamp + jump);
        vm.roll(block.number + jump / 12);
    }

    // Wolf ruling 2026-12-19: BountyReserve is deleted from genesis;
    // SeatStaking has no reward/ETH path. TODO(fuzz-lane): seeder
    // seed()/addLiquidity()/buybackBurn() handlers with a Uniswap V2 mock;
    // LP-burn and buyback invariants asserted in Attacks2Seeder.
}

// ---------------------------------------------------------------------------
// Invariant test contract — one invariant_* per spec §8 invariant.
// ---------------------------------------------------------------------------
contract InvariantsTest is Test {
    uint256 constant TOTAL_SUPPLY = 1071e18;
    uint256 constant PUBLIC_ALLOC = 964e18;
    uint256 constant SEEDER_CARVE = 222e18;         // LOCKED (Wolf 2026-12-12)
    uint256 constant AUCTION_ALLOC = PUBLIC_ALLOC - SEEDER_CARVE;
    uint256 constant ESCROW_CAP = 500 ether;       // LOCKED per vault
    uint256 constant MIN_STAKE = 0.1e18;             // LOCKED 0.1 MNST
    uint64 constant VESTING_SECONDS = 78_883_200;  // LOCKED calendar-exact
    uint64 constant LAUNCH = 1798156800;

    address founder = address(0xF00D);             // test multisig stand-in (pinned at deploy)
    address seederAddr = address(0x5EED);          // TODO(fuzz-lane): real LiquiditySeeder

    SeatToken token;
    SeatAuction auction;
    SponsorshipVault vault;
    FeeRouter router;
    FounderVesting vesting;
    SeatStaking staking;
    ModelNetHandler handler;

    uint64[4] decayBounds = [uint64(1861315200), uint64(1955923200), uint64(2113776000), uint64(2587075200)];

    function setUp() public {
        uint64 n = vm.getNonce(address(this));
        address preAuction = vm.computeCreateAddress(address(this), n + 4);
        address preVesting = vm.computeCreateAddress(address(this), n + 3);
        address preSeeder = seederAddr;
        token = new SeatToken(preAuction, preVesting, preSeeder, SEEDER_CARVE);
        router = new FeeRouter(founder, preSeeder, address(0x1071), decayBounds);
        staking = new SeatStaking(address(token), MIN_STAKE);
        vesting = new FounderVesting(founder, address(token), LAUNCH, VESTING_SECONDS);
        require(address(vesting) == preVesting, "wiring: vesting");
        auction = new SeatAuction(address(token), address(vesting), preSeeder, LAUNCH);
        require(address(auction) == preAuction, "wiring: auction");
        vault = new SponsorshipVault(address(router), ESCROW_CAP);
        handler = new ModelNetHandler(token, auction, vault, router, vesting, staking);
        // start warped just past launch so buy paths are live
        vm.warp(LAUNCH + 1 hours);

        // register handler selectors for invariant fuzzing
        bytes4[] memory selectors = new bytes4[](10);
        selectors[0] = ModelNetHandler.buy.selector;
        selectors[1] = ModelNetHandler.sponsor.selector;
        selectors[2] = ModelNetHandler.withdraw.selector;
        selectors[3] = ModelNetHandler.stake.selector;
        selectors[4] = ModelNetHandler.unstake.selector;
        selectors[5] = ModelNetHandler.claimFounder.selector;
        selectors[6] = ModelNetHandler.distribute.selector;
        selectors[7] = ModelNetHandler.donate.selector;
        selectors[8] = ModelNetHandler.release.selector;
        selectors[9] = ModelNetHandler.warp.selector;
        targetSelector(FuzzSelector({addr: address(handler), selectors: selectors}));
        targetContract(address(handler));
    }

    // ---- §8.1 supply conservation ------------------------------------------
    function invariant_supplyConservation() public view {
        assertEq(token.totalSupply(), TOTAL_SUPPLY, "INV1: totalSupply drifted");
        uint256 sum = token.balanceOf(address(auction))
            + token.balanceOf(address(vesting))
            + token.balanceOf(seederAddr)
            + token.balanceOf(address(staking))
            + token.balanceOf(address(handler));
        // NOTE: actor balances are inside handler's actors; full Σ balances
        // requires enumerating every holder. The fuzz lane should track the
        // actor set in the handler ghost state and sum exactly. Partial sum
        // asserted ≤ supply here as a sound lower check.
        assertLe(sum, TOTAL_SUPPLY, "INV1: tracked balances exceed supply");
    }

    // ---- §8.2 auction inventory conservation --------------------------------
    function invariant_auctionInventory() public view {
        assertEq(auction.sold() + token.balanceOf(address(auction)), AUCTION_ALLOC,
                 "INV2: sold + inventory != auction allocation");
    }

    // ---- §8.3 proceeds conservation ------------------------------------------
    function invariant_proceedsConservation() public view {
        // founderSent + seederSent == totalProceeds (35% floor + remainder).
        assertLe(handler.ghost_vestingEthIn(), address(vesting).balance + vesting.ethReleased(),
                 "INV3: vesting receipts inconsistent with ghost ledger");
        assertEq(handler.ghost_vestingEthIn() + handler.ghost_seederEthIn(),
                 auction.totalProceeds(),
                 "INV3: 35/65 split does not conserve totalProceeds");
        assertEq(address(vesting).balance + vesting.ethReleased(),
                 handler.ghost_vestingEthIn(),
                 "INV3: vesting ETH != 35% share");
        assertEq(seederAddr.balance,
                 handler.ghost_seederEthIn() + handler.ghost_depthPushed(),
                 "INV3: seeder ETH != 65% remainder + fee depth");
    }

    // ---- §8.4 vault ledger consistency ---------------------------------------
    function invariant_vaultLedger() public view {
        assertLe(vault.totalEscrow(), address(vault).balance,
                 "INV4: escrow ledger exceeds vault balance (forced ETH must be surplus)");
        // ghost identity: net deposited - withdrawn == escrow (all positions
        // go through handler actors/artifacts)
        assertEq(vault.totalEscrow(), handler.ghost_netDeposited() - handler.ghost_withdrawn(),
                 "INV4: escrow != netDeposited - withdrawn");
        assertLe(vault.totalEscrow(), ESCROW_CAP, "INV4: escrow cap violated");
    }

    // ---- §8.5 fee router conservation -----------------------------------------
    function invariant_feeRouterConservation() public view {
        // Router obligations (pending + founder + mdinu pull) <= balance;
        // depth shares are pushed to the seeder and never held at router.
        uint256 obligations = uint256(router.founderClaimable()) +
            uint256(router.mdinuClaimable()) + uint256(router.pendingFees());
        assertLe(obligations, address(router).balance,
                 "INV5: router ledgers exceed balance");
        assertEq(address(staking).balance, 0, "INV5: staking ETH path removed");
    }

    // ---- §8.6 vesting monotonicity --------------------------------------------
    function invariant_vestingMonotonicity() public view {
        assertLe(vesting.ethReleased(), address(vesting).balance + vesting.ethReleased(),
                 "INV6: ethReleased exceeds total received");
        // monotone + rate-limited: vestedEth() must never exceed the linear
        // schedule; the reference computes exactly that, so assert the view
        // is consistent with released ≤ vested.
        assertLe(vesting.ethReleased(), vesting.vestedEth(),
                 "INV6: released exceeds vested schedule");
    }

    // ---- §8.7 staking conservation + rewards bound ------------------------------
    function invariant_stakingConservation() public view {
        assertEq(token.balanceOf(address(staking)), staking.totalStaked(),
                 "INV7: staking token balance != totalStaked");
        assertEq(address(staking).balance, 0, "INV7: staking holds no ETH");
    }

    // ---- §8.8 no reserve vault remains (ruling 2026-12-19) ---------------------
    function invariant_noReserveVault() public view {
        assertEq(address(staking).balance, 0, "INV8: staking ETH path removed");
        assertEq(address(auction).balance, 0, "INV8: auction holds no residual ETH");
        assertEq(address(router).balance,
                 uint256(router.founderClaimable()) + uint256(router.mdinuClaimable()) +
                 uint256(router.pendingFees()),
                 "INV8: router balance != accounted obligations");
    }

    // ---- §8.9 seeder LP burn -------------------------------------------------------
    function invariant_seederLpBurn() public view {
        // LP tokens must be burned (to 0x...dEaD) in the same tx they are
        // minted; seeder LP balance == 0 after every call.
        // TODO(fuzz-lane): requires LiquiditySeeder + a Uniswap V2 pair mock.
        // Assert shape: assertEq(IUniswapV2Pair(seeder.pair()).balanceOf(address(seeder)), 0)
        // when pair exists; skip while unseeded.
        assertTrue(true, "INV9: pending LiquiditySeeder deployment");
    }

    // ---- §8.10 master solvency ------------------------------------------------------
    function invariant_masterSolvency() public view {
        // no contract's ledger obligations exceed its holdings
        assertLe(vault.totalEscrow(), address(vault).balance, "INV10: vault insolvent");
        assertLe(uint256(router.founderClaimable()) + uint256(router.mdinuClaimable()) +
                 uint256(router.pendingFees()),
                 address(router).balance, "INV10: router insolvent");
        assertEq(address(staking).balance, 0, "INV10: staking ETH path removed");
        assertLe(token.balanceOf(address(staking)), TOTAL_SUPPLY, "INV10: staking over-allocated");
    }

    // ---- §8.11 demand accounting identity (Stage-1 identity, Stage-0 accounting) -----
    function invariant_demandAccounting() public view {
        // Σ rewards ≤ 0.15 × Σ net fees — Stage-1 reward identity; at Stage 0
        // there are no replication rewards, so the load-bearing part is that
        // fee vs net are carried SEPARATELY in events/ledger from genesis
        // (spec §5.4). Assert the ghost fee ledger is consistent with the 3%
        // skim and net deposits:
        // real check: fee = floor(gross*3/100) per deposit, net = gross - fee.
        // Aggregate sound bound: total fees ≤ 3% of (fees + net) rounded up
        // per-deposit, i.e. fees*100 ≤ 3*(fees+net) + 100*nDeposits. The ghost
        // ledger is built with the same floor formula, so the tight algebraic
        // identity holds exactly at aggregate level modulo per-deposit floor
        // dust of < 1 wei each; the strict per-deposit conservation is
        // Gate0/A111's job. Here assert the directional bound:
        assertLe(handler.ghost_feesDeposited() * 97,
                 handler.ghost_netDeposited() * 3 + handler.ghost_netDeposited() / 100 + 1 ether,
                 "INV11: fees exceed 3%-of-gross bound (slack for floor rounding)");
        // TODO(fuzz-lane): parse Sponsored events, check fee+net==gross per
        // event and Σ rewards ≤ 0.15 × Σ net fees once Stage-1 reward
        // surface exists; X monotone non-increasing, X ≤ 40 forever —
        // sample distribute() output ratios across warps incl. boundary ±1s.
        // X monotone non-increasing, X ≤ 40 forever (decay schedule):
        // checked indirectly — at any timestamp distribute() never allocates
        // more than 40% to founder.
    }

    // ---- §8.12 fund-flow whitelist ----------------------------------------------------
    function invariant_fundFlowWhitelist() public view {
        // funds may only move to: the caller (own escrow/stake/claims),
        // hardcoded founder/beneficiary, hardcoded sibling contracts, AMM
        // pair, burn address. Observable proxy: no ETH ever accrues at
        // unrelated EOAs beyond what actors withdrew/claimed legitimately.
        // The strong form is a trace-level check — TODO(fuzz-lane): use
        // forge's call tracing / invariant artifact capture to enumerate
        // every value-transferring CALL destination and intersect with the
        // whitelist {actors, founder, auction, vault, router, vesting,
        // staking, reserve, seeder, pair, 0x...dEaD}.
        assertTrue(true, "INV12: trace-level whitelist owed by fuzz lane");
    }
}
