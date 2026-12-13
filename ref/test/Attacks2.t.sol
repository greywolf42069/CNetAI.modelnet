// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

import "forge-std/Test.sol";
import "../reference/SeatToken.sol";
import "../reference/SeatAuction.sol";
import "../reference/SponsorshipVault.sol";
import "../reference/FeeRouter.sol";
import "../reference/FounderVesting.sol";
import "../reference/SeatStaking.sol";
import "../reference/BountyReserve.sol";

/// ===========================================================================
/// Attacks2.t.sol — adversary batch 3 executable lane, A131-A160 (2026-12-12).
/// A121-A130 live in Attacks.t.sol. Seeder attacks A151-A155 live in
/// Attacks2Seeder.t.sol (mock Uniswap). Every test names its adversary entry.
/// Honest failures found by this lane were fixed in the reference + spec
/// (see CONTRACT_SPEC changelog 2026-12-12 adversary-executable entry):
///   BUG-1 FeeRouter dust distribute brick (A145/A143)
///   BUG-2 BountyReserve election overwrite + voted-key collision (A148)
///   BUG-3 SeatAuction.quote wrap to 0 at q >= 2^255 (A135/A136)
///   BUG-4 no balance-delta checks on token value moves (A131/A147)
///   BUG-5 returndata-copy bomb in auction helpers (A159/A056)
///   BUG-6 trailing calldata accepted on state-changing fns (A158/A055, spec 7)
///   BUG-7 LiquiditySeeder fake-pair permanent brick (A153, seeder file)
///   BUG-8 FeeRouter decay bounds not required ascending (A157)
/// ===========================================================================

// ---------------------------------------------------------------------------
// Mocks
// ---------------------------------------------------------------------------

/// Receiver that can be toggled to revert; optionally fires one callback.
contract CallbackReceiver {
    bool public accept = true;
    bool public hookCalled;
    address public cbTarget;
    bytes public cbData;
    uint256 public cbValue;
    bool public cbArmed;
    bool public cbOk;
    uint256 public receivedTotal;
    // read-only-reentrancy observations
    uint256 public obsA;
    uint256 public obsB;
    address public obsTarget;
    bytes public obsCallA;
    bytes public obsCallB;

    function setAccept(bool a) external { accept = a; }
    function arm(address t, bytes calldata d) external { cbTarget = t; cbData = d; cbArmed = true; }
    function armValue(address t, bytes calldata d, uint256 v) external {
        cbTarget = t; cbData = d; cbValue = v; cbArmed = true;
    }
    function observe(address t, bytes calldata a, bytes calldata b) external {
        obsTarget = t; obsCallA = a; obsCallB = b;
    }
    function exec(address t, bytes calldata d) external payable returns (bool ok) {
        (ok, ) = t.call{value: msg.value}(d);
    }
    function execOwn(address t, bytes calldata d, uint256 v) external returns (bool ok) {
        (ok, ) = t.call{value: v}(d);
    }
    receive() external payable {
        require(accept, "nope");
        hookCalled = true;
        receivedTotal += msg.value;
        if (obsTarget != address(0)) {
            (, bytes memory ra) = obsTarget.staticcall(obsCallA);
            if (ra.length == 32) obsA = abi.decode(ra, (uint256));
            if (obsCallB.length > 0) {
                (, bytes memory rb) = obsTarget.staticcall(obsCallB);
                if (rb.length == 32) obsB = abi.decode(rb, (uint256));
            }
        }
        if (cbArmed) {
            cbArmed = false;
            (bool ok, ) = cbTarget.call{value: cbValue}(cbData);
            cbOk = ok;
        }
    }
}

/// Fake / hook token. Modes: honest ledger, no-move (returns true, moves
/// nothing), hook (fires callback mid-transferFrom/transfer), false-return,
/// no-returndata. balanceOf always reports the internal ledger honestly —
/// the A131 residual is a token that also lies about balanceOf, which only
/// deploy-ceremony sibling verification can exclude.
contract FakeToken {
    mapping(address => uint256) public bal;
    mapping(address => mapping(address => uint256)) public allow;
    bool public noMove;
    bool public falseReturn;
    bool public noReturn;
    address public hookTarget;
    bytes public hookData;
    bool public hookArmed;

    function mint(address to, uint256 amt) external { bal[to] += amt; }
    function setNoMove(bool v) external { noMove = v; }
    function setFalseReturn(bool v) external { falseReturn = v; }
    function setNoReturn(bool v) external { noReturn = v; }
    function armHook(address t, bytes calldata d) external {
        hookTarget = t; hookData = d; hookArmed = true;
    }
    function balanceOf(address a) external view returns (uint256) { return bal[a]; }
    function approve(address s, uint256 amt) external returns (bool) {
        allow[msg.sender][s] = amt;
        return true;
    }
    function allowance(address o, address s) external view returns (uint256) {
        return allow[o][s];
    }
    function _fire() internal {
        if (hookArmed) {
            hookArmed = false;
            (bool ok, ) = hookTarget.call(hookData);
            ok; // hook result recorded by target side effects
        }
    }
    function transfer(address to, uint256 amt) external returns (bool) {
        if (falseReturn) return false;
        if (!noMove) {
            require(bal[msg.sender] >= amt, "bal");
            bal[msg.sender] -= amt;
            bal[to] += amt;
        }
        _fire();
        if (noReturn) {
            assembly { return(0, 0) }
        }
        return true;
    }
    function transferFrom(address from, address to, uint256 amt) external returns (bool) {
        if (falseReturn) return false;
        if (!noMove) {
            require(bal[from] >= amt, "bal");
            bal[from] -= amt;
            bal[to] += amt;
        }
        _fire();
        if (noReturn) {
            assembly { return(0, 0) }
        }
        return true;
    }
}

/// ERC777-style hook recipient: hook() is called by FakeToken mid-transfer;
/// the actor then calls its target as ITSELF (msg.sender == actor), which is
/// the real hook-reentrancy shape.
contract HookActor {
    address public target;
    bytes public data;
    bool public hookOk;
    function arm(address t, bytes calldata d) external { target = t; data = d; }
    function hook() external {
        (bool ok, ) = target.call(data);
        hookOk = ok;
    }
    function exec(address t, bytes calldata d) external returns (bool ok) {
        (ok, ) = t.call(d);
    }
}

/// Honest ledger, but balanceOf/transfer return a valid first word followed
/// by a huge returndata bomb (A159).
contract BombToken {
    mapping(address => uint256) public bal;
    uint256 public bombBytes = 2_000_000;
    function mint(address to, uint256 amt) external { bal[to] += amt; }
    function _bomb(uint256 word) internal view {
        uint256 n = bombBytes;
        assembly {
            mstore(0, word)
            return(0, add(32, n))
        }
    }
    function balanceOf(address a) external view returns (uint256) {
        _bomb(bal[a]);
        return 0; // unreachable
    }
    function transfer(address to, uint256 amt) external returns (bool) {
        require(bal[msg.sender] >= amt, "bal");
        bal[msg.sender] -= amt;
        bal[to] += amt;
        _bomb(1);
        return true; // unreachable
    }
}

/// Event clone for A160: identical event signatures, different emitter.
contract EventClone {
    event Distributed(uint256 founder, uint256 reserve, uint256 staking);
    event Sponsored(bytes32 indexed artifactId, address indexed sponsor, uint128 net, uint128 fee, string manifestURI);
    function fakeDistribute() external { emit Distributed(35 ether, 40 ether, 20 ether); }
    function fakeSponsor(bytes32 id) external {
        emit Sponsored(id, msg.sender, 0.97 ether, 0.03 ether, "ipfs://fake");
    }
}

// ---------------------------------------------------------------------------
// Harness
// ---------------------------------------------------------------------------

contract Attacks2Test is Test {
    uint64 constant LAUNCH = 1798156800;
    address founder = address(0xF00D);
    address mdinu = address(0x1071);
    SeatToken token;
    SeatAuction auction;
    SponsorshipVault vault;
    FeeRouter router;
    FounderVesting vesting;
    SeatStaking staking;
    BountyReserve reserve;
    uint64[4] decayBounds =
        [uint64(1861315200), uint64(1955923200), uint64(2113776000), uint64(2587075200)];

    function deploySystem(address founder_, address mdinu_) internal {
        uint64 n = vm.getNonce(address(this));
        address preAuction = vm.computeCreateAddress(address(this), n + 5);
        address preVesting = vm.computeCreateAddress(address(this), n + 4);
        address preStaking = vm.computeCreateAddress(address(this), n + 3);
        address preRouter = vm.computeCreateAddress(address(this), n + 2);
        token = new SeatToken(preAuction, preVesting, address(0x5EED), 222e18);
        reserve = new BountyReserve(preStaking, preRouter);
        router = new FeeRouter(founder_, address(reserve), preStaking, mdinu_, decayBounds);
        staking = new SeatStaking(address(token), address(router), 0.1e18, address(reserve));
        vesting = new FounderVesting(founder_, address(token), LAUNCH, 78_883_200);
        auction = new SeatAuction(
            address(token), address(vesting), address(reserve), address(0x5EED), LAUNCH
        );
        vault = new SponsorshipVault(address(router), 500 ether);
    }

    function setUp() public {
        deploySystem(founder, mdinu);
        vm.warp(LAUNCH + 1 hours);
        vm.deal(address(this), 100000 ether);
    }

    function buySeats(uint256 qty) internal returns (uint256 cost) {
        cost = auction.quote(qty);
        auction.buy{value: cost}(qty, cost, block.timestamp + 100);
    }

    function buyFor(address who, uint256 qty) internal returns (uint256 cost) {
        cost = auction.quote(qty);
        vm.deal(who, who.balance + cost);
        vm.prank(who);
        auction.buy{value: cost}(qty, cost, block.timestamp + 100);
    }

    function stakeFor(address who, uint256 qty) internal {
        vm.startPrank(who);
        token.approve(address(staking), qty);
        staking.stake(qty);
        vm.stopPrank();
    }

    function fundRouter(uint256 amt) internal {
        (bool ok, ) = address(router).call{value: amt}("");
        assertTrue(ok);
    }

    receive() external payable {}

    // =======================================================================
    // A131 / A147 — fake-token + hook-token value moves (balance-delta, BUG-4)
    // =======================================================================

    function test_A131_fakeTokenStakeReverts() public {
        FakeToken fake = new FakeToken();
        SeatStaking st2 = new SeatStaking(address(fake), address(router), 0.1e18, address(reserve));
        fake.mint(address(this), 10e18);
        fake.setNoMove(true); // transferFrom returns true, moves nothing
        vm.expectRevert(bytes("stake custody"));
        st2.stake(10e18);
        assertEq(st2.staked(address(this)), 0);
        assertEq(st2.totalStaked(), 0);
    }

    function test_A147_hookTokenUnstakeDuringStakeReverts() public {
        FakeToken fake = new FakeToken();
        SeatStaking st2 = new SeatStaking(address(fake), address(router), 0.1e18, address(reserve));
        address victim = address(0x1111);
        fake.mint(victim, 100e18);
        vm.prank(victim);
        st2.stake(100e18);
        // attacker contract stakes; token hook fires mid-transferFrom and
        // attacker reenters unstake(10) to pull victim custody before its
        // own tokens arrive. Custody delta must catch the shortfall.
        HookActor attacker = new HookActor();
        fake.mint(address(attacker), 10e18);
        attacker.arm(address(st2), abi.encodeWithSignature("unstake(uint256)", 10e18));
        fake.armHook(address(attacker), abi.encodeWithSignature("hook()"));
        bool ok = attacker.exec(
            address(st2), abi.encodeWithSignature("stake(uint256)", 10e18)
        );
        assertFalse(ok, "hook unstake-during-stake must revert whole stake");
        assertEq(fake.bal(address(st2)), 100e18, "victim custody intact");
        assertEq(st2.staked(victim), 100e18);
        assertEq(st2.staked(address(attacker)), 0);
        assertEq(fake.bal(address(attacker)), 10e18, "attacker tokens restored");
    }

    function test_A147_benignHookStakeSucceeds() public {
        FakeToken fake = new FakeToken();
        SeatStaking st2 = new SeatStaking(address(fake), address(router), 0.1e18, address(reserve));
        fake.mint(address(this), 10e18);
        // hook reads a view only; custody delta is correct -> succeeds
        fake.armHook(address(st2), abi.encodeWithSignature("totalStaked()"));
        st2.stake(10e18);
        assertEq(st2.staked(address(this)), 10e18);
        // unstake with no-move token must also revert (ledger preserved)
        fake.setNoMove(true);
        vm.expectRevert(bytes("unstake custody"));
        st2.unstake(10e18);
        assertEq(st2.staked(address(this)), 10e18);
    }

    function test_A131_fakeTokenAuctionBuyReverts() public {
        FakeToken fake = new FakeToken();
        SeatAuction a2 = new SeatAuction(
            address(fake), address(vesting), address(reserve), address(0x5EED), LAUNCH
        );
        fake.mint(address(a2), 742e18);
        fake.setNoMove(true);
        uint256 cost = a2.quote(1e18);
        uint256 balBefore = address(this).balance;
        vm.expectRevert(bytes("seat custody"));
        a2.buy{value: cost}(1e18, cost, block.timestamp + 100);
        assertEq(address(this).balance, balBefore, "buyer ETH intact");
        assertEq(a2.sold(), 0);
        // false-return token also reverts
        fake.setNoMove(false);
        fake.setFalseReturn(true);
        vm.expectRevert(bytes("seat transfer failed"));
        a2.buy{value: cost}(1e18, cost, block.timestamp + 100);
        // no-returndata but honest move: tolerated, delta check is the guard
        fake.setFalseReturn(false);
        fake.setNoReturn(true);
        a2.buy{value: cost}(1e18, cost, block.timestamp + 100);
        assertEq(fake.bal(address(this)), 1e18);
    }

    function test_A131_fakeTokenVestingReleaseReverts() public {
        FakeToken fake = new FakeToken();
        FounderVesting v2 = new FounderVesting(founder, address(fake), LAUNCH, 78_883_200);
        fake.mint(address(v2), 107e18);
        fake.setNoMove(true);
        vm.warp(LAUNCH + 78_883_200); // fully vested
        vm.expectRevert(bytes("seat custody"));
        v2.release();
        assertEq(v2.seatReleased(), 0);
    }

    function test_A131_realTokenHasNoHook() public {
        CallbackReceiver recv = new CallbackReceiver();
        buySeats(2e18);
        token.transfer(address(recv), 1e18);
        assertFalse(recv.hookCalled(), "plain ERC-20: no tokensReceived hook");
        // stake/unstake of real MNST never calls back into staker contract
        CallbackReceiver staker = new CallbackReceiver();
        token.transfer(address(staker), 1e18);
        vm.startPrank(address(staker));
        token.approve(address(staking), 1e18);
        staking.stake(1e18);
        staking.unstake(1e18);
        vm.stopPrank();
        assertFalse(staker.hookCalled());
    }

    // =======================================================================
    // A132 allowance race (ACCEPTED, quantified) / A133 zero-address
    // =======================================================================

    function test_A132_allowanceRaceQuantified() public {
        buySeats(10e18);
        address spender = address(0x9999);
        token.approve(spender, 100); // owner intends to reduce to 50
        vm.prank(spender);
        token.transferFrom(address(this), spender, 100); // front-run spend
        token.approve(spender, 50);
        vm.prank(spender);
        token.transferFrom(address(this), spender, 50);
        // ACCEPTED classic ERC-20 race: 150 spent vs 50 final intent.
        // Mitigation is frontend approve-exact / approve-0-first, not contract.
        assertEq(token.balanceOf(spender), 150);
        // infinite approval is not decremented (canonical semantics)
        token.approve(spender, type(uint256).max);
        vm.prank(spender);
        token.transferFrom(address(this), spender, 1e18);
        assertEq(token.allowance(address(this), spender), type(uint256).max);
    }

    function test_A133_zeroAddressAndSelf() public {
        buySeats(2e18);
        vm.expectRevert();
        token.transfer(address(0), 1);
        vm.expectRevert();
        token.approve(address(0), 1);
        token.approve(address(this), 1e18);
        vm.expectRevert();
        token.transferFrom(address(this), address(0), 1);
        // self transferFrom still needs allowance (canonical); with it, net zero
        uint256 b = token.balanceOf(address(this));
        token.transferFrom(address(this), address(this), 1e18);
        assertEq(token.balanceOf(address(this)), b);
        assertEq(token.totalSupply(), 1071e18);
        // self transfer net zero, zero transfer allowed and harmless
        token.transfer(address(this), 1e18);
        token.transfer(address(0xB0B), 0);
        assertEq(token.balanceOf(address(this)), b);
    }

    // =======================================================================
    // A134 dust quantity / A135 beyond remaining + quote domain (BUG-3)
    // A136 quote == charged fuzz
    // =======================================================================

    function test_A134_zeroAndDustQuantity() public {
        uint256 cost = auction.quote(1e18);
        vm.expectRevert();
        auction.buy{value: cost}(0, cost, block.timestamp + 100);
        // 1 wei-seat: cost rounds UP to >= 1 wei, never free
        assertEq(auction.quote(1), 1);
        auction.buy{value: 1}(1, 1, block.timestamp + 100);
        assertEq(token.balanceOf(address(this)), 1);
        assertEq(auction.sold(), 1);
        // dust split: 1 wei cost -> founder 0 / reserve 0 / seeder remainder 1
        assertEq(address(0x5EED).balance, 1);
        assertEq(address(vesting).balance, 0);
        assertEq(reserve.totalReceived(), 0);
        // fuzz-ish sweep: cost > 0 and monotone for dust quantities
        uint256 prev = 0;
        for (uint256 q = 1; q <= 100000; q = q * 3 + 1) {
            uint256 c = auction.quote(q);
            assertGt(c, 0);
            assertGe(c, prev);
            prev = c;
        }
    }

    function test_A135_beyondRemainingAndQuoteDomain() public {
        uint256 rem = auction.remaining();
        assertEq(rem, 742e18);
        vm.expectRevert();
        auction.buy{value: 10000 ether}(rem + 1, type(uint256).max, block.timestamp + 100);
        // BUG-3: quote(q >= 2^255) used to wrap int256 and return 0.
        // Quote domain is now [0, total supply]; outside reverts.
        vm.expectRevert(bytes("quantity domain"));
        auction.quote(1 << 255);
        vm.expectRevert(bytes("quantity domain"));
        auction.quote(type(uint256).max);
        vm.expectRevert(bytes("quantity domain"));
        auction.quote(1071e18 + 1);
        // quote at exactly total supply still answers (extrapolation bound)
        assertGt(auction.quote(1071e18), 0);
        // buying exactly all remaining succeeds; sold == inventory
        uint256 cost = auction.quote(rem);
        emit log_named_uint("A135 cost to buy all 742 seats (wei)", cost);
        auction.buy{value: cost}(rem, cost, block.timestamp + 100);
        assertEq(auction.remaining(), 0);
        assertEq(auction.sold(), rem);
        vm.expectRevert();
        auction.buy{value: 1 ether}(1, type(uint256).max, block.timestamp + 100);
    }

    function testFuzz_A136_quoteEqualsCharged(uint256 qty, uint256 overpay) public {
        qty = bound(qty, 1, 200e18);
        overpay = bound(overpay, 0, 5 ether);
        uint256 quoted = auction.quote(qty);
        uint256 balBefore = address(this).balance;
        uint256 tokBefore = token.balanceOf(address(this));
        auction.buy{value: quoted + overpay}(qty, quoted, block.timestamp + 100);
        assertEq(balBefore - address(this).balance, quoted, "charged != quoted");
        assertEq(token.balanceOf(address(this)) - tokBefore, qty);
        // splits sum to cost exactly (A111 conservation on this path)
        uint256 pushed = address(vesting).balance + reserve.totalReceived()
            + address(0x5EED).balance;
        assertEq(pushed, quoted);
    }

    // =======================================================================
    // A137 refund reentrancy + cross-function reentrancy variants
    // =======================================================================

    function test_A137_refundReenterBuyPaysPostBuyPrice() public {
        CallbackReceiver buyer = new CallbackReceiver();
        vm.deal(address(buyer), 100 ether);
        uint256 cost1 = auction.quote(10e18);
        // during refund callback, reenter buy(10) with maxCost = cost1 (stale).
        // Post-buy integral for the next 10 is strictly higher -> must fail.
        buyer.arm(
            address(auction),
            abi.encodeWithSignature(
                "buy(uint256,uint256,uint256)", 10e18, cost1, block.timestamp + 100
            )
        );
        // arm value: reentrant buy needs ETH; set via armValue instead
        buyer.armValue(
            address(auction),
            abi.encodeWithSignature(
                "buy(uint256,uint256,uint256)", 10e18, cost1, block.timestamp + 100
            ),
            cost1
        );
        // observe read-only state during refund: sold already final
        buyer.observe(
            address(auction), abi.encodeWithSignature("sold()"),
            abi.encodeWithSignature("remaining()")
        );
        bool okBuy = buyer.execOwn(
            address(auction),
            abi.encodeWithSignature("buy(uint256,uint256,uint256)", 10e18, cost1, block.timestamp + 100),
            cost1 + 5 ether
        );
        assertTrue(okBuy);
        assertFalse(buyer.cbOk(), "stale-price reentrant buy must revert");
        assertEq(buyer.obsA(), 10e18, "read-only: sold final during refund");
        assertEq(buyer.obsB(), 732e18, "read-only: remaining final during refund");
        assertEq(token.balanceOf(address(buyer)), 10e18);
        assertEq(auction.sold(), 10e18);
        // refund arrived in full (5 ETH) despite failed reentry
        assertEq(address(buyer).balance, 100 ether - cost1);
    }

    function test_A137_refundReenterBuyAtFairPriceSucceeds() public {
        CallbackReceiver buyer = new CallbackReceiver();
        vm.deal(address(buyer), 100 ether);
        uint256 cost1 = auction.quote(10e18);
        // fair reentry: generous maxCost, pays post-buy integral, no discount
        buyer.armValue(
            address(auction),
            abi.encodeWithSignature(
                "buy(uint256,uint256,uint256)", 10e18, 10 ether, block.timestamp + 100
            ),
            10 ether
        );
        bool okBuy2 = buyer.execOwn(
            address(auction),
            abi.encodeWithSignature("buy(uint256,uint256,uint256)", 10e18, cost1, block.timestamp + 100),
            cost1 + 5 ether
        );
        assertTrue(okBuy2);
        assertTrue(buyer.cbOk());
        assertEq(token.balanceOf(address(buyer)), 20e18);
        assertEq(auction.sold(), 20e18);
        // total paid == sequential integral cost(20) at same timestamp
        // (buyer started 100, refund of reentry excess returns to buyer)
        uint256 totalPaid = 100 ether - address(buyer).balance;
        // sequential integral == one-shot integral: proceeds ledger is the sum
        assertEq(totalPaid, auction.totalProceeds());
    }

    function test_Reentrancy_crossFunctionClaimDuringDistribute() public {
        // founder is a contract that, when paid, reenters distribute+claimMdinu
        CallbackReceiver f = new CallbackReceiver();
        deploySystem(address(f), address(f)); // founder == mdinu == callback
        vm.warp(LAUNCH + 1 hours);
        fundRouter(100 ether);
        router.distribute();
        assertEq(router.founderClaimable(), 35.716 ether);
        assertEq(router.mdinuClaimable(), 4.284 ether);
        // claimFounder callback -> claimMdinu (cross-function, other ledger)
        f.arm(address(router), abi.encodeWithSignature("claimMdinu()"));
        router.claimFounder();
        assertTrue(f.cbOk(), "cross-function claim of other ledger is legitimate");
        assertEq(address(f).balance, 40 ether, "35.716 + 4.284 exactly once each");
        assertEq(router.founderClaimable(), 0);
        assertEq(router.mdinuClaimable(), 0);
        vm.expectRevert();
        router.claimFounder();
        vm.expectRevert();
        router.claimMdinu();
    }

    function test_Reentrancy_stakingClaimCallbackVariants() public {
        CallbackReceiver staker = new CallbackReceiver();
        vm.deal(address(staker), 10 ether);
        buyFor(address(staker), 10e18);
        stakeFor(address(staker), 10e18);
        fundRouter(100 ether);
        router.distribute();
        vm.warp(block.timestamp + 30 days);
        uint256 earnedBefore = staking.earned(address(staker));
        assertGt(earnedBefore, 19 ether);
        // during claim payout: observe earned (read-only reentrancy) and
        // reenter claim (must fail: ledger zeroed) 
        staker.observe(
            address(staking),
            abi.encodeWithSignature("earned(address)", address(staker)),
            abi.encodeWithSignature("totalStaked()")
        );
        staker.arm(address(staking), abi.encodeWithSignature("claim()"));
        vm.prank(address(staker));
        staking.claim();
        assertFalse(staker.cbOk(), "reentrant claim pays nothing twice");
        assertLt(staker.obsA(), 0.001 ether, "read-only earned consistent mid-claim");
        assertEq(staker.obsB(), 10e18);
        assertEq(staker.receivedTotal(), earnedBefore, "claim paid earned exactly once");
        // cross-function: claim callback unstakes — legitimate, stake returns
        fundRouter(100 ether);
        router.distribute();
        vm.warp(block.timestamp + 30 days);
        staker.arm(address(staking), abi.encodeWithSignature("unstake(uint256)", 10e18));
        vm.prank(address(staker));
        staking.claim();
        assertTrue(staker.cbOk());
        assertEq(token.balanceOf(address(staker)), 10e18);
        assertEq(staking.staked(address(staker)), 0);
    }

    function test_Reentrancy_vaultWithdrawCallback() public {
        CallbackReceiver sponsor = new CallbackReceiver();
        vm.deal(address(sponsor), 10 ether);
        bytes32 art = keccak256("art1");
        bool okS = sponsor.execOwn(
            address(vault),
            abi.encodeWithSignature("sponsor(bytes32,string)", art, "ipfs://x"),
            1 ether
        );
        assertTrue(okS);
        vm.warp(block.timestamp + 111 days + 1);
        // observe position during withdraw payout: already zeroed
        sponsor.observe(
            address(vault),
            abi.encodeWithSignature("totalEscrow()"), ""
        );
        // reenter withdraw same artifact: must fail
        sponsor.arm(address(vault), abi.encodeWithSignature("withdraw(bytes32)", art));
        vm.prank(address(sponsor));
        vault.withdraw(art);
        assertFalse(sponsor.cbOk());
        assertEq(sponsor.obsA(), 0, "read-only totalEscrow final mid-withdraw");
        assertEq(address(sponsor).balance, 10 ether - 0.03 ether);
    }

    function test_Reentrancy_vestingReleaseCallback() public {
        CallbackReceiver ben = new CallbackReceiver();
        deploySystem(address(ben), mdinu);
        vm.warp(LAUNCH + 1 hours);
        buySeats(10e18); // vesting gets 35% ETH + holds 107 MNST
        vm.warp(LAUNCH + 78_883_200 / 2);
        ben.arm(address(vesting), abi.encodeWithSignature("release()"));
        vesting.release();
        // reentrant release pays ~0 second time; totals = half schedule once
        uint256 ethBal = address(ben).balance;
        assertApproxEqRel(ethBal, vesting.totalEthReceived() / 2, 0.01e18);
        assertApproxEqRel(token.balanceOf(address(ben)), uint256(53.5e18), 0.01e18);
        // cross-function: release callback claims founder fees too
        fundRouter(100 ether);
        router.distribute();
        ben.arm(address(router), abi.encodeWithSignature("claimFounder()"));
        vm.warp(block.timestamp + 1 days);
        vesting.release();
        assertTrue(ben.cbOk());
        assertEq(router.founderClaimable(), 0);
    }

    // =======================================================================
    // A138 reverting sibling / reverting refund receiver
    // =======================================================================

    function test_A138_revertingSiblingBricksBuyAtomically() public {
        CallbackReceiver badVesting = new CallbackReceiver();
        badVesting.setAccept(false);
        SeatAuction a2 = new SeatAuction(
            address(token), address(badVesting), address(reserve), address(0x5EED), LAUNCH
        );
        // give a2 inventory from this contract's bought seats
        buySeats(5e18);
        token.transfer(address(a2), 5e18);
        uint256 cost = a2.quote(1e18);
        uint256 balBefore = address(this).balance;
        vm.expectRevert(bytes("push failed"));
        a2.buy{value: cost}(1e18, cost, block.timestamp + 100);
        assertEq(address(this).balance, balBefore, "atomic: buyer keeps ETH");
        assertEq(a2.sold(), 0);
        assertEq(token.balanceOf(address(a2)), 5e18);
        // real siblings all accept: canonical buy pushes succeed (setUp system)
        buySeats(1e18);
        assertGt(address(vesting).balance, 0);
    }

    function test_A138_revertingRefundReceiverExactPayWorks() public {
        CallbackReceiver buyer = new CallbackReceiver();
        buyer.setAccept(false);
        vm.deal(address(buyer), 10 ether);
        uint256 cost = auction.quote(1e18);
        // overpay -> refund reverts -> whole buy reverts
        bool ok = buyer.execOwn(
            address(auction),
            abi.encodeWithSignature("buy(uint256,uint256,uint256)", 1e18, cost, block.timestamp + 100),
            cost + 1 ether
        );
        assertFalse(ok);
        assertEq(token.balanceOf(address(buyer)), 0);
        assertEq(address(buyer).balance, 10 ether);
        // exact payment: no refund call, succeeds
        ok = buyer.execOwn(
            address(auction),
            abi.encodeWithSignature("buy(uint256,uint256,uint256)", 1e18, cost, block.timestamp + 100),
            cost
        );
        assertTrue(ok);
        assertEq(token.balanceOf(address(buyer)), 1e18);
    }

    // =======================================================================
    // A139 manifest URI size/XSS (quantify; cap value = Wolf decision)
    // A140 sybil breadth / A141 escrow cap edge / A142 reverting sponsor
    // =======================================================================

    function test_A139_oversizedAndXssManifestUri() public {
        bytes32 art = keccak256("big");
        string memory big = new string(10000);
        bytes memory b = bytes(big);
        for (uint256 i = 0; i < b.length; i++) b[i] = "A";
        uint256 g0 = gasleft();
        vault.sponsor{value: 0.005 ether}(art, string(b));
        uint256 gasUsed = g0 - gasleft();
        emit log_named_uint("A139 sponsor 10KB URI gas", gasUsed);
        // No contract cap today: caller pays gas + log data; indexer must
        // truncate/escape. XSS payload stored verbatim in event (by design,
        // rendering safety is frontend/indexer duty, A046).
        vm.recordLogs();
        vault.sponsor{value: 0.005 ether}(
            keccak256("xss"), "<script>alert(1)</script>"
        );
        Vm.Log[] memory logs = vm.getRecordedLogs();
        bool foundPayload = false;
        for (uint256 i = 0; i < logs.length; i++) {
            if (logs[i].emitter == address(vault)) {
                bytes memory d = logs[i].data;
                // payload substring present in raw log data
                if (_contains(d, bytes("<script>"))) foundPayload = true;
            }
        }
        assertTrue(foundPayload, "payload verbatim in log; escape off-chain");
    }

    function _contains(bytes memory hay, bytes memory needle) internal pure returns (bool) {
        if (needle.length > hay.length) return false;
        for (uint256 i = 0; i + needle.length <= hay.length; i++) {
            bool m = true;
            for (uint256 j = 0; j < needle.length; j++) {
                if (hay[i + j] != needle[j]) { m = false; break; }
            }
            if (m) return true;
        }
        return false;
    }

    function test_A140_sybilBreadthNoBonus() public {
        bytes32 art = keccak256("breadth");
        for (uint160 i = 1; i <= 20; i++) {
            address sybil = address(0xA000 + i);
            vm.deal(sybil, 1 ether);
            vm.prank(sybil);
            vault.sponsor{value: 0.005 ether}(art, "ipfs://x");
        }
        (uint128 amt, ) = vault.artifactTotal(art);
        // 20 sybils x 0.00485 net; demand signal = fees only (20 x 0.00015)
        assertEq(amt, 20 * 0.00485 ether);
        assertEq(vault.totalFeesPaid(), 20 * 0.00015 ether);
        assertEq(vault.totalEscrow(), amt);
    }

    function test_A141_escrowCapEdgeGlobal() public {
        // cap 500 ETH on NET escrow, global across artifacts/sponsors
        bytes32 a1 = keccak256("a1");
        bytes32 a2 = keccak256("a2");
        // gross G with net = G*97/100 exactly 500 -> G = 500/0.97 not integer;
        // use two deposits: net 485 + net 14.55 = 499.55, then top to cap edge
        vault.sponsor{value: 500 ether}(a1, "ipfs://x"); // net 485
        assertEq(vault.totalEscrow(), 485 ether);
        vault.sponsor{value: 15 ether}(a2, "ipfs://x"); // net 14.55
        assertEq(vault.totalEscrow(), 499.55 ether);
        // next min deposit net 0.00485 fits (499.55485 <= 500)
        vault.sponsor{value: 0.005 ether}(a2, "ipfs://x");
        // a deposit pushing net over cap reverts, split-artifact no bypass
        vm.expectRevert(bytes("escrow cap"));
        vault.sponsor{value: 1 ether}(keccak256("a3"), "ipfs://x");
        address other = address(0xBEEF);
        vm.deal(other, 10 ether);
        vm.prank(other);
        vm.expectRevert(bytes("escrow cap"));
        vault.sponsor{value: 1 ether}(a1, "ipfs://x");
        emit log_named_uint("A141 totalEscrow at cap edge (wei)", vault.totalEscrow());
    }

    function test_A142_revertingSponsorWithdrawPreserves() public {
        CallbackReceiver sponsor = new CallbackReceiver();
        vm.deal(address(sponsor), 10 ether);
        bytes32 art = keccak256("rev");
        bool ok = sponsor.execOwn(
            address(vault),
            abi.encodeWithSignature("sponsor(bytes32,string)", art, "ipfs://x"),
            1 ether
        );
        assertTrue(ok);
        vm.warp(block.timestamp + 111 days + 1);
        sponsor.setAccept(false);
        vm.prank(address(sponsor));
        vm.expectRevert(bytes("eth send failed"));
        vault.withdraw(art);
        (uint128 amt, ) = vault.positionOf(address(sponsor), art);
        assertEq(amt, 0.97 ether, "position preserved after failed withdraw");
        sponsor.setAccept(true);
        vm.prank(address(sponsor));
        vault.withdraw(art);
        assertEq(address(sponsor).balance, 10 ether - 0.03 ether);
    }

    // =======================================================================
    // A143 distribute crank spam / A145 rate truncation + dust brick (BUG-1)
    // =======================================================================

    function test_A143_distributeIdempotentSpam() public {
        router.distribute(); // zero pending, zero accrued: no-op
        fundRouter(100 ether);
        router.distribute(); // no stakers: staking share accrues
        assertEq(router.stakingAccrued(), 20 ether);
        uint256 founderBefore = router.founderClaimable();
        for (uint256 i = 0; i < 5; i++) {
            vm.warp(block.timestamp + 1 days);
            router.distribute(); // accrued-only crank: state unchanged
            assertEq(router.stakingAccrued(), 20 ether);
            assertEq(router.founderClaimable(), founderBefore);
            assertEq(router.pendingFees(), 0);
        }
    }

    function test_A145_dustDistributeDoesNotBrick() public {
        // BUG-1: with a staker present, pendingFees dust whose staking share
        // < 2,592,000 wei (30d in seconds) made notifyReward revert
        // ("rate dust"), bricking the WHOLE distribute incl founder/reserve.
        buySeats(10e18);
        stakeFor(address(this), 10e18);
        fundRouter(1); // 1 wei pending
        router.distribute(); // must not revert; staking dust held accrued
        assertEq(router.pendingFees(), 0);
        assertEq(router.stakingAccrued(), 1);
        // accumulate to exactly threshold: staking share 2,592,000 delivers
        // bal needed: staking = bal - 40% - 40% = 20% (+rounding) ;
        // fund 12,959,995 more -> total stakingOut = 1 + share
        fundRouter(12_959_995);
        router.distribute();
        emit log_named_uint("A145 stakingAccrued after threshold crank", router.stakingAccrued());
        emit log_named_uint("A145 rewardRate", staking.rewardRate());
        assertEq(router.stakingAccrued(), 0, "delivered at threshold");
        assertEq(staking.rewardRate(), 1, "rate 1 wei/sec");
    }

    function test_A145_notifyTruncationQuantified() public {
        buySeats(100e18);
        stakeFor(address(this), 100e18);
        // direct notify via router prank: value = 2*30d - 1 wei
        vm.deal(address(router), 100 ether);
        vm.prank(address(router));
        staking.notifyReward{value: 2 * 2592000 - 1}();
        assertEq(staking.rewardRate(), 1);
        // over full period exactly 2,592,000 payable; 2,591,999 stranded
        // unless a later notify rolls leftover forward before period end.
        vm.warp(block.timestamp + 30 days);
        uint256 earnedAmt = staking.earned(address(this));
        emit log_named_uint("A145 earned from 5183999 wei notify (wei)", earnedAmt);
        assertApproxEqAbs(earnedAmt, 2592000, 1000);
        // dust notify below 30d wei reverts at staking layer (router holds)
        vm.prank(address(router));
        vm.expectRevert(bytes("rate dust"));
        staking.notifyReward{value: 2591999}();
    }

    function test_A145_frequentSettleTruncationBounded() public {
        buySeats(100e18);
        stakeFor(address(this), 100e18);
        // large drip: 20 ETH; settle every block via stake/unstake churn by
        // a second staker; loss bounded by settles * totalStaked/1e18 wei.
        fundRouter(100 ether);
        router.distribute();
        address churner = address(0xC001);
        buyFor(churner, 1e18);
        stakeFor(churner, 1e18);
        for (uint256 i = 0; i < 100; i++) {
            vm.warp(block.timestamp + 12);
            vm.prank(churner);
            staking.unstake(1e18);
            stakeFor(churner, 1e18);
        }
        vm.warp(block.timestamp + 30 days);
        uint256 totalEarned = staking.earned(address(this)) + staking.earned(churner);
        emit log_named_uint("A145 total earned of 20 ETH after 100 settles (wei)", totalEarned);
        // loss < 0.001 ETH (bound: 100 settles * 101 wei + rate dust 2.6M wei)
        assertGt(totalEarned, 20 ether - 0.001 ether);
        assertLe(totalEarned, 20 ether);
    }

    // =======================================================================
    // A144 first-staker backlog — QUANTIFICATION (numbers, not just pass)
    // Backlog B accrues while totalStaked==0; first staker (min 1 MNST)
    // cranks distribute, B drips over 30d. Capture depends only on stake
    // share during drip. Self-funded backlog is net-negative (fee split).
    // =======================================================================

    function _backlogSetup(uint256 fees) internal returns (address attacker) {
        fundRouter(fees);
        router.distribute(); // no stakers -> stakingAccrued = 20% of fees
        attacker = address(0xA144);
        vm.deal(attacker, 1000 ether);
        buyFor(attacker, 1e18); // min stake seat, ~0.222 ETH, recoverable
        stakeFor(attacker, 1e18);
        router.distribute(); // backlog delivered as 30d drip
    }

    function test_A144_firstStakerSoleCapture() public {
        uint256 backlog = 20 ether; // from 100 ETH fees
        address attacker = _backlogSetup(100 ether);
        assertEq(router.stakingAccrued(), 0);
        emit log_named_uint("A144 backlog B (wei)", backlog);
        emit log_named_uint("A144 rewardRate wei/sec", staking.rewardRate());
        vm.warp(block.timestamp + 30 days);
        uint256 cap = staking.earned(attacker);
        emit log_named_uint("A144 sole-staker capture after 30d (wei)", cap);
        // ~100% of B minus rate truncation dust (< 2,592,000 wei)
        assertGt(cap, backlog - 0.001 ether);
        assertLe(cap, backlog);
        // attacker unstakes (seat back) and claims: capital was 1 seat
        vm.startPrank(attacker);
        staking.unstake(1e18);
        staking.claim();
        vm.stopPrank();
        assertEq(token.balanceOf(attacker), 1e18, "seat recovered");
    }

    function test_A144_honestJoinDilutionTable() public {
        // Snapshot after backlog drip starts; branch honest-join timing.
        address attacker = _backlogSetup(100 ether); // B = 20 ETH
        uint256 snap = vm.snapshotState();
        uint256[5] memory joinDays = [uint256(0), 1, 7, 15, 29];
        for (uint256 i = 0; i < joinDays.length; i++) {
            vm.revertToState(snap);
            snap = vm.snapshotState();
            vm.warp(block.timestamp + joinDays[i] * 1 days);
            address honest = address(0xB144);
            vm.deal(honest, 1000 ether);
            buyFor(honest, 99e18);
            stakeFor(honest, 99e18); // attacker share 1/100 after join
            vm.warp(block.timestamp + (30 - joinDays[i]) * 1 days);
            uint256 cap = staking.earned(attacker);
            emit log_named_uint("A144 honest 99 MNST joins day", joinDays[i]);
            emit log_named_uint("A144 attacker capture (wei)", cap);
            // analytic: B*(join/30 + (1-join/30)/100) approx
            uint256 expected = (20 ether * joinDays[i]) / 30
                + (20 ether * (30 - joinDays[i])) / 30 / 100;
            assertApproxEqRel(cap, expected, 0.02e18);
        }
        vm.revertToState(snap);
    }

    function test_A144_backlogScaleAndSelfFunded() public {
        // scale: fees 10 / 1000 ETH -> backlog 2 / 200 ETH sole capture
        address attacker = _backlogSetup(10 ether);
        vm.warp(block.timestamp + 30 days);
        emit log_named_uint("A144 B=2ETH sole capture (wei)", staking.earned(attacker));
        assertGt(staking.earned(attacker), 2 ether - 0.001 ether);

        deploySystem(founder, mdinu);
        vm.warp(LAUNCH + 1 hours);
        attacker = _backlogSetup(1000 ether);
        vm.warp(block.timestamp + 30 days);
        emit log_named_uint("A144 B=200ETH sole capture (wei)", staking.earned(attacker));
        assertGt(staking.earned(attacker), 200 ether - 0.001 ether);

        // self-funded backlog: sponsor 100 ETH own artifact, fee 3 ETH to
        // router, staking backlog = 20% of 3 = 0.6 ETH; capture 0.6 back,
        // net -2.4 ETH of fee (founder/reserve keep 2.4). Negative.
        deploySystem(founder, mdinu);
        vm.warp(LAUNCH + 1 hours);
        vault.sponsor{value: 100 ether}(keccak256("self"), "ipfs://x");
        router.distribute();
        assertEq(router.stakingAccrued(), 0.6 ether);
        emit log_named_uint("A144 self-funded backlog (wei)", router.stakingAccrued());
        // min stake enforced: 1-wei staker impossible at minStake=0.1 MNST (LOCKED)
        buySeats(1e18);
        token.approve(address(staking), 1);
        vm.expectRevert(bytes("below min stake"));
        staking.stake(1);
    }

    function test_A144_lateFirstStakerAfterHonest() public {
        // honest stake first, backlog delivers into their drip; attacker
        // min-stake joining after captures only 1/101 of remaining drip.
        buyFor(address(0xB144), 100e18);
        stakeFor(address(0xB144), 100e18);
        fundRouter(100 ether);
        router.distribute(); // 20 ETH drip to honest
        address attacker = address(0xA144);
        buyFor(attacker, 1e18);
        stakeFor(attacker, 1e18);
        vm.warp(block.timestamp + 30 days);
        uint256 cap = staking.earned(attacker);
        emit log_named_uint("A144 late min-staker capture (wei)", cap);
        assertApproxEqRel(cap, uint256(20 ether) / 101, 0.02e18);
    }

    // =======================================================================
    // A146 unstake-all then claim ordering / sequence
    // =======================================================================

    function test_A146_unstakeAllThenClaim() public {
        buySeats(10e18);
        stakeFor(address(this), 10e18);
        fundRouter(100 ether);
        router.distribute();
        vm.warp(block.timestamp + 15 days);
        uint256 earnedMid = staking.earned(address(this));
        staking.unstake(10e18); // settle-on-unstake preserves rewards ledger
        assertEq(staking.earned(address(this)), earnedMid);
        vm.warp(block.timestamp + 15 days);
        // no stake during second half: earned does not grow
        assertEq(staking.earned(address(this)), earnedMid);
        uint256 balBefore = address(this).balance;
        staking.claim();
        assertEq(address(this).balance - balBefore, earnedMid);
        vm.expectRevert(bytes("nothing to claim"));
        staking.claim();
        // restake + claim ordering: new drip only on new stake period
        stakeFor(address(this), 10e18);
        fundRouter(100 ether);
        router.distribute();
        vm.warp(block.timestamp + 30 days);
        assertGt(staking.earned(address(this)), 19 ether);
    }

    // =======================================================================
    // A148 successor flash-stake/ghost-weight (LOCKED staked-at-finalize)
    // A149 cap basis / window burst / A150 sweep race
    // =======================================================================

    function _electSuccessor(address who) internal {
        // LOCKED mechanism: vote window, then separate finalize window
        // (staked-at-finalize). Caller must hold stake through the warp.
        reserve.proposeSuccessor(who);
        reserve.voteSuccessor(who);
        vm.warp(block.timestamp + 14 days);
        reserve.finalizeSuccessor();
    }

    function test_A148_flashStakeVoteSoleStaker() public {
        // Sole staker = 100% of snapshot, but flash capture FAILS: finalize
        // during the vote window reverts, and unstaking before finalize
        // zeroes the effective tally (staked-at-finalize, LOCKED).
        buySeats(1e18);
        stakeFor(address(this), 1e18);
        (bool ok, ) = address(reserve).call{value: 100 ether}("");
        assertTrue(ok);
        reserve.proposeSuccessor(address(this));
        reserve.voteSuccessor(address(this));
        vm.expectRevert(bytes("vote still open"));
        reserve.finalizeSuccessor(); // same-block flash finalize blocked
        staking.unstake(1e18); // flash exit before finalize
        vm.warp(block.timestamp + 14 days);
        assertEq(reserve.effectiveTally(), 0, "ghost weight counts zero");
        vm.expectRevert(bytes("no quorum"));
        reserve.finalizeSuccessor();
        assertEq(reserve.successor(), address(0), "no successor from flash");
        // Honest path: restake, fresh election after expiry, hold through
        // finalize -> successor set; 90d timelock still bounds release.
        vm.warp(block.timestamp + 14 days);
        token.approve(address(staking), 1e18);
        staking.stake(1e18);
        _electSuccessor(address(this));
        assertEq(reserve.successor(), address(this));
        vm.expectRevert(bytes("timelock"));
        reserve.release(1 ether);
        vm.warp(block.timestamp + 90 days);
        uint256 cap = (reserve.balance() * 2) / 100; // incl. auction proceeds
        reserve.release(cap);
        vm.expectRevert(bytes("window cap"));
        reserve.release(1);
        emit log_named_uint("A148 sole-staker successor release cap (wei)", cap);
    }

    function test_A148_quorumThresholdAndGhostWeight() public {
        address honest = address(0xB148);
        buyFor(honest, 100e18);
        stakeFor(honest, 100e18);
        address attacker = address(0xA148);
        buyFor(attacker, 24e18);
        stakeFor(attacker, 24e18);
        reserve.proposeSuccessor(attacker); // snapshot 124, quorum ceil=25
        vm.prank(attacker);
        reserve.voteSuccessor(attacker);
        // top-up after voting does not raise recorded weight (cap = cast)
        buyFor(attacker, 1e18);
        stakeFor(attacker, 1e18);
        vm.prank(attacker);
        vm.expectRevert(bytes("already voted"));
        reserve.voteSuccessor(attacker);
        vm.warp(block.timestamp + 14 days);
        // effective 24 < quorum 25 (snapshot denominator cannot shrink)
        vm.expectRevert(bytes("no quorum"));
        reserve.finalizeSuccessor();
        // ghost weight: unstake all -> effective 0, finalize still fails.
        // (Pre-lock placeholder finalized here on ghost weight; LOCKED
        // staked-at-finalize kills it.)
        vm.prank(attacker);
        staking.unstake(25e18);
        assertEq(reserve.effectiveTally(), 0);
        vm.expectRevert(bytes("no quorum"));
        reserve.finalizeSuccessor();
        assertEq(reserve.successor(), address(0));
        emit log_named_uint("A148 ghost effective tally", reserve.effectiveTally());
        emit log_named_uint("A148 quorum vs snapshot", reserve.quorumRequired());
    }

    function test_A148_electionOverwriteAndKeyCollision() public {
        buySeats(10e18);
        stakeFor(address(this), 10e18);
        address cand1 = address(0xCA01);
        address cand2 = address(0xCA02);
        reserve.proposeSuccessor(cand1);
        reserve.voteSuccessor(cand1);
        // active election cannot be overwritten during vote OR finalize phase
        vm.expectRevert(bytes("election active"));
        reserve.proposeSuccessor(cand2);
        vm.warp(block.timestamp + 14 days);
        vm.expectRevert(bytes("election active"));
        reserve.proposeSuccessor(cand2);
        reserve.finalizeSuccessor();
        assertEq(reserve.successor(), cand1);
        // double-finalize / replay reverts (election closed)
        vm.expectRevert(bytes("no election"));
        reserve.finalizeSuccessor();
        // fresh election: same voter can vote again (electionId keying)
        reserve.proposeSuccessor(cand2);
        reserve.voteSuccessor(cand2);
        vm.warp(block.timestamp + 14 days);
        reserve.finalizeSuccessor();
        assertEq(reserve.successor(), cand2);
        // expired election (vote+finalize windows passed) can be overwritten;
        // late finalize reverts
        reserve.proposeSuccessor(cand1);
        reserve.voteSuccessor(cand1);
        vm.warp(block.timestamp + 28 days);
        vm.expectRevert(bytes("finalize window closed"));
        reserve.finalizeSuccessor();
        reserve.proposeSuccessor(cand2);
        assertEq(reserve.candidate(), cand2);
        // vote after vote window reverts
        vm.warp(block.timestamp + 14 days);
        vm.expectRevert(bytes("window closed"));
        reserve.voteSuccessor(cand2);
    }

    function test_A149_capBasisDonationAndWindowBurst() public {
        buySeats(10e18);
        stakeFor(address(this), 10e18);
        (bool ok, ) = address(reserve).call{value: 100 ether}("");
        assertTrue(ok);
        _electSuccessor(address(this));
        vm.warp(block.timestamp + 90 days);
        // successor self-donates 100 ETH before window opens: basis 200,
        // cap 4. Net vs no-donate: +2 extra release now, -100 donated
        // (recoverable only 2%/window). Self-inflation is net-negative.
        (ok, ) = address(reserve).call{value: 100 ether}("");
        assertTrue(ok);
        uint256 basis0 = reserve.balance(); // 200 + auction-proceeds share
        uint256 cap0 = (basis0 * 2) / 100;
        reserve.release(cap0);
        assertEq(reserve.windowStartBalance(), basis0);
        // mid-window donation does NOT raise current cap
        (ok, ) = address(reserve).call{value: 100 ether}("");
        assertTrue(ok);
        vm.expectRevert(bytes("window cap"));
        reserve.release(1);
        // window burst: at windowStart+30d new window, cap again immediately
        vm.warp(block.timestamp + 30 days);
        uint256 basis = reserve.balance();
        reserve.release((basis * 2) / 100);
        emit log_named_uint("A149 second window cap (wei)", (basis * 2) / 100);
        // forced ETH (bypasses receive) does NOT enter cap basis
        vm.deal(address(reserve), address(reserve).balance + 1000 ether);
        vm.warp(block.timestamp + 30 days);
        uint256 ledgerBasis = reserve.balance();
        reserve.release((ledgerBasis * 2) / 100);
        assertEq(reserve.windowStartBalance(), ledgerBasis);
    }

    function test_A150_sweepSurplusRaceExact() public {
        // forced 100 ETH into reserve; permissionless sweep -> router ->
        // distribute splits it: founder gross 40 (mdinu 4.284), reserve
        // back 40, staking 20 accrued. Forced-to-reserve != reserve's.
        vm.deal(address(reserve), 100 ether);
        reserve.sweepSurplus();
        assertEq(router.pendingFees(), 100 ether);
        router.distribute();
        assertEq(router.founderClaimable(), 35.716 ether);
        assertEq(router.mdinuClaimable(), 4.284 ether);
        assertEq(reserve.totalReceived(), 40 ether);
        assertEq(router.stakingAccrued(), 20 ether);
        // vault surplus sweep likewise joins split; escrow untouched
        vault.sponsor{value: 1 ether}(keccak256("s"), "ipfs://x");
        vm.deal(address(vault), address(vault).balance + 10 ether);
        uint256 escrowBefore = vault.totalEscrow();
        vault.sweepSurplus();
        assertEq(vault.totalEscrow(), escrowBefore);
        assertEq(router.pendingFees(), 10.03 ether); // 10 swept + 0.03 sponsor fee
    }

    function test_Reentrancy_reserveReleaseCallback() public {
        CallbackReceiver succ = new CallbackReceiver();
        buySeats(10e18);
        stakeFor(address(this), 10e18);
        (bool ok, ) = address(reserve).call{value: 100 ether}("");
        assertTrue(ok);
        _electSuccessor(address(succ));
        vm.warp(block.timestamp + 90 days);
        // successor reenters release(2 ETH) during payout: cap already
        // debited, second release must fail window cap
        succ.arm(
            address(reserve), abi.encodeWithSignature("release(uint256)", 2 ether)
        );
        vm.prank(address(succ));
        reserve.release(2 ether);
        assertFalse(succ.cbOk());
        assertEq(address(succ).balance, 2 ether);
        assertEq(reserve.totalReleased(), 2 ether);
    }

    // =======================================================================
    // A156 claim to non-receiving founder/MDINU/beneficiary
    // A157 decay bounds config (BUG-8)
    // =======================================================================

    function test_A156_nonReceivingClaimTargetsPreserveLedger() public {
        CallbackReceiver bad = new CallbackReceiver();
        bad.setAccept(false);
        deploySystem(address(bad), address(bad));
        vm.warp(LAUNCH + 1 hours);
        fundRouter(100 ether);
        router.distribute(); // distribute itself never pushes to founder/mdinu
        assertEq(router.founderClaimable(), 35.716 ether);
        vm.expectRevert(bytes("founder send failed"));
        router.claimFounder();
        assertEq(router.founderClaimable(), 35.716 ether, "ledger preserved");
        vm.expectRevert(bytes("mdinu send failed"));
        router.claimMdinu();
        assertEq(router.mdinuClaimable(), 4.284 ether);
        // vesting release blocked by same bad beneficiary; counters preserved
        buySeats(10e18);
        vm.warp(LAUNCH + 78_883_200);
        vm.expectRevert(bytes("eth send failed"));
        vesting.release();
        assertEq(vesting.ethReleased(), 0);
        assertEq(vesting.seatReleased(), 0);
        assertEq(token.balanceOf(address(vesting)), 107e18);
        // once receiver accepts (multisig fixed), everything pays out
        bad.setAccept(true);
        router.claimFounder();
        router.claimMdinu();
        vesting.release();
        assertEq(token.balanceOf(address(bad)), 107e18);
        assertGt(address(bad).balance, 40 ether);
    }

    function test_A157_decayBoundsAscendingEnforced() public {
        // each bound flips exactly; monotone non-increasing over century
        assertEq(router.founderSharePct(decayBounds[0] - 1), 40);
        assertEq(router.founderSharePct(decayBounds[0]), 25);
        assertEq(router.founderSharePct(decayBounds[1]), 15);
        assertEq(router.founderSharePct(decayBounds[2]), 10);
        assertEq(router.founderSharePct(decayBounds[3]), 5);
        uint256 prev = 40;
        for (uint64 t = LAUNCH; t < LAUNCH + 100 * 365 days; t += 365 days) {
            uint256 x = router.founderSharePct(t);
            assertLe(x, prev);
            prev = x;
        }
        // BUG-8: misordered / zero bounds now revert at construction
        uint64[4] memory bad1 = [uint64(200), uint64(100), uint64(300), uint64(400)];
        vm.expectRevert(bytes("decay bounds order"));
        new FeeRouter(founder, address(reserve), address(staking), mdinu, bad1);
        uint64[4] memory bad2 = [uint64(0), uint64(100), uint64(200), uint64(300)];
        vm.expectRevert(bytes("decay bounds order"));
        new FeeRouter(founder, address(reserve), address(staking), mdinu, bad2);
        uint64[4] memory bad3 = [uint64(100), uint64(100), uint64(200), uint64(300)];
        vm.expectRevert(bytes("decay bounds order"));
        new FeeRouter(founder, address(reserve), address(staking), mdinu, bad3);
    }

    // =======================================================================
    // A158 dirty calldata corpus (BUG-6) — canonical behavior table:
    //  state-changing fns: EXACT calldata length, dirty high bits revert
    //  views/getters: Solidity decoder (trailing ignored, dirty bits revert)
    //  truncated / unknown selector / short calldata: revert everywhere
    //  sponsor string: canonical offset 0x40 + exact length; dirty padding
    //    bytes in final word ignored (decoder behavior, Huff must match)
    // =======================================================================

    function _callOk(address to, bytes memory cd) internal returns (bool) {
        (bool ok, ) = to.call(cd);
        return ok;
    }
    function _callOkVal(address to, bytes memory cd, uint256 v) internal returns (bool) {
        (bool ok, ) = to.call{value: v}(cd);
        return ok;
    }

    function test_A158_dirtyHighBitsRevert() public {
        buySeats(5e18);
        // dirty address in transfer / approve / transferFrom / balanceOf
        bytes32 dirtyAddr = bytes32(uint256(0xDEAD) << 160 | uint256(uint160(address(0xA11CE))));
        assertFalse(_callOk(address(token), abi.encodePacked(
            bytes4(keccak256("transfer(address,uint256)")), dirtyAddr, bytes32(uint256(1)))));
        assertFalse(_callOk(address(token), abi.encodePacked(
            bytes4(keccak256("approve(address,uint256)")), dirtyAddr, bytes32(uint256(1)))));
        assertFalse(_callOk(address(token), abi.encodePacked(
            bytes4(keccak256("balanceOf(address)")), dirtyAddr)));
        assertEq(token.balanceOf(address(0xA11CE)), 0);
        // dirty uint64 in founderSharePct and voted(uint64,address) getter
        assertFalse(_callOk(address(router), abi.encodePacked(
            bytes4(keccak256("founderSharePct(uint64)")),
            bytes32((uint256(1) << 64) | 100))));
        assertFalse(_callOk(address(reserve), abi.encodePacked(
            bytes4(keccak256("voted(uint64,address)")),
            bytes32((uint256(1) << 64) | 1), bytes32(uint256(uint160(address(this)))))));
        // dirty address in proposeSuccessor / earned / positionOf
        assertFalse(_callOk(address(reserve), abi.encodePacked(
            bytes4(keccak256("proposeSuccessor(address)")), dirtyAddr)));
        assertFalse(_callOk(address(staking), abi.encodePacked(
            bytes4(keccak256("earned(address)")), dirtyAddr)));
        assertFalse(_callOk(address(vault), abi.encodePacked(
            bytes4(keccak256("positionOf(address,bytes32)")), dirtyAddr, bytes32(uint256(1)))));
        // clean versions succeed (control)
        assertTrue(_callOk(address(token), abi.encodeWithSignature(
            "transfer(address,uint256)", address(0xA11CE), 1)));
        assertTrue(_callOk(address(router), abi.encodeWithSignature(
            "founderSharePct(uint64)", uint64(100))));
    }

    function test_A158_trailingCalldataStateChangingReverts() public {
        buySeats(5e18);
        bytes memory trail = abi.encodePacked(bytes32(uint256(0x1234)));
        // token writes
        assertFalse(_callOk(address(token), abi.encodePacked(
            abi.encodeWithSignature("transfer(address,uint256)", address(0xB0B), 1), trail)));
        assertFalse(_callOk(address(token), abi.encodePacked(
            abi.encodeWithSignature("approve(address,uint256)", address(0xB0B), 1), trail)));
        // auction buy (payable, trailing)
        uint256 cost = auction.quote(1e18);
        assertFalse(_callOkVal(address(auction), abi.encodePacked(
            abi.encodeWithSignature("buy(uint256,uint256,uint256)",
                1e18, cost, block.timestamp + 100), trail), cost));
        // vault sponsor / withdraw
        assertFalse(_callOkVal(address(vault), abi.encodePacked(
            abi.encodeWithSignature("sponsor(bytes32,string)", keccak256("t"), "ipfs://x"),
            trail), 0.005 ether));
        assertFalse(_callOk(address(vault), abi.encodePacked(
            abi.encodeWithSignature("withdraw(bytes32)", keccak256("t")), trail)));
        // router cranks/claims, staking, reserve, vesting
        assertFalse(_callOk(address(router), abi.encodePacked(
            bytes4(keccak256("distribute()")), trail)));
        assertFalse(_callOk(address(router), abi.encodePacked(
            bytes4(keccak256("claimFounder()")), trail)));
        assertFalse(_callOk(address(staking), abi.encodePacked(
            abi.encodeWithSignature("stake(uint256)", 1e18), trail)));
        assertFalse(_callOk(address(staking), abi.encodePacked(
            bytes4(keccak256("claim()")), trail)));
        assertFalse(_callOk(address(reserve), abi.encodePacked(
            abi.encodeWithSignature("proposeSuccessor(address)", address(0xCA01)), trail)));
        assertFalse(_callOk(address(vesting), abi.encodePacked(
            bytes4(keccak256("release()")), trail)));
        // views/getters: trailing IGNORED (Solidity decoder; Huff must match)
        assertTrue(_callOk(address(token), abi.encodePacked(
            bytes4(keccak256("totalSupply()")), trail)));
        assertTrue(_callOk(address(auction), abi.encodePacked(
            abi.encodeWithSignature("quote(uint256)", 1e18), trail)));
        assertTrue(_callOk(address(router), abi.encodePacked(
            bytes4(keccak256("pendingFees()")), trail)));
    }

    function test_A158_truncatedUnknownShortRevert() public {
        // truncated args
        assertFalse(_callOk(address(token), abi.encodePacked(
            bytes4(keccak256("transfer(address,uint256)")),
            bytes32(uint256(uint160(address(0xB0B)))))));
        assertFalse(_callOk(address(auction), abi.encodePacked(
            bytes4(keccak256("buy(uint256,uint256,uint256)")), bytes32(uint256(1e18)))));
        assertFalse(_callOk(address(vault), abi.encodePacked(
            bytes4(keccak256("withdraw(bytes32)")))));
        // unknown selector everywhere (no fallback)
        assertFalse(_callOk(address(token), hex"deadbeef"));
        assertFalse(_callOkVal(address(router), hex"deadbeef", 1 ether));
        assertFalse(_callOk(address(staking), hex"deadbeef"));
        assertFalse(_callOk(address(auction), hex"deadbeef"));
        // short calldata 1-3 bytes, with and without value
        assertFalse(_callOkVal(address(router), hex"aa", 1 ether));
        assertFalse(_callOkVal(address(router), hex"aabbcc", 1 ether));
        assertFalse(_callOk(address(token), hex"aabb"));
        // empty calldata: only receive() contracts accept (with value)
        assertFalse(_callOkVal(address(token), "", 1 ether));
        assertFalse(_callOkVal(address(auction), "", 1 ether));
        assertFalse(_callOkVal(address(vault), "", 1 ether));
        assertFalse(_callOkVal(address(staking), "", 1 ether));
        assertTrue(_callOkVal(address(router), "", 1 ether));
        assertTrue(_callOkVal(address(reserve), "", 1 ether));
        assertTrue(_callOkVal(address(vesting), "", 1 ether));
        // value sent to nonpayable functions reverts
        assertFalse(_callOkVal(address(token), abi.encodeWithSignature(
            "transfer(address,uint256)", address(0xB0B), 0), 1 ether));
        assertFalse(_callOkVal(address(router),
            abi.encodePacked(bytes4(keccak256("distribute()"))), 1 ether));
        assertFalse(_callOkVal(address(staking), abi.encodeWithSignature(
            "stake(uint256)", 1e18), 1 ether));
    }

    function test_A158_sponsorStringEncoding() public {
        bytes32 art = keccak256("enc");
        // canonical control
        assertTrue(_callOkVal(address(vault), abi.encodeWithSignature(
            "sponsor(bytes32,string)", art, "ipfs://x"), 0.005 ether));
        // non-canonical offset (0x60 with gap word): decoder would follow it;
        // canonical-encoding rule rejects
        bytes memory nonCanon = abi.encodePacked(
            bytes4(keccak256("sponsor(bytes32,string)")),
            art,
            bytes32(uint256(0x60)),
            bytes32(uint256(0)), // gap
            bytes32(uint256(8)),
            bytes32(bytes("ipfs://x"))
        );
        assertFalse(_callOkVal(address(vault), nonCanon, 0.005 ether));
        // offset pointing into head / huge offset / huge length: revert
        bytes memory badOff = abi.encodePacked(
            bytes4(keccak256("sponsor(bytes32,string)")),
            art, bytes32(uint256(0)), bytes32(uint256(8)), bytes32(bytes("ipfs://x"))
        );
        assertFalse(_callOkVal(address(vault), badOff, 0.005 ether));
        bytes memory hugeLen = abi.encodePacked(
            bytes4(keccak256("sponsor(bytes32,string)")),
            art, bytes32(uint256(0x40)), bytes32(type(uint256).max)
        );
        assertFalse(_callOkVal(address(vault), hugeLen, 0.005 ether));
        // truncated string data (length 100, only 32 bytes present)
        bytes memory trunc = abi.encodePacked(
            bytes4(keccak256("sponsor(bytes32,string)")),
            art, bytes32(uint256(0x40)), bytes32(uint256(100)), bytes32(uint256(1))
        );
        assertFalse(_callOkVal(address(vault), trunc, 0.005 ether));
        // dirty padding bytes after string content: IGNORED (decoder behavior)
        bytes memory dirtyPad = abi.encodePacked(
            bytes4(keccak256("sponsor(bytes32,string)")),
            art,
            bytes32(uint256(0x40)),
            bytes32(uint256(2)),
            bytes32(uint256(0x6869) << 240 | 0xDEADBEEF) // "hi" + dirty padding
        );
        assertTrue(_callOkVal(address(vault), dirtyPad, 0.005 ether));
    }

    // =======================================================================
    // A159 returndata bomb (BUG-5 bounded copies in auction helpers)
    // =======================================================================

    function test_A159_returndataBombBounded() public {
        BombToken bomb = new BombToken();
        SeatAuction a2 = new SeatAuction(
            address(bomb), address(vesting), address(reserve), address(0x5EED), LAUNCH
        );
        bomb.mint(address(a2), 742e18);
        uint256 cost = a2.quote(1e18);
        uint256 g0 = gasleft();
        a2.buy{value: cost}(1e18, cost, block.timestamp + 100);
        uint256 gasUsed = g0 - gasleft();
        emit log_named_uint("A159 buy gas vs 2MB returndata bomb", gasUsed);
        assertEq(bomb.bal(address(this)), 1e18);
        // Bounded copy: caller never copies the bomb. Residual gas is the
        // CALLEE paying memory expansion to return 2MB (unavoidable for any
        // caller; only a gas-forwarding cap would bound it, rejected for
        // century repricing risk against our own sibling token).
        // Pre-fix unbounded copy measured 47.1M gas; bounded must be <35M.
        assertLt(gasUsed, 35_000_000);
    }

    // =======================================================================
    // A160 event spoofing (indexer must filter by emitter)
    // =======================================================================

    function test_A160_eventCloneIndistinguishableExceptEmitter() public {
        EventClone clone = new EventClone();
        fundRouter(100 ether);
        vm.recordLogs();
        router.distribute();
        clone.fakeDistribute();
        vault.sponsor{value: 1 ether}(keccak256("real"), "ipfs://real");
        clone.fakeSponsor(keccak256("real"));
        Vm.Log[] memory logs = vm.getRecordedLogs();
        uint256 distTopicCount = 0;
        bool sawRealDist = false;
        bool sawCloneDist = false;
        bytes32 distTopic = keccak256("Distributed(uint256,uint256,uint256)");
        for (uint256 i = 0; i < logs.length; i++) {
            if (logs[i].topics.length > 0 && logs[i].topics[0] == distTopic) {
                distTopicCount++;
                if (logs[i].emitter == address(router)) sawRealDist = true;
                if (logs[i].emitter == address(clone)) sawCloneDist = true;
            }
        }
        assertEq(distTopicCount, 2, "identical topic from real + clone");
        assertTrue(sawRealDist && sawCloneDist);
        // topics/data carry no authenticity; ONLY emitter address does.
        // Indexer rule (A058/A160): filter canonical addresses, read state
        // for money figures.
    }

    // =======================================================================
    // Donation / forced-asset stranded quantification (A059/A124 variants;
    // staking + seeder have no sweepSurplus — spec 9.6 gap, Wolf decision)
    // =======================================================================

    function test_DonationsStrandedAndAuctionInventory() public {
        buySeats(12e18);
        // MNST donated to staking: balance > totalStaked, stranded forever
        token.transfer(address(staking), 5e18);
        assertEq(token.balanceOf(address(staking)), 5e18);
        assertEq(staking.totalStaked(), 0);
        // MNST donated back to auction: becomes sellable inventory again,
        // sold counter does not decrease (invariant sold+bal == alloc is
        // donation-sensitive; resale proceeds split normally)
        token.transfer(address(auction), 5e18);
        assertEq(auction.remaining(), 742e18 - 12e18 + 5e18);
        assertEq(auction.sold(), 12e18);
        // forced ETH into staking: no sweep, inert + trapped (quantify:
        // obligations are mapping-distributed, surplus not computable)
        vm.deal(address(staking), 7 ether);
        fundRouter(100 ether);
        // no stakers -> accrued; stake then crank, claim after drip:
        stakeFor(address(this), 1e18);
        router.distribute();
        vm.warp(block.timestamp + 30 days);
        staking.claim();
        // ~20 ETH drip paid; forced 7 ETH remains trapped in staking
        assertApproxEqAbs(address(staking).balance, 7 ether, 0.001 ether);
        emit log_named_uint("staking trapped forced ETH (wei)", address(staking).balance);
    }
}
