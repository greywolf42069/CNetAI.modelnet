// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

// Differential tests: Huff BountyReserve (creation bytecode read from
// BountyReserve.creation.bin, compiled by pinned hnc 1.7.1) vs Solidity
// reference ref/reference/BountyReserve.sol.
// Same inputs -> same success/failure, same returndata on success, same
// logs (topics+data), same ledger/election/bond/lock state, same mock state.
// Known intentional divergence: revert DATA (reference has reason strings,
// Huff reverts empty) EXCEPT the bubbled staking-returndata path, where
// both bubble verbatim and data equality is asserted there specifically.
//
// HARDENED 2026-12-13 surface (SR-1..4): quorum floor, exact tally (no
// staking reads in effectiveTally/finalize), escalating proposal bond,
// vote-lock mirrored in MockStaking.unstake, settle/claim crank surface.
// NO voters array: slot 0x07 is proposer|failedElections now.

import "forge-std/Test.sol";
import "ref/reference/BountyReserve.sol";

interface IBountyReserveMin {
    function FINALIZE_WINDOW() external view returns (uint64);
    function QUORUM_PCT() external view returns (uint256);
    function SUCCESSOR_TIMELOCK() external view returns (uint64);
    function VOTE_WINDOW() external view returns (uint64);
    function WINDOW_CAP_NUMERATOR() external view returns (uint256);
    function WINDOW_DURATION() external view returns (uint64);
    function QUORUM_FLOOR() external view returns (uint256);
    function BOND_BASE() external view returns (uint256);
    function BOND_MAX_SHIFT() external view returns (uint256);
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
    function proposer() external view returns (address);
    function failedElections() external view returns (uint64);
    function bondAmount() external view returns (uint128);
    function pendingRefundTotal() external view returns (uint128);
    function currentBond() external view returns (uint256);
    function lockedWeight(address) external view returns (uint256);
    function bondRefunds(address) external view returns (uint128);
    function voteLock(address) external view returns (uint256);
    function voted(uint64, address) external view returns (uint128);
    function finalizeSuccessor() external;
    function proposeSuccessor(address) external payable;
    function voteSuccessor(address) external;
    function settleExpiredElection() external;
    function claimBond() external;
    function release(uint256) external;
    function sweepSurplus() external;
}

/// @dev Mock SeatStaking sibling. Per-address staked + totalStaked.
///      fallback-only implementation so return encoding can be hostile:
///      mode 0 normal, 1 revert-with-data, 2 short return (16 bytes),
///      3 dirty-high return (bits above 128 set), 4 extra-long (64B).
///      Also mirrors the SeatStaking unstake vote-lock rule (SR-1):
///      unstake() reverts unless remaining stake >= reserve.lockedWeight.
///      setStaked stays the raw manipulation backdoor (bypasses the lock)
///      used to prove tally is exact even if stake moves post-vote.
contract MockStaking {
    mapping(address => uint128) public staked_;
    uint128 public totalStaked_;
    uint256 public mode;
    address public reserve;

    function setReserve(address r) external {
        reserve = r;
    }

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

    /// @dev Lock-enforcing unstake, mirroring SeatStaking.unstake:
    ///      reverts unless staked_[who] - amount >= lockedWeight(who).
    function unstake(address who, uint256 amount) external {
        require(staked_[who] >= amount, "insufficient stake");
        require(
            uint256(staked_[who]) - amount
                >= IBountyReserveMin(reserve).lockedWeight(who),
            "vote locked"
        );
        staked_[who] -= uint128(amount);
        totalStaked_ -= uint128(amount);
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

/// @dev Contract proposer for claimBond edge tests: can propose (payable),
///      claim, revert on receive, and reenter once (disarmed before the
///      inner call). Shared across both sides like RevertingReceiver —
///      its counters are not part of the compared state.
contract BondPlayer {
    bool public revertReceive;
    address public reenterTarget;
    bytes public reenterData;
    bool public reenterArmed;
    bool public innerOk;

    function setRevert(bool v) external {
        revertReceive = v;
    }

    function armReenter(address target, bytes memory data) external {
        reenterTarget = target;
        reenterData = data;
        reenterArmed = true;
    }

    function propose(address reserveAddr, address cand_) external payable returns (bool ok) {
        (ok, ) = reserveAddr.call{value: msg.value}(abi.encodeWithSelector(0xb4426fac, cand_));
    }

    function claim(address reserveAddr) external returns (bool ok) {
        (ok, ) = reserveAddr.call(abi.encodeWithSelector(0xc7cf7484));
    }

    receive() external payable {
        require(!revertReceive, "nope");
        if (reenterArmed) {
            reenterArmed = false; // disarm BEFORE the inner call
            (bool ok, ) = reenterTarget.call(reenterData);
            innerOk = ok;
        }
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

    uint256 internal constant FLOOR = 53.55e18;
    uint256 internal constant BOND = 0.222 ether;

    struct Side {
        IBountyReserveMin reserve;
        MockStaking staking;
        MockReceiver feeRouter;
    }

    Side internal refSide;
    Side internal huffSide;

    /// @dev false after custom-EOA deploys: mock counters stale/dummy.
    bool internal mocksActive;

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
        // wire each side's staking mock to its own reserve (unstake lock)
        refSide.staking.setReserve(address(refSide.reserve));
        huffSide.staking.setReserve(address(huffSide.reserve));
        mocksActive = true;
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

    /// @dev bubble-path variant: revert DATA compared (both bubble verbatim).
    ///      No-value overload — vote-path bubbles need no value.
    function _bothBubbleData(address sender, bytes memory data) internal returns (bool ok) {
        return _bothBubbleData(sender, data, 0);
    }

    /// @dev value-carrying overload — propose-path bubbles must clear the
    ///      bond check to reach the reverting staking call at all.
    function _bothBubbleData(address sender, bytes memory data, uint256 value) internal returns (bool ok) {
        vm.deal(sender, value);
        vm.recordLogs();
        vm.prank(sender);
        (bool okR, bytes memory retR) = address(refSide.reserve).call{value: value}(data);
        vm.deal(sender, value);
        vm.recordLogs();
        vm.prank(sender);
        (bool okH, bytes memory retH) = address(huffSide.reserve).call{value: value}(data);
        assertEq(okH, okR, "success mismatch");
        assertEq(retH, retR, "bubble data mismatch");
        _assertSameState();
        return okR;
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
        assertEq(h.proposer(), r.proposer(), "proposer");
        assertEq(h.failedElections(), r.failedElections(), "failedElections");
        assertEq(h.bondAmount(), r.bondAmount(), "bondAmount");
        assertEq(h.pendingRefundTotal(), r.pendingRefundTotal(), "pendingRefundTotal");
        assertEq(h.currentBond(), r.currentBond(), "currentBond");
        assertEq(address(h).balance, address(r).balance, "reserve ETH balance");

        // effectiveTally is exact now (no staking calls) — always comparable
        assertEq(h.effectiveTally(), r.effectiveTally(), "effectiveTally");

        // tracked actors: bond refunds, vote locks, locked weight, voted()
        address[4] memory tracked = [alice, bob, carol, dave];
        uint64 eid = r.electionId();
        for (uint256 i = 0; i < 4; i++) {
            assertEq(h.bondRefunds(tracked[i]), r.bondRefunds(tracked[i]), "bondRefunds");
            assertEq(h.voteLock(tracked[i]), r.voteLock(tracked[i]), "voteLock");
            assertEq(h.lockedWeight(tracked[i]), r.lockedWeight(tracked[i]), "lockedWeight");
            if (eid > 0) {
                assertEq(h.voted(eid, tracked[i]), r.voted(eid, tracked[i]), "voted cur");
                assertEq(h.voted(eid - 1, tracked[i]), r.voted(eid - 1, tracked[i]), "voted prev");
                assertEq(h.voted(eid + 1, tracked[i]), r.voted(eid + 1, tracked[i]), "voted next");
            }
        }

        // Huff raw slots 0-8 per spec §3.7 packing, built from huff getters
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
        // slot 0x07: proposer addr (LSB) | failedElections << 160
        assertEq(
            vm.load(address(h), bytes32(uint256(7))),
            bytes32(uint256(uint160(h.proposer())) | (uint256(h.failedElections()) << 160)),
            "huff slot7"
        );
        // slot 0x08: bondAmount u128 (LSB) | pendingRefundTotal << 128
        assertEq(
            vm.load(address(h), bytes32(uint256(8))),
            bytes32(uint256(h.bondAmount()) | (uint256(h.pendingRefundTotal()) << 128)),
            "huff slot8"
        );

        // voted mapping slots: nested keccak256(addr, keccak256(eid, 5))
        if (eid > 0) {
            bytes32 inner = keccak256(abi.encode(uint256(eid), uint256(5)));
            for (uint256 i = 0; i < 4; i++) {
                bytes32 slot = keccak256(abi.encode(uint256(uint160(tracked[i])), inner));
                assertEq(
                    vm.load(address(h), slot),
                    bytes32(uint256(h.voted(eid, tracked[i]))),
                    "huff voted slot"
                );
            }
        }
        // bondRefunds / voteLock raw mapping slots for tracked actors
        for (uint256 i = 0; i < 4; i++) {
            bytes32 refundSlot = keccak256(abi.encode(uint256(uint160(tracked[i])), uint256(0x09)));
            assertEq(
                vm.load(address(h), refundSlot),
                bytes32(uint256(h.bondRefunds(tracked[i]))),
                "huff bondRefunds slot"
            );
            bytes32 lockSlot = keccak256(abi.encode(uint256(uint160(tracked[i])), uint256(0x0A)));
            assertEq(
                vm.load(address(h), lockSlot),
                bytes32(h.voteLock(tracked[i])),
                "huff voteLock slot"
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
    }

    function _setFeeRouterRevert(bool v) internal {
        refSide.feeRouter.setRevertReceive(v);
        huffSide.feeRouter.setRevertReceive(v);
    }

    /// @dev Lock-enforcing unstake on both mock stakings; both sides must
    ///      agree on success/failure. Returns the agreed success flag.
    function _tryUnstakeBoth(address who, uint256 amount) internal returns (bool ok) {
        bytes memory data = abi.encodeWithSelector(MockStaking.unstake.selector, who, amount);
        (bool okR, ) = address(refSide.staking).call(data);
        (bool okH, ) = address(huffSide.staking).call(data);
        assertEq(okH, okR, "unstake success mismatch");
        assertEq(
            huffSide.staking.totalStaked_(), refSide.staking.totalStaked_(),
            "unstake totals mismatch"
        );
        return okR;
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

    function _settleData() internal pure returns (bytes memory) {
        return abi.encodeWithSelector(0x1283306e);
    }

    function _claimData() internal pure returns (bytes memory) {
        return abi.encodeWithSelector(0xc7cf7484);
    }

    function _releaseData(uint256 amount) internal pure returns (bytes memory) {
        return abi.encodeWithSelector(0x37bdc99b, amount);
    }

    function _sweepData() internal pure returns (bytes memory) {
        return abi.encodeWithSelector(0x855bd22d);
    }

    /// @dev propose on both sides carrying the bond value
    function _proposeBoth(address sender, address who, uint256 value) internal returns (bool ok) {
        return _both(sender, _proposeData(who), value);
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
        assertEq(h.QUORUM_FLOOR(), FLOOR);
        assertEq(h.BOND_BASE(), BOND);
        assertEq(h.BOND_MAX_SHIFT(), 4);
        assertEq(h.FINALIZE_WINDOW(), r.FINALIZE_WINDOW());
        assertEq(h.QUORUM_PCT(), r.QUORUM_PCT());
        assertEq(h.SUCCESSOR_TIMELOCK(), r.SUCCESSOR_TIMELOCK());
        assertEq(h.VOTE_WINDOW(), r.VOTE_WINDOW());
        assertEq(h.WINDOW_CAP_NUMERATOR(), r.WINDOW_CAP_NUMERATOR());
        assertEq(h.WINDOW_DURATION(), r.WINDOW_DURATION());
        assertEq(h.QUORUM_FLOOR(), r.QUORUM_FLOOR(), "floor mismatch");
        assertEq(h.BOND_BASE(), r.BOND_BASE(), "bond base mismatch");
        assertEq(h.BOND_MAX_SHIFT(), r.BOND_MAX_SHIFT(), "bond max shift mismatch");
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
        // total snapshot 100, quorum floor-bound: max(20, 53.55) = 53.55
        _proposeBoth(alice, cand, BOND);
        assertEq(refSide.reserve.electionId(), 1);
        assertEq(refSide.reserve.totalStakedSnapshot(), 100 ether);
        assertEq(refSide.reserve.candidate(), cand);
        assertEq(refSide.reserve.voteStart(), uint64(block.timestamp));
        assertEq(refSide.reserve.proposer(), alice);
        assertEq(refSide.reserve.bondAmount(), BOND);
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
        // electionId NOT reset
        assertEq(refSide.reserve.electionId(), 1);
        // honest finalize: bond refundable, escalation reset
        assertEq(refSide.reserve.bondAmount(), 0);
        assertEq(refSide.reserve.bondRefunds(alice), BOND);
        assertEq(refSide.reserve.pendingRefundTotal(), BOND);
        assertEq(refSide.reserve.failedElections(), 0);
        // proposer NOT cleared by finalize
        assertEq(refSide.reserve.proposer(), alice);
        // double-finalize reverts
        assertFalse(_both(alice, _finalizeData()));
        // pull the bond refund
        assertTrue(_both(alice, _claimData()));
        assertEq(refSide.reserve.bondRefunds(alice), 0);
        assertEq(refSide.reserve.pendingRefundTotal(), 0);
        assertEq(alice.balance, BOND, "bond paid once");
    }

    function test_release_happy_path_cap_math() public {
        _setupElection();
        _both(alice, _voteData(cand));
        _both(bob, _voteData(cand));
        vm.warp(block.timestamp + VOTE_W);
        _both(alice, _finalizeData());
        // claim the bond refund so pending does not skew sweep/balance math
        _both(alice, _claimData());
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
    // 4. Quorum edges (hardened: max(ceil(20% snapshot), 53.55 floor))
    // =========================================================================

    function test_quorum_pct_bound_exactly_passes() public {
        // snapshot 300 -> quorum ceil(60) = 60 exactly, pct dominates floor
        _setStaked(alice, 60 ether);
        _setStaked(bob, 240 ether);
        _proposeBoth(alice, cand, BOND);
        assertEq(refSide.reserve.quorumRequired(), 60 ether);
        _both(alice, _voteData(cand)); // exactly 60
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(alice, _finalizeData()));
    }

    function test_quorum_pct_bound_minus_one_wei_fails() public {
        // snapshot 300 ether -> quorum exactly 60 ether; the only voter
        // carries 60 ether - 1 wei -> finalize must fail
        _setStaked(alice, 60 ether - 1);
        _setStaked(bob, 240 ether + 1);
        _proposeBoth(alice, cand, BOND);
        assertEq(refSide.reserve.totalStakedSnapshot(), 300 ether);
        assertEq(refSide.reserve.quorumRequired(), 60 ether);
        _both(alice, _voteData(cand));
        assertEq(refSide.reserve.effectiveTally(), 60 ether - 1);
        vm.warp(block.timestamp + VOTE_W);
        assertFalse(_both(alice, _finalizeData()));
    }

    function test_quorum_floor_bound_exactly_passes() public {
        // snapshot 100 -> pct 20 < floor; quorum is exactly 53.55e18
        _setStaked(alice, 53.55 ether);
        _setStaked(bob, 46.45 ether);
        _proposeBoth(alice, cand, BOND);
        assertEq(refSide.reserve.quorumRequired(), FLOOR);
        _both(alice, _voteData(cand)); // exactly 53.55
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(alice, _finalizeData()));
    }

    function test_quorum_floor_bound_minus_one_wei_fails() public {
        _setStaked(alice, 53.55 ether - 1);
        _setStaked(bob, 46.45 ether + 1);
        _proposeBoth(alice, cand, BOND);
        assertEq(refSide.reserve.totalStakedSnapshot(), 100 ether);
        assertEq(refSide.reserve.quorumRequired(), FLOOR);
        _both(alice, _voteData(cand));
        assertEq(refSide.reserve.tally(), FLOOR - 1);
        vm.warp(block.timestamp + VOTE_W);
        assertFalse(_both(alice, _finalizeData()));
    }

    function test_quorum_dust_snapshot_floor_rescue() public {
        // dust snapshot 1 ether: even unanimous voting cannot reach the
        // floor; a new staker after propose can rescue the election
        _setStaked(alice, 1 ether);
        _proposeBoth(alice, cand, BOND);
        assertEq(refSide.reserve.totalStakedSnapshot(), 1 ether);
        assertEq(refSide.reserve.quorumRequired(), FLOOR);
        _both(alice, _voteData(cand));
        // all stake voted, still way sub-quorum
        assertEq(refSide.reserve.tally(), 1 ether);
        assertLt(refSide.reserve.tally(), refSide.reserve.quorumRequired());
        // bob stakes AFTER the proposal; weight counts, denominator is the
        // snapshot (1 ether) but the floor is what matters
        _setStaked(bob, 53.55 ether);
        assertTrue(_both(bob, _voteData(cand)));
        assertEq(refSide.reserve.tally(), 54.55 ether);
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(alice, _finalizeData()));
    }

    function test_snapshot_denominator_not_shrunk_by_unstake() public {
        // NOTE: with exact tally + vote-lock, unstaking post-vote no longer
        // erodes the tally; this test now only covers the snapshot quorum
        // denominator remaining fixed. setStaked bypasses the lock (the
        // lock is staking's job; the reserve never re-reads stake).
        _setStaked(alice, 30 ether);
        _setStaked(bob, 70 ether);
        _proposeBoth(alice, cand, BOND);
        _setStaked(bob, 0);
        assertEq(refSide.reserve.totalStakedSnapshot(), 100 ether);
        assertEq(refSide.reserve.quorumRequired(), FLOOR);
        // quorum is floor-bound; alice's 30 cannot pass alone
        _both(alice, _voteData(cand));
        vm.warp(block.timestamp + VOTE_W);
        assertFalse(_both(alice, _finalizeData()));
    }

    // =========================================================================
    // 5. Exact tally + vote-lock (SR-1/SR-4)
    // =========================================================================

    function test_ghost_weight_tally_exact_finalize_passes() public {
        // ghost stake: voter unstakes ALL post-vote via the backdoor.
        // Tally is exact — effectiveTally == tally regardless, finalize ok.
        _setStaked(alice, 70 ether);
        _setStaked(bob, 30 ether);
        _proposeBoth(alice, cand, BOND);
        _both(alice, _voteData(cand));
        _setStaked(alice, 0);
        assertEq(refSide.reserve.effectiveTally(), 70 ether, "tally exact");
        assertEq(refSide.reserve.effectiveTally(), refSide.reserve.tally());
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(bob, _finalizeData()));
    }

    function test_partial_unstake_tally_exact() public {
        _setStaked(alice, 70 ether);
        _setStaked(bob, 30 ether);
        _proposeBoth(alice, cand, BOND);
        _both(alice, _voteData(cand)); // cast 70
        // partial unstake to 10 via backdoor: tally unchanged (no min())
        _setStaked(alice, 10 ether);
        assertEq(refSide.reserve.effectiveTally(), 70 ether);
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(bob, _finalizeData()));
    }

    function test_unstake_restake_tally_unchanged() public {
        _setStaked(alice, 70 ether);
        _setStaked(bob, 30 ether);
        _proposeBoth(alice, cand, BOND);
        _both(alice, _voteData(cand));
        _setStaked(alice, 0);
        _setStaked(alice, 70 ether);
        assertEq(refSide.reserve.effectiveTally(), 70 ether);
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(bob, _finalizeData()));
    }

    function test_vote_lock_unstake_simulation() public {
        // lock enforcement is staking's job: MockStaking.unstake mirrors
        // the SeatStaking rule. setStaked bypasses it (backdoor).
        _setStaked(alice, 70 ether);
        _setStaked(bob, 30 ether);
        uint256 t0 = block.timestamp;
        _proposeBoth(alice, cand, BOND);
        _both(alice, _voteData(cand));
        assertEq(refSide.reserve.lockedWeight(alice), 70 ether);
        // any unstake fails: stake 70 - amount < locked 70 for amount > 0
        assertFalse(_tryUnstakeBoth(alice, 1));
        // headroom: stake more after voting (lock stays at voted 70)
        _setStaked(alice, 100 ether);
        // unstaking down to exactly lockedWeight succeeds
        assertFalse(_tryUnstakeBoth(alice, 30 ether + 1));
        assertTrue(_tryUnstakeBoth(alice, 30 ether));
        assertEq(refSide.staking.staked_(alice), 70 ether);
        // further unstake still locked until voteStart + 28d
        assertFalse(_tryUnstakeBoth(alice, 1));
        vm.warp(t0 + VOTE_W + FIN_W - 1);
        assertEq(refSide.reserve.lockedWeight(alice), 70 ether, "unlock-1 locked");
        assertFalse(_tryUnstakeBoth(alice, 1));
        // at exactly voteStart+28d the lock expires
        vm.warp(t0 + VOTE_W + FIN_W);
        assertEq(refSide.reserve.lockedWeight(alice), 0, "unlock free");
        assertTrue(_tryUnstakeBoth(alice, 70 ether));
    }

    function test_new_staker_after_propose_can_vote() public {
        _setStaked(alice, 100 ether);
        _proposeBoth(alice, cand, BOND);
        // carol stakes AFTER the proposal; weight counts, quorum is the
        // floor 53.55 (snapshot 100 -> pct 20 < floor)
        _setStaked(carol, 55 ether);
        assertTrue(_both(carol, _voteData(cand)));
        assertEq(refSide.reserve.tally(), 55 ether);
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(alice, _finalizeData()));
    }

    // =========================================================================
    // 6. Election rules
    // =========================================================================

    function test_propose_zero_candidate_reverts() public {
        _setStaked(alice, 100 ether);
        assertFalse(_proposeBoth(alice, address(0), BOND));
    }

    function test_propose_zero_bond_reverts() public {
        _setStaked(alice, 100 ether);
        assertFalse(_proposeBoth(alice, cand, 0));
        assertFalse(_proposeBoth(alice, cand, BOND - 1));
        assertTrue(_proposeBoth(alice, cand, BOND));
    }

    function test_propose_while_active() public {
        // quorum-met active election: cannot be displaced during the vote
        // window NOR the finalize window (a live quorum must be finalizable)
        _setupElection();
        _both(alice, _voteData(cand));
        _both(bob, _voteData(cand)); // tally 75 >= floor 53.55
        assertFalse(_proposeBoth(bob, cand2, BOND), "vote window");
        vm.warp(block.timestamp + VOTE_W + 1);
        assertFalse(_proposeBoth(bob, cand2, BOND), "quorum-met in finalize window");
        // settle crank also blocked while quorum-met in finalize window
        assertFalse(_both(bob, _settleData()));

        // sub-quorum active election: dead at vote-window end, displaceable
        // inside the finalize window — bond slashed in the same call, and
        // the displacement bond is the DOUBLED amount
        _deployBoth();
        _setStaked(alice, 40 ether);
        _setStaked(bob, 35 ether);
        _setStaked(carol, 25 ether);
        _proposeBoth(alice, cand, BOND);
        _both(alice, _voteData(cand)); // tally 40 < 53.55 floor
        vm.warp(block.timestamp + VOTE_W + 1);
        // the old bond is now insufficient: settle doubles it first
        assertFalse(_proposeBoth(bob, cand2, BOND), "doubled bond required");
        assertTrue(_proposeBoth(bob, cand2, 2 * BOND));
        // slashed: alice's bond went to the reserve ledger
        assertEq(refSide.reserve.failedElections(), 1);
        assertEq(refSide.reserve.totalReceived(), BOND);
        assertEq(refSide.reserve.bondRefunds(alice), 0);
        // new election live with doubled bond locked
        assertEq(refSide.reserve.candidate(), cand2);
        assertEq(refSide.reserve.bondAmount(), 2 * BOND);
        assertEq(refSide.reserve.proposer(), bob);
        assertEq(refSide.reserve.electionId(), 2);
    }

    function test_propose_after_expiry_election_increments() public {
        // quorum-met but never finalized: displaced only at 28d, bond
        // refundable (honest proposer), failedElections unchanged
        _setupElection();
        _both(alice, _voteData(cand));
        _both(bob, _voteData(cand));
        vm.warp(block.timestamp + VOTE_W + FIN_W);
        assertTrue(_proposeBoth(bob, cand2, BOND));
        assertEq(refSide.reserve.electionId(), 2);
        // quorum-met expiry: bond refundable, no escalation
        assertEq(refSide.reserve.failedElections(), 0);
        assertEq(refSide.reserve.bondRefunds(alice), BOND);
        assertEq(refSide.reserve.pendingRefundTotal(), BOND);
        assertEq(refSide.reserve.totalReceived(), 0, "no slash");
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
        _both(alice, _claimData());
        // replacement election can start immediately (candidate == 0 after close)
        assertTrue(_proposeBoth(alice, cand2, BOND));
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
    // 7. Release rules
    // =========================================================================

    function _setupActiveSuccessor() internal {
        _setupElection();
        _both(alice, _voteData(cand));
        _both(bob, _voteData(cand));
        vm.warp(block.timestamp + VOTE_W);
        _both(alice, _finalizeData());
        // claim the proposer bond so pending refunds don't skew surplus math
        _both(alice, _claimData());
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
        _proposeBoth(alice, address(candR), BOND);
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
        _proposeBoth(alice, address(inner), BOND);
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
    // 8. Bond mechanics (SR-3)
    // =========================================================================

    function test_bond_excess_refundable_during_active_election() public {
        _setStaked(alice, 100 ether);
        // overpay by 0.5 ether: excess instantly refundable, no event,
        // claimable even while the election is still active
        assertTrue(_proposeBoth(alice, cand, BOND + 0.5 ether));
        assertEq(refSide.reserve.bondAmount(), BOND);
        assertEq(refSide.reserve.bondRefunds(alice), 0.5 ether);
        assertEq(refSide.reserve.pendingRefundTotal(), 0.5 ether);
        assertTrue(_both(alice, _claimData()));
        assertEq(refSide.reserve.bondRefunds(alice), 0);
        assertEq(refSide.reserve.pendingRefundTotal(), 0);
        // the bond itself is still locked in the active election
        assertEq(refSide.reserve.bondAmount(), BOND);
        assertEq(refSide.reserve.candidate(), cand);
    }

    function test_bond_huge_excess_trunc128() public {
        // truncating cast: excess = uint128(msg.value - bond) truncates.
        // msg.value = bond + 2^128 + 5 -> excess credited is just 5 wei.
        // vm.deal takes a full uint256 so the deal itself is fine.
        _setStaked(alice, 100 ether);
        uint256 big = BOND + (uint256(1) << 128) + 5;
        assertTrue(_proposeBoth(alice, cand, big));
        assertEq(refSide.reserve.bondAmount(), BOND);
        assertEq(refSide.reserve.bondRefunds(alice), 5, "trunc128 excess");
        assertEq(refSide.reserve.pendingRefundTotal(), 5);
        // claim before finalize: avoids u128 overflow when the bond itself
        // becomes refundable on top of a near-2^128 balance
        assertTrue(_both(alice, _claimData()));
        assertEq(refSide.reserve.bondRefunds(alice), 0);
    }

    function test_bond_escalation_and_cap() public {
        // repeated sub-quorum elections: bond doubles per consecutive
        // failure, capped at 16x base (3.552 ether) from failedElections>=4
        _setStaked(alice, 100 ether);
        uint256[6] memory bonds = [
            uint256(0.222 ether), 0.444 ether, 0.888 ether,
            1.776 ether, 3.552 ether, 3.552 ether
        ];
        for (uint256 i = 0; i < 5; i++) {
            assertEq(refSide.reserve.failedElections(), i, "failed count");
            assertEq(refSide.reserve.currentBond(), bonds[i], "bond level");
            if (i > 0 && bonds[i - 1] < bonds[i]) {
                // the pre-failure bond amount is no longer enough
                assertFalse(_proposeBoth(alice, cand, bonds[i - 1]), "old bond accepted");
            }
            assertTrue(_proposeBoth(alice, cand, bonds[i]));
            // no votes: sub-quorum. expire at vote-window end and settle.
            vm.warp(block.timestamp + VOTE_W);
            assertTrue(_both(alice, _settleData()));
            assertEq(refSide.reserve.failedElections(), i + 1, "escalation");
            assertEq(refSide.reserve.currentBond(), bonds[i + 1], "doubled");
            assertEq(refSide.reserve.bondAmount(), 0, "bond settled");
            assertEq(refSide.reserve.candidate(), address(0));
        }
        // cap: 5 consecutive failures, bond still 16x
        assertEq(refSide.reserve.failedElections(), 5);
        assertEq(refSide.reserve.currentBond(), 3.552 ether, "cap 16x");
        // slashed bonds accumulated in the reserve ledger:
        // 0.222+0.444+0.888+1.776+3.552 = 6.882 ether
        assertEq(refSide.reserve.totalReceived(), 6.882 ether);
        // a finalized election resets the escalation
        assertTrue(_proposeBoth(alice, cand, 3.552 ether));
        _both(alice, _voteData(cand)); // 100 ether >> quorum
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(alice, _finalizeData()));
        assertEq(refSide.reserve.failedElections(), 0, "reset on finalize");
        assertEq(refSide.reserve.currentBond(), BOND, "back to base");
    }

    function test_auto_settle_on_propose_quorum_met_at_28d() public {
        // quorum-met unfinalized election: settles as REFUNDABLE when
        // displaced at 28d; failedElections unchanged; claimBond pays
        _setupElection();
        _both(alice, _voteData(cand));
        _both(bob, _voteData(cand)); // quorum met
        vm.warp(block.timestamp + VOTE_W + FIN_W);
        assertTrue(_proposeBoth(bob, cand2, BOND));
        assertEq(refSide.reserve.failedElections(), 0, "no escalation");
        assertEq(refSide.reserve.bondRefunds(alice), BOND);
        assertEq(refSide.reserve.totalReceived(), 0, "not slashed");
        // alice pulls her refunded bond
        assertTrue(_both(alice, _claimData()));
        assertEq(alice.balance, BOND, "refund paid");
    }

    // =========================================================================
    // 9. settleExpiredElection guards
    // =========================================================================

    function test_settle_no_election_reverts() public {
        assertFalse(_both(alice, _settleData()));
    }

    function test_settle_active_vote_window_reverts() public {
        _setupElection();
        assertFalse(_both(alice, _settleData()));
        vm.warp(block.timestamp + VOTE_W - 1);
        assertFalse(_both(alice, _settleData()));
    }

    function test_settle_quorum_met_in_finalize_window_reverts() public {
        _setupElection();
        _both(alice, _voteData(cand));
        _both(bob, _voteData(cand));
        vm.warp(block.timestamp + VOTE_W);
        // quorum met and finalize window open: settle is blocked until 28d
        assertFalse(_both(alice, _settleData()));
        vm.warp(block.timestamp + FIN_W - 1);
        assertFalse(_both(alice, _settleData()));
        // at 28d it cranks
        vm.warp(block.timestamp + 1);
        assertTrue(_both(alice, _settleData()));
        assertEq(refSide.reserve.bondRefunds(alice), BOND);
        assertEq(refSide.reserve.candidate(), address(0));
        assertEq(refSide.reserve.tally(), 0);
        assertEq(refSide.reserve.totalStakedSnapshot(), 0);
        // windowStartBalance is PRESERVED by settle (unlike finalize)
    }

    function test_settle_subquorum_at_vote_window_end() public {
        _setupElection();
        _both(alice, _voteData(cand)); // 40 < 53.55 floor
        vm.warp(block.timestamp + VOTE_W);
        assertTrue(_both(bob, _settleData()));
        // slashed: bond into the ledger, escalation incremented
        assertEq(refSide.reserve.totalReceived(), BOND);
        assertEq(refSide.reserve.failedElections(), 1);
        assertEq(refSide.reserve.bondAmount(), 0);
        assertEq(refSide.reserve.bondRefunds(alice), 0);
        // double-settle reverts (no election anymore)
        assertFalse(_both(bob, _settleData()));
    }

    // =========================================================================
    // 10. claimBond
    // =========================================================================

    function test_claim_no_refund_reverts() public {
        assertFalse(_both(alice, _claimData()));
    }

    function test_claim_double_reverts() public {
        _setStaked(alice, 100 ether);
        _proposeBoth(alice, cand, BOND + 0.5 ether);
        assertTrue(_both(alice, _claimData()));
        assertFalse(_both(alice, _claimData()));
    }

    function test_claim_reverting_receiver_then_success() public {
        // ETH-rejecting proposer blocks nothing: the refund sits in the
        // pull ledger until the receiver un-reverts
        BondPlayer player = new BondPlayer();
        _setStaked(alice, 100 ether);
        vm.deal(address(player), 2 * BOND);
        assertTrue(player.propose{value: BOND}(address(refSide.reserve), cand));
        assertTrue(player.propose{value: BOND}(address(huffSide.reserve), cand));
        // quorum-met expiry at 28d -> refundable in both reserves
        _both(alice, _voteData(cand));
        vm.warp(block.timestamp + VOTE_W + FIN_W);
        assertTrue(_both(bob, _settleData()));
        uint128 refundR = refSide.reserve.bondRefunds(address(player));
        uint128 refundH = huffSide.reserve.bondRefunds(address(player));
        assertEq(refundH, refundR);
        assertEq(refundR, BOND);
        // reverting receiver: claim fails on BOTH sides, refund intact
        player.setRevert(true);
        assertFalse(player.claim(address(refSide.reserve)));
        assertFalse(player.claim(address(huffSide.reserve)));
        assertEq(refSide.reserve.bondRefunds(address(player)), BOND);
        assertEq(huffSide.reserve.bondRefunds(address(player)), BOND);
        assertEq(refSide.reserve.pendingRefundTotal(), BOND);
        // un-revert: claim pays
        player.setRevert(false);
        assertTrue(player.claim(address(refSide.reserve)));
        assertTrue(player.claim(address(huffSide.reserve)));
        assertEq(refSide.reserve.bondRefunds(address(player)), 0);
        assertEq(huffSide.reserve.bondRefunds(address(player)), 0);
        assertEq(refSide.reserve.pendingRefundTotal(), 0);
        _assertSameState();
    }

    function test_claim_reentrancy_pays_once() public {
        // CEI: reentrant inner claimBond sees a zeroed refund and fails;
        // the outer call pays exactly once
        BondPlayer player = new BondPlayer();
        _setStaked(alice, 100 ether);
        vm.deal(address(player), 2 * BOND);
        assertTrue(player.propose{value: BOND}(address(refSide.reserve), cand));
        assertTrue(player.propose{value: BOND}(address(huffSide.reserve), cand));
        _both(alice, _voteData(cand));
        vm.warp(block.timestamp + VOTE_W + FIN_W);
        assertTrue(_both(bob, _settleData()));
        uint256 balBefore = address(player).balance;
        // ref side
        player.armReenter(address(refSide.reserve), _claimData());
        assertTrue(player.claim(address(refSide.reserve)));
        assertFalse(player.innerOk(), "inner claim must fail (CEI)");
        // huff side
        player.armReenter(address(huffSide.reserve), _claimData());
        assertTrue(player.claim(address(huffSide.reserve)));
        assertFalse(player.innerOk(), "inner claim must fail (CEI)");
        // paid exactly once per side
        assertEq(address(player).balance, balBefore + 2 * BOND, "paid once per side");
        assertEq(refSide.reserve.pendingRefundTotal(), 0);
        assertEq(huffSide.reserve.pendingRefundTotal(), 0);
        _assertSameState();
    }

    // =========================================================================
    // 11. Vote-lock merge semantics
    // =========================================================================

    function test_vote_lock_merge_max_amount_max_unlock() public {
        _setStaked(alice, 100 ether);
        uint256 t0 = block.timestamp;
        _proposeBoth(alice, cand, BOND);
        _both(alice, _voteData(cand)); // weight 100
        uint64 unlock1 = uint64(t0) + VOTE_W + FIN_W;
        assertEq(refSide.reserve.voteLock(alice), uint256(100 ether) | (uint256(unlock1) << 128));
        // finalize election 1 at 14d
        vm.warp(block.timestamp + VOTE_W);
        _both(alice, _finalizeData());
        _both(alice, _claimData());
        // election 2: alice's stake "moved" to 40 via the backdoor; she
        // votes 40 but the merge keeps amount = max(40, 100) = 100 and
        // extends the unlock to the new election's finalize window end
        _setStaked(alice, 40 ether);
        uint256 t1 = block.timestamp;
        _proposeBoth(alice, cand2, BOND);
        _both(alice, _voteData(cand2));
        uint64 unlock2 = uint64(t1) + VOTE_W + FIN_W;
        assertGt(unlock2, unlock1, "second unlock later");
        assertEq(
            refSide.reserve.voteLock(alice),
            uint256(100 ether) | (uint256(unlock2) << 128),
            "max amount, max unlock"
        );
        assertEq(refSide.reserve.lockedWeight(alice), 100 ether);
    }

    function test_vote_lock_reset_after_expiry() public {
        _setStaked(alice, 100 ether);
        uint256 t0 = block.timestamp;
        _proposeBoth(alice, cand, BOND);
        _both(alice, _voteData(cand));
        // let everything expire: past voteStart + 28d the old lock is dead
        vm.warp(t0 + VOTE_W + FIN_W);
        assertEq(refSide.reserve.lockedWeight(alice), 0);
        // settle the sub-quorum... actually quorum was met (100 snapshot,
        // tally 100): settle is the quorum-met refundable path at 28d
        assertTrue(_both(bob, _settleData()));
        // fresh election, small vote: amount resets to the small weight
        _setStaked(alice, 10 ether);
        uint256 t1 = block.timestamp;
        _proposeBoth(alice, cand2, BOND);
        _both(alice, _voteData(cand2));
        uint64 unlock = uint64(t1) + VOTE_W + FIN_W;
        assertEq(
            refSide.reserve.voteLock(alice),
            uint256(10 ether) | (uint256(unlock) << 128),
            "expired lock does not merge"
        );
        assertEq(refSide.reserve.lockedWeight(alice), 10 ether);
    }

    // =========================================================================
    // 12. Sweep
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

    function test_sweep_with_bond_and_pending_obligations() public {
        // active bond 0.222 + pending refund 1.0 (excess) are obligations,
        // not surplus: sweep moves only balance - ledger - bond - pending
        _setStaked(alice, 100 ether);
        _proposeBoth(alice, cand, BOND + 1 ether);
        // balance is 1.222 ether (bond+excess); obligations == balance
        // exactly -> no surplus despite ETH sitting in the reserve
        assertFalse(_both(alice, _sweepData()), "balance == obligations");
        // force 2 ether in: sweep moves exactly 2, obligations stay
        vm.deal(address(this), 2 ether);
        new Forcer{value: 2 ether}(address(refSide.reserve));
        vm.deal(address(this), 2 ether);
        new Forcer{value: 2 ether}(address(huffSide.reserve));
        assertTrue(_both(alice, _sweepData()));
        assertEq(refSide.feeRouter.receivedTotal(), 2 ether);
        assertEq(address(refSide.reserve).balance, BOND + 1 ether, "obligations remain");
        // and again: balance == obligations -> reverts
        assertFalse(_both(alice, _sweepData()));
    }

    // =========================================================================
    // 13. Hostile staking
    // =========================================================================

    function test_eoa_staking_reverts() public {
        _deployBothCustomStaking(eoaStaking);
        // extcodesize == 0 -> revert empty on all staking-touching paths
        assertFalse(_proposeBoth(alice, cand, BOND));
    }

    function test_eoa_staking_effective_tally_and_vote() public {
        // NOTE: an election cannot even be opened with EOA staking
        // (propose reads totalStaked), so there is no finalize-with-EOA
        // path to test — propose/vote coverage is all there is.
        _deployBothCustomStaking(eoaStaking);
        assertFalse(_proposeBoth(alice, cand, BOND));
    }

    function test_staking_revert_bubbles_data() public {
        _setStaked(alice, 100 ether);
        _setMode(1); // revert-with-data
        // BOND sent: the reference checks the bond BEFORE the totalStaked()
        // staking call — without value both sides correctly revert at the
        // bond gate and the bubble path is never exercised. With it, the
        // staking revert data bubbles verbatim on both sides.
        assertFalse(_bothBubbleData(alice, _proposeData(cand), BOND));
    }

    function test_staking_short_return_reverts() public {
        _setStaked(alice, 100 ether);
        _setMode(2);
        assertFalse(_proposeBoth(alice, cand, BOND));
    }

    function test_staking_dirty_high_return_reverts() public {
        _setStaked(alice, 100 ether);
        _setMode(3);
        assertFalse(_proposeBoth(alice, cand, BOND));
    }

    function test_staking_extralong_return_ok() public {
        _setStaked(alice, 100 ether);
        _setMode(4);
        assertTrue(_proposeBoth(alice, cand, BOND));
        assertEq(refSide.reserve.totalStakedSnapshot(), 100 ether);
        _setMode(0);
    }

    function test_hostile_staking_vote_paths() public {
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
        _setMode(0);
    }

    function test_hostile_staking_finalize_now_succeeds() public {
        // SR-4: effectiveTally/finalize make NO staking calls anymore —
        // hostile modes 1/2/3 cannot block or corrupt finalization
        for (uint256 mode = 1; mode <= 3; mode++) {
            _deployBoth();
            _setStaked(alice, 40 ether);
            _setStaked(bob, 35 ether);
            _setStaked(carol, 25 ether);
            _proposeBoth(alice, cand, BOND);
            _both(alice, _voteData(cand));
            _both(bob, _voteData(cand));
            vm.warp(block.timestamp + VOTE_W);
            _setMode(mode);
            // finalize SUCCEEDS under hostile staking (exact tally)
            assertTrue(_both(alice, _finalizeData()), "finalize under hostile mode");
            assertEq(refSide.reserve.successor(), cand);
            _setMode(0);
        }
    }

    // =========================================================================
    // 14. Malformed calldata
    // =========================================================================

    function test_unknown_selector_reverts() public {
        assertFalse(_both(alice, hex"deadbeef"));
    }

    function test_voters_selector_removed_reverts() public {
        // voters(uint256) 0xda58c7d9 is REMOVED: unknown selector now,
        // reverting like any other — with and without value
        assertFalse(_both(alice, abi.encodeWithSelector(0xda58c7d9, uint256(0))));
        assertFalse(_both(alice, abi.encodeWithSelector(0xda58c7d9, uint256(0)), 1));
        // trailing bytes don't help either
        assertFalse(_both(alice, abi.encodePacked(bytes4(0xda58c7d9), bytes32(uint256(0)), hex"ff")));
    }

    function test_short_calldata_reverts() public {
        assertFalse(_both(alice, hex"aa"));
        assertFalse(_both(alice, hex"aabb"));
        assertFalse(_both(alice, hex"aabbcc"));
    }

    function test_value_to_nonreceive_reverts() public {
        assertFalse(_both(alice, _sweepData(), 1));
        assertFalse(_both(alice, _releaseData(1), 1));
        assertFalse(_both(alice, _settleData(), 1));
        assertFalse(_both(alice, _claimData(), 1));
        assertFalse(_both(alice, _finalizeData(), 1));
        assertFalse(_both(alice, _voteData(cand), 1));
        assertFalse(_both(alice, abi.encodeWithSelector(0xb69ef8a8), 1)); // balance() view
        // value to unknown selector also reverts
        assertFalse(_both(alice, hex"deadbeef", 1));
        // value to 1-3 byte calldata reverts
        assertFalse(_both(alice, hex"aabbcc", 1));
    }

    function test_value_to_propose_ok() public {
        // propose is the ONLY value-accepting selector besides receive
        _setStaked(alice, 100 ether);
        assertTrue(_proposeBoth(alice, cand, BOND));
        // but a TRUNCATED propose with value still reverts
        bytes memory trunc36 = new bytes(35);
        for (uint256 i = 0; i < 35; i++) trunc36[i] = _proposeData(cand)[i];
        assertFalse(_both(alice, trunc36, BOND));
    }

    function test_exact_length_violations() public {
        // propose: trailing byte -> revert (state-changing exact length)
        assertFalse(_both(alice, abi.encodePacked(_proposeData(cand), hex"00"), BOND));
        // propose: truncated -> revert
        bytes memory trunc36 = new bytes(35);
        for (uint256 i = 0; i < 35; i++) trunc36[i] = _proposeData(cand)[i];
        assertFalse(_both(alice, trunc36, BOND));
        // finalize: trailing byte -> revert
        assertFalse(_both(alice, abi.encodePacked(_finalizeData(), hex"00")));
        // settle: trailing byte -> revert
        assertFalse(_both(alice, abi.encodePacked(_settleData(), hex"00")));
        // claim: trailing byte -> revert
        assertFalse(_both(alice, abi.encodePacked(_claimData(), hex"00")));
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
        assertFalse(_both(alice, abi.encodePacked(bytes4(0xb4426fac), dirtyArg), BOND));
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
        // dirty address in lockedWeight()
        assertFalse(_both(alice, abi.encodePacked(bytes4(0x9bdd0ba6), dirtyVoter)));
        // dirty address in bondRefunds()
        assertFalse(_both(alice, abi.encodePacked(bytes4(0x0c549b86), dirtyVoter)));
        // dirty address in voteLock()
        assertFalse(_both(alice, abi.encodePacked(bytes4(0x4e27e916), dirtyVoter)));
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
        // lockedWeight()/bondRefunds()/voteLock(): truncated revert, trailing ok
        bytes32 cleanAddr = bytes32(uint256(uint160(alice)));
        bytes4[3] memory sels = [bytes4(0x9bdd0ba6), bytes4(0x0c549b86), bytes4(0x4e27e916)];
        for (uint256 k = 0; k < 3; k++) {
            bytes memory full = abi.encodePacked(sels[k], cleanAddr);
            bytes memory trunc = new bytes(4 + 10);
            for (uint256 i = 0; i < trunc.length; i++) trunc[i] = full[i];
            assertFalse(_both(alice, trunc), "truncated view reverts");
            assertTrue(_both(alice, abi.encodePacked(full, hex"ff")), "trailing ok");
        }
    }

    // =========================================================================
    // 15. Fuzz
    // =========================================================================

    function testFuzz_election(
        uint96[4] memory stakes,
        uint8 voteMask,
        uint8 unstakeMask
    ) public {
        address[4] memory vts = [alice, bob, carol, dave];
        uint128 total;
        for (uint256 i = 0; i < 4; i++) {
            // scaled to cross the 53.55 floor
            uint128 s = uint128(uint256(stakes[i]) % 80 ether);
            _setStaked(vts[i], s);
        }
        // snapshot must be nonzero for propose to succeed
        for (uint256 i = 0; i < 4; i++) {
            total += refSide.staking.staked_(vts[i]);
        }
        uint256 bond = refSide.reserve.currentBond();
        bool proposeOk = _both(alice, _proposeData(cand), bond);
        assertEq(proposeOk, total > 0, "propose success mismatch vs totalStaked");
        if (!proposeOk) return;
        for (uint256 i = 0; i < 4; i++) {
            if (voteMask & (1 << i) != 0) {
                _both(vts[i], _voteData(cand));
            }
        }
        // random unstakes after voting (backdoor; tally stays exact)
        for (uint256 i = 0; i < 4; i++) {
            if (unstakeMask & (1 << i) != 0) {
                _setStaked(vts[i], uint128(uint256(stakes[i]) % 7 ether));
            }
        }
        vm.warp(block.timestamp + VOTE_W);
        // branch on exact tally vs quorum: finalize or settle+claim
        uint256 tallyNow = refSide.reserve.tally();
        uint256 quorum = refSide.reserve.quorumRequired();
        if (tallyNow >= quorum) {
            assertTrue(_both(alice, _finalizeData()), "quorum must finalize");
        } else {
            assertFalse(_both(alice, _finalizeData()), "sub-quorum must not finalize");
            assertTrue(_both(alice, _settleData()), "sub-quorum settles at 14d");
        }
        // claim attempt either way (refund exists only on the honest paths)
        _both(alice, _claimData());
    }

    function testFuzz_sequence(uint256 seed) public {
        address[4] memory actors = [alice, bob, carol, dave];
        uint256 rng = seed;
        for (uint256 step = 0; step < 14; step++) {
            rng = uint256(keccak256(abi.encode(rng)));
            uint256 op = rng % 10;
            address actor = actors[rng % 4];
            if (op == 0) {
                // fund 0..10 ether
                _both(actor, "", rng % 10 ether);
            } else if (op == 1) {
                // propose with values around the bond: 0 / bond-1 / bond /
                // bond+excess
                uint256 bond = refSide.reserve.currentBond();
                uint256 choice = (rng >> 8) % 4;
                uint256 v;
                if (choice == 0) v = 0;
                else if (choice == 1) v = bond - 1;
                else if (choice == 2) v = bond;
                else v = bond + (rng % 1 ether);
                _both(actor, _proposeData((rng % 2 == 0) ? cand : cand2), v);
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
            } else if (op == 7) {
                // set stake 0..80 ether (crosses the quorum floor)
                _setStaked(actor, uint128(rng % 80 ether));
            } else if (op == 8) {
                _both(actor, _settleData());
            } else {
                _both(actor, _claimData());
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
