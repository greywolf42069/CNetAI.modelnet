// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

// Differential tests: Huff FeeRouter (creation bytecode read from
// ../FeeRouter.creation.bin, compiled by pinned hnc — see ../TOOLCHAIN.md)
// vs Solidity reference ../../ref/reference/FeeRouter.sol.
// Same inputs -> same success/failure, same returndata on success, same
// logs (topics+data, emitter normalized), same ledger state / mock state.
// Known intentional divergence: revert DATA (reference has reason strings,
// Huff reverts empty). Success/failure must still match exactly; revert
// data is NEVER compared.

import "forge-std/Test.sol";
import "ref/reference/FeeRouter.sol";

interface IFeeRouterMin {
    function founder() external view returns (address);
    function reserve() external view returns (address);
    function staking() external view returns (address);
    function mdinuTreasury() external view returns (address);
    function decayBound0() external view returns (uint64);
    function decayBound1() external view returns (uint64);
    function decayBound2() external view returns (uint64);
    function decayBound3() external view returns (uint64);
    function MDINU_BPS_OF_FOUNDER() external view returns (uint256);
    function founderClaimable() external view returns (uint128);
    function stakingAccrued() external view returns (uint128);
    function lastDistribute() external view returns (uint64);
    function pendingFees() external view returns (uint128);
    function mdinuClaimable() external view returns (uint128);
    function founderSharePct(uint64 t) external view returns (uint256);
    function distribute() external;
    function claimFounder() external;
    function claimMdinu() external;
    function sweepSurplus() external;
}

/// @dev Mock SeatStaking sibling. totalStaked configurable; notifyReward
///      records receipt and can reenter (target+data armed, disarmed before
///      the inner call).
contract MockStaking {
    uint128 public totalStaked_;
    bool public revertTotal;
    bool public revertNotify;

    uint256 public notifyTotal;
    uint256 public notifyCount;

    address public reenterTarget;
    bytes public reenterData;
    bool public reenterArmed;
    bool public innerOk;

    function setTotalStaked(uint128 v) external {
        totalStaked_ = v;
    }

    function setRevertTotal(bool v) external {
        revertTotal = v;
    }

    function setRevertNotify(bool v) external {
        revertNotify = v;
    }

    function armReenter(address target, bytes memory data) external {
        reenterTarget = target;
        reenterData = data;
        reenterArmed = true;
    }

    function totalStaked() external view returns (uint128) {
        require(!revertTotal, "totalStaked revert");
        return totalStaked_;
    }

    function notifyReward() external payable {
        require(!revertNotify, "notify revert");
        notifyTotal += msg.value;
        notifyCount++;
        if (reenterArmed) {
            reenterArmed = false; // disarm BEFORE the inner call
            (bool ok, ) = reenterTarget.call(reenterData);
            innerOk = ok;
        }
    }
}

/// @dev Mock receiver for reserve/founder/mdinuTreasury. receive() records,
///      can revert, can reenter (disarmed before the inner call).
contract MockReceiver {
    bool public revertReceive;

    uint256 public receivedTotal;
    uint256 public receivedCount;

    address public reenterTarget;
    bytes public reenterData;
    bool public reenterArmed;
    bool public innerOk;

    function setRevertReceive(bool v) external {
        revertReceive = v;
    }

    function armReenter(address target, bytes memory data) external {
        reenterTarget = target;
        reenterData = data;
        reenterArmed = true;
    }

    receive() external payable {
        require(!revertReceive, "receive revert");
        receivedTotal += msg.value;
        receivedCount++;
        if (reenterArmed) {
            reenterArmed = false; // disarm BEFORE the inner call
            (bool ok, ) = reenterTarget.call(reenterData);
            innerOk = ok;
        }
    }
}

/// @dev Force-feeds ETH to a target via selfdestruct (bypasses receive()).
contract Forcer {
    constructor(address target) payable {
        selfdestruct(payable(target));
    }
}

contract FeeRouterDiffTest is Test {
    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");
    address internal eoaStaking = makeAddr("eoaStaking");
    address internal eoaReserve = makeAddr("eoaReserve");
    address internal eoaFounder = makeAddr("eoaFounder");
    address internal eoaMdinu = makeAddr("eoaMdinu");

    uint64 internal constant B0 = 1861315200;
    uint64 internal constant B1 = 1955923200;
    uint64 internal constant B2 = 2113776000;
    uint64 internal constant B3 = 2587075200;

    struct Side {
        IFeeRouterMin router;
        MockReceiver founder;
        MockReceiver reserve;
        MockStaking staking;
        MockReceiver mdinu;
    }

    Side internal refSide;
    Side internal huffSide;

    /// @dev false after _deployBothCustom (EOA tests): mock counters are
    ///      stale/dummy and must not be compared.
    bool internal mocksActive;

    // ---- Huff deployment from artifact ------------------------------------

    function _creationCode() internal view returns (bytes memory) {
        string memory hexStr = vm.readFile("FeeRouter.creation.bin");
        return _parseHex(hexStr);
    }

    function _runtimeTemplateLen() internal view returns (uint256) {
        string memory hexStr = vm.readFile("FeeRouter.runtime.bin");
        return _parseHex(hexStr).length;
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

    function _deployHuff(
        address founder_,
        address reserve_,
        address staking_,
        address mdinu_,
        uint64[4] memory bounds
    ) internal returns (address deployed) {
        bytes memory init = abi.encodePacked(_creationCode(), abi.encode(founder_, reserve_, staking_, mdinu_, bounds));
        assembly {
            deployed := create(0, add(init, 0x20), mload(init))
        }
    }

    function _deployHuffRaw(bytes memory rawArgs) internal returns (address deployed) {
        bytes memory init = abi.encodePacked(_creationCode(), rawArgs);
        assembly {
            deployed := create(0, add(init, 0x20), mload(init))
        }
    }

    function _deployBoth() internal {
        delete refSide;
        delete huffSide;
        refSide.founder = new MockReceiver();
        refSide.reserve = new MockReceiver();
        refSide.staking = new MockStaking();
        refSide.mdinu = new MockReceiver();
        huffSide.founder = new MockReceiver();
        huffSide.reserve = new MockReceiver();
        huffSide.staking = new MockStaking();
        huffSide.mdinu = new MockReceiver();
        uint64[4] memory bounds = _defaultBounds();
        refSide.router = IFeeRouterMin(address(new FeeRouter(
            address(refSide.founder), address(refSide.reserve), address(refSide.staking), address(refSide.mdinu), bounds
        )));
        address h = _deployHuff(
            address(huffSide.founder), address(huffSide.reserve), address(huffSide.staking), address(huffSide.mdinu), bounds
        );
        require(h != address(0), "huff deploy failed");
        huffSide.router = IFeeRouterMin(h);
        mocksActive = true;
    }

    /// @dev Custom-address deploy for EOA tests: both routers point at the
    ///      SAME externally supplied addresses (EOAs have no per-side
    ///      identity). Mock fields keep stale pointers; mocksActive = false
    ///      guards the state compare.
    function _deployBothCustom(address founder_, address reserve_, address staking_, address mdinu_) internal {
        uint64[4] memory bounds = _defaultBounds();
        refSide.router = IFeeRouterMin(address(new FeeRouter(founder_, reserve_, staking_, mdinu_, bounds)));
        address h = _deployHuff(founder_, reserve_, staking_, mdinu_, bounds);
        require(h != address(0), "huff deploy failed");
        huffSide.router = IFeeRouterMin(h);
        mocksActive = false;
    }

    function setUp() public {
        vm.warp(1_800_000_000); // before decayBound0, x = 40
        _deployBoth();
    }

    // ---- differential core --------------------------------------------------

    function _both(address sender, bytes memory data) internal returns (bool ok) {
        return _both(sender, data, 0);
    }

    function _both(address sender, bytes memory data, uint256 value) internal returns (bool ok) {
        vm.deal(sender, value);
        vm.recordLogs();
        vm.prank(sender);
        (bool okR, bytes memory retR) = address(refSide.router).call{value: value}(data);
        Vm.Log[] memory logsR = vm.getRecordedLogs();

        vm.deal(sender, value);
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
        _assertSameState();
        return okR;
    }

    function _assertSameState() internal {
        IFeeRouterMin r = refSide.router;
        IFeeRouterMin h = huffSide.router;
        assertEq(h.founderClaimable(), r.founderClaimable(), "founderClaimable");
        assertEq(h.stakingAccrued(), r.stakingAccrued(), "stakingAccrued");
        assertEq(h.lastDistribute(), r.lastDistribute(), "lastDistribute");
        assertEq(h.pendingFees(), r.pendingFees(), "pendingFees");
        assertEq(h.mdinuClaimable(), r.mdinuClaimable(), "mdinuClaimable");
        assertEq(address(h).balance, address(r).balance, "router balance");
        // Immutable-target balances equal across sides (meaningful always,
        // including custom EOA deploys).
        assertEq(r.founder().balance, h.founder().balance, "founder balance");
        assertEq(r.reserve().balance, h.reserve().balance, "reserve balance");
        assertEq(r.staking().balance, h.staking().balance, "staking balance");
        assertEq(r.mdinuTreasury().balance, h.mdinuTreasury().balance, "mdinu balance");
        // Huff spec-layout storage assertions (spec §3.4 is normative;
        // the Solidity reference packs differently, so raw slots are
        // checked against the HUFF layout using huff getter values only).
        assertEq(
            vm.load(address(h), bytes32(uint256(0))),
            bytes32(uint256(h.founderClaimable())),
            "huff slot0"
        );
        assertEq(
            vm.load(address(h), bytes32(uint256(1))),
            bytes32(uint256(h.stakingAccrued()) | (uint256(h.lastDistribute()) << 128)),
            "huff slot1"
        );
        assertEq(
            vm.load(address(h), bytes32(uint256(2))),
            bytes32(uint256(h.pendingFees())),
            "huff slot2"
        );
        assertEq(
            vm.load(address(h), bytes32(uint256(3))),
            bytes32(uint256(h.mdinuClaimable())),
            "huff slot3"
        );
        if (mocksActive) {
            assertEq(huffSide.founder.receivedTotal(), refSide.founder.receivedTotal(), "founder receivedTotal");
            assertEq(huffSide.founder.receivedCount(), refSide.founder.receivedCount(), "founder receivedCount");
            assertEq(huffSide.reserve.receivedTotal(), refSide.reserve.receivedTotal(), "reserve receivedTotal");
            assertEq(huffSide.reserve.receivedCount(), refSide.reserve.receivedCount(), "reserve receivedCount");
            assertEq(huffSide.mdinu.receivedTotal(), refSide.mdinu.receivedTotal(), "mdinu receivedTotal");
            assertEq(huffSide.mdinu.receivedCount(), refSide.mdinu.receivedCount(), "mdinu receivedCount");
            assertEq(huffSide.staking.notifyTotal(), refSide.staking.notifyTotal(), "staking notifyTotal");
            assertEq(huffSide.staking.notifyCount(), refSide.staking.notifyCount(), "staking notifyCount");
        }
    }

    // ---- config helpers (apply to BOTH sides) --------------------------------

    function _setStaked(uint128 v) internal {
        refSide.staking.setTotalStaked(v);
        huffSide.staking.setTotalStaked(v);
    }

    function _setReserveRevert(bool v) internal {
        refSide.reserve.setRevertReceive(v);
        huffSide.reserve.setRevertReceive(v);
    }

    function _setFounderRevert(bool v) internal {
        refSide.founder.setRevertReceive(v);
        huffSide.founder.setRevertReceive(v);
    }

    function _setMdinuRevert(bool v) internal {
        refSide.mdinu.setRevertReceive(v);
        huffSide.mdinu.setRevertReceive(v);
    }

    function _setNotifyRevert(bool v) internal {
        refSide.staking.setRevertNotify(v);
        huffSide.staking.setRevertNotify(v);
    }

    function _setTotalRevert(bool v) internal {
        refSide.staking.setRevertTotal(v);
        huffSide.staking.setRevertTotal(v);
    }

    function _armReserveReenter(bytes memory data) internal {
        refSide.reserve.armReenter(address(refSide.router), data);
        huffSide.reserve.armReenter(address(huffSide.router), data);
    }

    function _armFounderReenter(bytes memory data) internal {
        refSide.founder.armReenter(address(refSide.router), data);
        huffSide.founder.armReenter(address(huffSide.router), data);
    }

    function _armMdinuReenter(bytes memory data) internal {
        refSide.mdinu.armReenter(address(refSide.router), data);
        huffSide.mdinu.armReenter(address(huffSide.router), data);
    }

    function _armStakingReenter(bytes memory data) internal {
        refSide.staking.armReenter(address(refSide.router), data);
        huffSide.staking.armReenter(address(huffSide.router), data);
    }

    // ---- convenience calldata -------------------------------------------------

    function _distributeData() internal pure returns (bytes memory) {
        return abi.encodeCall(IFeeRouterMin.distribute, ());
    }

    function _claimFounderData() internal pure returns (bytes memory) {
        return abi.encodeCall(IFeeRouterMin.claimFounder, ());
    }

    function _claimMdinuData() internal pure returns (bytes memory) {
        return abi.encodeCall(IFeeRouterMin.claimMdinu, ());
    }

    function _sweepData() internal pure returns (bytes memory) {
        return abi.encodeCall(IFeeRouterMin.sweepSurplus, ());
    }

    // =========================================================================
    // 1. Constructor getters
    // =========================================================================

    function test_ctor_getters() public {
        IFeeRouterMin r = refSide.router;
        IFeeRouterMin h = huffSide.router;
        assertEq(h.founder(), address(huffSide.founder));
        assertEq(h.reserve(), address(huffSide.reserve));
        assertEq(h.staking(), address(huffSide.staking));
        assertEq(h.mdinuTreasury(), address(huffSide.mdinu));
        assertEq(r.founder(), address(refSide.founder));
        assertEq(r.reserve(), address(refSide.reserve));
        assertEq(h.decayBound0(), B0);
        assertEq(h.decayBound1(), B1);
        assertEq(h.decayBound2(), B2);
        assertEq(h.decayBound3(), B3);
        assertEq(h.MDINU_BPS_OF_FOUNDER(), 1071);
        // zero state
        assertEq(h.founderClaimable(), 0);
        assertEq(h.mdinuClaimable(), 0);
        assertEq(h.stakingAccrued(), 0);
        assertEq(h.pendingFees(), 0);
        assertEq(h.lastDistribute(), 0);
        // deployed code = runtime template + 256-byte immutable trailer
        assertEq(address(h).code.length, _runtimeTemplateLen() + 256, "huff deployed codesize");
    }

    // =========================================================================
    // 2. Constructor reverts
    // =========================================================================

    function test_ctor_reverts_zero_addresses() public {
        uint64[4] memory bounds = _defaultBounds();
        address f = address(refSide.founder);
        address rv = address(refSide.reserve);
        address st = address(refSide.staking);
        address md = address(refSide.mdinu);
        assertEq(_deployHuff(address(0), rv, st, md, bounds), address(0));
        assertEq(_deployHuff(f, address(0), st, md, bounds), address(0));
        assertEq(_deployHuff(f, rv, address(0), md, bounds), address(0));
        assertEq(_deployHuff(f, rv, st, address(0), bounds), address(0));
        vm.expectRevert();
        new FeeRouter(address(0), rv, st, md, bounds);
        vm.expectRevert();
        new FeeRouter(f, address(0), st, md, bounds);
        vm.expectRevert();
        new FeeRouter(f, rv, address(0), md, bounds);
        vm.expectRevert();
        new FeeRouter(f, rv, st, address(0), bounds);
    }

    function test_ctor_reverts_bad_bounds() public {
        address f = address(refSide.founder);
        address rv = address(refSide.reserve);
        address st = address(refSide.staking);
        address md = address(refSide.mdinu);
        uint64[4] memory bad0 = [uint64(0), B1, B2, B3];
        uint64[4] memory badEq = [uint64(B0), B0, B2, B3];
        uint64[4] memory badOrd = [uint64(B0), B2, B1, B3]; // b1 > b2
        assertEq(_deployHuff(f, rv, st, md, bad0), address(0));
        assertEq(_deployHuff(f, rv, st, md, badEq), address(0));
        assertEq(_deployHuff(f, rv, st, md, badOrd), address(0));
        vm.expectRevert();
        new FeeRouter(f, rv, st, md, bad0);
        vm.expectRevert();
        new FeeRouter(f, rv, st, md, badEq);
        vm.expectRevert();
        new FeeRouter(f, rv, st, md, badOrd);
    }

    function test_ctor_reverts_dirty_words() public {
        bytes32 fw = bytes32(uint256(uint160(address(refSide.founder))));
        bytes32 rw = bytes32(uint256(uint160(address(refSide.reserve))));
        bytes32 sw = bytes32(uint256(uint160(address(refSide.staking))));
        bytes32 mw = bytes32(uint256(uint160(address(refSide.mdinu))));
        bytes32 b0 = bytes32(uint256(B0));
        bytes32 b1 = bytes32(uint256(B1));
        bytes32 b2 = bytes32(uint256(B2));
        bytes32 b3 = bytes32(uint256(B3));

        // founder word with bit 200 set (dirty high bits)
        bytes32 dirtyF = bytes32((uint256(1) << 200) | uint256(uint160(address(refSide.founder))));
        bytes memory argsDirtyF = abi.encodePacked(dirtyF, rw, sw, mw, b0, b1, b2, b3);
        // bound0 word with bit 100 set (dirty uint64)
        bytes32 dirtyB0 = bytes32((uint256(1) << 100) | uint256(B0));
        bytes memory argsDirtyB0 = abi.encodePacked(fw, rw, sw, mw, dirtyB0, b1, b2, b3);

        assertEq(_deployHuffRaw(argsDirtyF), address(0), "huff dirty founder deployed");
        assertEq(_deployHuffRaw(argsDirtyB0), address(0), "huff dirty b0 deployed");

        // same raw args through the Solidity creation code: abi decoder rejects
        bytes memory initF = abi.encodePacked(type(FeeRouter).creationCode, argsDirtyF);
        bytes memory initB = abi.encodePacked(type(FeeRouter).creationCode, argsDirtyB0);
        address dep;
        assembly {
            dep := create(0, add(initF, 0x20), mload(initF))
        }
        assertEq(dep, address(0), "ref dirty founder deployed");
        assembly {
            dep := create(0, add(initB, 0x20), mload(initB))
        }
        assertEq(dep, address(0), "ref dirty b0 deployed");
    }

    // =========================================================================
    // 3. receive / pending / no-op distribute
    // =========================================================================

    function test_receive_pending() public {
        assertTrue(_both(alice, hex"", 3 ether));
        assertEq(refSide.router.pendingFees(), 3 ether);
        assertEq(huffSide.router.pendingFees(), 3 ether);
        // zero-value empty call ok
        assertTrue(_both(alice, hex""));
    }

    function test_distribute_empty_noop() public {
        // fresh router, nothing pending: success, no state change
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.router.lastDistribute(), 0);
        // real distribute, then second is a no-op (staking delivered)
        _setStaked(1 ether);
        assertTrue(_both(alice, hex"", 100 ether));
        assertTrue(_both(alice, _distributeData()));
        uint64 ld = refSide.router.lastDistribute();
        assertGt(ld, 0);
        vm.warp(block.timestamp + 100);
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.router.lastDistribute(), ld, "no-op crank must not update lastDistribute");
    }

    // =========================================================================
    // 4. Exact split at every tier boundary
    // =========================================================================

    function test_exact_split_each_tier() public {
        uint256[5] memory times = [
            uint256(B0) - 1,
            uint256(B0),
            uint256(B1),
            uint256(B2),
            uint256(B3)
        ];
        uint256[5] memory founderExp = [
            uint256(35.716 ether),
            uint256(22.3225 ether),
            uint256(13.3935 ether),
            uint256(8.929 ether),
            uint256(4.4645 ether)
        ];
        uint256[5] memory mdinuExp = [
            uint256(4.284 ether),
            uint256(2.6775 ether),
            uint256(1.6065 ether),
            uint256(1.071 ether),
            uint256(0.5355 ether)
        ];
        uint256[5] memory reserveExp = [
            uint256(40 ether),
            uint256(55 ether),
            uint256(65 ether),
            uint256(70 ether),
            uint256(75 ether)
        ];
        for (uint256 i = 0; i < 5; i++) {
            _deployBoth();
            vm.warp(times[i]);
            _setStaked(1 ether);
            assertTrue(_both(alice, hex"", 100 ether));
            assertTrue(_both(alice, _distributeData()));
            assertEq(refSide.router.founderClaimable(), founderExp[i], "founder share");
            assertEq(refSide.router.mdinuClaimable(), mdinuExp[i], "mdinu share");
            assertEq(refSide.reserve.receivedTotal(), reserveExp[i], "reserve pushed");
            assertEq(refSide.staking.notifyTotal(), 20 ether, "staking pushed");
            // claims pay the mocks, claimables zero
            assertTrue(_both(bob, _claimFounderData()));
            assertTrue(_both(bob, _claimMdinuData()));
            assertEq(refSide.founder.receivedTotal(), founderExp[i]);
            assertEq(refSide.mdinu.receivedTotal(), mdinuExp[i]);
            assertEq(refSide.router.founderClaimable(), 0);
            assertEq(refSide.router.mdinuClaimable(), 0);
        }
    }

    // =========================================================================
    // 5. Rounding exactness identity
    // =========================================================================

    function test_rounding_exactness() public {
        uint256[8] memory amounts = [
            uint256(1), 3, 7, 99, 101, 1000, 123456789, 1 ether + 1
        ];
        for (uint256 i = 0; i < amounts.length; i++) {
            _deployBoth();
            _setStaked(1 ether);
            assertTrue(_both(alice, hex"", amounts[i]));
            assertTrue(_both(alice, _distributeData()));
            uint256 sum = uint256(refSide.router.founderClaimable())
                + uint256(refSide.router.mdinuClaimable())
                + refSide.reserve.receivedTotal()
                + refSide.staking.notifyTotal()
                + uint256(refSide.router.stakingAccrued());
            assertEq(sum, amounts[i], "exactness identity violated");
        }
    }

    // =========================================================================
    // 6. No-stakers hold + redelivery of the backlog
    // =========================================================================

    function test_noStakers_hold_and_redeliver() public {
        _setStaked(0);
        assertTrue(_both(alice, hex"", 100 ether));
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.reserve.receivedTotal(), 40 ether, "reserve pushed");
        assertEq(refSide.router.stakingAccrued(), 20 ether, "staking held");
        assertEq(refSide.staking.notifyTotal(), 0, "nothing notified");
        // backlog-only crank: still held
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.router.stakingAccrued(), 20 ether);
        assertEq(refSide.staking.notifyTotal(), 0);
        assertEq(refSide.reserve.receivedTotal(), 40 ether, "no double reserve push");
        // stakers appear; new fees crank the backlog out
        _setStaked(1 ether);
        assertTrue(_both(alice, hex"", 50 ether));
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.staking.notifyTotal(), 30 ether, "20 backlog + 10 new");
        assertEq(refSide.router.stakingAccrued(), 0);
    }

    // =========================================================================
    // 7. Dust boundary + totalStaked short-circuit
    // =========================================================================

    function test_dust_boundary_delivery() public {
        _setStaked(1 ether);
        assertTrue(_both(alice, hex"", 12_960_000));
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.staking.notifyTotal(), 2_592_000, "exactly 30 days delivered");
        assertEq(refSide.router.stakingAccrued(), 0);
    }

    function test_dust_below_boundary_held() public {
        _setStaked(1 ether);
        assertTrue(_both(alice, hex"", 12_900_000));
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.staking.notifyTotal(), 0, "dust held despite stakers");
        assertEq(refSide.router.stakingAccrued(), 2_580_000);
    }

    function test_dust_shortcircuits_totalStaked() public {
        // staking share below dust threshold: totalStaked is never consulted,
        // so a reverting totalStaked does not block distribute.
        _setStaked(1 ether);
        _setTotalRevert(true);
        assertTrue(_both(alice, hex"", 12_900_000));
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.router.stakingAccrued(), 2_580_000);
        // large amount: stakingOut >= dust threshold -> totalStaked IS called
        // -> reverting totalStaked bricks the whole distribute.
        assertTrue(_both(alice, hex"", 100 ether));
        assertFalse(_both(alice, _distributeData()));
        assertEq(refSide.router.pendingFees(), 100 ether, "pending intact");
    }

    // =========================================================================
    // 8. Claims
    // =========================================================================

    function test_claims() public {
        // nothing accrued yet: both revert
        assertFalse(_both(alice, _claimFounderData()));
        assertFalse(_both(alice, _claimMdinuData()));
        _setStaked(1 ether);
        assertTrue(_both(alice, hex"", 100 ether));
        assertTrue(_both(alice, _distributeData()));
        // random caller triggers; paid to the hardcoded mocks
        assertTrue(_both(bob, _claimFounderData()));
        assertTrue(_both(bob, _claimMdinuData()));
        assertEq(refSide.founder.receivedTotal(), 35.716 ether);
        assertEq(refSide.mdinu.receivedTotal(), 4.284 ether);
        assertEq(refSide.founder.receivedCount(), 1);
        assertEq(refSide.mdinu.receivedCount(), 1);
        // second claim reverts
        assertFalse(_both(bob, _claimFounderData()));
        assertFalse(_both(bob, _claimMdinuData()));
    }

    function test_claim_recipient_reverts() public {
        _setStaked(1 ether);
        assertTrue(_both(alice, hex"", 100 ether));
        assertTrue(_both(alice, _distributeData()));
        // founder revertReceive -> claim fails, claimable intact
        _setFounderRevert(true);
        assertFalse(_both(bob, _claimFounderData()));
        assertEq(refSide.router.founderClaimable(), 35.716 ether, "founder claimable intact");
        _setFounderRevert(false);
        assertTrue(_both(bob, _claimFounderData()));
        assertEq(refSide.router.founderClaimable(), 0);
        // same for mdinu
        _setMdinuRevert(true);
        assertFalse(_both(bob, _claimMdinuData()));
        assertEq(refSide.router.mdinuClaimable(), 4.284 ether, "mdinu claimable intact");
        _setMdinuRevert(false);
        assertTrue(_both(bob, _claimMdinuData()));
        assertEq(refSide.router.mdinuClaimable(), 0);
    }

    // =========================================================================
    // 9. Sweep / forced ETH
    // =========================================================================

    function test_sweep_forced_eth() public {
        _setStaked(1 ether);
        assertTrue(_both(alice, hex"", 10 ether));
        vm.deal(address(this), 20 ether); // fund the Forcer creations
        new Forcer{value: 7 ether}(address(refSide.router));
        new Forcer{value: 7 ether}(address(huffSide.router));
        assertTrue(_both(alice, _distributeData()));
        // only the 10 ether of pending was split
        assertEq(refSide.reserve.receivedTotal(), 4 ether);
        assertEq(refSide.router.pendingFees(), 0);
        // forced 7 ether is inert surplus; sweep moves it to pending
        assertTrue(_both(alice, _sweepData()));
        assertEq(refSide.router.pendingFees(), 7 ether);
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.reserve.receivedTotal(), 4 ether + 2.8 ether, "7 split x=40");
        assertEq(refSide.router.pendingFees(), 0);
        // no surplus left
        assertFalse(_both(alice, _sweepData()));
    }

    function test_sweep_with_obligations() public {
        _setStaked(1 ether);
        assertTrue(_both(alice, hex"", 100 ether));
        assertTrue(_both(alice, _distributeData()));
        // founder/mdinu claimables outstanding; force extra ETH on top
        vm.deal(address(this), 20 ether); // fund the Forcer creations
        new Forcer{value: 3 ether}(address(refSide.router));
        new Forcer{value: 3 ether}(address(huffSide.router));
        assertTrue(_both(alice, _sweepData()));
        // surplus is ONLY the forced 3 ether, not the outstanding claimables
        assertEq(refSide.router.pendingFees(), 3 ether);
        assertEq(refSide.router.founderClaimable(), 35.716 ether);
        // sweeping again reverts: no surplus
        assertFalse(_both(alice, _sweepData()));
    }

    // =========================================================================
    // 10. Reserve push failure rolls back everything
    // =========================================================================

    function test_reserve_push_failure() public {
        _setStaked(1 ether);
        _setReserveRevert(true);
        assertTrue(_both(alice, hex"", 100 ether));
        assertFalse(_both(alice, _distributeData()));
        assertEq(refSide.router.pendingFees(), 100 ether, "pending intact");
        assertEq(refSide.reserve.receivedTotal(), 0);
        assertEq(refSide.router.founderClaimable(), 0, "full rollback");
        _setReserveRevert(false);
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.reserve.receivedTotal(), 40 ether);
    }

    // =========================================================================
    // 11. notifyReward failure rolls back everything
    // =========================================================================

    function test_notify_failure() public {
        _setStaked(1 ether);
        _setNotifyRevert(true);
        assertTrue(_both(alice, hex"", 100 ether));
        assertFalse(_both(alice, _distributeData()));
        assertEq(refSide.reserve.receivedTotal(), 0, "reserve push rolled back");
        assertEq(refSide.router.pendingFees(), 100 ether, "pending intact");
        _setNotifyRevert(false);
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.staking.notifyTotal(), 20 ether);
    }

    // =========================================================================
    // 12. EOA siblings
    // =========================================================================

    function test_eoa_staking_reverts_on_delivery() public {
        _deployBothCustom(eoaFounder, eoaReserve, eoaStaking, eoaMdinu);
        assertTrue(_both(alice, hex"", 100 ether));
        assertFalse(_both(alice, _distributeData()));
        assertEq(refSide.router.pendingFees(), 100 ether);
    }

    function test_eoa_staking_dust_held_succeeds() public {
        _deployBothCustom(eoaFounder, eoaReserve, eoaStaking, eoaMdinu);
        assertTrue(_both(alice, hex"", 12_900_000));
        // dust share: totalStaked never called -> EOA staking irrelevant
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.router.stakingAccrued(), 2_580_000);
    }

    function test_eoa_reserve_receives_push() public {
        // Shared staking mock for both routers (custom deploy disables the
        // mock-counter compare; staking mock state is configurationally
        // identical for both sides throughout this test).
        MockStaking shared = new MockStaking();
        shared.setTotalStaked(1 ether);
        _deployBothCustom(eoaFounder, eoaReserve, address(shared), eoaMdinu);
        assertTrue(_both(alice, hex"", 100 ether));
        uint256 before = eoaReserve.balance;
        assertTrue(_both(alice, _distributeData()));
        // x=40: reserve share = 40 ether pushed to the plain EOA (low-level
        // call, no extcodesize requirement). NOTE: both the Huff and the
        // reference router share this one EOA address (_deployBothCustom),
        // so the measured delta is 2x the single-side payment.
        assertEq(eoaReserve.balance - before, 80 ether, "EOA reserve paid by both sides");
    }

    function test_eoa_founder_claim() public {
        MockStaking shared = new MockStaking();
        shared.setTotalStaked(1 ether);
        _deployBothCustom(eoaFounder, eoaReserve, address(shared), eoaMdinu);
        assertTrue(_both(alice, hex"", 100 ether));
        assertTrue(_both(alice, _distributeData()));
        uint256 before = eoaFounder.balance;
        assertTrue(_both(bob, _claimFounderData()));
        // Both routers share this one founder EOA, so the measured delta is
        // 2x the single-side claim of 35.716 ether.
        assertEq(eoaFounder.balance - before, 71.432 ether, "EOA founder paid by both sides");
    }


    // =========================================================================
    // 13. Reentrancy
    // =========================================================================

    function test_reenter_reserve_distribute_deliver_case() public {
        _setStaked(1 ether);
        _armReserveReenter(_distributeData());
        assertTrue(_both(alice, hex"", 100 ether));
        assertTrue(_both(alice, _distributeData()));
        // inner distribute: pending already zero -> early return; paid once
        assertEq(refSide.reserve.receivedTotal(), 40 ether);
        assertEq(refSide.reserve.receivedCount(), 1);
        assertEq(refSide.staking.notifyTotal(), 20 ether);
    }

    function test_reenter_reserve_distribute_hold_case() public {
        _setStaked(0);
        _armReserveReenter(_distributeData());
        assertTrue(_both(alice, hex"", 100 ether));
        assertTrue(_both(alice, _distributeData()));
        // inner crank sees the 20 ether backlog but zero stakers: still held,
        // no double reserve push.
        assertEq(refSide.reserve.receivedTotal(), 40 ether);
        assertEq(refSide.reserve.receivedCount(), 1);
        assertEq(refSide.router.stakingAccrued(), 20 ether);
    }

    function test_reenter_founder_claimFounder() public {
        _setStaked(1 ether);
        assertTrue(_both(alice, hex"", 100 ether));
        assertTrue(_both(alice, _distributeData()));
        _armFounderReenter(_claimFounderData());
        assertTrue(_both(bob, _claimFounderData()));
        // inner claim: ledger already zeroed -> reverts; outer pays once
        assertFalse(refSide.founder.innerOk(), "inner claim must fail");
        assertEq(refSide.founder.receivedCount(), 1);
        assertEq(refSide.founder.receivedTotal(), 35.716 ether);
    }

    function test_reenter_mdinu_claimMdinu() public {
        _setStaked(1 ether);
        assertTrue(_both(alice, hex"", 100 ether));
        assertTrue(_both(alice, _distributeData()));
        _armMdinuReenter(_claimMdinuData());
        assertTrue(_both(bob, _claimMdinuData()));
        assertFalse(refSide.mdinu.innerOk(), "inner claim must fail");
        assertEq(refSide.mdinu.receivedCount(), 1);
        assertEq(refSide.mdinu.receivedTotal(), 4.284 ether);
    }

    function test_reenter_staking_notify_distribute() public {
        _setStaked(1 ether);
        _armStakingReenter(_distributeData());
        assertTrue(_both(alice, hex"", 100 ether));
        assertTrue(_both(alice, _distributeData()));
        // inner distribute early-returns; everything paid exactly once
        assertEq(refSide.staking.notifyTotal(), 20 ether);
        assertEq(refSide.staking.notifyCount(), 1);
        assertEq(refSide.reserve.receivedTotal(), 40 ether);
    }

    function test_reenter_reserve_claimFounder() public {
        _setStaked(1 ether);
        // seed a founder claimable in a first crank
        assertTrue(_both(alice, hex"", 100 ether));
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.router.founderClaimable(), 35.716 ether);
        // second crank: reserve reenters claimFounder mid-distribute
        _armReserveReenter(_claimFounderData());
        assertTrue(_both(alice, hex"", 50 ether));
        assertTrue(_both(alice, _distributeData()));
        // effects precede the reserve push: the inner claim pays the
        // COMBINED claimable (36 accrued + 18 new x=40 gross*0.8929
        // precisely: 50e18*40/100 = 20e18 gross, minus 10.71% -> 17.858e18)
        // exactly once; final claimable is zero.
        assertEq(refSide.founder.receivedTotal(), 35.716 ether + 17.858 ether);
        assertEq(refSide.founder.receivedCount(), 1);
        assertEq(refSide.router.founderClaimable(), 0, "inner claim drained both epochs");
    }

    // =========================================================================
    // 14. Malformed calldata
    // =========================================================================

    function test_malformed_calldata() public {
        assertFalse(_both(alice, hex"deadbeef")); // unknown selector
        assertFalse(_both(alice, hex"aa")); // 1 byte
        assertFalse(_both(alice, hex"aabb")); // 2 bytes
        assertFalse(_both(alice, hex"aabbcc")); // 3 bytes
        // state-changing functions with a trailing byte revert
        assertFalse(_both(alice, abi.encodePacked(_distributeData(), hex"00")));
        assertFalse(_both(alice, abi.encodePacked(_claimFounderData(), hex"00")));
        assertFalse(_both(alice, abi.encodePacked(_claimMdinuData(), hex"00")));
        assertFalse(_both(alice, abi.encodePacked(_sweepData(), hex"00")));
        // value to nonpayable functions reverts
        assertFalse(_both(alice, _distributeData(), 1 wei));
        assertFalse(_both(alice, abi.encodeCall(IFeeRouterMin.founderClaimable, ()), 1 wei));
        // views ignore trailing bytes
        assertTrue(_both(alice, abi.encodePacked(abi.encodeCall(IFeeRouterMin.founderClaimable, ()), hex"00")));
        assertTrue(_both(alice, abi.encodePacked(abi.encodeCall(IFeeRouterMin.pendingFees, ()), hex"00")));
        // founder() returns a different mock per side, so it can't go
        // through _both (returndata compare would always fail). Instead:
        // decayBound0() trailing via _both (identical on both sides) plus
        // per-side trailing-calldata founder() calls asserting success and
        // the side's own mock address.
        assertTrue(_both(alice, abi.encodePacked(abi.encodeCall(IFeeRouterMin.decayBound0, ()), hex"00")));
        bytes memory founderTrailing = abi.encodePacked(abi.encodeCall(IFeeRouterMin.founder, ()), hex"00");
        (bool okR, bytes memory retR) = address(refSide.router).staticcall(founderTrailing);
        assertTrue(okR, "ref founder trailing reverted");
        assertEq(abi.decode(retR, (address)), address(refSide.founder), "ref founder trailing");
        (bool okH, bytes memory retH) = address(huffSide.router).staticcall(founderTrailing);
        assertTrue(okH, "huff founder trailing reverted");
        assertEq(abi.decode(retH, (address)), address(huffSide.founder), "huff founder trailing");
        assertTrue(
            _both(
                alice,
                abi.encodePacked(abi.encodeCall(IFeeRouterMin.founderSharePct, (uint64(0))), hex"00")
            )
        );
        // truncated (4/35-byte) and dirty-arg cases:
        // see test_founderSharePct_truncation_and_dirty.
    }

    function test_founderSharePct_truncation_and_dirty() public {
        bytes memory full = abi.encodeCall(IFeeRouterMin.founderSharePct, (uint64(0)));
        // 35 bytes: selector + 31 bytes of the word
        bytes memory t35 = new bytes(35);
        for (uint256 i = 0; i < 35; i++) t35[i] = full[i];
        assertFalse(_both(alice, t35));
        // 4 bytes: bare selector
        bytes memory t4 = new bytes(4);
        for (uint256 i = 0; i < 4; i++) t4[i] = full[i];
        assertFalse(_both(alice, t4));
        // dirty uint64 arg (bit 64 set) reverts
        bytes memory dirty = abi.encodePacked(
            IFeeRouterMin.founderSharePct.selector, bytes32(uint256(1) << 64)
        );
        assertFalse(_both(alice, dirty));
        // clean max uint64 works
        assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.founderSharePct, (type(uint64).max))));
    }

    // =========================================================================
    // 15. founderSharePct boundary table
    // =========================================================================

    function test_founderSharePct_boundaries() public {
        uint64[10] memory ts = [
            uint64(0),
            B0 - 1,
            B0,
            B1 - 1,
            B1,
            B2 - 1,
            B2,
            B3 - 1,
            B3,
            type(uint64).max
        ];
        uint256[10] memory expect = [
            uint256(40), 40, 25, 25, 15, 15, 10, 10, 5, 5
        ];
        for (uint256 i = 0; i < 10; i++) {
            assertTrue(_both(alice, abi.encodeCall(IFeeRouterMin.founderSharePct, (ts[i]))));
            assertEq(refSide.router.founderSharePct(ts[i]), expect[i], "pct mismatch");
        }
    }

    // =========================================================================
    // 16. lastDistribute semantics
    // =========================================================================

    function test_lastDistribute() public {
        _setStaked(1 ether);
        assertTrue(_both(alice, hex"", 1 ether));
        uint256 t0 = block.timestamp;
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.router.lastDistribute(), t0);
        // empty crank after warp does NOT update
        vm.warp(t0 + 100);
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.router.lastDistribute(), t0);
        // funding + crank DOES update
        assertTrue(_both(alice, hex"", 1 ether));
        assertTrue(_both(alice, _distributeData()));
        assertEq(refSide.router.lastDistribute(), t0 + 100);
    }

    // =========================================================================
    // 17. uint128 receive edges
    // =========================================================================

    function test_receive_uint128_max() public {
        assertTrue(_both(alice, hex"", uint256(type(uint128).max)));
        assertEq(refSide.router.pendingFees(), type(uint128).max);
        // one more wei overflows the uint128 ledger: reverts both
        assertFalse(_both(alice, hex"", 1 wei));
        assertEq(refSide.router.pendingFees(), type(uint128).max);
    }

    function test_receive_truncation() public {
        // Reference semantics: explicit uint128(msg.value) cast truncates, so
        // receiving (1<<128)+5 on a fresh router yields pending == 5. (Flagged
        // in REPORT.md: the Huff artifact checks the unmasked sum's high bits
        // and is expected to diverge here until fixed.)
        assertTrue(_both(alice, hex"", (uint256(1) << 128) + 5));
        assertEq(refSide.router.pendingFees(), 5);
        assertEq(huffSide.router.pendingFees(), 5);
    }

    // =========================================================================
    // 18. Fuzz: arbitrary split
    // =========================================================================

    function testFuzz_split(uint256 amount, uint8 tier, bool staked) public {
        amount = bound(amount, 0, 1000 ether);
        uint256[5] memory times = [
            uint256(B0) - 1,
            uint256(B0),
            uint256(B1),
            uint256(B2),
            uint256(B3)
        ];
        vm.warp(times[uint256(tier) % 5]);
        _setStaked(staked ? 1 ether : 0);
        if (amount > 0) assertTrue(_both(alice, hex"", amount));
        assertTrue(_both(alice, _distributeData()));
        uint256 sum = uint256(refSide.router.founderClaimable())
            + uint256(refSide.router.mdinuClaimable())
            + refSide.reserve.receivedTotal()
            + refSide.staking.notifyTotal()
            + uint256(refSide.router.stakingAccrued());
        assertEq(sum, amount, "exactness identity violated");
        if (refSide.router.founderClaimable() > 0) assertTrue(_both(bob, _claimFounderData()));
        if (refSide.router.mdinuClaimable() > 0) assertTrue(_both(bob, _claimMdinuData()));
    }

    // =========================================================================
    // 19. Fuzz: random op sequence
    // =========================================================================

    function testFuzz_sequence(uint256 seed) public {
        uint256 s = seed;
        bool staked;
        for (uint256 i = 0; i < 8; i++) {
            s = uint256(keccak256(abi.encode(s, i)));
            uint256 op = s % 7;
            if (op == 0) {
                uint256 amt = (s >> 8) % 5 ether;
                if (amt > 0) _both(alice, hex"", amt);
            } else if (op == 1) {
                _both(alice, _distributeData());
            } else if (op == 2) {
                _both(bob, _claimFounderData());
            } else if (op == 3) {
                _both(bob, _claimMdinuData());
            } else if (op == 4) {
                _both(alice, _sweepData());
            } else if (op == 5) {
                vm.warp(block.timestamp + 40 days);
            } else {
                staked = !staked;
                _setStaked(staked ? 1 ether : 0);
            }
        }
    }
}
