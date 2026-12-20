// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

import "forge-std/Test.sol";
import "../reference/SeatToken.sol";
import "../reference/SeatAuction.sol";
import "../reference/SponsorshipVault.sol";
import "../reference/FeeRouter.sol";
import "../reference/FounderVesting.sol";
import "../reference/SeatStaking.sol";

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
    event Distributed(uint256 founder, uint256 depth);
    event Sponsored(bytes32 indexed artifactId, address indexed sponsor, uint128 net, uint128 fee, string manifestURI);
    function fakeDistribute() external { emit Distributed(35 ether, 60 ether); }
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
    address constant DEPTH = address(0x5EED);
    SeatToken token;
    SeatAuction auction;
    SponsorshipVault vault;
    FeeRouter router;
    FounderVesting vesting;
    SeatStaking staking;
    uint64[4] decayBounds =
        [uint64(1861315200), uint64(1955923200), uint64(2113776000), uint64(2587075200)];

    function deploySystem(address founder_, address mdinu_) internal {
        uint64 n = vm.getNonce(address(this));
        // order: token, router, staking, vesting, auction, vault
        address preAuction = vm.computeCreateAddress(address(this), n + 4);
        address preVesting = vm.computeCreateAddress(address(this), n + 3);
        address preStaking = vm.computeCreateAddress(address(this), n + 2);
        address preRouter = vm.computeCreateAddress(address(this), n + 1);
        token = new SeatToken(preAuction, preVesting, DEPTH, 222e18);
        router = new FeeRouter(founder_, DEPTH, mdinu_, decayBounds);
        require(address(router) == preRouter, "wiring: router");
        staking = new SeatStaking(address(token), 0.1e18);
        require(address(staking) == preStaking, "wiring: staking");
        vesting = new FounderVesting(founder_, address(token), LAUNCH, 78_883_200);
        require(address(vesting) == preVesting, "wiring: vesting");
        auction = new SeatAuction(address(token), address(vesting), DEPTH, LAUNCH);
        require(address(auction) == preAuction, "wiring: auction");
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
        SeatStaking st2 = new SeatStaking(address(fake), 0.1e18);
        fake.mint(address(this), 10e18);
        fake.setNoMove(true); // transferFrom returns true, moves nothing
        vm.expectRevert(bytes("stake custody"));
        st2.stake(10e18);
        assertEq(st2.staked(address(this)), 0);
        assertEq(st2.totalStaked(), 0);
    }

    function test_A147_hookTokenUnstakeDuringStakeReverts() public {
        FakeToken fake = new FakeToken();
        SeatStaking st2 = new SeatStaking(address(fake), 0.1e18);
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
        SeatStaking st2 = new SeatStaking(address(fake), 0.1e18);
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
            address(fake), address(vesting), DEPTH, LAUNCH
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
        // dust split: 1 wei cost -> founder 0 / seeder remainder 1
        assertEq(address(DEPTH).balance, 1);
        assertEq(address(vesting).balance, 0);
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
        uint256 pushed = address(vesting).balance + address(DEPTH).balance;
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

    function test_Reentrancy_stakingHasNoRewardCallback() public {
        CallbackReceiver staker = new CallbackReceiver();
        buyFor(address(staker), 10e18);
        stakeFor(address(staker), 10e18);
        uint256 depthBefore = address(DEPTH).balance;
        fundRouter(100 ether);
        router.distribute();
        assertEq(address(DEPTH).balance - depthBefore, 60 ether, "depth pushed to seeder");
        assertEq(address(staking).balance, 0, "staking holds no ETH");
        (bool ok,) = address(staking).call{value: 1 ether}(
            abi.encodeWithSignature("notifyReward()")
        );
        assertFalse(ok, "notifyReward removed");
        vm.prank(address(staker));
        staking.unstake(10e18);
        assertFalse(staker.hookCalled(), "no callback on unstake");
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
            address(token), address(badVesting), DEPTH, LAUNCH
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
        router.distribute(); // zero pending: no-op
        fundRouter(100 ether);
        router.distribute();
        assertEq(router.founderClaimable(), 35.716 ether);
        assertEq(router.mdinuClaimable(), 4.284 ether);
        assertEq(address(DEPTH).balance, 60 ether);
        for (uint256 i = 0; i < 5; i++) {
            vm.warp(block.timestamp + 1 days);
            router.distribute();
            assertEq(router.founderClaimable(), 35.716 ether);
            assertEq(router.mdinuClaimable(), 4.284 ether);
            assertEq(address(DEPTH).balance, 60 ether);
            assertEq(router.pendingFees(), 0);
        }
    }

    function test_A145_dustDistributeDoesNotBrick() public {
        fundRouter(1); // 1 wei pending: founder 0, depth remainder 1
        router.distribute();
        assertEq(router.pendingFees(), 0);
        assertEq(router.founderClaimable(), 0);
        assertEq(router.mdinuClaimable(), 0);
        assertEq(address(DEPTH).balance, 1);
    }

    function test_A145_feeSplitExactAtEachDecayStep() public {
        uint64[5] memory times = [
            decayBounds[0] - 1,
            decayBounds[0],
            decayBounds[1],
            decayBounds[2],
            decayBounds[3]
        ];
        uint256[5] memory xs = [uint256(40), 25, 15, 10, 5];
        uint256[5] memory amounts =
            [uint256(1), 3, 7, 99, 1_000_000_000_000_000_001];
        for (uint256 i = 0; i < times.length; i++) {
            vm.warp(times[i]);
            uint256 founderBefore = router.founderClaimable();
            uint256 mdinuBefore = router.mdinuClaimable();
            uint256 depthBefore = address(DEPTH).balance;
            uint256 amt = amounts[i];
            fundRouter(amt);
            router.distribute();
            uint256 founderGross = (amt * xs[i]) / 100;
            uint256 mdinuShare = (founderGross * 1071) / 10000;
            uint256 founderShare = founderGross - mdinuShare;
            uint256 depthShare = amt - founderGross;
            assertEq(router.founderClaimable() - founderBefore, founderShare);
            assertEq(router.mdinuClaimable() - mdinuBefore, mdinuShare);
            assertEq(address(DEPTH).balance - depthBefore, depthShare);
            assertEq(founderShare + mdinuShare + depthShare, amt);
        }
    }

    // =======================================================================
    // A144/A146 — staking earns nothing; no reward capture/drip exists.
    // =======================================================================

    function test_A144_stakersDoNotShareFees() public {
        buyFor(address(0xB144), 100e18);
        stakeFor(address(0xB144), 100e18);
        uint256 depthBefore = address(DEPTH).balance;
        fundRouter(100 ether);
        router.distribute();
        assertEq(address(DEPTH).balance - depthBefore, 60 ether, "depth to seeder only");
        assertEq(router.founderClaimable(), 35.716 ether);
        assertEq(router.mdinuClaimable(), 4.284 ether);
        assertEq(address(staking).balance, 0, "staking holds no ETH");
        // removed reward selectors revert
        (bool ok,) = address(staking).call(
            abi.encodeWithSignature("earned(address)", address(0xB144))
        );
        assertFalse(ok, "earned removed");
        (ok,) = address(staking).call(abi.encodeWithSignature("claim()"));
        assertFalse(ok, "claim removed");
        // min stake still enforced (0.1 MNST LOCKED)
        buySeats(1e18);
        token.approve(address(staking), 1);
        vm.expectRevert(bytes("below min stake"));
        staking.stake(1);
    }

    function test_A146_unstakeImmediateNoClaim() public {
        buySeats(10e18);
        stakeFor(address(this), 10e18);
        uint256 depthBefore = address(DEPTH).balance;
        fundRouter(100 ether);
        router.distribute();
        assertEq(address(staking).balance, 0);
        assertEq(address(DEPTH).balance - depthBefore, 60 ether);
        // no lockup: unstake immediately in full
        staking.unstake(10e18);
        assertEq(staking.staked(address(this)), 0);
        assertEq(token.balanceOf(address(this)), 10e18);
        (bool ok,) = address(staking).call(abi.encodeWithSignature("claim()"));
        assertFalse(ok, "no claim surface");
    }

    // =======================================================================
    // A148/A149/A150 — voting and BountyReserve REMOVED (Wolf rulings
    // 2026-12-18/19). No reserve vault exists; FeeRouter forced ETH sweeps
    // into the normal founder/depth split; staking unstake is immediate.
    // =======================================================================

    function test_A148_voteSelectorsRevert() public {
        buySeats(60e18);
        stakeFor(address(this), 60e18);
        bytes[6] memory cds = [
            abi.encodeWithSignature("proposeSuccessor(address)", address(0xCA01)),
            abi.encodeWithSignature("voteSuccessor(address)", address(0xCA01)),
            abi.encodeWithSignature("finalizeSuccessor()"),
            abi.encodeWithSignature("settleExpiredElection()"),
            abi.encodeWithSignature("claimBond()"),
            abi.encodeWithSignature("release(uint256)", 1 ether)
        ];
        for (uint256 i = 0; i < cds.length; i++) {
            (bool ok, ) = address(staking).call(cds[i]);
            assertFalse(ok, "removed selector must revert");
            (ok, ) = address(staking).call{value: 0.222 ether}(cds[i]);
            assertFalse(ok, "removed value selector must revert");
        }
        (bool ok, ) = address(router).call(abi.encodeWithSignature("reserve()"));
        assertFalse(ok, "router reserve getter removed");
        (ok, ) = address(auction).call(abi.encodeWithSignature("reserve()"));
        assertFalse(ok, "auction reserve getter removed");
        (ok, ) = address(staking).call(abi.encodeWithSignature("bountyReserve()"));
        assertFalse(ok, "staking reserve getter removed");
        assertEq(address(staking).balance, 0);
    }

    function test_A148_unstakeNoVoteLock() public {
        buySeats(60e18);
        stakeFor(address(this), 60e18);
        (bool ok, ) = address(staking).call(
            abi.encodeWithSignature("voteSuccessor(address)", address(this))
        );
        assertFalse(ok);
        staking.unstake(60e18);
        assertEq(staking.staked(address(this)), 0);
        assertEq(staking.totalStaked(), 0);
    }

    function test_A149_forcedEthSweepOnly() public {
        vm.deal(address(router), 100 ether); // forced ETH bypasses receive()
        router.distribute();
        assertEq(router.pendingFees(), 0, "forced ETH inert until sweep");
        assertEq(router.founderClaimable(), 0);
        assertEq(address(DEPTH).balance, 0);
        router.sweepSurplus();
        assertEq(router.pendingFees(), 100 ether);
        router.distribute();
        assertEq(router.founderClaimable(), 35.716 ether);
        assertEq(router.mdinuClaimable(), 4.284 ether);
        assertEq(address(DEPTH).balance, 60 ether);
        assertEq(address(staking).balance, 0);
        assertEq(address(router).balance, 40 ether);
        vm.expectRevert(bytes("no surplus"));
        router.sweepSurplus();
    }

    function test_A150_sweepSurplusExact() public {
        vm.deal(address(router), 100 ether);
        router.sweepSurplus();
        router.distribute();
        assertEq(address(DEPTH).balance, 60 ether);
        // vault surplus sweep likewise joins split; escrow untouched
        vault.sponsor{value: 1 ether}(keccak256("s"), "ipfs://x");
        vm.deal(address(vault), address(vault).balance + 10 ether);
        uint256 escrowBefore = vault.totalEscrow();
        vault.sweepSurplus();
        assertEq(vault.totalEscrow(), escrowBefore);
        assertEq(router.pendingFees(), 10.03 ether); // 10 swept + 0.03 sponsor fee
    }

    function test_Reentrancy_routerDepthPushNoReserveCallback() public {
        fundRouter(100 ether);
        router.distribute();
        assertEq(address(router).balance, 35.716 ether + 4.284 ether);
        assertEq(
            address(router).balance,
            uint256(router.founderClaimable()) + uint256(router.mdinuClaimable())
        );
        vm.expectRevert(bytes("no surplus"));
        router.sweepSurplus();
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
        new FeeRouter(founder, DEPTH, mdinu, bad1);
        uint64[4] memory bad2 = [uint64(0), uint64(100), uint64(200), uint64(300)];
        vm.expectRevert(bytes("decay bounds order"));
        new FeeRouter(founder, DEPTH, mdinu, bad2);
        uint64[4] memory bad3 = [uint64(100), uint64(100), uint64(200), uint64(300)];
        vm.expectRevert(bytes("decay bounds order"));
        new FeeRouter(founder, DEPTH, mdinu, bad3);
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
        // dirty uint64 in founderSharePct
        assertFalse(_callOk(address(router), abi.encodePacked(
            bytes4(keccak256("founderSharePct(uint64)")),
            bytes32((uint256(1) << 64) | 100))));
        // dirty address in staked / positionOf
        assertFalse(_callOk(address(staking), abi.encodePacked(
            bytes4(keccak256("staked(address)")), dirtyAddr)));
        assertFalse(_callOk(address(vault), abi.encodePacked(
            bytes4(keccak256("positionOf(address,bytes32)")), dirtyAddr, bytes32(uint256(1)))));
        // removed reserve getters revert (unknown selector)
        assertFalse(_callOk(address(router), abi.encodeWithSignature("reserve()")));
        assertFalse(_callOk(address(auction), abi.encodeWithSignature("reserve()")));
        // clean versions succeed (control)
        assertTrue(_callOk(address(token), abi.encodeWithSignature(
            "transfer(address,uint256)", address(0xA11CE), 1)));
        assertTrue(_callOk(address(router), abi.encodeWithSignature(
            "founderSharePct(uint64)", uint64(100))));
        assertTrue(_callOk(address(router), abi.encodeWithSignature("seeder()")));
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
        // router cranks/claims, staking, vesting
        assertFalse(_callOk(address(router), abi.encodePacked(
            bytes4(keccak256("distribute()")), trail)));
        assertFalse(_callOk(address(router), abi.encodePacked(
            bytes4(keccak256("claimFounder()")), trail)));
        assertFalse(_callOk(address(router), abi.encodePacked(
            bytes4(keccak256("sweepSurplus()")), trail)));
        assertFalse(_callOk(address(staking), abi.encodePacked(
            abi.encodeWithSignature("stake(uint256)", 1e18), trail)));
        assertFalse(_callOk(address(staking), abi.encodePacked(
            abi.encodeWithSignature("unstake(uint256)", 1e18), trail)));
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
            address(bomb), address(vesting), DEPTH, LAUNCH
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
        bytes32 distTopic = keccak256("Distributed(uint256,uint256)");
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
        // forced ETH into staking: no sweep and no ETH path, inert forever
        vm.deal(address(staking), 7 ether);
        uint256 depthBefore = address(DEPTH).balance;
        fundRouter(100 ether);
        stakeFor(address(this), 1e18);
        router.distribute();
        assertEq(address(DEPTH).balance - depthBefore, 60 ether, "depth to seeder, not staker");
        assertEq(address(staking).balance, 7 ether, "forced ETH inert");
        emit log_named_uint("staking trapped forced ETH (wei)", address(staking).balance);
    }
}
