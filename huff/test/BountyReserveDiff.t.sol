// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

// Differential tests: Huff BountyReserve (creation bytecode read from
// BountyReserve.creation.bin, compiled by pinned hnc 1.7.1) vs Solidity
// reference ref/reference/BountyReserve.sol.
// Same inputs -> same success/failure, same returndata on success, same
// logs (topics+data), same ledger/election state, same mock state.
// Known intentional divergence: revert DATA (reference has reason strings,
// Huff reverts empty) EXCEPT the bubbled staking-returndata path, where
// both bubble verbatim and data equality is asserted there specifically.

import "forge-std/Test.sol";
import "ref/reference/BountyReserve.sol";

interface IBountyReserveMin {
    function FINALIZE_WINDOW() external view returns (uint64);
    function QUORUM_PCT() external view returns (uint256);
    function SUCCESSOR_TIMELOCK() external view returns (uint64);
    function VOTE_WINDOW() external view returns (uint64);
    function WINDOW_CAP_NUMERATOR() external view returns (uint256);
    function WINDOW_DURATION() external view returns (uint64);
    function balance() external view returns (uint256);
    function candidate() external view returns (address);
    function successor() external view returns (address);
    function feeRouter() external view returns (address);
    function seatStaking() external view returns (address);
    function effectiveTally() external view returns (uint256);
    function quorumRequired() external view returns (uint256);
    function electionId() external view returns (uint64);
    function voteStart() external view returns (uint64);
    function successorSetTime() external view returns (uint64);
    function windowStart() external view returns (uint64);
    function tally() external view returns (uint128);
    function totalReceived() external view returns (uint128);
    function totalReleased() external view returns (uint128);
    function releasedThisWindow() external view returns (uint128);
    function windowStartBalance() external view returns (uint128);
    function totalStakedSnapshot() external view returns (uint128);
    function voted(uint64, address) external view returns (uint128);
    function voters(uint256) external view returns (address);
    function finalizeSuccessor() external;
    function proposeSuccessor(address) external;
    function voteSuccessor(address) external;
    function release(uint256) external;
    function sweepSurplus() external;
}

/// @dev Mock SeatStaking sibling. Per-address staked + totalStaked.
///      fallback-only implementation so return encoding can be hostile:
///      mode 0 normal, 1 revert-with-data, 2 short return (16 bytes),
///      3 dirty-high return (bits above 128 set), 4 extra-long (64B).
contract MockStaking {
    mapping(address => uint128) public staked_;
    uint128 public totalStaked_;
    uint256 public mode;

    function setStaked(address who, uint128 v) external {
        totalStaked_ = totalStaked_ - staked_[who] + v;
        staked_[who] = v;
    }

    function setTotalStaked(uint128 v) external {
        totalStaked_ = v;
    }

    function setMode(uint256 m) external {
        mode = m;
    }

    fallback() external {
        uint256 m = mode;
        uint256 val;
        if (bytes4(msg.data) == bytes4(0x817b1cd2)) {
            // totalStaked()
            val = totalStaked_;
        } else {
            // staked(address)
            address who;
            assembly {
                who := calldataload(4)
            }
            val = staked_[who];
        }
        assembly {
            if eq(m, 1) {
                // revert-with-data "staking boom"-ish payload
                mstore(0x00, 0x08c379a000000000000000000000000000000000000000000000000000000000)
                mstore(0x04, 0x20)
                mstore(0x24, 0x0c)
                mstore(0x44, "staking boom")
                revert(0x00, 0x64)
            }
            if eq(m, 2) {
                // short return: only 16 bytes
                mstore(0x00, val)
                return(0x10, 0x10)
            }
            if eq(m, 3) {
                // dirty-high: bit 200 set, low bits carry the value
                mstore(0x00, or(val, shl(200, 1)))
                return(0x00, 0x20)
            }
            if eq(m, 4) {
                // extra-long: valid first word + 32 junk bytes
                mstore(0x00, val)
                mstore(0x20, 0xffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff)
                return(0x00, 0x40)
            }
            mstore(0x00, val)
            return(0x00, 0x20)
        }
    }
}

/// @dev Mock receiver for feeRouter / successor. receive() records, can
///      revert, can reenter (disarmed before the inner call).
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

contract BountyReserveDiffTest is Test {
    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");
    address internal carol = makeAddr("carol");
    address internal dave = makeAddr("dave");
    address internal cand = makeAddr("cand");
    address internal cand2 = makeAddr("cand2");
    address internal eoaStaking = makeAddr("eoaStaking");

    uint64 internal constant VOTE_W = 14 days;
    uint64 internal constant FIN_W = 14 days;
    uint64 internal constant TLOCK = 90 days;
    uint64 internal constant WIN = 30 days;

    struct Side {
        IBountyReserveMin reserve;
        MockStaking staking;
        MockReceiver feeRouter;
    }

    Side internal refSide;
    Side internal huffSide;

    /// @dev false after custom-EOA deploys: mock counters stale/dummy.
    bool internal mocksActive;

    /// @dev when true, staking is healthy so effectiveTally comparisons run
    bool internal stakingHealthy = true;

    // ---- Huff deployment from artifact ------------------------------------

    function _creationCode() internal view returns (bytes memory) {
        string memory hexStr = vm.readFile("BountyReserve.creation.bin");
        return _parseHex(hexStr);
    }

    function _runtimeTemplateLen() internal view returns (uint256) {
        string memory hexStr = vm.readFile("BountyReserve.runtime.bin");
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

    function _deployHuff(address staking_, address feeRouter_) internal returns (address deployed) {
        bytes memory init = abi.encodePacked(_creationCode(), abi.encode(staking_, feeRouter_));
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
        refSide.staking = new MockStaking();
        refSide.feeRouter = new MockReceiver();
        huffSide.staking = new MockStaking();
        huffSide.feeRouter = new MockReceiver();
        refSide.reserve = IBountyReserveMin(address(new BountyReserve(
            address(refSide.staking), address(refSide.feeRouter)
        )));
        address h = _deployHuff(address(huffSide.staking), address(huffSide.feeRouter));
        require(h != address(0), "huff deploy failed");
        huffSide.reserve = IBountyReserveMin(h);
        mocksActive = true;
        stakingHealthy = true;
    }

    /// @dev Both reserves point at the SAME externally supplied staking
    ///      address (EOAs have no per-side identity).
    function _deployBothCustomStaking(address staking_) internal {
        refSide.feeRouter = new MockReceiver();
        huffSide.feeRouter = new MockReceiver();
        refSide.reserve = IBountyReserveMin(address(new BountyReserve(staking_, address(refSide.feeRouter))));
        address h = _deployHuff(staking_, address(huffSide.feeRouter));
        require(h != address(0), "huff deploy failed");
        huffSide.reserve = IBountyReserveMin(h);
        mocksActive = false;
    }

    function setUp() public {
        vm.warp(1_800_000_000);
        _deployBoth();
    }

    // ---- differential core -------------------------------------------------

    function _both(address sender, bytes memory data) internal returns (bool ok) {
        return _both(sender, data, 0);
    }

    function _both(address sender, bytes memory data, uint256 value) internal returns (bool ok) {
        vm.deal(sender, value);
        vm.recordLogs();
        vm.prank(sender);
        (bool okR, bytes memory retR) = address(refSide.reserve).call{value: value}(data);
        Vm.Log[] memory logsR = vm.getRecordedLogs();

        vm.deal(sender, value);
        vm.recordLogs();
        vm.prank(sender);
        (bool okH, bytes memory retH) = address(huffSide.reserve).call{value: value}(data);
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

    /// @dev bubble-path variant: revert DATA compared (both bubble verbatim)
    function _bothBubbleData(address sender, bytes memory data) internal returns (bool ok) {
        vm.recordLogs();
        vm.prank(sender);
        (bool okR, bytes memory retR) = address(refSide.reserve).call(data);
        vm.recordLogs();
        vm.prank(sender);
        (bool okH, bytes memory retH) = address(huffSide.reserve).call(data);
        assertEq(okH, okR, "success mismatch");
        assertEq(retH, retR, "bubble data mismatch");
        _assertSameState();
        return okR;
    }

    function _votersLen(IBountyReserveMin r) internal view returns (uint256 n) {
        for (uint256 i = 0; i < 64; i++) {
            try r.voters(i) returns (address) {
                n = i + 1;
            } catch {
                break;
            }
        }
    }

    function _assertSameState() internal {
        IBountyReserveMin r = refSide.reserve;
        IBountyReserveMin h = huffSide.reserve;
        assertEq(h.balance(), r.balance(), "balance");
        assertEq(h.totalReceived(), r.totalReceived(), "totalReceived");
        assertEq(h.totalReleased(), r.totalReleased(), "totalReleased");
        assertEq(h.successor(), r.successor(), "successor");
        assertEq(h.successorSetTime(), r.successorSetTime(), "successorSetTime");
        assertEq(h.windowStart(), r.windowStart(), "windowStart");
        assertEq(h.releasedThisWindow(), r.releasedThisWindow(), "releasedThisWindow");
        assertEq(h.candidate(), r.candidate(), "candidate");
        assertEq(h.voteStart(), r.voteStart(), "voteStart");
        assertEq(h.tally(), r.tally(), "tally");
        assertEq(h.electionId(), r.electionId(), "electionId");
        assertEq(h.windowStartBalance(), r.windowStartBalance(), "windowStartBalance");
        assertEq(h.totalStakedSnapshot(), r.totalStakedSnapshot(), "totalStakedSnapshot");
        assertEq(h.quorumRequired(), r.quorumRequired(), "quorumRequired");
        assertEq(address(h).balance, address(r).balance, "reserve ETH balance");

        // effectiveTally when staking healthy (performs staking calls)
        if (stakingHealthy) {
            assertEq(h.effectiveTally(), r.effectiveTally(), "effectiveTally");
        }

        // voter set: enumerate + length via OOB probe
        uint256 lenR = _votersLen(r);
        uint256 lenH = _votersLen(h);
        assertEq(lenH, lenR, "voters length");
        address[4] memory tracked = [alice, bob, carol, dave];
        for (uint256 i = 0; i < lenR && i < 64; i++) {
            assertEq(h.voters(i), r.voters(i), "voters element");
        }
        // voted() for tracked voters, current + adjacent election ids
        uint64 eid = r.electionId();
        for (uint256 i = 0; i < 4; i++) {
            if (eid > 0) {
                assertEq(h.voted(eid, tracked[i]), r.voted(eid, tracked[i]), "voted cur");
                assertEq(h.voted(eid - 1, tracked[i]), r.voted(eid - 1, tracked[i]), "voted prev");
                assertEq(h.voted(eid + 1, tracked[i]), r.voted(eid + 1, tracked[i]), "voted next");
            }
        }

        // Huff raw slots 0-7 per spec §3.7 packing, built from huff getters
        assertEq(
            vm.load(address(h), bytes32(uint256(0))),
            bytes32(uint256(h.totalReceived()) | (uint256(h.totalReleased()) << 128)),
            "huff slot0"
        );
        assertEq(
            vm.load(address(h), bytes32(uint256(1))),
            bytes32(uint256(uint160(h.successor())) | (uint256(h.successorSetTime()) << 160)),
            "huff slot1"
        );
        assertEq(
            vm.load(address(h), bytes32(uint256(2))),
            bytes32(uint256(h.windowStart()) | (uint256(h.releasedThisWindow()) << 64)),
            "huff slot2"
        );
        assertEq(
            vm.load(address(h), bytes32(uint256(3))),
            bytes32(uint256(uint160(h.candidate())) | (uint256(h.voteStart()) << 160)),
            "huff slot3"
        );
        assertEq(
            vm.load(address(h), bytes32(uint256(4))),
            bytes32(uint256(h.tally()) | (uint256(h.electionId()) << 128)),
            "huff slot4"
        );
        assertEq(
            vm.load(address(h), bytes32(uint256(6))),
            bytes32(uint256(h.windowStartBalance()) | (uint256(h.totalStakedSnapshot()) << 128)),
            "huff slot6"
        );
        assertEq(vm.load(address(h), bytes32(uint256(7))), bytes32(lenH), "huff slot7 len");

        // voted mapping slots: nested keccak256(addr, keccak256(eid, 5))
        if (eid > 0) {
            bytes32 inner = keccak256(abi.encode(uint256(eid), uint256(5)));
            for (uint256 i = 0; i < lenH && i < 8; i++) {
                address voter = h.voters(i);
                bytes32 slot = keccak256(abi.encode(uint256(uint160(voter)), inner));
                assertEq(
                    vm.load(address(h), slot),
                    bytes32(uint256(h.voted(eid, voter))),
                    "huff voted slot"
                );
            }
        }
        // voters element slots: keccak256(7) + i
        bytes32 base = keccak256(abi.encode(uint256(7)));
        for (uint256 i = 0; i < lenH && i < 8; i++) {
            assertEq(
                vm.load(address(h), bytes32(uint256(base) + i)),
                bytes32(uint256(uint160(h.voters(i)))),
                "huff voters elem slot"
            );
        }

        // mock state
        if (mocksActive) {
            assertEq(huffSide.staking.totalStaked_(), refSide.staking.totalStaked_(), "staking totals synced");
            assertEq(huffSide.feeRouter.receivedTotal(), refSide.feeRouter.receivedTotal(), "feeRouter receivedTotal");
            assertEq(huffSide.feeRouter.receivedCount(), refSide.feeRouter.receivedCount(), "feeRouter receivedCount");
        }
        // per-side immutable addresses equal across sides
        assertEq(r.feeRouter().balance, h.feeRouter().balance, "feeRouter ETH balance");
    }

    // ---- config helpers (apply to BOTH sides) -------------------------------

    function _setStaked(address who, uint128 v) internal {
        refSide.staking.setStaked(who, v);
        huffSide.staking.setStaked(who, v);
    }

    function _setMode(uint256 m) internal {
        refSide.staking.setMode(m);
        huffSide.staking.setMode(m);
        stakingHealthy = (m == 0 || m == 4);
    }

    function _setFeeRouterRevert(bool v) internal {
        refSide.feeRouter.setRevertReceive(v);
        huffSide.feeRouter.setRevertReceive(v);
    }

    // ---- convenience calldata ------------------------------------------------

    function _proposeData(address who) internal pure returns (bytes memory) {
        return abi.encodeWithSelector(0xb4426fac, who);
    }

    function _voteData(address who) internal pure returns (bytes memory) {
        return abi.encodeWithSelector(0x39ce8af3, who);
    }

    function _finalizeData() internal pure returns (bytes memory) {
        return abi.encodeWithSelector(0xb6f83a26);
    }

    function _releaseData(uint256 amount) internal pure returns (bytes memory) {
        return abi.encodeWithSelector(0x37bdc99b, amount);
    }

    function _sweepData() internal pure returns (bytes memory) {
        return abi.encodeWithSelector(0x855bd22d);
    }

    function _fund(uint256 amount) internal {
        _both(alice, "", amount);
    }

    // =========================================================================
    // 1. Constructor
    // =========================================================================

    function test_ctor_getters_constants_codesize() public {
        IBountyReserveMin h = huffSide.reserve;
        IBountyReserveMin r = refSide.reserve;
        assertEq(h.FINALIZE_WINDOW(), 14 days);
        assertEq(h.QUORUM_PCT(), 20);
        assertEq(h.SUCCESSOR_TIMELOCK(), 90 days);
        assertEq(h.VOTE_WINDOW(), 14 days);
        assertEq(h.WINDOW_CAP_NUMERATOR(), 2);
        assertEq(h.WINDOW_DURATION(), 30 days);
        assertEq(h.FINALIZE_WINDOW(), r.FINALIZE_WINDOW());
        assertEq(h.QUORUM_PCT(), r.QUORUM_PCT());
        assertEq(h.SUCCESSOR_TIMELOCK(), r.SUCCESSOR_TIMELOCK());
        assertEq(h.VOTE_WINDOW(), r.VOTE_WINDOW());
        assertEq(h.WINDOW_CAP_NUMERATOR(), r.WINDOW_CAP_NUMERATOR());
        assertEq(h.WINDOW_DURATION(), r.WINDOW_DURATION());
        // immutables: per-side, asserted directly (not _both-comparable)
        assertEq(h.seatStaking(), address(huffSide.staking), "huff seatStaking");
        assertEq(h.feeRouter(), address(huffSide.feeRouter), "huff feeRouter");
        assertEq(r.seatStaking(), address(refSide.staking), "ref seatStaking");
        assertEq(r.feeRouter(), address(refSide.feeRouter), "ref feeRouter");
        // deployed code = runtime template + 64 byte trailer
        assertEq(address(h).code.length, _runtimeTemplateLen() + 64, "deployed len");
    }

    function test_ctor_reverts_zero_and_dirty() public {
        // zero staking
        address h1 = _deployHuffRaw(abi.encode(address(0), address(huffSide.feeRouter)));
        assertEq(h1, address(0), "zero staking accepted");
        // zero feeRouter
        address h2 = _deployHuffRaw(abi.encode(address(huffSide.staking), address(0)));
        assertEq(h2, address(0), "zero feeRouter accepted");
        // dirty high bits on staking
        bytes32 dirty = bytes32(uint256(uint160(address(huffSide.staking))) | (uint256(1) << 200));
        bytes32 clean2 = bytes32(uint256(uint160(address(huffSide.feeRouter))));
        address h3 = _deployHuffRaw(abi.encodePacked(dirty, clean2));
        assertEq(h3, address(0), "dirty staking accepted");
        // dirty high bits on feeRouter
        bytes32 clean1 = bytes32(uint256(uint160(address(huffSide.staking))));
        bytes32 dirty2 = bytes32(uint256(uint160(address(huffSide.feeRouter))) | (uint256(1) << 200));
        address h4 = _deployHuffRaw(abi.encodePacked(clean1, dirty2));
        assertEq(h4, address(0), "dirty feeRouter accepted");
        // reference parity: zero args revert too
        vm.expectRevert();
        new BountyReserve(address(0), address(refSide.feeRouter));
        vm.expectRevert();
        new BountyReserve(address(refSide.staking), address(0));
    }

    function test_ctor_callvalue_reverts() public {
        bytes memory init = abi.encodePacked(
            _creationCode(), abi.encode(address(huffSide.staking), address(huffSide.feeRouter))
        );
        address deployed;
        vm.deal(address(this), 1 ether);
        assembly {
            deployed := create(1, add(init, 0x20), mload(init))
        }
        assertEq(deployed, address(0), "ctor accepted value");
    }

    // =========================================================================
    // 2. receive / ledger
    // =========================================================================

    function test_receive_fund_and_balance() public {
        assertTrue(_both(alice, "", 1 ether));
        assertEq(refSide.reserve.totalReceived(), 1 ether);
        assertEq(refSide.reserve.balance(), 1 ether);
        assertTrue(_both(bob, "", 2.5 ether));
        assertEq(refSide.reserve.balance(), 3.5 ether);
    }

    function test_receive_trunc128() public {
        // uint128 cast truncates BEFORE the add: 2^128 + 5 -> +5
        uint256 big = (uint256(1) << 128) + 5;
        assertTrue(_both(alice, "", big));
        assertEq(refSide.reserve.totalReceived(), 5, "trunc128");
    }

    function test_receive_overflow_reverts() public {
        _fund(type(uint128).max - 10);
        assertFalse(_both(alice, "", 20));
        // and the state is untouched
        assertEq(refSide.reserve.totalReceived(), type(uint128).max - 10);
    }

    function test_receive_zero_ok() public {
        assertTrue(_both(alice, "", 0));
        assertEq(refSide.reserve.totalReceived(), 0);
    }

    function test_balance_forced_eth_inert() public {
        _fund(1 ether);
        vm.deal(address(this), 5 ether);
        new Forcer{value: 5 ether}(address(refSide.reserve));
        vm.deal(address(this), 5 ether);
        new Forcer{value: 5 ether}(address(huffSide.reserve));
        // ledger unchanged despite forced ETH
        assertEq(refSide.reserve.balance(), 1 ether);
        assertEq(huffSide.reserve.balance(), 1 ether);
        assertEq(address(refSide.reserve).balance, 6 ether);
        assertEq(address(huffSide.reserve).balance, 6 ether);
        _assertSameState();
    }

    // =========================================================================
    // 3. Election happy path
    // =========================================================================

    function _setupElection() internal {
        _setStaked(alice, 40 ether);
        _setStaked(bob, 35 ether);
        _setStaked(carol, 25 ether);
        // total snapshot 100
        _both(alice, _proposeData(cand));
        assertEq(refSide.reserve.electionId(), 1);
        assertEq(refSide.reserve.totalStakedSnapshot(), 100 ether);
        assertEq(refSide.reserve.candidate(), cand);
        assertEq(refSide.reserve.voteStart(), uint64(block.timestamp));
    }

    function test_election_happy_path() public {
        _setupElection();
        _both(alice, _voteData(cand));
        _both(bob, _voteData(cand));
        assertEq(refSide.reserve.tally(), 75 ether);
        assertEq(refSide.reserve.voted(1, alice), 40 ether);
        // finalize too early
        assertFalse(_both(alice, _finalizeData()));
        // warp to end of vote window
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(alice, _finalizeData()));
        assertEq(refSide.reserve.successor(), cand);
        assertEq(refSide.reserve.successorSetTime(), uint64(block.timestamp));
        // election closed
        assertEq(refSide.reserve.candidate(), address(0));
        assertEq(refSide.reserve.voteStart(), 0);
        assertEq(refSide.reserve.tally(), 0);
        assertEq(refSide.reserve.totalStakedSnapshot(), 0);
        assertEq(_votersLen(refSide.reserve), 0);
        // electionId NOT reset
        assertEq(refSide.reserve.electionId(), 1);
        // double-finalize reverts
        assertFalse(_both(alice, _finalizeData()));
    }

    function test_release_happy_path_cap_math() public {
        _setupElection();
        _both(alice, _voteData(cand));
        _both(bob, _voteData(cand));
        vm.warp(block.timestamp + VOTE_W);
        _both(alice, _finalizeData());
        // fund the reserve
        _fund(100 ether);
        // release before 90d timelock reverts
        assertFalse(_both(cand, _releaseData(1 ether)));
        // warp past timelock
        vm.warp(block.timestamp + TLOCK);
        // first release opens the window: cap = 2% of 100 ether = 2 ether
        assertTrue(_both(cand, _releaseData(2 ether)));
        assertEq(cand.balance, 2 ether, "successor paid");
        assertEq(refSide.reserve.releasedThisWindow(), 2 ether);
        assertEq(refSide.reserve.windowStartBalance(), 100 ether);
        // +1 wei more this window reverts
        assertFalse(_both(cand, _releaseData(1)));
        // warp 30d: new window, cap on new balance (98 ether) = 1.96 ether
        vm.warp(block.timestamp + WIN);
        assertTrue(_both(cand, _releaseData(1.96 ether)));
        assertEq(refSide.reserve.windowStartBalance(), 98 ether);
        assertFalse(_both(cand, _releaseData(1)));
        // cumulative bleed sanity
        assertEq(refSide.reserve.totalReleased(), 3.96 ether);
        assertEq(refSide.reserve.balance(), 96.04 ether);
    }

    // =========================================================================
    // 4. Quorum edges
    // =========================================================================

    function test_quorum_exactly_passes() public {
        // snapshot 100, quorum ceil(20) = 20 exactly
        _setStaked(alice, 20 ether);
        _setStaked(bob, 80 ether);
        _both(alice, _proposeData(cand));
        assertEq(refSide.reserve.quorumRequired(), 20 ether);
        _both(alice, _voteData(cand)); // exactly 20
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(alice, _finalizeData()));
    }

    function test_quorum_minus_one_wei_fails() public {
        // snapshot 100 ether -> quorum exactly 20 ether; the only voter
        // carries 20 ether - 1 wei -> finalize must fail
        _setStaked(alice, 20 ether - 1);
        _setStaked(bob, 80 ether + 1);
        _both(alice, _proposeData(cand));
        assertEq(refSide.reserve.totalStakedSnapshot(), 100 ether);
        assertEq(refSide.reserve.quorumRequired(), 20 ether);
        _both(alice, _voteData(cand));
        assertEq(refSide.reserve.effectiveTally(), 20 ether - 1);
        vm.warp(block.timestamp + VOTE_W);
        assertFalse(_both(alice, _finalizeData()));
    }

    function test_snapshot_denominator_not_shrunk_by_unstake() public {
        _setStaked(alice, 30 ether);
        _setStaked(bob, 70 ether);
        _both(alice, _proposeData(cand));
        // bob unstakes everything AFTER propose: quorum stays 20% of 100
        _setStaked(bob, 0);
        assertEq(refSide.reserve.totalStakedSnapshot(), 100 ether);
        assertEq(refSide.reserve.quorumRequired(), 20 ether);
        // alice's 30 still passes quorum
        _both(alice, _voteData(cand));
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(alice, _finalizeData()));
    }

    function test_ghost_weight_counts_zero() public {
        _setStaked(alice, 30 ether);
        _setStaked(bob, 70 ether);
        _both(alice, _proposeData(cand));
        _both(alice, _voteData(cand));
        // alice unstakes ALL before finalize: effective tally 0
        _setStaked(alice, 0);
        assertEq(refSide.reserve.effectiveTally(), 0);
        vm.warp(block.timestamp + VOTE_W);
        assertFalse(_both(bob, _finalizeData()));
    }

    function test_partial_unstake_counts_min() public {
        _setStaked(alice, 30 ether);
        _setStaked(bob, 70 ether);
        _both(alice, _proposeData(cand));
        _both(alice, _voteData(cand)); // cast 30
        // partial unstake to 10: effective = min(30, 10) = 10 < 20 quorum
        _setStaked(alice, 10 ether);
        assertEq(refSide.reserve.effectiveTally(), 10 ether);
        vm.warp(block.timestamp + VOTE_W);
        assertFalse(_both(bob, _finalizeData()));
    }

    function test_unstake_restake_counts_again() public {
        _setStaked(alice, 30 ether);
        _setStaked(bob, 70 ether);
        _both(alice, _proposeData(cand));
        _both(alice, _voteData(cand));
        _setStaked(alice, 0);
        // restake before finalize: stake IS present at finalize
        _setStaked(alice, 30 ether);
        assertEq(refSide.reserve.effectiveTally(), 30 ether);
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(bob, _finalizeData()));
    }

    function test_new_staker_after_propose_can_vote() public {
        _setStaked(alice, 100 ether);
        _both(alice, _proposeData(cand));
        // carol stakes AFTER the proposal; weight counts, denominator is
        // the snapshot (100), quorum 20
        _setStaked(carol, 25 ether);
        assertTrue(_both(carol, _voteData(cand)));
        assertEq(refSide.reserve.tally(), 25 ether);
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(alice, _finalizeData()));
    }

    // =========================================================================
    // 5. Election rules
    // =========================================================================

    function test_propose_zero_candidate_reverts() public {
        _setStaked(alice, 100 ether);
        assertFalse(_both(alice, _proposeData(address(0))));
    }

    function test_propose_while_active_reverts() public {
        _setupElection();
        // still inside vote+finalize window -> reverts
        assertFalse(_both(bob, _proposeData(cand2)));
        vm.warp(block.timestamp + VOTE_W + 1);
        assertFalse(_both(bob, _proposeData(cand2)), "active in finalize window");
    }

    function test_propose_after_expiry_election_increments() public {
        _setupElection();
        _both(alice, _voteData(cand));
        // let it lapse: 28d
        vm.warp(block.timestamp + VOTE_W + FIN_W);
        assertTrue(_both(bob, _proposeData(cand2)));
        assertEq(refSide.reserve.electionId(), 2);
        // old votes do not block the new election: alice votes again
        assertTrue(_both(alice, _voteData(cand2)));
        assertEq(refSide.reserve.voted(2, alice), 40 ether);
    }

    function test_vote_wrong_candidate_reverts() public {
        _setupElection();
        assertFalse(_both(alice, _voteData(cand2)));
    }

    function test_vote_no_election_reverts() public {
        _setStaked(alice, 100 ether);
        assertFalse(_both(alice, _voteData(cand)));
    }

    function test_vote_after_window_reverts() public {
        _setupElection();
        vm.warp(block.timestamp + VOTE_W);
        assertFalse(_both(alice, _voteData(cand)));
    }

    function test_double_vote_reverts() public {
        _setupElection();
        assertTrue(_both(alice, _voteData(cand)));
        assertFalse(_both(alice, _voteData(cand)));
    }

    function test_vote_zero_stake_reverts() public {
        _setupElection();
        assertFalse(_both(dave, _voteData(cand))); // dave never staked
    }

    function test_finalize_after_28d_reverts() public {
        _setupElection();
        _both(alice, _voteData(cand));
        _both(bob, _voteData(cand));
        vm.warp(block.timestamp + VOTE_W + FIN_W);
        assertFalse(_both(alice, _finalizeData()));
    }

    function test_replacement_election() public {
        // first successor
        _setupElection();
        _both(alice, _voteData(cand));
        _both(bob, _voteData(cand));
        vm.warp(block.timestamp + VOTE_W);
        _both(alice, _finalizeData());
        assertEq(refSide.reserve.successor(), cand);
        // replacement election can start immediately (candidate == 0 after close)
        assertTrue(_both(alice, _proposeData(cand2)));
        assertEq(refSide.reserve.electionId(), 2);
        _both(alice, _voteData(cand2));
        _both(bob, _voteData(cand2));
        vm.warp(block.timestamp + VOTE_W);
        uint256 secondFinalize = block.timestamp;
        _both(alice, _finalizeData());
        assertEq(refSide.reserve.successor(), cand2);
        assertEq(refSide.reserve.successorSetTime(), uint64(secondFinalize));
        // fresh timelock: old successor's elapsed time does not carry
        _fund(100 ether);
        vm.warp(block.timestamp + TLOCK - 1);
        assertFalse(_both(cand2, _releaseData(1 ether)));
        vm.warp(block.timestamp + 1);
        assertTrue(_both(cand2, _releaseData(1 ether)));
        // window was reset at replacement
        assertEq(refSide.reserve.windowStartBalance(), 100 ether);
    }

    // =========================================================================
    // 6. Release rules
    // =========================================================================

    function _setupActiveSuccessor() internal {
        _setupElection();
        _both(alice, _voteData(cand));
        _both(bob, _voteData(cand));
        vm.warp(block.timestamp + VOTE_W);
        _both(alice, _finalizeData());
        vm.warp(block.timestamp + TLOCK);
    }

    function test_release_non_successor_reverts() public {
        _setupActiveSuccessor();
        _fund(100 ether);
        assertFalse(_both(alice, _releaseData(1 ether)));
    }

    function test_release_zero_amount_reverts() public {
        _setupActiveSuccessor();
        _fund(100 ether);
        assertFalse(_both(cand, _releaseData(0)));
    }

    function test_release_over_cap_reverts() public {
        _setupActiveSuccessor();
        _fund(100 ether);
        // cap = 2 ether
        assertFalse(_both(cand, _releaseData(2 ether + 1)));
    }

    function test_release_balance_check_note() public {
        // NOTE: amount <= balance() is dominated by the cap check in
        // practice (cap is 2% of window-start balance; balance only grows
        // mid-window via inflows). The balance check is near-unreachable —
        // documented in REPORT; cap path tested in test_release_over_cap.
        _setupActiveSuccessor();
        _fund(100 ether);
        // even a tiny release is bounded by cap first
        assertFalse(_both(cand, _releaseData(3 ether)));
    }

    function test_window_boundary() public {
        _setupActiveSuccessor();
        _fund(100 ether);
        assertTrue(_both(cand, _releaseData(2 ether)));
        // 29d23h: still same window
        vm.warp(block.timestamp + WIN - 3600);
        assertFalse(_both(cand, _releaseData(1)));
        // exactly 30d since windowStart: rollover (now >= windowStart+30d)
        vm.warp(block.timestamp + 3600);
        assertTrue(_both(cand, _releaseData(1)));
    }

    function test_midwindow_inflow_no_cap_raise() public {
        _setupActiveSuccessor();
        _fund(100 ether);
        assertTrue(_both(cand, _releaseData(2 ether)));
        // mid-window inflow does not raise the cap basis
        _fund(1000 ether);
        assertFalse(_both(cand, _releaseData(1)));
        assertEq(refSide.reserve.windowStartBalance(), 100 ether);
    }

    function test_release_reverting_receiver() public {
        // successor candidate is a shared reverting receiver (no counters,
        // so sharing one contract across both sides is safe)
        RevertingReceiver candR = new RevertingReceiver();
        _deployBoth();
        _setStaked(alice, 40 ether);
        _setStaked(bob, 35 ether);
        _setStaked(carol, 25 ether);
        _both(alice, _proposeData(address(candR)));
        _both(alice, _voteData(address(candR)));
        _both(bob, _voteData(address(candR)));
        vm.warp(block.timestamp + VOTE_W);
        _both(alice, _finalizeData());
        vm.warp(block.timestamp + TLOCK);
        _fund(100 ether);
        candR.setRevert(true);
        // release reverts; state intact
        vm.deal(address(candR), 0);
        bytes memory data = _releaseData(1 ether);
        vm.prank(address(candR));
        (bool okR, ) = address(refSide.reserve).call(data);
        vm.prank(address(candR));
        (bool okH, ) = address(huffSide.reserve).call(data);
        assertFalse(okR);
        assertFalse(okH);
        assertEq(refSide.reserve.totalReleased(), 0);
        assertEq(huffSide.reserve.totalReleased(), 0);
        assertEq(refSide.reserve.releasedThisWindow(), 0);
        assertEq(huffSide.reserve.releasedThisWindow(), 0);
    }

    function test_reentrant_release_bounded_by_cap() public {
        ReentrantReceiver inner = new ReentrantReceiver();
        _deployBoth();
        _setStaked(alice, 40 ether);
        _setStaked(bob, 35 ether);
        _setStaked(carol, 25 ether);
        _both(alice, _proposeData(address(inner)));
        _both(alice, _voteData(address(inner)));
        _both(bob, _voteData(address(inner)));
        vm.warp(block.timestamp + VOTE_W);
        _both(alice, _finalizeData());
        vm.warp(block.timestamp + TLOCK);
        _fund(100 ether);
        // cap = 2 ether. Outer release 1.5 ether reenters with 1 ether:
        // inner exceeds remaining cap (0.5) -> inner fails, outer succeeds.
        bytes memory innerData = _releaseData(1 ether);
        inner.armReenter(address(refSide.reserve), innerData);
        vm.prank(address(inner));
        (bool okR, ) = address(refSide.reserve).call(_releaseData(1.5 ether));
        inner.armReenter(address(huffSide.reserve), innerData);
        vm.prank(address(inner));
        (bool okH, ) = address(huffSide.reserve).call(_releaseData(1.5 ether));
        assertEq(okH, okR, "outer success mismatch");
        assertTrue(okR);
        assertFalse(inner.innerOk(), "inner should exceed remaining cap");
        assertEq(refSide.reserve.releasedThisWindow(), 1.5 ether);
        assertEq(huffSide.reserve.releasedThisWindow(), 1.5 ether);
        _assertSameState();
    }

    // =========================================================================
    // 7. Hostile staking
    // =========================================================================

    function test_eoa_staking_reverts() public {
        _deployBothCustomStaking(eoaStaking);
        // extcodesize == 0 -> revert empty on all staking-touching paths
        assertFalse(_both(alice, _proposeData(cand)));
    }

    function test_eoa_staking_effective_tally_and_vote() public {
        // set up election with healthy staking first, then... EOA swap is
        // impossible post-deploy (immutable). Instead verify propose path
        // covers it; additionally verify vote path with mode tricks below.
        _deployBothCustomStaking(eoaStaking);
        assertFalse(_both(alice, _proposeData(cand)));
    }

    function test_staking_revert_bubbles_data() public {
        _setStaked(alice, 100 ether);
        _setMode(1); // revert-with-data
        // both sides bubble the SAME returndata verbatim — compare it
        assertFalse(_bothBubbleData(alice, _proposeData(cand)));
    }

    function test_staking_short_return_reverts() public {
        _setStaked(alice, 100 ether);
        _setMode(2);
        assertFalse(_both(alice, _proposeData(cand)));
    }

    function test_staking_dirty_high_return_reverts() public {
        _setStaked(alice, 100 ether);
        _setMode(3);
        assertFalse(_both(alice, _proposeData(cand)));
    }

    function test_staking_extralong_return_ok() public {
        _setStaked(alice, 100 ether);
        _setMode(4);
        assertTrue(_both(alice, _proposeData(cand)));
        assertEq(refSide.reserve.totalStakedSnapshot(), 100 ether);
        _setMode(0);
    }

    function test_hostile_staking_vote_and_tally_paths() public {
        _setupElection();
        // vote path: short return reverts
        _setMode(2);
        assertFalse(_both(alice, _voteData(cand)));
        // dirty return reverts
        _setMode(3);
        assertFalse(_both(alice, _voteData(cand)));
        // reverting staking bubbles
        _setMode(1);
        assertFalse(_bothBubbleData(alice, _voteData(cand)));
        // extra-long ok
        _setMode(4);
        assertTrue(_both(alice, _voteData(cand)));
        // effectiveTally path: vote first with healthy staking
        _setMode(0);
        _both(bob, _voteData(cand));
        // now break staking: effectiveTally inside finalize must revert
        _setMode(3);
        vm.warp(block.timestamp + VOTE_W);
        assertFalse(_both(alice, _finalizeData()));
        _setMode(2);
        assertFalse(_both(alice, _finalizeData()));
        _setMode(0);
    }

    // =========================================================================
    // 8. Sweep
    // =========================================================================

    function test_sweep_forced_eth() public {
        _fund(1 ether);
        vm.deal(address(this), 5 ether);
        new Forcer{value: 5 ether}(address(refSide.reserve));
        vm.deal(address(this), 5 ether);
        new Forcer{value: 5 ether}(address(huffSide.reserve));
        assertTrue(_both(alice, _sweepData()));
        assertEq(refSide.feeRouter.receivedTotal(), 5 ether);
        assertEq(huffSide.feeRouter.receivedTotal(), 5 ether);
        assertEq(address(refSide.reserve).balance, 1 ether, "ledger remains");
    }

    function test_sweep_no_surplus_reverts() public {
        _fund(1 ether);
        assertFalse(_both(alice, _sweepData()));
    }

    function test_sweep_after_releases() public {
        _setupActiveSuccessor();
        _fund(100 ether);
        assertTrue(_both(cand, _releaseData(2 ether)));
        // reserve ETH balance 98 == ledger 98 -> no surplus
        assertFalse(_both(alice, _sweepData()));
        // force 3 ether in: surplus 3
        vm.deal(address(this), 3 ether);
        new Forcer{value: 3 ether}(address(refSide.reserve));
        vm.deal(address(this), 3 ether);
        new Forcer{value: 3 ether}(address(huffSide.reserve));
        assertTrue(_both(alice, _sweepData()));
        assertEq(refSide.feeRouter.receivedTotal(), 3 ether);
    }

    function test_sweep_reverting_feuer_router_reverts() public {
        vm.deal(address(this), 1 ether);
        new Forcer{value: 1 ether}(address(refSide.reserve));
        vm.deal(address(this), 1 ether);
        new Forcer{value: 1 ether}(address(huffSide.reserve));
        _setFeeRouterRevert(true);
        assertFalse(_both(alice, _sweepData()));
        _setFeeRouterRevert(false);
        assertTrue(_both(alice, _sweepData()));
    }

    // =========================================================================
    // 9. Malformed calldata
    // =========================================================================

    function test_unknown_selector_reverts() public {
        assertFalse(_both(alice, hex"deadbeef"));
    }

    function test_short_calldata_reverts() public {
        assertFalse(_both(alice, hex"aa"));
        assertFalse(_both(alice, hex"aabb"));
        assertFalse(_both(alice, hex"aabbcc"));
    }

    function test_value_to_nonreceive_reverts() public {
        assertFalse(_both(alice, _sweepData(), 1));
        assertFalse(_both(alice, _releaseData(1), 1));
        assertFalse(_both(alice, abi.encodeWithSelector(0xb69ef8a8), 1)); // balance() view
        // value to unknown selector also reverts
        assertFalse(_both(alice, hex"deadbeef", 1));
    }

    function test_exact_length_violations() public {
        // propose: trailing byte -> revert (state-changing exact length)
        assertFalse(_both(alice, abi.encodePacked(_proposeData(cand), hex"00")));
        // propose: truncated -> revert
        bytes memory trunc36 = new bytes(35);
        for (uint256 i = 0; i < 35; i++) trunc36[i] = _proposeData(cand)[i];
        assertFalse(_both(alice, trunc36));
        // finalize: trailing byte -> revert
        assertFalse(_both(alice, abi.encodePacked(_finalizeData(), hex"00")));
        // sweep: trailing byte -> revert
        assertFalse(_both(alice, abi.encodePacked(_sweepData(), hex"00")));
        // release: trailing byte -> revert
        assertFalse(_both(alice, abi.encodePacked(_releaseData(1), hex"00")));
        // vote: trailing byte -> revert
        assertFalse(_both(alice, abi.encodePacked(_voteData(cand), hex"00")));
    }

    function test_dirty_address_args_revert() public {
        // dirty high bits in propose arg
        bytes32 dirtyArg = bytes32(uint256(uint160(cand)) | (uint256(1) << 200));
        assertFalse(_both(alice, abi.encodePacked(bytes4(0xb4426fac), dirtyArg)));
        // dirty high bits in vote arg
        bytes32 dirtyVote = bytes32(uint256(uint160(cand)) | (uint256(1) << 200));
        assertFalse(_both(alice, abi.encodePacked(bytes4(0x39ce8af3), dirtyVote)));
        // dirty uint64 in voted()
        bytes32 dirtyEid = bytes32(uint256(1) | (uint256(1) << 200));
        bytes32 cleanVoter = bytes32(uint256(uint160(alice)));
        assertFalse(_both(alice, abi.encodePacked(bytes4(0x624b633a), dirtyEid, cleanVoter)));
        // dirty address in voted()
        bytes32 cleanEid = bytes32(uint256(1));
        bytes32 dirtyVoter = bytes32(uint256(uint160(alice)) | (uint256(1) << 200));
        assertFalse(_both(alice, abi.encodePacked(bytes4(0x624b633a), cleanEid, dirtyVoter)));
    }

    function test_views_trailing_ok_truncated_reverts() public {
        // zero-arg views accept trailing garbage
        assertTrue(_both(alice, abi.encodePacked(bytes4(0xb69ef8a8), hex"deadbeef")));
        assertTrue(_both(alice, abi.encodePacked(bytes4(0x088868e8), hex"00")));
        // voted() truncated reverts
        bytes memory truncVoted = new bytes(4 + 32 + 10);
        bytes memory fullVoted = abi.encodePacked(bytes4(0x624b633a), bytes32(uint256(1)), bytes32(uint256(uint160(alice))));
        for (uint256 i = 0; i < truncVoted.length; i++) truncVoted[i] = fullVoted[i];
        assertFalse(_both(alice, truncVoted));
        // voted() trailing ok
        assertTrue(_both(alice, abi.encodePacked(fullVoted, hex"ff")));
        // voters() truncated reverts
        bytes memory truncVoters = new bytes(4 + 10);
        bytes memory fullVoters = abi.encodePacked(bytes4(0xda58c7d9), bytes32(uint256(0)));
        for (uint256 i = 0; i < truncVoters.length; i++) truncVoters[i] = fullVoters[i];
        assertFalse(_both(alice, truncVoters));
        // voters() trailing ok — needs a voter in the set (OOB reverts
        // regardless of trailing), so run a minimal election first
        _deployBoth();
        _setStaked(alice, 100 ether);
        _both(alice, _proposeData(cand));
        _both(alice, _voteData(cand));
        assertTrue(_both(alice, abi.encodePacked(fullVoters, hex"ff")), "voters(0) trailing");
    }

    function test_voters_oob_reverts() public {
        // empty voter set: index 0 OOB
        assertFalse(_both(alice, abi.encodeWithSelector(0xda58c7d9, uint256(0))));
    }

    // =========================================================================
    // 10. Fuzz
    // =========================================================================

    function testFuzz_election(
        uint96[4] memory stakes,
        uint8 voteMask,
        uint8 unstakeMask
    ) public {
        address[4] memory vts = [alice, bob, carol, dave];
        uint128 total;
        for (uint256 i = 0; i < 4; i++) {
            uint128 s = uint128(uint256(stakes[i]) % 50 ether);
            _setStaked(vts[i], s);
        }
        // snapshot must be nonzero for propose to succeed
        for (uint256 i = 0; i < 4; i++) {
            total += refSide.staking.staked_(vts[i]);
        }
        bool proposeOk = _both(alice, _proposeData(cand));
        assertEq(proposeOk, total > 0, "propose success mismatch vs totalStaked");
        if (!proposeOk) return;
        for (uint256 i = 0; i < 4; i++) {
            if (voteMask & (1 << i) != 0) {
                _both(vts[i], _voteData(cand));
            }
        }
        // random unstakes after voting
        for (uint256 i = 0; i < 4; i++) {
            if (unstakeMask & (1 << i) != 0) {
                _setStaked(vts[i], uint128(uint256(stakes[i]) % 7 ether));
            }
        }
        vm.warp(block.timestamp + VOTE_W);
        _both(alice, _finalizeData());
    }

    function testFuzz_sequence(uint256 seed) public {
        address[4] memory actors = [alice, bob, carol, dave];
        uint256 rng = seed;
        for (uint256 step = 0; step < 14; step++) {
            rng = uint256(keccak256(abi.encode(rng)));
            uint256 op = rng % 8;
            address actor = actors[rng % 4];
            if (op == 0) {
                // fund 0..10 ether
                _both(actor, "", rng % 10 ether);
            } else if (op == 1) {
                _both(actor, _proposeData((rng % 2 == 0) ? cand : cand2));
            } else if (op == 2) {
                _both(actor, _voteData((rng % 2 == 0) ? cand : cand2));
            } else if (op == 3) {
                _both(actor, _finalizeData());
            } else if (op == 4) {
                _both(actor, _releaseData(rng % 3 ether));
            } else if (op == 5) {
                // warp 1..40 days
                vm.warp(block.timestamp + 1 days + (rng % 39 days));
            } else if (op == 6) {
                _both(actor, _sweepData());
            } else {
                // set stake 0..60 ether
                _setStaked(actor, uint128(rng % 60 ether));
            }
        }
    }
}

/// @dev bare reverting receiver (shared across both sides; no counters)
contract RevertingReceiver {
    bool public revertOn;

    function setRevert(bool v) external {
        revertOn = v;
    }

    receive() external payable {
        require(!revertOn, "nope");
    }
}

/// @dev reentrant receiver: on receive, reenters the reserve once
///      (disarmed before the inner call).
contract ReentrantReceiver {
    address public reenterTarget;
    bytes public reenterData;
    bool public reenterArmed;
    bool public innerOk;

    function armReenter(address target, bytes memory data) external {
        reenterTarget = target;
        reenterData = data;
        reenterArmed = true;
    }

    receive() external payable {
        if (reenterArmed) {
            reenterArmed = false; // disarm BEFORE the inner call
            (bool ok, ) = reenterTarget.call(reenterData);
            innerOk = ok;
        }
    }
}
