// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

import "forge-std/Test.sol";
import "../reference/SeatToken.sol";
import "../reference/SeatAuction.sol";
import "../reference/FeeRouter.sol";
import "../reference/FounderVesting.sol";
import "../reference/SeatStaking.sol";
import "../reference/BountyReserve.sol";
import "../reference/SponsorshipVault.sol";
import "../reference/LiquiditySeeder.sol";

/// ===========================================================================
/// SecurityReviewDec13.t.sol — independent fresh-eyes review kill-shots
/// (2026-12-13). Each test PROVES a finding in lanes/SECURITY_REVIEW_DEC13.md;
/// "passing" here means the attacked behavior reproduced exactly as claimed.
/// The one exception is the seeder refund-conservation test, which asserts
/// correct accounting and FAILED pre-fix (BUG-10: router ETH refund was
/// double-subtracted from pendingEth, stranding the refund).
/// ===========================================================================

// --- Minimal Uniswap V2 mocks (real load-bearing semantics: optimal
// --- amounts, mins, token pull, ETH refund to caller, LP mint to `to`) ---
contract SecRevWETH {
    function deposit() external payable {}
    function approve(address, uint256) external pure returns (bool) { return true; }
}

contract SecRevPair {
    address public token0;
    address public token1;
    uint112 private r0;
    uint112 private r1;
    mapping(address => uint256) public balanceOf;
    constructor(address a, address b) { (token0, token1) = a < b ? (a, b) : (b, a); }
    function getReserves() external view returns (uint112, uint112, uint32) {
        return (r0, r1, uint32(block.timestamp));
    }
    function setReserves(uint112 a, uint112 b) external { r0 = a; r1 = b; }
    function mintLp(address to, uint256 amt) external { balanceOf[to] += amt; }
}

interface ISecRevERC20 {
    function transferFrom(address, address, uint256) external returns (bool);
}

contract SecRevFactory {
    mapping(address => mapping(address => address)) public pairs;
    function getPair(address a, address b) external view returns (address) {
        return pairs[a][b];
    }
    function createPair(address a, address b) external returns (address pair) {
        require(pairs[a][b] == address(0), "PAIR_EXISTS");
        pair = address(new SecRevPair(a, b));
        pairs[a][b] = pair;
        pairs[b][a] = pair;
    }
}

contract SecRevRouter {
    SecRevFactory public factory;
    address public weth;
    constructor(SecRevFactory f, address w) { factory = f; weth = w; }
    receive() external payable {}

    function _optimal(
        uint256 rToken, uint256 rEth, uint256 desired, uint256 ethIn,
        uint256 minToken, uint256 minEth
    ) internal pure returns (uint256 amountToken, uint256 amountETH) {
        if (rToken == 0 || rEth == 0) return (desired, ethIn);
        uint256 ethOptimal = (desired * rEth) / rToken;
        if (ethOptimal <= ethIn) {
            require(ethOptimal >= minEth, "INSUFFICIENT_B_AMOUNT");
            return (desired, ethOptimal);
        }
        uint256 tokenOptimal = (ethIn * rToken) / rEth;
        require(tokenOptimal >= minToken, "INSUFFICIENT_A_AMOUNT");
        return (tokenOptimal, ethIn);
    }

    function _reserves(SecRevPair pair, address token)
        internal view returns (uint256 rToken, uint256 rEth)
    {
        (uint112 r0, uint112 r1,) = pair.getReserves();
        (rToken, rEth) =
            pair.token0() == token ? (uint256(r0), uint256(r1)) : (uint256(r1), uint256(r0));
    }

    function _updateReserves(SecRevPair pair, address token, uint256 rToken, uint256 rEth)
        internal
    {
        if (pair.token0() == token) {
            pair.setReserves(uint112(rToken), uint112(rEth));
        } else {
            pair.setReserves(uint112(rEth), uint112(rToken));
        }
    }

    function addLiquidityETH(
        address token, uint256 amountTokenDesired, uint256 amountTokenMin,
        uint256 amountETHMin, address to, uint256 deadline
    ) external payable returns (uint256 amountToken, uint256 amountETH, uint256 liquidity) {
        require(block.timestamp <= deadline, "EXPIRED");
        address pairAddr = factory.getPair(token, weth);
        if (pairAddr == address(0)) pairAddr = factory.createPair(token, weth);
        SecRevPair pair = SecRevPair(pairAddr);
        (uint256 rToken, uint256 rEth) = _reserves(pair, token);
        (amountToken, amountETH) = _optimal(
            rToken, rEth, amountTokenDesired, msg.value, amountTokenMin, amountETHMin
        );
        require(ISecRevERC20(token).transferFrom(msg.sender, pairAddr, amountToken), "pull");
        _updateReserves(pair, token, rToken + amountToken, rEth + amountETH);
        liquidity = amountETH;
        pair.mintLp(to, liquidity);
        if (msg.value > amountETH) {
            (bool ok,) = msg.sender.call{value: msg.value - amountETH}("");
            require(ok, "refund failed");
        }
    }
}

// --- Malicious FeeRouter siblings for the in-flight sweep proof ---
contract SecRevEvilReserve {
    FeeRouter public router;
    bool public armed;
    function arm(FeeRouter r) external { router = r; armed = true; }
    receive() external payable {
        if (armed) {
            armed = false;
            router.sweepSurplus(); // reenter during distribute's reserve push
        }
    }
}

contract SecRevStakingMock {
    function totalStaked() external pure returns (uint128) { return 1e18; }
    function notifyReward() external payable {}
}

contract SecurityReviewDec13Test is Test {
    uint64 constant LAUNCH = 1798156800;
    address founder = address(0xF00D);
    address attacker = address(0xA77ACC);
    address honest = address(0xB0B);

    SeatToken token;
    SeatAuction auction;
    FeeRouter router;
    FounderVesting vesting;
    SeatStaking staking;
    BountyReserve reserve;
    LiquiditySeeder seeder;
    SecRevFactory factory;
    SecRevRouter uniRouter;
    SecRevWETH weth;
    uint64[4] decayBounds =
        [uint64(1861315200), uint64(1955923200), uint64(2113776000), uint64(2587075200)];

    function setUp() public {
        factory = new SecRevFactory();
        weth = new SecRevWETH();
        uniRouter = new SecRevRouter(factory, address(weth));
        uint64 n = vm.getNonce(address(this));
        address preAuction = vm.computeCreateAddress(address(this), n + 6);
        address preSeeder = vm.computeCreateAddress(address(this), n + 5);
        address preVesting = vm.computeCreateAddress(address(this), n + 4);
        address preStaking = vm.computeCreateAddress(address(this), n + 3);
        address preRouter = vm.computeCreateAddress(address(this), n + 2);
        token = new SeatToken(preAuction, preVesting, preSeeder, 222e18);
        reserve = new BountyReserve(preStaking, preRouter);
        router = new FeeRouter(founder, address(reserve), preStaking, address(0x1071), decayBounds);
        staking = new SeatStaking(address(token), address(router), 0.1e18, address(reserve));
        vesting = new FounderVesting(founder, address(token), LAUNCH, 78_883_200);
        seeder = new LiquiditySeeder(
            address(token), preAuction, address(factory), address(uniRouter), address(weth),
            address(router)
        );
        auction = new SeatAuction(
            address(token), address(vesting), address(reserve), address(seeder), LAUNCH
        );
        vm.warp(LAUNCH + 1 hours);
        vm.deal(address(this), 100000 ether);
    }

    receive() external payable {}

    function buySeats(uint256 qty) internal returns (uint256 cost) {
        cost = auction.quote(qty);
        auction.buy{value: cost}(qty, cost, block.timestamp + 100);
    }

    function _setPairReserves(SecRevPair p, uint256 seatRes, uint256 ethRes) internal {
        if (p.token0() == address(token)) {
            p.setReserves(uint112(seatRes), uint112(ethRes));
        } else {
            p.setReserves(uint112(ethRes), uint112(seatRes));
        }
    }

    // -----------------------------------------------------------------------
    // BUG-10 (MED): seeder router-refund double-subtraction.
    // Pool price 4% BELOW marginal at seed: router uses full seatAmt, only
    // 96% of ethAmt, refunds 4% ETH. Refund lands in receive() and re-credits
    // pendingEth; seed() then subtracted the refund AGAIN, so ledger <
    // balance by the refund amount, stranded forever (seeder has no sweep).
    // Correct invariant: pendingEth == seeder ETH balance (no forced ETH).
    // -----------------------------------------------------------------------
    function test_SecRev_seederRefundConservation() public {
        address pair = factory.createPair(address(token), address(weth));
        SecRevPair p = SecRevPair(pair);
        buySeats(111e18);
        uint256 marginal = auction.spotPrice();
        // pool price 4% below marginal: 10 seats / (10*marginal*0.96)
        _setPairReserves(p, 10e18, (marginal * 96) / 10);
        uint256 pendBefore = seeder.pendingEth();
        seeder.seed();
        assertTrue(seeder.seeded());
        emit log_named_uint("BUG10 pendingEth before seed", pendBefore);
        emit log_named_uint("BUG10 pendingEth after seed", seeder.pendingEth());
        emit log_named_uint("BUG10 seeder ETH balance after seed", address(seeder).balance);
        assertEq(
            seeder.pendingEth(), address(seeder).balance,
            "pendingEth ledger must equal ETH balance (refund stranded if less)"
        );
    }

    // -----------------------------------------------------------------------
    // SR-1 (HIGH, design): staked-at-finalize checks two INSTANTS, not
    // continuous stake. Spec 6.3 claims "capture capital must stay staked
    // >=14 days" — false. Attacker stakes borrowed MNST, votes, unstakes
    // immediately, holds nothing for 14 days, restakes in the finalize
    // block, finalizes, unstakes. Two flash loans suffice.
    // -----------------------------------------------------------------------
    function _standalone() internal returns (SeatToken t, SeatStaking s, BountyReserve r) {
        t = new SeatToken(address(this), address(0xBEEF), address(0xCAFE), 222e18);
        uint64 n = vm.getNonce(address(this));
        address preS = vm.computeCreateAddress(address(this), n);
        address preR = vm.computeCreateAddress(address(this), n + 1);
        s = new SeatStaking(address(t), address(0xFEE), 0.1e18, preR);
        r = new BountyReserve(preS, address(0xFEE));
        vm.deal(address(this), 1000 ether);
        vm.deal(attacker, 1000 ether);
        vm.deal(honest, 1000 ether);
    }

    function _stake(SeatToken t, SeatStaking s, address who, uint256 amt) internal {
        t.transfer(who, amt);
        vm.startPrank(who);
        t.approve(address(s), amt);
        s.stake(amt);
        vm.stopPrank();
    }

    // SR-1 HARDENED: vote-lock blocks unstake until finalize window end.
    function test_SecRev_successorFlashTwoInstants() public {
        (SeatToken t, SeatStaking s, BountyReserve r) = _standalone();
        _stake(t, s, honest, 40e18);
        _stake(t, s, attacker, 60e18); // above floor, borrowed
        r.proposeSuccessor{value: r.currentBond()}(attacker);
        vm.prank(attacker);
        r.voteSuccessor(attacker);
        // flash exit now reverts: stake is vote-locked 28d
        vm.prank(attacker);
        vm.expectRevert(bytes("vote locked"));
        s.unstake(60e18);
        vm.warp(block.timestamp + 14 days);
        vm.prank(attacker);
        vm.expectRevert(bytes("vote locked"));
        s.unstake(1e18);
        r.finalizeSuccessor(); // capital stayed locked the whole window
        assertEq(r.successor(), attacker);
        vm.warp(block.timestamp + 14 days); // finalize window end
        vm.prank(attacker);
        s.unstake(60e18); // unlocks only now
        assertEq(s.staked(attacker), 0);
    }

    // SR-2 HARDENED: quorum floor kills low-snapshot capture.
    function test_SecRev_successorLowSnapshotCapture() public {
        (SeatToken t, SeatStaking s, BountyReserve r) = _standalone();
        _stake(t, s, honest, 0.1e18);
        r.proposeSuccessor{value: r.currentBond()}(attacker);
        assertEq(r.quorumRequired(), 53.55e18, "absolute floor");
        _stake(t, s, attacker, 0.1e18);
        vm.prank(attacker);
        r.voteSuccessor(attacker);
        vm.warp(block.timestamp + 14 days);
        vm.expectRevert(bytes("no quorum"));
        r.finalizeSuccessor();
        assertEq(r.successor(), address(0));
    }

    // SR-3 HARDENED: junk elections die at 14d, bond slashed + doubles;
    // honest replacement opens at each 14d expiry, grief cost escalates.
    function test_SecRev_proposalGriefBlocksReplacement() public {
        (SeatToken t, SeatStaking s, BountyReserve r) = _standalone();
        _stake(t, s, honest, 60e18);
        _stake(t, s, attacker, 60e18);
        r.proposeSuccessor{value: r.currentBond()}(attacker);
        vm.prank(attacker);
        r.voteSuccessor(attacker);
        vm.warp(block.timestamp + 14 days);
        r.finalizeSuccessor();
        assertEq(r.successor(), attacker);
        uint256 reserveBefore = r.balance();
        for (uint256 cycle = 0; cycle < 3; cycle++) {
            uint256 bond = r.currentBond();
            assertEq(bond, 0.222 ether << (2 * cycle), "bond doubles per failure");
            vm.prank(attacker);
            r.proposeSuccessor{value: bond}(address(0xDEAD)); // junk, no votes
            vm.prank(honest);
            vm.expectRevert(bytes("election active"));
            r.proposeSuccessor{value: bond}(honest);
            vm.warp(block.timestamp + 14 days); // sub-quorum: dead at 14d
            r.settleExpiredElection(); // slash junk bond, bond now known
            vm.prank(honest);
            r.proposeSuccessor{value: r.currentBond()}(honest);
            assertEq(r.candidate(), honest);
            // honest abandons (no votes); settle to continue proof
            vm.warp(block.timestamp + 14 days);
            r.settleExpiredElection();
        }
        assertGt(r.balance(), reserveBefore, "slashed bonds accrue to reserve");
        emit log_named_uint("SR3 failed elections", r.failedElections());
    }

    // SR-4 HARDENED: no voter scan; recycled-stake sybils cannot unstake
    // (vote-lock), finalize gas is O(1) in voter count.
    function test_SecRev_voterLoopFinalizeGas() public {
        (SeatToken t, SeatStaking s, BountyReserve r) = _standalone();
        _stake(t, s, honest, 60e18);
        r.proposeSuccessor{value: r.currentBond()}(honest);
        vm.prank(honest);
        r.voteSuccessor(honest);
        uint256 n = 200;
        for (uint256 i = 0; i < n; i++) {
            address sybil = address(uint160(0x100000 + i));
            t.transfer(sybil, 0.1e18); // each sybil needs its OWN locked pot
            vm.startPrank(sybil);
            t.approve(address(s), 0.1e18);
            s.stake(0.1e18);
            r.voteSuccessor(honest);
            vm.expectRevert(bytes("vote locked"));
            s.unstake(0.1e18); // recycling blocked
            vm.stopPrank();
        }
        vm.warp(block.timestamp + 14 days);
        uint256 g0 = gasleft();
        r.finalizeSuccessor();
        uint256 used = g0 - gasleft();
        emit log_named_uint("SR4 voters", n + 1);
        emit log_named_uint("SR4 finalize gas (O(1))", used);
        assertLt(used, 200_000, "finalize independent of voter count");
        assertEq(r.successor(), honest);
    }

    // SR-5 HARDENED: drip pauses while empty; sweep exists for forced ETH.
    function test_SecRev_stakingDripStrandedWhenEmpty() public {
        SeatToken t = new SeatToken(address(this), address(0xBEEF), address(0xCAFE), 222e18);
        SeatStaking s;
        (t, s, ) = _standalone2(t);
        _stake(t, s, honest, 1e18);
        s.notifyReward{value: 30 ether}();
        vm.prank(honest);
        s.unstake(1e18);
        vm.warp(block.timestamp + 31 days);
        _stake(t, s, honest, 1e18); // drip resumes, not burned
        vm.warp(block.timestamp + 30 days);
        assertGt(s.earned(honest), 28.9 ether, "drip paid after pause");
        vm.prank(honest);
        s.claim();
        // forced ETH sweepable
        vm.deal(address(s), address(s).balance + 5 ether);
        uint256 before = address(this).balance;
        s.sweepSurplus();
        assertGe(address(this).balance, before + 5 ether - 1 ether);
    }

    function _standalone2(SeatToken t0)
        internal
        returns (SeatToken t, SeatStaking s, BountyReserve r)
    {
        t = t0;
        uint64 n = vm.getNonce(address(this));
        address preS = vm.computeCreateAddress(address(this), n);
        address preR = vm.computeCreateAddress(address(this), n + 1);
        s = new SeatStaking(address(t), address(this), 0.1e18, preR);
        r = new BountyReserve(preS, address(this));
        vm.deal(address(this), 1000 ether);
    }

    // -----------------------------------------------------------------------
    // SR-6 (LOW, defense-in-depth): FeeRouter.distribute in-flight sweep.
    // Reserve share is pushed BEFORE staking notify; during the reserve
    // call, stakingOut is still in the router balance but in NO ledger, so
    // a reentrant sweepSurplus counts it as surplus and inflates
    // pendingFees unbacked (obligations > balance). Real BountyReserve
    // receive() is trivial and cannot reenter — this needs a hostile
    // sibling, i.e. deploy-wiring failure — but "CEI-clean" is overstated.
    // -----------------------------------------------------------------------
    function test_SecRev_feeRouterInflightSweep() public {
        SecRevEvilReserve evil = new SecRevEvilReserve();
        SecRevStakingMock sm = new SecRevStakingMock();
        FeeRouter fr = new FeeRouter(founder, address(evil), address(sm), address(0x1071), decayBounds);
        evil.arm(fr);
        (bool ok,) = address(fr).call{value: 100 ether}("");
        assertTrue(ok);
        fr.distribute();
        emit log_named_uint("SR6 pendingFees after distribute", fr.pendingFees());
        emit log_named_uint("SR6 router balance", address(fr).balance);
        emit log_named_uint("SR6 founderClaimable", fr.founderClaimable());
        emit log_named_uint("SR6 mdinuClaimable", fr.mdinuClaimable());
        // staking share (20 ETH) double-counted into pendingFees
        assertEq(fr.pendingFees(), 20 ether);
        uint256 obligations =
            uint256(fr.pendingFees()) + fr.founderClaimable() + fr.mdinuClaimable() + fr.stakingAccrued();
        assertGt(obligations, address(fr).balance, "ledger obligations exceed balance");
    }

    // -----------------------------------------------------------------------
    // SR-7 (INFO): SeatToken constructor aliasing overwrites allocations.
    // auction == vesting == seeder => balance = last write (222), sum of
    // balances != totalSupply 1071. Deploy script asserts distinct
    // predicted addresses; contract itself does not. Huff mirrors exactly.
    // -----------------------------------------------------------------------
    function test_SecRev_seatTokenConstructorAliasing() public {
        address a = address(0xAAAA);
        SeatToken t = new SeatToken(a, a, a, 222e18);
        assertEq(t.totalSupply(), 1071e18);
        assertEq(t.balanceOf(a), 222e18, "allocations overwritten, 849 MNST never exist");
    }

    // -----------------------------------------------------------------------
    // SR-8 (LOW): SponsorshipVault.sweepSurplus has NO calldata-length
    // check — trailing bytes succeed, contradicting A158's "trailing bytes
    // revert on ALL state-changing fns". Huff replicates the asymmetry
    // deliberately (differential-consistent). Fix both sides or fix claim.
    // -----------------------------------------------------------------------
    function test_SecRev_vaultSweepTrailingCalldata() public {
        SponsorshipVault v = new SponsorshipVault(address(this), 500 ether);
        vm.deal(address(v), 1 ether); // forced surplus
        bytes memory cd = abi.encodePacked(
            bytes4(keccak256("sweepSurplus()")), bytes32(uint256(0xdead))
        );
        (bool ok,) = address(v).call(cd);
        assertTrue(ok, "trailing calldata accepted by sweepSurplus");
    }

    // -----------------------------------------------------------------------
    // SR-10 (MED, design) — FIXED: late seed at floor price stranded seeder
    // ETH forever. seed() is permissionless once 111 sold; if sales stall
    // ~9 weeks the marginal hits the 0.1x floor, seed becomes seat-limited
    // and deploys the ENTIRE 222 carve for ~4.9 ETH. pendingSeat = 0
    // forever after (donations don't re-credit the ledger) and addLiquidity
    // requires both legs, so pre-fix 30% of ALL future auction proceeds
    // stranded in the seeder permanently (proof: 4.10 ETH at seed, 5.75
    // ETH after +100 seats, growing per sale). Fix: permissionless
    // sweepExhaustedEth() sends the ETH to FeeRouter once seeded with the
    // seat leg exhausted. This test replays the exact scenario and asserts
    // nothing remains stranded.
    // -----------------------------------------------------------------------
    function test_SecRev_lateSeedStrandsSeederEth() public {
        buySeats(111e18);
        vm.warp(block.timestamp + 70 days); // target 350+, deviation < -225: floor
        assertEq(auction.spotPrice(), 0.0222 ether, "marginal at 0.1x floor");
        seeder.seed();
        emit log_named_uint("SR10 pendingEth after floor seed", seeder.pendingEth());
        emit log_named_uint("SR10 pendingSeat after floor seed", seeder.pendingSeat());
        assertEq(seeder.pendingSeat(), 0, "entire carve deployed at floor");
        assertGt(seeder.pendingEth(), 4 ether, "seed ETH left over");
        // future sales keep feeding pendingEth; none of it can ever deploy
        // into liquidity (seat leg terminal) — but it is no longer stranded
        buySeats(100e18);
        uint256 stranded = seeder.pendingEth();
        emit log_named_uint("SR10 pendingEth after +100 seats (pre-sweep)", stranded);
        vm.expectRevert(bytes("nothing pending"));
        seeder.addLiquidity();
        // permissionless sweep recovers the full balance to FeeRouter,
        // credited to pendingFees for redistribution under locked splits
        uint256 feesBefore = router.pendingFees();
        uint256 balBefore = address(seeder).balance;
        assertEq(balBefore, stranded, "no forced ETH in this scenario");
        vm.prank(attacker); // anyone can crank; caller gets nothing
        seeder.sweepExhaustedEth();
        assertEq(seeder.pendingEth(), 0, "ledger cleared");
        assertEq(address(seeder).balance, 0, "ETH no longer stranded");
        assertEq(router.pendingFees(), feesBefore + stranded, "swept to FeeRouter");
        // and it stays recoverable as more sales land
        buySeats(10e18);
        uint256 trickle = seeder.pendingEth();
        assertGt(trickle, 0);
        seeder.sweepExhaustedEth();
        assertEq(address(seeder).balance, 0);
        assertEq(router.pendingFees(), feesBefore + stranded + trickle);
        // empty sweep reverts cleanly
        vm.expectRevert(bytes("nothing to sweep"));
        seeder.sweepExhaustedEth();
    }

    // -----------------------------------------------------------------------
    // SR-9 (INFO): spec invariant 2 (sold + balanceOf(auction) == 742)
    // breaks under MNST donation to the auction: donated seats become
    // sellable inventory again and can be re-sold (proceeds re-split).
    // Donor-funded, no theft; invariant needs a donation caveat.
    // -----------------------------------------------------------------------
    function test_SecRev_auctionDonationResale() public {
        buySeats(10e18);
        assertEq(auction.sold(), 10e18);
        token.transfer(address(auction), 10e18); // donate seats back
        assertEq(auction.remaining(), 742e18);
        assertEq(auction.sold() + auction.remaining(), 752e18, "invariant 2 broken by donation");
        buySeats(10e18); // re-buy the donated seats; sold exceeds unique seats
        assertEq(auction.sold(), 20e18);
    }
}
