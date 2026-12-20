// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

import "forge-std/Test.sol";
import "../reference/SeatToken.sol";
import "../reference/SeatAuction.sol";
import "../reference/SponsorshipVault.sol";
import "../reference/FeeRouter.sol";
import "../reference/FounderVesting.sol";
import "../reference/SeatStaking.sol";

/// Batch-3 adversary tests (A121-A160 subset executable against reference),
/// updated for the Wolf 2026-12-19 split ruling.
contract AttacksTest is Test {
    uint64 constant LAUNCH = 1798156800;
    address founder = address(0xF00D);
    address mdinu = address(0x1071);
    address constant DEPTH = address(0x5EED);
    SeatToken token; SeatAuction auction; SponsorshipVault vault;
    FeeRouter router; FounderVesting vesting; SeatStaking staking;
    uint64[4] decayBounds = [uint64(1861315200), uint64(1955923200), uint64(2113776000), uint64(2587075200)];

    function setUp() public {
        uint64 n = vm.getNonce(address(this));
        address preAuction = vm.computeCreateAddress(address(this), n + 4);
        address preVesting = vm.computeCreateAddress(address(this), n + 3);
        token = new SeatToken(preAuction, preVesting, DEPTH, 222e18);
        router = new FeeRouter(founder, DEPTH, mdinu, decayBounds);
        staking = new SeatStaking(address(token), 0.1e18);
        vesting = new FounderVesting(founder, address(token), LAUNCH, 78_883_200);
        auction = new SeatAuction(address(token), address(vesting), DEPTH, LAUNCH);
        vault = new SponsorshipVault(address(router), 500 ether);
        vm.warp(LAUNCH + 1 hours);
        vm.deal(address(this), 10000 ether);
    }

    function buySeats(uint256 qty) internal returns (uint256 cost) {
        cost = auction.quote(qty);
        auction.buy{value: cost}(qty, cost, block.timestamp + 100);
    }

    // A121 MDINU split exactness: 10.71% of founder gross, remainder depth.
    function test_A121_mdinuSplitExact() public {
        uint256 depthBefore = DEPTH.balance;
        (bool ok,) = address(router).call{value: 100 ether}("");
        assertTrue(ok);
        router.distribute();
        // founder gross 40, mdinu 40*1071/10000 = 4.284, founder keeps 35.716
        assertEq(router.mdinuClaimable(), 4.284 ether);
        assertEq(router.founderClaimable(), 35.716 ether);
        assertEq(DEPTH.balance - depthBefore, 60 ether);
        assertEq(address(staking).balance, 0);
        router.claimMdinu();
        assertEq(mdinu.balance, 4.284 ether);
        assertEq(router.mdinuClaimable(), 0);
    }

    // A122 decay boundary: share flips exactly at bound, never rises
    function test_A122_decayBoundary() public view {
        assertEq(router.founderSharePct(decayBounds[0] - 1), 40);
        assertEq(router.founderSharePct(decayBounds[0]), 25);
        assertEq(router.founderSharePct(decayBounds[3]), 5);
        assertEq(router.founderSharePct(type(uint64).max), 5);
    }

    // A123 reentrant founder claim pays once
    function test_A123_reentrantClaim() public {
        (bool ok,) = address(router).call{value: 10 ether}("");
        assertTrue(ok);
        router.distribute();
        uint256 before = founder.balance;
        router.claimFounder();
        assertEq(founder.balance - before, 3.5716 ether);
        vm.expectRevert();
        router.claimFounder();
    }

    // A124 forced ETH inert: selfdestruct-style surplus doesn't enter split until sweep
    function test_A124_forcedEthInert() public {
        vm.deal(address(router), 50 ether); // forced, bypasses receive
        router.distribute(); // pendingFees == 0, nothing splits
        assertEq(router.founderClaimable(), 0);
        router.sweepSurplus();
        assertEq(router.pendingFees(), 50 ether);
    }

    // A125 buy protections: maxCost + deadline enforced; proceeds split 35/65
    function test_A125_buyGuards() public {
        uint256 cost = auction.quote(1e18);
        vm.expectRevert();
        auction.buy{value: cost}(1e18, cost - 1, block.timestamp + 100);
        vm.expectRevert();
        auction.buy{value: cost}(1e18, cost, block.timestamp - 1);

        uint256 vBefore = address(vesting).balance;
        uint256 dBefore = DEPTH.balance;
        auction.buy{value: cost}(1e18, cost, block.timestamp + 100);
        assertEq(address(vesting).balance - vBefore, cost * 35 / 100);
        assertEq(DEPTH.balance - dBefore, cost - (cost * 35 / 100));
    }

    // A126 integral > spot*qty ahead of schedule (A001 executable)
    function test_A126_integralExceedsSpot() public {
        uint256 spot = auction.spotPrice();
        uint256 cost = auction.quote(100e18);
        assertGt(cost, spot * 100);
    }

    // A127 sponsor lock: withdraw before 111d reverts, after succeeds, fee kept
    function test_A127_sponsorLock() public {
        bytes32 art = keccak256("ergo");
        vault.sponsor{value: 1 ether}(art, "ipfs://x");
        vm.expectRevert();
        vault.withdraw(art);
        vm.warp(block.timestamp + 111 days + 1);
        uint256 before = address(this).balance;
        vault.withdraw(art);
        assertEq(address(this).balance - before, 0.97 ether);
    }

    // A128 locking MNST earns nothing; fee depth goes to seeder sink.
    function test_A128_lockingEarnsNothing() public {
        buySeats(10e18);
        token.approve(address(staking), 10e18);
        staking.stake(10e18);
        assertEq(staking.totalStaked(), 10e18);
        assertEq(address(staking).balance, 0);
        uint256 depthBefore = DEPTH.balance;
        (bool ok,) = address(router).call{value: 100 ether}("");
        assertTrue(ok);
        router.distribute(); // 60% depth at X=40
        assertEq(DEPTH.balance - depthBefore, 60 ether);
        assertEq(address(staking).balance, 0);
        // Immediate full unstake, no lockup, no reward claim surface.
        staking.unstake(10e18);
        assertEq(token.balanceOf(address(this)), 10e18);
        assertEq(staking.totalStaked(), 0);
    }

    // A129 removed reward/dispatch selectors and no payable path.
    function test_A129_noRewardSurface() public {
        (bool ok,) = address(staking).call{value: 1 ether}(
            abi.encodeWithSignature("notifyReward()")
        );
        assertFalse(ok, "notifyReward removed");
        (ok,) = address(staking).call{value: 1 ether}("");
        assertFalse(ok, "staking has no receive");
        bytes[5] memory cds = [
            abi.encodeWithSignature("earned(address)", address(this)),
            abi.encodeWithSignature("claim()"),
            abi.encodeWithSignature("rewardRate()"),
            abi.encodeWithSignature("feeRouter()"),
            abi.encodeWithSignature("sweepSurplus()")
        ];
        for (uint256 i = 0; i < cds.length; i++) {
            (ok,) = address(staking).staticcall(cds[i]);
            assertFalse(ok, "removed staking selector must revert");
        }
    }

    // A130 vesting: nothing before start+elapsed fraction, linear
    function test_A130_vestingLinear() public {
        buySeats(10e18);
        uint256 total = vesting.totalEthReceived();
        assertGt(total, 0);
        vm.warp(LAUNCH + 78_883_200 / 2);
        assertApproxEqRel(vesting.vestedEth(), total / 2, 0.01e18);
    }

    receive() external payable {}
}
