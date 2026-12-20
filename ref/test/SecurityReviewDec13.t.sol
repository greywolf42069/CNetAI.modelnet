// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

import "forge-std/Test.sol";
import "../reference/SeatToken.sol";
import "../reference/SeatAuction.sol";
import "../reference/FeeRouter.sol";
import "../reference/FounderVesting.sol";
import "../reference/SeatStaking.sol";
import "../reference/SponsorshipVault.sol";
import "../reference/LiquiditySeeder.sol";

/// ===========================================================================
/// SecurityReviewDec13.t.sol — independent fresh-eyes review kill-shots
/// (2026-12-13), updated for the Wolf 2026-12-19 split ruling:
/// BountyReserve deleted, SeatStaking reward machinery removed, seeder
/// buyback-burn replaces sweep-to-FeeRouter.
/// ===========================================================================

contract SecRevWETH {
    function deposit() external payable {}
    function approve(address, uint256) external pure returns (bool) { return true; }
}

interface ISecRevERC20 {
    function transferFrom(address, address, uint256) external returns (bool);
    function transfer(address, uint256) external returns (bool);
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
    function transferToken(address tk, address to, uint256 amt) external {
        require(tk == token0 || tk == token1, "token");
        require(ISecRevERC20(tk).transfer(to, amt), "pair transfer");
    }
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
    uint256 public lastSwapMinOut;
    address public lastSwapTo;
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

    function swapExactETHForTokens(
        uint256 amountOutMin, address[] calldata path, address to, uint256 deadline
    ) external payable returns (uint256[] memory amounts) {
        require(block.timestamp <= deadline, "EXPIRED");
        require(path.length == 2 && path[0] == weth, "path");
        address pairAddr = factory.getPair(path[0], path[1]);
        require(pairAddr != address(0), "pair=0");
        SecRevPair pair = SecRevPair(pairAddr);
        (uint256 rToken, uint256 rEth) = _reserves(pair, path[1]);
        require(rToken != 0 && rEth != 0, "empty pool");
        uint256 amountInWithFee = msg.value * 997;
        uint256 out = (amountInWithFee * rToken) / (rEth * 1000 + amountInWithFee);
        require(out >= amountOutMin, "INSUFFICIENT_OUTPUT_AMOUNT");
        _updateReserves(pair, path[1], rToken - out, rEth + msg.value);
        pair.transferToken(path[1], to, out);
        lastSwapMinOut = amountOutMin;
        lastSwapTo = to;
        amounts = new uint256[](2);
        amounts[0] = msg.value;
        amounts[1] = out;
    }
}

/// @dev Malicious seeder for the distribute in-flight reentrancy check.
contract SecRevEvilSeeder {
    FeeRouter public router;
    bool public armed;
    bool public innerOk;
    function arm(FeeRouter r) external { router = r; armed = true; }
    receive() external payable {
        if (armed) {
            armed = false;
            (bool ok,) = address(router).call(abi.encodeWithSignature("sweepSurplus()"));
            innerOk = ok;
        }
    }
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
        // order after mocks: token, router, staking, vesting, seeder, auction
        address preAuction = vm.computeCreateAddress(address(this), n + 5);
        address preSeeder = vm.computeCreateAddress(address(this), n + 4);
        address preVesting = vm.computeCreateAddress(address(this), n + 3);
        address preStaking = vm.computeCreateAddress(address(this), n + 2);
        address preRouter = vm.computeCreateAddress(address(this), n + 1);
        token = new SeatToken(preAuction, preVesting, preSeeder, 222e18);
        router = new FeeRouter(founder, preSeeder, address(0x1071), decayBounds);
        require(address(router) == preRouter, "wiring: router");
        staking = new SeatStaking(address(token), 0.1e18);
        require(address(staking) == preStaking, "wiring: staking");
        vesting = new FounderVesting(founder, address(token), LAUNCH, 78_883_200);
        seeder = new LiquiditySeeder(
            address(token), preAuction, address(factory), address(uniRouter), address(weth)
        );
        require(address(seeder) == preSeeder, "wiring: seeder");
        auction = new SeatAuction(address(token), address(vesting), address(seeder), LAUNCH);
        require(address(auction) == preAuction, "wiring: auction");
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

    function _standalone() internal returns (SeatToken t, SeatStaking s) {
        t = new SeatToken(address(this), address(0xBEEF), address(0xCAFE), 222e18);
        s = new SeatStaking(address(t), 0.1e18);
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

    // BUG-10 (MED): seeder router-refund conservation still holds.
    function test_SecRev_seederRefundConservation() public {
        address pair = factory.createPair(address(token), address(weth));
        SecRevPair p = SecRevPair(pair);
        buySeats(111e18);
        uint256 marginal = auction.spotPrice();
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

    // No-voting / no-reserve regression: reserve is deleted from genesis.
    function test_SecRev_successorMechanismRemoved() public {
        (SeatToken t, SeatStaking s) = _standalone();
        _stake(t, s, honest, 40e18);
        _stake(t, s, attacker, 60e18);
        bytes[5] memory cds = [
            abi.encodeWithSignature("proposeSuccessor(address)", attacker),
            abi.encodeWithSignature("voteSuccessor(address)", attacker),
            abi.encodeWithSignature("finalizeSuccessor()"),
            abi.encodeWithSignature("claimBond()"),
            abi.encodeWithSignature("release(uint256)", 1 ether)
        ];
        for (uint256 i = 0; i < cds.length; i++) {
            (bool ok,) = address(s).call(cds[i]);
            assertFalse(ok, "removed selector must revert");
        }
        // No vote-lock: immediate full unstake succeeds.
        vm.prank(attacker);
        s.unstake(60e18);
        assertEq(s.staked(attacker), 0);
    }

    function test_SecRev_noStakingRewardOrEthPath() public {
        (SeatToken t, SeatStaking s) = _standalone();
        _stake(t, s, attacker, 10e18);
        (bool ok,) = address(s).call{value: 10 ether}("");
        assertFalse(ok, "staking has no receive");
        (ok,) = address(s).call{value: 1 ether}(
            abi.encodeWithSignature("notifyReward()")
        );
        assertFalse(ok, "notifyReward removed");
        (ok,) = address(s).staticcall(abi.encodeWithSignature("earned(address)", attacker));
        assertFalse(ok, "earned removed");
        vm.prank(attacker);
        s.unstake(10e18);
        assertEq(s.staked(attacker), 0);
        assertEq(address(s).balance, 0);
    }

    // A346 is moot: no drip, no reward ledger, no claim, no sweepSurplus.
    function test_SecRev_A346_stakingDripMoot() public {
        (SeatToken t, SeatStaking s) = _standalone();
        bytes[5] memory cds = [
            abi.encodeWithSignature("claim()"),
            abi.encodeWithSignature("rewardPerToken()"),
            abi.encodeWithSignature("rewardRate()"),
            abi.encodeWithSignature("sweepSurplus()"),
            abi.encodeWithSignature("periodFinish()")
        ];
        for (uint256 i = 0; i < cds.length; i++) {
            (bool ok,) = address(s).call(cds[i]);
            assertFalse(ok, "removed reward selector must revert");
        }
        vm.deal(address(s), 5 ether); // forced ETH stays inert, not attributable
        assertEq(address(s).balance, 5 ether);
        assertEq(t.balanceOf(address(s)), 0);
    }

    // SR-6: one push only (depth to seeder) and CEI prevents in-flight sweep.
    function test_SecRev_feeRouterInflightSweepBlocked() public {
        SecRevEvilSeeder evil = new SecRevEvilSeeder();
        FeeRouter fr = new FeeRouter(founder, address(evil), address(0x1071), decayBounds);
        evil.arm(fr);
        (bool ok,) = address(fr).call{value: 100 ether}("");
        assertTrue(ok);
        fr.distribute();
        assertFalse(evil.innerOk(), "reentrant sweep must fail (no surplus)");
        assertEq(address(evil).balance, 60 ether);
        assertEq(fr.pendingFees(), 0);
        assertEq(address(fr).balance, 35.716 ether + 4.284 ether);
        vm.expectRevert(bytes("no surplus"));
        fr.sweepSurplus();
    }

    // SR-7 (INFO): SeatToken constructor aliasing overwrites allocations.
    function test_SecRev_seatTokenConstructorAliasing() public {
        address a = address(0xAAAA);
        SeatToken t = new SeatToken(a, a, a, 222e18);
        assertEq(t.totalSupply(), 1071e18);
        assertEq(t.balanceOf(a), 222e18, "allocations overwritten, 849 MNST never exist");
    }

    // SR-8 (LOW): SponsorshipVault.sweepSurplus has NO calldata-length check.
    function test_SecRev_vaultSweepTrailingCalldata() public {
        SponsorshipVault v = new SponsorshipVault(address(this), 500 ether);
        vm.deal(address(v), 1 ether);
        bytes memory cd = abi.encodePacked(
            bytes4(keccak256("sweepSurplus()")), bytes32(uint256(0xdead))
        );
        (bool ok,) = address(v).call(cd);
        assertTrue(ok, "trailing calldata accepted by sweepSurplus");
    }

    // SR-10 replaced: late seed at floor exhausts seats; future ETH then
    // stays in ledger and is released ONLY through capped buyback-burn,
    // never swept back to FeeRouter (no founder skim loop).
    function test_SecRev_lateSeedUsesBuybackNotSweep() public {
        buySeats(111e18);
        vm.warp(block.timestamp + 70 days); // marginal at 0.1x floor
        assertEq(auction.spotPrice(), 0.0222 ether, "marginal at 0.1x floor");
        seeder.seed();
        assertEq(seeder.pendingSeat(), 0, "entire carve deployed at floor");
        assertGt(seeder.pendingEth(), 4 ether, "seed ETH left over");
        buySeats(100e18);
        uint256 queued = seeder.pendingEth();
        assertGt(queued, 0);
        vm.expectRevert(bytes("nothing pending"));
        seeder.addLiquidity();
        assertFalse(_hasSelector(address(seeder), "sweepExhaustedEth()"), "sweep removed");
        uint256 feesBefore = router.pendingFees();
        uint256 seederBalBefore = address(seeder).balance;
        uint256 burnBefore = token.balanceOf(seeder.LP_BURN());
        vm.prank(attacker); // anyone can crank; caller gets nothing
        seeder.buybackBurn();
        assertGt(token.balanceOf(seeder.LP_BURN()), burnBefore, "MNST burned");
        assertLt(seeder.pendingEth(), queued, "ledger debited");
        assertLt(address(seeder).balance, seederBalBefore, "ETH left seeder");
        assertEq(router.pendingFees(), feesBefore, "not swept to FeeRouter");
        assertEq(attacker.balance, 0, "caller gets nothing");
    }

    function _hasSelector(address target, string memory sig) internal view returns (bool) {
        (bool ok,) = target.staticcall(abi.encodeWithSignature(sig));
        return ok;
    }

    // SR-9 (INFO): donated seats become sellable inventory again.
    function test_SecRev_auctionDonationResale() public {
        buySeats(10e18);
        assertEq(auction.sold(), 10e18);
        token.transfer(address(auction), 10e18);
        assertEq(auction.remaining(), 742e18);
        assertEq(auction.sold() + auction.remaining(), 752e18, "invariant 2 broken by donation");
        buySeats(10e18);
        assertEq(auction.sold(), 20e18);
    }
}
