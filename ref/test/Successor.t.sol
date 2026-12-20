// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

import "forge-std/Test.sol";
import "../reference/SeatToken.sol";
import "../reference/SeatAuction.sol";
import "../reference/FeeRouter.sol";
import "../reference/FounderVesting.sol";
import "../reference/SeatStaking.sol";

/// @title No-reserve / no-voting / no-reward regression tests.
/// Wolf rulings 2026-12-18 and 2026-12-19: BountyReserve is deleted from
/// genesis; SeatStaking has no voting oracle, no fee share, no drip and no
/// ETH path. Unstake is immediate. A346 (staking drip stranding) is moot:
/// there is no drip, no reward ledger, and no function that can receive ETH.
contract SuccessorTest is Test {
    uint64 constant LAUNCH = 1798221600;
    address founder = address(0xF00D);
    address constant DEPTH = address(0x5EED);
    SeatToken token;
    SeatAuction auction;
    FeeRouter router;
    FounderVesting vesting;
    SeatStaking staking;
    uint64[4] decayBounds =
        [uint64(1861380000), uint64(1955988000), uint64(2113840800), uint64(2587140000)];

    function setUp() public {
        uint64 n = vm.getNonce(address(this));
        address preAuction = vm.computeCreateAddress(address(this), n + 4);
        address preVesting = vm.computeCreateAddress(address(this), n + 3);
        token = new SeatToken(preAuction, preVesting, DEPTH, 222e18);
        router = new FeeRouter(founder, DEPTH, address(0x1071), decayBounds);
        staking = new SeatStaking(address(token), 0.1e18);
        vesting = new FounderVesting(founder, address(token), LAUNCH, 78_883_200);
        auction = new SeatAuction(address(token), address(vesting), DEPTH, LAUNCH);
        vm.warp(LAUNCH + 1 hours);
        vm.deal(address(this), 100000 ether);
    }

    receive() external payable {}

    function buyFor(address who, uint256 qty) internal {
        uint256 cost = auction.quote(qty);
        vm.deal(who, who.balance + cost);
        vm.prank(who);
        auction.buy{value: cost}(qty, cost, block.timestamp + 100);
    }

    function _callReverts(address target, bytes memory cd) internal view {
        (bool ok,) = target.staticcall(cd);
        assertFalse(ok, "removed selector must revert");
    }

    // No reserve address, ledger, or release path exists anywhere in genesis.
    function test_noReserveSurfaceRemains() public {
        _callReverts(address(router), abi.encodeWithSignature("reserve()"));
        _callReverts(address(router), abi.encodeWithSignature("staking()"));
        _callReverts(address(router), abi.encodeWithSignature("stakingAccrued()"));
        _callReverts(address(auction), abi.encodeWithSignature("reserve()"));
        _callReverts(address(staking), abi.encodeWithSignature("bountyReserve()"));
        _callReverts(address(staking), abi.encodeWithSignature("lockedWeight(address)", address(this)));
        _callReverts(address(staking), abi.encodeWithSignature("feeRouter()"));
    }

    // FeeRouter depth push goes only to seeder; no staking notification path.
    function test_feeDepthPushOnlyToSeeder() public {
        uint256 depthBefore = DEPTH.balance;
        (bool ok,) = address(router).call{value: 100 ether}("");
        assertTrue(ok);
        router.distribute();
        assertEq(DEPTH.balance - depthBefore, 60 ether);
        assertEq(router.founderClaimable(), 35.716 ether);
        assertEq(router.mdinuClaimable(), 4.284 ether);
        assertEq(address(staking).balance, 0);
        assertEq(address(router).balance, 35.716 ether + 4.284 ether);
    }

    // A346 is moot: staking has no drip, reward rate, claim, or ETH receive.
    function test_A346_moot_noStakingDrip() public {
        bytes[8] memory cds = [
            abi.encodeWithSignature("notifyReward()"),
            abi.encodeWithSignature("sweepSurplus()"),
            abi.encodeWithSignature("claim()"),
            abi.encodeWithSignature("rewardPerToken()"),
            abi.encodeWithSignature("rewardRate()"),
            abi.encodeWithSignature("periodFinish()"),
            abi.encodeWithSignature("earned(address)", address(this)),
            abi.encodeWithSignature("rewards(address)", address(this))
        ];
        for (uint256 i = 0; i < cds.length; i++) {
            _callReverts(address(staking), cds[i]);
            (bool ok,) = address(staking).call{value: 0.5 ether}(cds[i]);
            assertFalse(ok, "staking ETH path removed");
        }
        (bool ok,) = address(staking).call{value: 1 ether}("");
        assertFalse(ok, "plain ETH transfer to staking reverts");
        assertEq(address(staking).balance, 0);
    }

    // Unstake is immediate and never consults any reserve or vote-lock oracle.
    function test_unstakeImmediateNoOracle() public {
        address staker = address(0x1101);
        buyFor(staker, 100e18);
        vm.startPrank(staker);
        token.approve(address(staking), 60e18);
        staking.stake(60e18);
        assertEq(staking.staked(staker), 60e18);
        assertEq(staking.totalStaked(), 60e18);
        staking.unstake(60e18);
        vm.stopPrank();
        assertEq(staking.staked(staker), 0);
        assertEq(staking.totalStaked(), 0);
        assertEq(token.balanceOf(staker), 100e18);
    }

    // Constructor surfaces and zero/ordering guards for the new wiring.
    function test_constructorAndWiringSurface() public {
        assertEq(address(staking.seatToken()), address(token));
        assertEq(staking.minStake(), 0.1e18);
        assertEq(router.seeder(), DEPTH);
        assertEq(auction.seeder(), DEPTH);
        vm.expectRevert(bytes("zero token"));
        new SeatStaking(address(0), 0.1e18);
        vm.expectRevert(bytes("minStake!=0.1"));
        new SeatStaking(address(token), 0.1e18 - 1);
        vm.expectRevert(bytes("zero founder"));
        new FeeRouter(address(0), DEPTH, address(0x1071), decayBounds);
        vm.expectRevert(bytes("zero seeder"));
        new FeeRouter(founder, address(0), address(0x1071), decayBounds);
        vm.expectRevert(bytes("zero mdinu treasury"));
        new FeeRouter(founder, DEPTH, address(0), decayBounds);
        uint64[4] memory bad = [uint64(2), uint64(2), uint64(3), uint64(4)];
        vm.expectRevert(bytes("decay bounds order"));
        new FeeRouter(founder, DEPTH, address(0x1071), bad);
        vm.expectRevert(bytes("token=0"));
        new SeatAuction(address(0), address(vesting), DEPTH, LAUNCH);
        vm.expectRevert(bytes("vesting=0"));
        new SeatAuction(address(token), address(0), DEPTH, LAUNCH);
        vm.expectRevert(bytes("seeder=0"));
        new SeatAuction(address(token), address(vesting), address(0), LAUNCH);
    }
}
