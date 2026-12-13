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

/// @title Successor attack tests — BountyReserve capped staked-vote migration.
/// @notice Mechanism LOCKED by Wolf 2026-12-12 (staked-at-finalize, 90-day
///         timelock, rate cap; treasury cannot be stranded).
///         PROPOSED params under test (pending Wolf, not locked):
///         quorum 20% of snapshot, 14d vote + 14d finalize, cap 2%/30d.
contract SuccessorTest is Test {
    uint64 constant LAUNCH = 1798156800; // 2026-12-25 00:00 UTC
    address founder = address(0xF00D);
    SeatToken token;
    SeatAuction auction;
    FeeRouter router;
    FounderVesting vesting;
    SeatStaking staking;
    BountyReserve reserve;
    uint64[4] decayBounds =
        [uint64(1861315200), uint64(1955923200), uint64(2113776000), uint64(2587075200)];

    function setUp() public {
        uint64 n = vm.getNonce(address(this));
        address preAuction = vm.computeCreateAddress(address(this), n + 5);
        address preVesting = vm.computeCreateAddress(address(this), n + 4);
        address preStaking = vm.computeCreateAddress(address(this), n + 3);
        address preRouter = vm.computeCreateAddress(address(this), n + 2);
        token = new SeatToken(preAuction, preVesting, address(0x5EED), 222e18);
        reserve = new BountyReserve(preStaking, preRouter);
        router = new FeeRouter(founder, address(reserve), preStaking, address(0x1071), decayBounds);
        staking = new SeatStaking(address(token), address(router), 0.1e18, address(reserve));
        vesting = new FounderVesting(founder, address(token), LAUNCH, 78_883_200);
        auction = new SeatAuction(
            address(token), address(vesting), address(reserve), address(0x5EED), LAUNCH
        );
        vm.warp(LAUNCH + 1 hours);
        vm.deal(address(this), 100000 ether);
    }

    function buyFor(address who, uint256 qty) internal {
        uint256 cost = auction.quote(qty);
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

    function elect(address who, address voter) internal {
        reserve.proposeSuccessor{value: reserve.currentBond()}(who);
        vm.prank(voter);
        reserve.voteSuccessor(who);
        vm.warp(block.timestamp + 14 days);
        reserve.finalizeSuccessor();
    }

    receive() external payable {}

    // Flash capture: stake -> vote -> unstake -> finalize must fail, and
    // same-block finalize must fail even while still staked.
    function test_flashCaptureFails() public {
        address honest = address(0x1101);
        buyFor(honest, 80e18);
        stakeFor(honest, 80e18);
        address attacker = address(0xA77ACC);
        buyFor(attacker, 60e18);
        stakeFor(attacker, 60e18);
        reserve.proposeSuccessor{value: reserve.currentBond()}(attacker);
        vm.prank(attacker);
        reserve.voteSuccessor(attacker);
        vm.expectRevert(bytes("vote still open"));
        reserve.finalizeSuccessor();
        // vote-lock: flash exit reverts (SR-1 hardening)
        vm.prank(attacker);
        vm.expectRevert(bytes("vote locked"));
        staking.unstake(60e18);
        vm.warp(block.timestamp + 14 days);
        assertEq(reserve.effectiveTally(), 60e18);
        reserve.finalizeSuccessor();
        assertEq(reserve.successor(), attacker);
        // still locked until finalize window ends (+14d more)
        vm.prank(attacker);
        vm.expectRevert(bytes("vote locked"));
        staking.unstake(1e18);
        vm.warp(block.timestamp + 14 days);
        vm.prank(attacker);
        staking.unstake(60e18);
    }

    // Vote-lock is amount-scoped: excess above locked weight unstakes.
    function test_partialUnstakeAndRestake() public {
        address voter = address(0x1102);
        buyFor(voter, 100e18);
        stakeFor(voter, 60e18); // vote with 60, keep 40 liquid
        reserve.proposeSuccessor{value: reserve.currentBond()}(voter);
        vm.prank(voter);
        reserve.voteSuccessor(voter);
        stakeFor(voter, 40e18); // stake more after voting
        vm.prank(voter);
        staking.unstake(40e18); // excess above lock exits fine
        vm.prank(voter);
        vm.expectRevert(bytes("vote locked"));
        staking.unstake(1e18);
        assertEq(reserve.effectiveTally(), 60e18);
        vm.warp(block.timestamp + 14 days);
        reserve.finalizeSuccessor();
        assertEq(reserve.successor(), voter);
        // bond refundable to proposer (this contract)
        uint256 before = address(this).balance;
        reserve.claimBond();
        assertEq(address(this).balance, before + 0.222 ether);
    }

    // Whale bleed bound: even a fully captured successor drains at most
    // 2% of window-start balance per 30 days (locked cap). Quantified
    // over 12 windows with zero inflows: >=78% of reserve remains.
    function test_whaleBleedBound() public {
        address whale = address(0xBEEF);
        buyFor(whale, 100e18);
        stakeFor(whale, 100e18);
        (bool ok, ) = address(reserve).call{value: 1000 ether}("");
        assertTrue(ok);
        elect(whale, whale);
        vm.warp(block.timestamp + 90 days);
        uint256 startBal = reserve.balance();
        uint256 totalOut = 0;
        for (uint256 i = 0; i < 12; i++) {
            uint256 basis = reserve.balance();
            uint256 cap = (basis * 2) / 100;
            vm.prank(whale);
            reserve.release(cap); // max allowed
            totalOut += cap;
            vm.prank(whale);
            vm.expectRevert(bytes("window cap"));
            reserve.release(1); // 1 wei over cap reverts
            vm.warp(block.timestamp + 30 days);
        }
        emit log_named_uint("whale 12-window drain (wei)", totalOut);
        emit log_named_uint("whale start balance (wei)", startBal);
        // 1 - 0.98^12 = 21.53% max; assert drain <= 21.6% and >=78% remains
        assertLe(totalOut * 1000, startBal * 216, "bleed <=21.6%/yr");
        assertGe(reserve.balance() * 100, startBal * 78, ">=78% remains");
    }

    // Timelock bypass attempts: early release, non-successor release, and
    // replacement successor inheriting predecessor's elapsed timelock.
    function test_timelockBypassFails() public {
        address voter = address(0x1103);
        buyFor(voter, 100e18);
        stakeFor(voter, 100e18);
        (bool ok, ) = address(reserve).call{value: 100 ether}("");
        assertTrue(ok);
        elect(voter, voter);
        vm.prank(voter);
        vm.expectRevert(bytes("timelock"));
        reserve.release(1 ether);
        vm.warp(block.timestamp + 90 days - 1);
        vm.prank(voter);
        vm.expectRevert(bytes("timelock"));
        reserve.release(1 ether);
        vm.warp(block.timestamp + 1);
        vm.expectRevert(bytes("not successor"));
        reserve.release(1 ether); // this contract is not successor
        vm.prank(voter);
        reserve.release(1 ether); // exactly at timelock expiry works
        // Replacement resets the timelock: new successor cannot release
        // on the predecessor's elapsed clock.
        address succ2 = address(0x1104);
        elect(succ2, voter);
        assertEq(reserve.successor(), succ2);
        vm.prank(succ2);
        vm.expectRevert(bytes("timelock"));
        reserve.release(1 ether);
        vm.prank(voter);
        vm.expectRevert(bytes("not successor"));
        reserve.release(1 ether);
    }

    // Double-migration / replay: finalize twice, vote replay into a new
    // election without re-voting, and stale election finalize all fail.
    function test_doubleMigrationReplayFails() public {
        address voter = address(0x1105);
        buyFor(voter, 100e18);
        stakeFor(voter, 100e18);
        elect(voter, voter);
        vm.expectRevert(bytes("no election"));
        reserve.finalizeSuccessor(); // second finalize = replay
        // New election for someone else: old vote does not carry over.
        address other = address(0x1106);
        reserve.proposeSuccessor{value: reserve.currentBond()}(other);
        assertEq(reserve.tally(), 0);
        assertEq(reserve.effectiveTally(), 0);
        vm.warp(block.timestamp + 14 days);
        vm.expectRevert(bytes("no quorum"));
        reserve.finalizeSuccessor();
        assertEq(reserve.successor(), voter, "successor unchanged");
        // Expired election cannot be finalized late.
        vm.warp(block.timestamp + 14 days);
        vm.expectRevert(bytes("finalize window closed"));
        reserve.finalizeSuccessor();
    }

    // Quorum denominator is the propose-time snapshot: honest unstaking
    // after propose cannot lower the bar for an attacker.
    function test_snapshotDenominator() public {
        address honest = address(0x1107);
        buyFor(honest, 90e18);
        stakeFor(honest, 90e18);
        address attacker = address(0x1108);
        buyFor(attacker, 10e18);
        stakeFor(attacker, 10e18);
        reserve.proposeSuccessor{value: reserve.currentBond()}(attacker); // snapshot 100, quorum floor 53.55
        vm.prank(attacker);
        reserve.voteSuccessor(attacker); // 10 < 20
        vm.prank(honest);
        staking.unstake(90e18); // denominator would be 10 live; snapshot holds
        vm.warp(block.timestamp + 14 days);
        assertEq(reserve.quorumRequired(), 53.55e18);
        vm.expectRevert(bytes("no quorum"));
        reserve.finalizeSuccessor();
    }
}
