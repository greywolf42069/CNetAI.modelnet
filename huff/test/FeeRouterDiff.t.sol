// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

// Differential tests: Huff FeeRouter (creation bytecode read from
// FeeRouter.creation.bin, compiled by pinned hnc — see ../TOOLCHAIN.md)
// vs Solidity reference ref/reference/FeeRouter.sol.
// Same inputs -> same success/failure, same returndata on success, same
// logs (topics+data), same ledger state / mock state. Known intentional
// divergence: revert DATA (reference has reason strings, Huff reverts
// empty). Success/failure must still match exactly; revert data is NEVER
// compared.
//
// Genesis splits (Wolf rulings 2026-12-18/19): founder decay
// 40/25/15/10/5 (MDINU 10.71% of the founder slice), depth remainder
// (100-X)% pushed to LiquiditySeeder. Reserve share 0% (BountyReserve
// deleted, no voting at all), staking reward share 0% (no
// stakingAccrued ledger, no hold/dust delivery path).

import "forge-std/Test.sol";
import "ref/reference/FeeRouter.sol";

interface IFeeRouterMin {
    function founder() external view returns (address);
    function seeder() external view returns (address);
    function mdinuTreasury() external view returns (address);
    function decayBound0() external view returns (uint64);
    function decayBound1() external view returns (uint64);
    function decayBound2() external view returns (uint64);
    function decayBound3() external view returns (uint64);
    function MDINU_BPS_OF_FOUNDER() external view returns (uint256);
    function founderClaimable() external view returns (uint128);
    function lastDistribute() external view returns (uint64);
    function pendingFees() external view returns (uint128);
    function mdinuClaimable() external view returns (uint128);
    function founderSharePct(uint64 t) external view returns (uint256);
    function distribute() external;
    function claimFounder() external;
    function claimMdinu() external;
    function sweepSurplus() external;
}

/// @dev Mock receiver for founder/seeder/mdinuTreasury. receive() records,
///      can revert, can reenter (disarmed before the inner call).
contract MockReceiver {
    bool public revertReceive;
    uint256 public receivedTotal;
    uint256 public receivedCount;
    address public reenterTarget;
    bytes public reenterData;
    uint256 public reenterValue;
    bool public reenterArmed;
    bool public innerOk;

    function setRevertReceive(bool v) external {
        revertReceive = v;
    }

    function armReenter(address target, bytes memory data, uint256 value) external {
        reenterTarget = target;
        reenterData = data;
        reenterValue = value;
        reenterArmed = true;
    }

    receive() external payable {
        require(!revertReceive, "receive revert");
        receivedTotal += msg.value;
        receivedCount++;
        if (reenterArmed) {
            reenterArmed = false; // disarm BEFORE the inner call
            (bool ok,) = reenterTarget.call{value: reenterValue}(reenterData);
            innerOk = ok;
        }
    }
}

contract FeeRouterDiffTest is Test {
    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");

    uint64 internal constant B0 = 1861380000;
    uint64 internal constant B1 = 1955988000;
    uint64 internal constant B2 = 2113840800;
    uint64 internal constant B3 = 2587140000;

    struct Side {
        IFeeRouterMin router;
        MockReceiver founder;
        MockReceiver seeder;
        MockReceiver mdinu;
    }

    Side internal refSide;
    Side internal huffSide;
    bool internal mocksActive;

    // ---- Huff deployment from artifact ------------------------------------
    function _creationCode() internal view returns (bytes memory) {
        return _parseHex(vm.readFile("FeeRouter.creation.bin"));
    }

    function _runtimeTemplate() internal view returns (bytes memory) {
        return _parseHex(vm.readFile("FeeRouter.runtime.bin"));
    }

    function _parseHex(string memory s) internal pure returns (bytes memory out) {
        bytes memory b = bytes(s);
        uint256 start = 0;
        uint256 end = b.length;
        while (end > start && (b[end - 1] == "\n" || b[end - 1] == "\r" || b[end - 1] == " ")) end--;
        if (end - start >= 2 && b[start] == "0" && (b[start + 1] == "x" || b[start + 1] == "X")) start += 2;
        require((end - start) % 2 == 0, "odd hex");
        out = new bytes((end - start) / 2);
        for (uint256 i = 0; i < out.length; i++) {
            out[i] = bytes1(_nib(b[start + 2 * i]) * 16 + _nib(b[start + 2 * i + 1]));
        }
    }

    function _nib(bytes1 c) internal pure returns (uint8) {
        if (c >= "0" && c <= "9") return uint8(c) - 48;
        if (c >= "a" && c <= "f") return uint8(c) - 87;
        if (c >= "A" && c <= "F") return uint8(c) - 55;
        revert("bad hex");
    }

    function _defaultBounds() internal pure returns (uint64[4] memory b) {
        b[0] = B0;
        b[1] = B1;
        b[2] = B2;
        b[3] = B3;
    }

    function _deployHuffRaw(bytes memory rawArgs) internal returns (address deployed) {
        bytes memory init = abi.encodePacked(_creationCode(), rawArgs);
        assembly {
            deployed := create(0, add(init, 0x20), mload(init))
        }
    }

    function _deployHuff(
        address founder_,
        address seeder_,
        address mdinu_,
        uint64[4] memory bounds
    ) internal returns (address deployed) {
        return _deployHuffRaw(abi.encode(founder_, seeder_, mdinu_, bounds));
    }

    function _deployBoth() internal {
        delete refSide;
        delete huffSide;
        refSide.founder = new MockReceiver();
        refSide.seeder = new MockReceiver();
        refSide.mdinu = new MockReceiver();
        huffSide.founder = new MockReceiver();
        huffSide.seeder = new MockReceiver();
        huffSide.mdinu = new MockReceiver();
        uint64[4] memory bounds = _defaultBounds();
        refSide.router = IFeeRouterMin(
            address(
                new FeeRouter(address(refSide.founder), address(refSide.seeder), address(refSide.mdinu), bounds)
            )
        );
        address h = _deployHuff(address(huffSide.founder), address(huffSide.seeder), address(huffSide.mdinu), bounds);
        require(h != address(0), "huff deploy failed");
        huffSide.router = IFeeRouterMin(h);
        mocksActive = true;
    }

    function _deployBothCustom(
        address founder_,
        address seeder_,
        address mdinu_,
        uint64[4] memory bounds
    ) internal {
        delete refSide;
        delete huffSide;
        refSide.router = IFeeRouterMin(address(new FeeRouter(founder_, seeder_, mdinu_, bounds)));
        address h = _deployHuff(founder_, seeder_, mdinu_, bounds);
        require(h != address(0), "huff deploy failed");
        huffSide.router = IFeeRouterMin(h);
        mocksActive = false;
    }

    function setUp() public {
        vm.warp(B0 - 1000);
        _deployBoth();
    }

    // ---- differential core --------------------------------------------------
    function _assertStateEq() internal view {
        assertEq(uint256(huffSide.router.founderClaimable()), uint256(refSide.router.founderClaimable()), "founderClaimable");
        assertEq(uint256(huffSide.router.mdinuClaimable()), uint256(refSide.router.mdinuClaimable()), "mdinuClaimable");
        assertEq(uint256(huffSide.router.lastDistribute()), uint256(refSide.router.lastDistribute()), "lastDistribute");
        assertEq(uint256(huffSide.router.pendingFees()), uint256(refSide.router.pendingFees()), "pendingFees");
        assertEq(address(huffSide.router).balance, address(refSide.router).balance, "router ETH balance");
        if (mocksActive) {
            assertEq(huffSide.founder.receivedTotal(), refSide.founder.receivedTotal(), "founder total");
            assertEq(huffSide.founder.receivedCount(), refSide.founder.receivedCount(), "founder count");
            assertEq(huffSide.seeder.receivedTotal(), refSide.seeder.receivedTotal(), "seeder total");
            assertEq(huffSide.seeder.receivedCount(), refSide.seeder.receivedCount(), "seeder count");
            assertEq(huffSide.mdinu.receivedTotal(), refSide.mdinu.receivedTotal(), "mdinu total");
            assertEq(huffSide.mdinu.receivedCount(), refSide.mdinu.receivedCount(), "mdinu count");
        }
    }

    function _both(address sender, bytes memory data) internal returns (bool ok) {
        return _both(sender, data, 0);
    }

    function _both(address sender, bytes memory data, uint256 value) internal returns (bool ok) {
        vm.deal(sender, value + 1 ether);
        vm.recordLogs();
        vm.prank(sender);
        (bool okR, bytes memory retR) = address(refSide.router).call{value: value}(data);
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        vm.deal(sender, value + 1 ether);
        vm.recordLogs();
        vm.prank(sender);
        (bool okH, bytes memory retH) = address(huffSide.router).call{value: value}(data);
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        assertEq(okH, okR, "success mismatch");
        if (okR) assertEq(retH, retR, "returndata mismatch");
        assertEq(logsH.length, logsR.length, "log count mismatch");
        for (uint256 i = 0; i < logsR.length; i++) {
            assertEq(logsH[i].topics.length, logsR[i].topics.length, "topic count");
            for (uint256 j = 0; j < logsR[i].topics.length; j++) {
                assertEq(logsH[i].topics[j], logsR[i].topics[j], "topic mismatch");
            }
            assertEq(logsH[i].data, logsR[i].data, "log data mismatch");
        }
        _assertStateEq();
        return okR;
    }

    function _fund(uint256 amount) internal {
        if (amount > 0) assertTrue(_both(alice, hex"", amount));
    }

    // ==================================================================
    // Constructor / immutables
    // ==================================================================
    function test_ctor_valid_and_getters() public view {
        assertEq(refSide.router.founder(), address(refSide.founder));
        assertEq(huffSide.router.founder(), address(huffSide.founder));
        assertEq(refSide.router.seeder(), address(refSide.seeder));
        assertEq(huffSide.router.seeder(), address(huffSide.seeder));
        assertEq(refSide.router.mdinuTreasury(), address(refSide.mdinu));
        assertEq(huffSide.router.mdinuTreasury(), address(huffSide.mdinu));
        assertEq(refSide.router.decayBound0(), B0);
        assertEq(huffSide.router.decayBound0(), B0);
        assertEq(refSide.router.decayBound1(), B1);
        assertEq(huffSide.router.decayBound1(), B1);
        assertEq(refSide.router.decayBound2(), B2);
        assertEq(huffSide.router.decayBound2(), B2);
        assertEq(refSide.router.decayBound3(), B3);
        assertEq(huffSide.router.decayBound3(), B3);
        assertEq(refSide.router.MDINU_BPS_OF_FOUNDER(), 1071);
        assertEq(huffSide.router.MDINU_BPS_OF_FOUNDER(), 1071);
        assertEq(address(huffSide.router).code.length, _runtimeTemplate().length + 224, "trailer 224B");
        // deleted surfaces absent on both
        string[4] memory gone = ["reserve()", "staking()", "stakingAccrued()", "notifyReward()"];
        for (uint256 i = 0; i < gone.length; i++) {
            (bool okR,) = address(refSide.router).staticcall(abi.encodeWithSignature(gone[i]));
            (bool okH,) = address(huffSide.router).staticcall(abi.encodeWithSignature(gone[i]));
            assertFalse(okR, "ref legacy getter present");
            assertFalse(okH, "huff legacy getter present");
        }
    }

    function test_ctor_rejects_invalid_args() public {
        address f = address(refSide.founder);
        address s = address(refSide.seeder);
        address m = address(refSide.mdinu);
        uint64[4] memory b = _defaultBounds();
        assertEq(_deployHuff(address(0), s, m, b), address(0));
        assertEq(_deployHuff(f, address(0), m, b), address(0));
        assertEq(_deployHuff(f, s, address(0), b), address(0));
        vm.expectRevert();
        new FeeRouter(address(0), s, m, b);
        vm.expectRevert();
        new FeeRouter(f, address(0), m, b);
        vm.expectRevert();
        new FeeRouter(f, s, address(0), b);

        uint64[4] memory badB = _defaultBounds();
        badB[0] = 0;
        assertEq(_deployHuff(f, s, m, badB), address(0));
        vm.expectRevert();
        new FeeRouter(f, s, m, badB);
        badB = _defaultBounds();
        badB[1] = badB[0];
        assertEq(_deployHuff(f, s, m, badB), address(0));
        vm.expectRevert();
        new FeeRouter(f, s, m, badB);
        badB = _defaultBounds();
        badB[2] = badB[1] - 1;
        assertEq(_deployHuff(f, s, m, badB), address(0));
        vm.expectRevert();
        new FeeRouter(f, s, m, badB);
        badB = _defaultBounds();
        badB[3] = badB[2];
        assertEq(_deployHuff(f, s, m, badB), address(0));
        vm.expectRevert();
        new FeeRouter(f, s, m, badB);

        // dirty address high bits (raw 224-byte trailer, both sides)
        bytes32 dirtyF = bytes32((uint256(1) << 200) | uint256(uint160(f)));
        bytes32 sW = bytes32(uint256(uint160(s)));
        bytes32 mW = bytes32(uint256(uint160(m)));
        bytes memory dirtyArgs = abi.encodePacked(dirtyF, sW, mW, abi.encode(b));
        assertEq(_deployHuffRaw(dirtyArgs), address(0), "huff dirty founder");
        bytes memory dirtyInit = abi.encodePacked(type(FeeRouter).creationCode, dirtyArgs);
        address df;
        assembly {
            df := create(0, add(dirtyInit, 0x20), mload(dirtyInit))
        }
        assertEq(df, address(0), "ref dirty founder");
        // dirty uint64 high bits in bound0
        bytes32 dirtyB0 = bytes32((uint256(1) << 70) | uint256(b[0]));
        bytes memory dirtyBArgs = abi.encodePacked(
            bytes32(uint256(uint160(f))), sW, mW, dirtyB0, abi.encode(b[1], b[2], b[3])
        );
        assertEq(_deployHuffRaw(dirtyBArgs), address(0), "huff dirty bound");
        bytes memory dirtyBInit = abi.encodePacked(type(FeeRouter).creationCode, dirtyBArgs);
        address db;
        assembly {
            db := create(0, add(dirtyBInit, 0x20), mload(dirtyBInit))
        }
        assertEq(db, address(0), "ref dirty bound");
        // callvalue rejected
        bytes memory cleanArgs = abi.encode(f, s, m, b);
        bytes memory init = abi.encodePacked(_creationCode(), cleanArgs);
        vm.deal(address(this), 2 ether);
        address v;
        assembly {
            v := create(1000000000000000000, add(init, 0x20), mload(init))
        }
        assertEq(v, address(0), "huff ctor value");
        bytes memory rinit = abi.encodePacked(type(FeeRouter).creationCode, cleanArgs);
        address rv;
        assembly {
            rv := create(1000000000000000000, add(rinit, 0x20), mload(rinit))
        }
        assertEq(rv, address(0), "ref ctor value");
    }

    // ==================================================================
    // Dispatcher / calldata discipline
    // ==================================================================
    function test_receive_and_calldata_discipline() public {
        assertFalse(_both(alice, hex"00"));
        assertFalse(_both(alice, hex"0000"));
        assertFalse(_both(alice, hex"000000"));
        assertFalse(_both(alice, abi.encodeWithSignature("nonexistent()")));
        // state-changing functions reject trailing bytes and value
        assertFalse(_both(alice, abi.encodePacked(abi.encodeCall(IFeeRouterMin.distribute, ()), hex"00")));
        assertFalse(_both(alice, abi.encodeCall(IFeeRouterMin.distribute, ()), 1 wei));
        assertFalse(_both(alice, abi.encodePacked(abi.encodeCall(IFeeRouterMin.claimFounder, ()), hex"00")));
        assertFalse(_both(alice, abi.encodeCall(IFeeRouterMin.claimFounder, ()), 1 wei));
        assertFalse(_both(alice, abi.encodePacked(abi.encodeCall(IFeeRouterMin.claimMdinu, ()), hex"00")));
        assertFalse(_both(alice, abi.encodePacked(abi.encodeCall(IFeeRouterMin.sweepSurplus, ()), hex"00")));
        // views accept trailing bytes; founderSharePct rejects dirty uint64 / short
        assertTrue(_both(alice, abi.encodePacked(abi.encodeCall(IFeeRouterMin.pendingFees, ()), hex"00")));
        assertTrue(_both(alice, abi.encodePacked(abi.encodeCall(IFeeRouterMin.founderSharePct, (B0)), hex"00")));
        assertFalse(
            _both(
                alice,
                abi.encodePacked(
                    IFeeRouterMin.founderSharePct.selector,
                    bytes32((uint256(1) << 70) | uint256(B0))
                )
            )
        );
        assertFalse(_both(alice, abi.encodePacked(IFeeRouterMin.founderSharePct.selector, bytes20(uint160(B0)))));
        // distribute with zero pending is an idempotent success, no logs
        assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.distribute, ())));
    }

    function test_founderSharePct_boundaries() public view {
        uint64[7] memory ts = [B0 - 1, B0, B1 - 1, B1, B2, B3, B3 + 1000];
        uint256[7] memory want = [uint256(40), 25, 25, 15, 10, 5, 5];
        for (uint256 i = 0; i < ts.length; i++) {
            assertEq(refSide.router.founderSharePct(ts[i]), want[i], "ref pct");
            assertEq(huffSide.router.founderSharePct(ts[i]), want[i], "huff pct");
        }
    }

    // ==================================================================
    // Split exactness at every decay tier
    // ==================================================================
    function test_fee_split_exact_each_decay_step() public {
        uint64[5] memory times = [B0 - 1, B0, B1, B2, B3];
        uint256[5] memory xs = [uint256(40), 25, 15, 10, 5];
        uint256[4] memory amounts = [uint256(1), 7, 100 ether, 1_000_000_000_000_000_001];
        for (uint256 ti = 0; ti < 5; ti++) {
            for (uint256 ai = 0; ai < 4; ai++) {
                vm.warp(times[ti]);
                _deployBoth();
                uint256 amt = amounts[ai];
                _fund(amt);
                assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.distribute, ())), "distribute ok");
                uint256 fg = (amt * xs[ti]) / 100;
                uint256 md = (fg * 1071) / 10000;
                uint256 founder = fg - md;
                uint256 depth = amt - fg;
                assertEq(uint256(refSide.router.founderClaimable()), founder, "founder floor");
                assertEq(uint256(refSide.router.mdinuClaimable()), md, "mdinu 10.71% floor");
                assertEq(refSide.seeder.receivedTotal(), depth, "depth remainder");
                assertEq(founder + md + depth, amt, "shares sum exactly");
                assertEq(address(refSide.router).balance, founder + md, "router holds pull shares only");
                assertEq(founder + md, fg, "founder + mdinu == founderGross");
            }
        }
    }

    function test_forced_eth_inert_until_sweep() public {
        vm.deal(address(refSide.router), 100 ether);
        vm.deal(address(huffSide.router), 100 ether);
        _assertStateEq();
        // distribute sees pendingFees 0 and is a no-op
        assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.distribute, ())));
        assertEq(uint256(refSide.router.pendingFees()), 0);
        assertEq(address(refSide.router).balance, 100 ether);
        assertEq(address(refSide.router).balance, address(huffSide.router).balance);
        // sweep moves the full forced surplus into pendingFees, emits event
        assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.sweepSurplus, ())));
        assertEq(uint256(refSide.router.pendingFees()), 100 ether);
        assertEq(uint256(huffSide.router.pendingFees()), 100 ether);
        // second sweep with no new surplus reverts on both
        assertFalse(_both(alice, abi.encodeCall(IFeeRouterMin.sweepSurplus, ())));
        // distribute splits the swept amount exactly (at pre-B0: 40%)
        vm.warp(B0 - 1);
        assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.distribute, ())));
        assertEq(uint256(refSide.router.founderClaimable()), 35.716 ether);
        assertEq(uint256(refSide.router.mdinuClaimable()), 4.284 ether);
        assertEq(refSide.seeder.receivedTotal(), 60 ether);
    }

    function test_claims_and_ledgers() public {
        _fund(100 ether);
        vm.warp(B0 - 1);
        assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.distribute, ())));
        // both claim paths; repeat claim reverts; balances move to targets
        assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.claimFounder, ())));
        assertEq(refSide.founder.receivedTotal(), 35.716 ether);
        assertEq(huffSide.founder.receivedTotal(), 35.716 ether);
        assertFalse(_both(alice, abi.encodeCall(IFeeRouterMin.claimFounder, ())));
        assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.claimMdinu, ())));
        assertEq(refSide.mdinu.receivedTotal(), 4.284 ether);
        assertEq(huffSide.mdinu.receivedTotal(), 4.284 ether);
        assertFalse(_both(alice, abi.encodeCall(IFeeRouterMin.claimMdinu, ())));
        assertEq(address(refSide.router).balance, 0);
        assertEq(address(huffSide.router).balance, 0);
    }

    function test_reverting_claim_target_preserves_ledger() public {
        _fund(100 ether);
        vm.warp(B0 - 1);
        assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.distribute, ())));
        refSide.founder.setRevertReceive(true);
        huffSide.founder.setRevertReceive(true);
        assertFalse(_both(alice, abi.encodeCall(IFeeRouterMin.claimFounder, ())));
        assertEq(uint256(refSide.router.founderClaimable()), 35.716 ether);
        assertEq(uint256(huffSide.router.founderClaimable()), 35.716 ether);
        refSide.mdinu.setRevertReceive(true);
        huffSide.mdinu.setRevertReceive(true);
        assertFalse(_both(alice, abi.encodeCall(IFeeRouterMin.claimMdinu, ())));
        assertEq(uint256(refSide.router.mdinuClaimable()), 4.284 ether);
        assertEq(uint256(huffSide.router.mdinuClaimable()), 4.284 ether);
    }

    function test_reverting_seeder_rolls_back_distribute() public {
        _fund(100 ether);
        vm.warp(B0 - 1);
        refSide.seeder.setRevertReceive(true);
        huffSide.seeder.setRevertReceive(true);
        assertFalse(_both(alice, abi.encodeCall(IFeeRouterMin.distribute, ())));
        assertEq(uint256(refSide.router.pendingFees()), 100 ether);
        assertEq(uint256(huffSide.router.pendingFees()), 100 ether);
        assertEq(uint256(refSide.router.founderClaimable()), 0);
        assertEq(uint256(huffSide.router.founderClaimable()), 0);
        assertEq(uint256(refSide.router.lastDistribute()), 0);
        assertEq(uint256(huffSide.router.lastDistribute()), 0);
    }

    function test_reentrant_seeder_distribute_noop() public {
        _fund(100 ether);
        vm.warp(B0 - 1);
        refSide.seeder.armReenter(
            address(refSide.router), abi.encodeCall(IFeeRouterMin.distribute, ()), 0
        );
        huffSide.seeder.armReenter(
            address(huffSide.router), abi.encodeCall(IFeeRouterMin.distribute, ()), 0
        );
        assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.distribute, ())));
        assertTrue(refSide.seeder.innerOk());
        assertTrue(huffSide.seeder.innerOk());
        assertEq(refSide.seeder.receivedTotal(), 60 ether);
        assertEq(refSide.seeder.receivedCount(), 1);
        assertEq(uint256(refSide.router.founderClaimable()), 35.716 ether);
        assertEq(uint256(refSide.router.mdinuClaimable()), 4.284 ether);
    }

    function test_reentrant_seeder_claimFounder() public {
        _fund(100 ether);
        vm.warp(B0 - 1);
        refSide.seeder.armReenter(
            address(refSide.router), abi.encodeCall(IFeeRouterMin.claimFounder, ()), 0
        );
        huffSide.seeder.armReenter(
            address(huffSide.router), abi.encodeCall(IFeeRouterMin.claimFounder, ()), 0
        );
        assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.distribute, ())));
        assertTrue(refSide.seeder.innerOk());
        assertTrue(huffSide.seeder.innerOk());
        // inner claim paid founder share once; outer ledger is zero
        assertEq(refSide.founder.receivedTotal(), 35.716 ether);
        assertEq(huffSide.founder.receivedTotal(), 35.716 ether);
        assertEq(refSide.founder.receivedCount(), 1);
        assertEq(huffSide.founder.receivedCount(), 1);
        assertEq(uint256(refSide.router.founderClaimable()), 0);
        assertEq(uint256(huffSide.router.founderClaimable()), 0);
        assertEq(refSide.seeder.receivedTotal(), 60 ether);
    }

    function test_eoa_receivers() public {
        address fRef = makeAddr("fRef");
        address fHuff = makeAddr("fHuff");
        address sRef = makeAddr("sRef");
        address sHuff = makeAddr("sHuff");
        address mRef = makeAddr("mRef");
        address mHuff = makeAddr("mHuff");
        uint64[4] memory bounds = _defaultBounds();
        // Deploy one side at a time against the same bounds to keep balance
        // accounting per target simple.
        IFeeRouterMin rRef = IFeeRouterMin(address(new FeeRouter(fRef, sRef, mRef, bounds)));
        IFeeRouterMin rHuff = IFeeRouterMin(_deployHuff(fHuff, sHuff, mHuff, bounds));
        vm.warp(B0 - 1);
        vm.deal(alice, 200 ether);
        vm.prank(alice);
        (bool ok1,) = address(rRef).call{value: 100 ether}("");
        vm.prank(alice);
        (bool ok2,) = address(rHuff).call{value: 100 ether}("");
        assertTrue(ok1 && ok2);
        rRef.distribute();
        rHuff.distribute();
        assertEq(sRef.balance, sHuff.balance, "seeder EOA push");
        assertEq(sRef.balance, 60 ether);
        rRef.claimFounder();
        rHuff.claimFounder();
        rRef.claimMdinu();
        rHuff.claimMdinu();
        assertEq(fRef.balance, fHuff.balance, "founder EOA claim");
        assertEq(mRef.balance, mHuff.balance, "mdinu EOA claim");
        assertEq(fRef.balance, 35.716 ether);
        assertEq(mRef.balance, 4.284 ether);
        assertEq(address(rHuff).balance, 0);
    }

    function testFuzz_distribute_matches(uint64 tSeed, uint96 amountSeed) public {
        vm.warp(B0 - 1 + uint256(tSeed % (uint64(B3) - B0 + 1000000)));
        uint256 amt = bound(uint256(amountSeed), 0, 1000 ether);
        _deployBoth();
        _fund(amt);
        assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.distribute, ())));
        uint256 x = refSide.router.founderSharePct(uint64(block.timestamp));
        uint256 fg = (amt * x) / 100;
        uint256 md = (fg * 1071) / 10000;
        assertEq(uint256(refSide.router.founderClaimable()), fg - md, "ref founder");
        assertEq(uint256(refSide.router.mdinuClaimable()), md, "ref mdinu");
        if (amt > 0) assertEq(refSide.seeder.receivedTotal(), amt - fg, "ref depth");
        if (amt > 0) assertEq(huffSide.seeder.receivedTotal(), amt - fg, "huff depth");
    }
}
