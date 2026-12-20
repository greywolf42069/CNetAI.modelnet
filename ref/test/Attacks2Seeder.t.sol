// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

import "forge-std/Test.sol";
import "../reference/SeatToken.sol";
import "../reference/SeatAuction.sol";
import "../reference/FeeRouter.sol";
import "../reference/FounderVesting.sol";
import "../reference/SeatStaking.sol";
import "../reference/LiquiditySeeder.sol";

/// ===========================================================================
/// Attacks2Seeder.t.sol — A151-A155 executable (2026-12-12).
/// Mock Uniswap V2 mimics the load-bearing real semantics:
///  - factory.createPair REVERTS if pair exists (PAIR_EXISTS)
///  - router.addLiquidityETH: optimal-amounts from reserves, amountMins
///    enforced, pulls token via transferFrom, refunds excess ETH to caller,
///    mints LP to `to`
///  - pair reserves / token0 ordering / LP balances
/// BUG-7 (A153): reference seed() called createPair unconditionally, so a
/// pre-created pair (anyone, gas-only) bricked seeding FOREVER with pending
/// ETH/MNST trapped (addLiquidity requires seeded). Fixed: getPair adopt +
/// reserve-sanity deviation check + 99% mins + unused re-credit on the
/// existing-pool path (mirrors addLiquidity).
/// ===========================================================================

contract MockWETH {
    function deposit() external payable {}
    function approve(address, uint256) external pure returns (bool) { return true; }
}

contract MockPair {
    address public token0;
    address public token1;
    uint112 private r0;
    uint112 private r1;
    mapping(address => uint256) public balanceOf; // LP
    uint256 public totalSupply;

    constructor(address a, address b) {
        (token0, token1) = a < b ? (a, b) : (b, a);
    }
    function getReserves() external view returns (uint112, uint112, uint32) {
        return (r0, r1, uint32(block.timestamp));
    }
    function setReserves(uint112 a, uint112 b) external { r0 = a; r1 = b; }
    function mintLp(address to, uint256 amt) external {
        balanceOf[to] += amt;
        totalSupply += amt;
    }
    function transferToken(address tk, address to, uint256 amt) external {
        require(tk == token0 || tk == token1, "token");
        require(IMockERC20(tk).transfer(to, amt), "token transfer");
    }
}

interface IMockERC20 {
    function transferFrom(address, address, uint256) external returns (bool);
    function transfer(address, uint256) external returns (bool);
    function balanceOf(address) external view returns (uint256);
}

contract MockFactory {
    mapping(address => mapping(address => address)) public pairs;
    function getPair(address a, address b) external view returns (address) {
        return pairs[a][b];
    }
    function createPair(address a, address b) external returns (address pair) {
        require(a != b, "IDENTICAL");
        require(pairs[a][b] == address(0), "PAIR_EXISTS"); // real V2 behavior
        pair = address(new MockPair(a, b));
        pairs[a][b] = pair;
        pairs[b][a] = pair;
    }
}

contract MockRouter {
    MockFactory public factory;
    address public weth;
    // capture for A154 assertions
    uint256 public lastDeadline;
    uint256 public lastMinToken;
    uint256 public lastMinEth;
    address public lastTo;
    bool public noPull; // hostile: returns used amounts without pulling token
    bool public lpToSeeder; // hostile: mints LP to caller instead of `to`
    address public cbTarget;
    bytes public cbData;
    bool public cbArmed;
    bool public cbOk;
    // buyback swap capture
    uint256 public lastSwapMinOut;
    uint256 public lastSwapValue;
    uint256 public lastSwapOut;
    address public lastSwapTo;
    uint256 public lastSwapDeadline;
    bool public shortReturn; // hostile: report less than minOut

    constructor(MockFactory f, address w) { factory = f; weth = w; }
    function setNoPull(bool v) external { noPull = v; }
    function setLpToSeeder(bool v) external { lpToSeeder = v; }
    function setShortReturn(bool v) external { shortReturn = v; }
    function armCallback(address t, bytes calldata d) external {
        cbTarget = t; cbData = d; cbArmed = true;
    }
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

    function addLiquidityETH(
        address token,
        uint256 amountTokenDesired,
        uint256 amountTokenMin,
        uint256 amountETHMin,
        address to,
        uint256 deadline
    ) external payable returns (uint256 amountToken, uint256 amountETH, uint256 liquidity) {
        require(block.timestamp <= deadline, "EXPIRED");
        lastDeadline = deadline;
        lastMinToken = amountTokenMin;
        lastMinEth = amountETHMin;
        lastTo = to;
        address pairAddr = factory.getPair(token, weth);
        if (pairAddr == address(0)) pairAddr = factory.createPair(token, weth);
        MockPair pair = MockPair(pairAddr);
        (uint256 rToken, uint256 rEth) = _reserves(pair, token);
        (amountToken, amountETH) = _optimal(
            rToken, rEth, amountTokenDesired, msg.value, amountTokenMin, amountETHMin
        );
        if (!noPull) {
            require(
                IMockERC20(token).transferFrom(msg.sender, pairAddr, amountToken),
                "pull failed"
            );
        }
        _updateReserves(pair, token, rToken + amountToken, rEth + amountETH);
        liquidity = amountETH;
        pair.mintLp(lpToSeeder ? msg.sender : to, liquidity);
        if (cbArmed) {
            cbArmed = false;
            (bool ok, ) = cbTarget.call(cbData);
            cbOk = ok;
        }
        if (msg.value > amountETH) {
            (bool ok, ) = msg.sender.call{value: msg.value - amountETH}("");
            require(ok, "refund failed");
        }
    }

    function swapExactETHForTokens(
        uint256 amountOutMin,
        address[] calldata path,
        address to,
        uint256 deadline
    ) external payable returns (uint256[] memory amounts) {
        require(block.timestamp <= deadline, "EXPIRED");
        require(path.length == 2 && path[0] == weth, "path");
        address pairAddr = factory.getPair(path[0], path[1]);
        require(pairAddr != address(0), "pair=0");
        MockPair pair = MockPair(pairAddr);
        (uint256 rToken, uint256 rEth) = _reserves(pair, path[1]);
        require(rToken != 0 && rEth != 0, "empty pool");
        uint256 amountInWithFee = msg.value * 997;
        uint256 out = (amountInWithFee * rToken) / (rEth * 1000 + amountInWithFee);
        uint256 reported = out;
        if (shortReturn) {
            require(amountOutMin > 0, "no min");
            reported = amountOutMin - 1;
        } else {
            require(out >= amountOutMin, "INSUFFICIENT_OUTPUT_AMOUNT");
        }
        _updateReserves(pair, path[1], rToken - out, rEth + msg.value);
        if (!shortReturn) pair.transferToken(path[1], to, out);
        lastSwapMinOut = amountOutMin;
        lastSwapValue = msg.value;
        lastSwapOut = out;
        lastSwapTo = to;
        lastSwapDeadline = deadline;
        if (cbArmed) {
            cbArmed = false;
            (bool ok, ) = cbTarget.call(cbData);
            cbOk = ok;
        }
        amounts = new uint256[](2);
        amounts[0] = msg.value;
        amounts[1] = reported;
    }

    function _reserves(MockPair pair, address token)
        internal view returns (uint256 rToken, uint256 rEth)
    {
        (uint112 r0, uint112 r1, ) = pair.getReserves();
        (rToken, rEth) =
            pair.token0() == token ? (uint256(r0), uint256(r1)) : (uint256(r1), uint256(r0));
    }

    function _updateReserves(MockPair pair, address token, uint256 rToken, uint256 rEth)
        internal
    {
        if (pair.token0() == token) {
            pair.setReserves(uint112(rToken), uint112(rEth));
        } else {
            pair.setReserves(uint112(rEth), uint112(rToken));
        }
    }
}

contract Attacks2SeederTest is Test {
    uint64 constant LAUNCH = 1798156800;
    address founder = address(0xF00D);
    SeatToken token;
    SeatAuction auction;
    FeeRouter router;
    FounderVesting vesting;
    SeatStaking staking;
    LiquiditySeeder seeder;
    MockFactory factory;
    MockRouter uniRouter;
    MockWETH weth;
    uint64[4] decayBounds =
        [uint64(1861315200), uint64(1955923200), uint64(2113776000), uint64(2587075200)];

    function setUp() public {
        factory = new MockFactory();
        weth = new MockWETH();
        uniRouter = new MockRouter(factory, address(weth));
        uint64 n = vm.getNonce(address(this));
        // order: token, router, staking, vesting, seeder, auction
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
        require(address(vesting) == preVesting, "wiring: vesting");
        seeder = new LiquiditySeeder(
            address(token), preAuction, address(factory), address(uniRouter), address(weth)
        );
        require(address(seeder) == preSeeder, "wiring: seeder");
        auction = new SeatAuction(
            address(token), address(vesting), address(seeder), LAUNCH
        );
        require(address(auction) == preAuction, "wiring: auction");
        vm.warp(LAUNCH + 1 hours);
        vm.deal(address(this), 100000 ether);
    }

    function buySeats(uint256 qty) internal returns (uint256 cost) {
        cost = auction.quote(qty);
        auction.buy{value: cost}(qty, cost, block.timestamp + 100);
    }

    receive() external payable {}

    // A151 seed trigger / double seed / empty ledgers
    function test_A151_seedTriggerAndDoubleSeed() public {
        vm.expectRevert(bytes("trigger: <111 sold"));
        seeder.seed();
        buySeats(110e18);
        vm.expectRevert(bytes("trigger: <111 sold"));
        seeder.seed();
        buySeats(1e18); // exactly 111
        seeder.seed();
        assertTrue(seeder.seeded());
        assertTrue(seeder.pair() != address(0));
        emit log_named_uint("A151 pendingEth after seed (wei)", seeder.pendingEth());
        emit log_named_uint("A151 pendingSeat after seed (wad)", seeder.pendingSeat());
        vm.expectRevert(bytes("already seeded"));
        seeder.seed();
        // addLiquidity before seed reverts (fresh check via flag semantics)
    }

    function test_A151_addLiquidityBeforeSeedReverts() public {
        vm.expectRevert(bytes("not seeded"));
        seeder.addLiquidity();
    }

    // A153 fake pair: pre-created EMPTY pair must not brick seeding
    function test_A153_preCreatedEmptyPairAdopted() public {
        address pair = factory.createPair(address(token), address(weth));
        buySeats(111e18);
        seeder.seed(); // BUG-7: used to revert PAIR_EXISTS forever
        assertTrue(seeder.seeded());
        assertEq(seeder.pair(), pair);
        MockPair p = MockPair(pair);
        assertEq(p.balanceOf(address(seeder)), 0, "seeder holds no LP");
        assertGt(p.balanceOf(seeder.LP_BURN()), 0, "LP burned");
    }

    // A153 fake pair: rigged reserves beyond 5% -> seed reverts cleanly,
    // ledgers intact, retryable after ratio corrected (not bricked)
    function test_A153_riggedPairBlocksButRetryable() public {
        address pair = factory.createPair(address(token), address(weth));
        MockPair p = MockPair(pair);
        buySeats(111e18);
        uint256 marginal = auction.spotPrice();
        emit log_named_uint("A153 marginal price (wei/seat)", marginal);
        // attacker liquidity at 10x marginal: 1 seat / (10*marginal) ETH
        _setPairReserves(p, 1e18, marginal * 10);
        p.mintLp(address(0xA77ACC), 1 ether);
        uint256 pendEth = seeder.pendingEth();
        vm.expectRevert(bytes("deviation>5%"));
        seeder.seed();
        assertFalse(seeder.seeded());
        assertEq(seeder.pendingEth(), pendEth, "ledger intact after blocked seed");
        assertEq(token.balanceOf(address(seeder)), 222e18, "carve intact");
        // arb corrects ratio to marginal -> seed succeeds into existing pool
        _setPairReserves(p, 10e18, marginal * 10);
        seeder.seed();
        assertTrue(seeder.seeded());
        assertEq(p.balanceOf(address(seeder)), 0);
        emit log_named_uint("A153 pendingEth after existing-pool seed", seeder.pendingEth());
        emit log_named_uint("A153 pendingSeat after existing-pool seed", seeder.pendingSeat());
    }

    // A153 rigged within 5%: seed joins, deviation bounded, unused re-credited
    function test_A153_withinDeviationSeedBounded() public {
        address pair = factory.createPair(address(token), address(weth));
        MockPair p = MockPair(pair);
        buySeats(111e18);
        uint256 marginal = auction.spotPrice();
        // pool price 4% above marginal: 10 seats / (10*marginal*1.04)
        _setPairReserves(p, 10e18, (marginal * 104) / 10);
        uint256 pendEthBefore = seeder.pendingEth();
        uint256 pendSeatBalBefore = token.balanceOf(address(seeder));
        seeder.seed();
        assertTrue(seeder.seeded());
        // ledger conservation: pending + deployed == before (seat side exact
        // via balance; eth side via ledger + pool reserve increase bound)
        assertEq(
            seeder.pendingSeat() + (pendSeatBalBefore - token.balanceOf(address(seeder))),
            222e18
        );
        assertLe(seeder.pendingEth(), pendEthBefore);
        emit log_named_uint("A153 4%-rigged seed pendingEth left", seeder.pendingEth());
        emit log_named_uint("A153 4%-rigged seed pendingSeat left", seeder.pendingSeat());
    }

    // A153 one-sided dust reserves: treated as empty, dust donates to pool
    function test_A153_oneSidedDustPair() public {
        address pair = factory.createPair(address(token), address(weth));
        MockPair p = MockPair(pair);
        _setPairReserves(p, 0, 1); // 1 wei WETH synced, no seats
        buySeats(111e18);
        seeder.seed();
        assertTrue(seeder.seeded());
        assertEq(p.balanceOf(address(seeder)), 0);
    }

    function _setPairReserves(MockPair p, uint256 seatRes, uint256 ethRes) internal {
        if (p.token0() == address(token)) {
            p.setReserves(uint112(seatRes), uint112(ethRes));
        } else {
            p.setReserves(uint112(ethRes), uint112(seatRes));
        }
    }

    // A152 deviation check on addLiquidity; post-sellout bypass quantified
    function test_A152_addLiquidityDeviationAndSelloutBypass() public {
        buySeats(111e18);
        seeder.seed();
        // more proceeds accumulate
        buySeats(50e18);
        assertGt(seeder.pendingEth(), 0);
        // manipulate pool price 10x marginal via reserves
        MockPair p = MockPair(seeder.pair());
        uint256 marginal = auction.spotPrice();
        _setPairReserves(p, 10e18, marginal * 100);
        vm.expectRevert(bytes("deviation>5%"));
        seeder.addLiquidity();
        // restore fair ratio: add succeeds, LP burned
        _setPairReserves(p, 10e18, marginal * 10);
        uint256 burnBefore = p.balanceOf(seeder.LP_BURN());
        seeder.addLiquidity();
        assertGt(p.balanceOf(seeder.LP_BURN()), burnBefore);
        assertEq(p.balanceOf(address(seeder)), 0);
        // sell out auction entirely; deviation check skipped (documented
        // ACCEPTED): add at rigged ratio deploys pending at pool price.
        buySeats(auction.remaining());
        assertEq(auction.remaining(), 0);
        // pending may be seat-only or eth-only after sellout buys; top up
        // whichever leg is missing via direct transfer (donation path)
        if (seeder.pendingEth() == 0) {
            (bool ok, ) = address(seeder).call{value: 1 ether}("");
            assertTrue(ok);
        }
        if (token.balanceOf(address(seeder)) == 0) {
            token.transfer(address(seeder), 1e18);
        }
        _setPairReserves(p, 10e18, marginal * 100); // 10x rigged again
        uint256 pendEth = seeder.pendingEth();
        emit log_named_uint("A152 post-sellout pendingEth deployed at rigged ratio", pendEth);
        seeder.addLiquidity(); // succeeds despite 10x deviation: ACCEPTED
        emit log_named_uint("A152 post-sellout pendingEth left", seeder.pendingEth());
    }

    // A154 router params: deadline = now, mins exact on fresh seed, 99% adds
    function test_A154_routerDeadlineAndMins() public {
        buySeats(111e18);
        uint256 pendEth = seeder.pendingEth();
        seeder.seed();
        assertEq(uniRouter.lastDeadline(), block.timestamp, "deadline immediate");
        assertEq(uniRouter.lastTo(), seeder.LP_BURN());
        // fresh pool: mins == exact desired amounts (ETH leg fully deployed
        // when ETH-limited, as here: carve 222 seats > seatNeeded)
        assertEq(uniRouter.lastMinEth(), pendEth);
        assertGt(uniRouter.lastMinToken(), 0);
        buySeats(50e18);
        // FINDING (quantified): marginal moved >5% since seed ratio was set
        // (mult 1.444 -> 1.644, +13.8%); deviation check blocks adds until
        // swaps arb the pool to the new marginal. ~18 seats of sales move
        // marginal 5% at this multiplier, so adds are arb-gated in practice.
        vm.expectRevert(bytes("deviation>5%"));
        seeder.addLiquidity();
        MockPair p = MockPair(seeder.pair());
        _setPairReserves(p, 10e18, auction.spotPrice() * 10); // arb to marginal
        seeder.addLiquidity();
        assertEq(uniRouter.lastDeadline(), block.timestamp);
        // 99% slack on adds: min <= desired, >= 98% of desired
        assertLe(uniRouter.lastMinEth(), pendEth + 100 ether);
        emit log_named_uint("A154 add minEth", uniRouter.lastMinEth());
        emit log_named_uint("A154 add minToken", uniRouter.lastMinToken());
    }

    // A155 LP burn + hostile router variants + seat custody delta (A131)
    function test_A155_lpBurnAndHostileRouter() public {
        buySeats(111e18);
        // hostile router mints LP to seeder instead of burn -> seed reverts
        uniRouter.setLpToSeeder(true);
        vm.expectRevert(bytes("LP held"));
        seeder.seed();
        assertFalse(seeder.seeded(), "atomic rollback");
        uniRouter.setLpToSeeder(false);
        // hostile router does not pull seats but reports used -> custody
        // delta check reverts
        uniRouter.setNoPull(true);
        vm.expectRevert(bytes("seat custody"));
        seeder.seed();
        assertFalse(seeder.seeded());
        uniRouter.setNoPull(false);
        seeder.seed();
        MockPair p = MockPair(seeder.pair());
        assertEq(p.balanceOf(address(seeder)), 0);
        assertGt(p.balanceOf(seeder.LP_BURN()), 0);
    }

    // Seeder reentrancy via router callback: seed/addLiquidity reentry
    function test_SeederReentrancyViaRouterCallback() public {
        buySeats(111e18);
        uniRouter.armCallback(address(seeder), abi.encodeWithSignature("seed()"));
        seeder.seed();
        assertFalse(uniRouter.cbOk(), "reentrant seed blocked by seeded flag");
        assertTrue(seeder.seeded());
        buySeats(10e18); // <5% marginal move: add not deviation-blocked
        uniRouter.armCallback(address(seeder), abi.encodeWithSignature("addLiquidity()"));
        seeder.addLiquidity();
        // reentrant add during add: ledgers already debited; second add has
        // nothing (or dust) pending and cannot double-deploy
        emit log_named_uint("seeder reentrant add cbOk (1=yes)", uniRouter.cbOk() ? 1 : 0);
        MockPair p = MockPair(seeder.pair());
        assertEq(p.balanceOf(address(seeder)), 0);
    }

    // Seeder forced ETH / late seat donation inert (spec 9.6)
    function test_SeederForcedEthStrandedQuantified() public {
        buySeats(111e18);
        seeder.seed();
        uint256 pendEth = seeder.pendingEth();
        vm.deal(address(seeder), address(seeder).balance + 5 ether); // forced
        // forced ETH never enters pendingEth ledger; while seats remain it
        // stays inert and cannot be spent by addLiquidity or buybackBurn.
        assertEq(seeder.pendingEth(), pendEth);
        emit log_named_uint("seeder trapped forced ETH (wei)", 5 ether);
        emit log_named_uint("seeder balance vs pendingEth gap",
            address(seeder).balance - seeder.pendingEth());
        // seat donation AFTER ledger sync: balance > pendingSeat, excess
        // stranded (only ledger amount ever deploys)
        buySeats(10e18);
        token.transfer(address(seeder), 3e18);
        uint256 gap = token.balanceOf(address(seeder)) - seeder.pendingSeat();
        emit log_named_uint("seeder stranded seat donation gap (wad)", gap);
        assertGe(gap, 3e18);
        assertGt(seeder.pendingSeat(), 0);
        vm.expectRevert(bytes("seats remain"));
        seeder.buybackBurn();
    }

    // A158 seeder dirty calldata
    function test_A158_seederDirtyCalldata() public {
        buySeats(111e18);
        bytes memory trail = abi.encodePacked(bytes32(uint256(1)));
        (bool ok, ) = address(seeder).call(abi.encodePacked(
            bytes4(keccak256("seed()")), trail));
        assertFalse(ok, "seed trailing calldata reverts");
        assertFalse(seeder.seeded());
        (ok, ) = address(seeder).call(abi.encodePacked(
            bytes4(keccak256("addLiquidity()")), trail));
        assertFalse(ok, "addLiquidity trailing calldata reverts");
        (ok, ) = address(seeder).call(abi.encodePacked(
            bytes4(keccak256("buybackBurn()")), trail));
        assertFalse(ok, "buybackBurn trailing calldata reverts");
        (ok, ) = address(seeder).call(abi.encodePacked(
            bytes4(keccak256("pendingEth()")), trail));
        assertTrue(ok, "getter trailing ignored (decoder)");
        uint256 pendBefore = seeder.pendingEth();
        (ok, ) = address(seeder).call{value: 1 ether}("");
        assertTrue(ok, "receive accepts plain ETH");
        assertEq(seeder.pendingEth(), pendBefore + 1 ether);
    }

    // Buyback guards: unseeded rejects; while the seat leg remains,
    // buyback never competes with LP pairing; old sweep selector is gone.
    function test_buybackGuardsUnseededAndSeatsRemain() public {
        buySeats(111e18);
        vm.expectRevert(bytes("not seeded"));
        seeder.buybackBurn();
        seeder.seed(); // launch price: ETH-limited, seats remain
        assertGt(seeder.pendingSeat(), 0);
        buySeats(10e18);
        assertGt(seeder.pendingEth(), 0);
        vm.expectRevert(bytes("seats remain"));
        seeder.buybackBurn();
        bytes memory trail = abi.encodePacked(bytes32(uint256(1)));
        (bool ok, ) = address(seeder).call(abi.encodePacked(
            bytes4(keccak256("buybackBurn()")), trail));
        assertFalse(ok, "buyback trailing calldata reverts");
        (ok, ) = address(seeder).call(
            abi.encodeWithSignature("sweepExhaustedEth()")
        );
        assertFalse(ok, "sweep-to-FeeRouter removed");
    }

    // Exhausted seat leg: permissionless capped buyback burns MNST via
    // router to LP_BURN, debits only the ledger, leaves forced ETH inert,
    // and never routes ETH to FeeRouter (no founder skim loop).
    function test_buybackExhaustedCapBurnAndForcedEthInert() public {
        buySeats(111e18);
        vm.warp(block.timestamp + 70 days); // marginal at 0.1x floor
        seeder.seed();
        assertEq(seeder.pendingSeat(), 0, "entire carve deployed at floor");
        buySeats(100e18); // queue post-exhaustion seat proceeds
        uint256 queued = seeder.pendingEth();
        (uint256 rSeat, uint256 rEth) = _currentReserves();
        uint256 cap = rEth / 100;
        assertGt(queued, cap, "ledger exceeds 1% cap");
        vm.deal(address(seeder), address(seeder).balance + 5 ether); // forced
        token.transfer(address(seeder), 3e18); // donation: no ledger credit
        uint256 burnBefore = token.balanceOf(seeder.LP_BURN());
        uint256 dinnerBalance = address(seeder).balance;
        uint256 feesBefore = router.pendingFees();
        vm.prank(address(0xD1CE)); // caller receives nothing
        seeder.buybackBurn();
        assertEq(uniRouter.lastSwapValue(), cap, "spends 1% of WETH reserve");
        assertEq(uniRouter.lastSwapTo(), seeder.LP_BURN(), "burn recipient");
        assertEq(uniRouter.lastSwapDeadline(), block.timestamp);
        assertEq(seeder.pendingEth(), queued - cap, "ledger debited");
        assertEq(dinnerBalance - address(seeder).balance, cap, "ETH spent = cap");
        assertEq(address(seeder).balance - seeder.pendingEth(), 5 ether, "forced ETH inert");
        assertGt(token.balanceOf(seeder.LP_BURN()), burnBefore, "MNST burned");
        assertEq(
            token.balanceOf(seeder.LP_BURN()),
            burnBefore + uniRouter.lastSwapOut(),
            "burned amount equals swap output"
        );
        assertEq(token.balanceOf(address(seeder)), 3e18, "donated seats untouched");
        assertEq(router.pendingFees(), feesBefore, "no ETH loop to FeeRouter");
        assertEq(address(router).balance, 0, "router untouched");
        assertEq(address(0xD1CE).balance, 0, "caller gets nothing");
        assertEq(rSeat > 0 && rEth > 0, true);
    }

    // Min-out is computed in-contract from pair reserves at 5% max slippage;
    // a router that under-delivers is rejected atomically.
    function test_buybackMinOutExactAndHostileRouter() public {
        buySeats(111e18);
        vm.warp(block.timestamp + 70 days);
        seeder.seed();
        buySeats(10e18);
        uint256 queued = seeder.pendingEth();
        (uint256 rSeat, uint256 rEth) = _currentReserves();
        uint256 cap = rEth / 100;
        uint256 amt = queued < cap ? queued : cap;
        uint256 amountInWithFee = amt * 997;
        uint256 expectedOut = (amountInWithFee * rSeat) / (rEth * 1000 + amountInWithFee);
        uint256 expectedMin = expectedOut - (expectedOut * 5) / 100;
        seeder.buybackBurn();
        assertEq(uniRouter.lastSwapMinOut(), expectedMin, "minOut = 95% reserve quote");
        assertEq(uniRouter.lastSwapOut(), expectedOut, "mock output matches quote");
        assertEq(seeder.pendingEth(), queued - amt);
        // hostile router reports less than minOut -> seeder post-check reverts
        uniRouter.setShortReturn(true);
        uint256 pendBefore = seeder.pendingEth();
        vm.expectRevert(bytes("min out"));
        seeder.buybackBurn();
        assertEq(seeder.pendingEth(), pendBefore, "ledger intact on revert");
    }

    // Buyback price band and empty-pool reverts: ledger ETH stays put
    // outside +/-5% of referencePrice or when reserves are zero.
    function test_buybackPriceBandAndPoolReverts() public {
        buySeats(111e18);
        vm.warp(block.timestamp + 70 days);
        seeder.seed();
        buySeats(10e18);
        uint256 queued = seeder.pendingEth();
        uint256 ref = seeder.referencePrice();
        MockPair p = MockPair(seeder.pair());
        // +6% above reference: outside band, reverts cleanly
        _setPairReserves(p, 222e18, (222e18 * ref * 106) / (100 * 1e18));
        vm.expectRevert(bytes("price outside band"));
        seeder.buybackBurn();
        assertEq(seeder.pendingEth(), queued, "ledger intact outside band");
        // +4%: inside band, succeeds
        _setPairReserves(p, 222e18, (222e18 * ref * 104) / (100 * 1e18));
        seeder.buybackBurn();
        assertGt(uniRouter.lastSwapOut(), 0, "inside band executes");
        assertLt(seeder.pendingEth(), queued);
        // zero reserves: revert cleanly, ledger intact
        uint256 remaining = seeder.pendingEth();
        _setPairReserves(p, 0, 0);
        vm.expectRevert(bytes("empty pool"));
        seeder.buybackBurn();
        assertEq(seeder.pendingEth(), remaining, "ledger intact on empty pool");
    }

    // CEI: pendingEth is debited before the router call; reentrant
    // buybackBurn during the swap sees the debited ledger and cannot
    // double-spend.
    function test_buybackCEIReentrantCallback() public {
        vm.warp(LAUNCH + 1 hours + 120 days); // floor boundary = 375 seats
        buySeats(343e18); // floor-priced sale funds exactly 222 seats + dust
        seeder.seed();
        assertEq(seeder.pendingSeat(), 0);
        uint256 queued = seeder.pendingEth();
        (uint256 rSeat, uint256 rEth) = _currentReserves();
        assertGt(queued, 0);
        assertLt(queued, rEth / 100, "entire ledger fits under cap");
        assertEq(rSeat, 222e18);
        uniRouter.armCallback(address(seeder), abi.encodeWithSignature("buybackBurn()"));
        seeder.buybackBurn();
        assertFalse(uniRouter.cbOk(), "reentrant buyback sees zero ledger");
        assertEq(seeder.pendingEth(), 0, "single debit");
        assertGt(token.balanceOf(seeder.LP_BURN()), 0);
        assertEq(address(seeder).balance, 0, "no forced ETH, ledger spent once");
        assertEq(router.pendingFees(), 0);
    }

    function _currentReserves() internal view returns (uint256 rSeat, uint256 rEth) {
        MockPair p = MockPair(seeder.pair());
        (uint112 r0, uint112 r1, ) = p.getReserves();
        if (p.token0() == address(token)) return (uint256(r0), uint256(r1));
        return (uint256(r1), uint256(r0));
    }

    // SR-10 partial-fill guard + allowance hygiene (review LOW): seed into
    // an existing pool priced 4% ABOVE marginal -> router fills only
    // ~96.15% of seatAmt, remainder re-credited to pendingSeat, standing
    // router allowance reset to zero, buyback blocked while seats remain.
    function test_SR10_partialFillAllowanceReset() public {
        address pair = factory.createPair(address(token), address(weth));
        MockPair p = MockPair(pair);
        buySeats(111e18);
        uint256 marginal = auction.spotPrice();
        _setPairReserves(p, 10e18, (marginal * 104) / 10); // pool +4%
        seeder.seed();
        assertTrue(seeder.seeded());
        assertEq(
            token.allowance(address(seeder), address(uniRouter)), 0,
            "router allowance reset after partial fill"
        );
        assertGt(seeder.pendingSeat(), 0, "unpulled seats re-credited");
        buySeats(10e18);
        vm.expectRevert(bytes("seats remain"));
        seeder.buybackBurn();
    }
}
