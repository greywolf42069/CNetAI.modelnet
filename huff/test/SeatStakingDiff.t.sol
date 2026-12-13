// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

// Differential tests: Huff SeatStaking (creation bytecode read from
// SeatStaking.creation.bin, compiled by pinned hnc — see input/README.md)
// vs Solidity reference ref/reference/SeatStaking.sol (hardened 5877b5f).
// Same inputs -> same success/failure, same returndata on success, same
// logs (topics+data), same balances / raw slot state.
// Known intentional divergence: revert DATA (reference has reason strings
// and overflow panics, Huff reverts empty) EXCEPT bubbled callee revert
// data, which must match verbatim. Success/failure, returndata, logs,
// balances and slots must match.
// Per-side mocks have DISTINCT addresses (shared-EOA double-pay bug class).
// Log comparison normalizes per-side token/staking/router addresses in
// topics AND emitter before comparing (BountyReserve lesson).
//
// HARDENED 2026-12-13 surface covered here:
//  - 4-arg constructor (token, router, minStake, bountyReserve), 128-byte
//    trailer, clean-160 nonzero addresses, exact 0.1e18 minStake, value
//    to constructor reverts.
//  - SR-1 vote-lock: unstake consults bountyReserve.lockedWeight BEFORE
//    settle; hostile reserve matrix (bubble verbatim / short return /
//    64B extra ignored / locked > 2^128 / EOA reserve).
//  - SR-5 drip pause: empty-elapsed periodFinish shift in settle.
//  - slot 0x06 sweep ledger + sweepSurplus (exact 4-byte calldata,
//    non-payable, failure reverts empty discarding returndata,
//    SurplusSwept emitted after the call).
//  - Huff+Huff circular nonce-map integration with BountyReserve.

import "forge-std/Test.sol";
import "ref/reference/SeatStaking.sol";

interface IStakingMin {
    function seatToken() external view returns (address);
    function feeRouter() external view returns (address);
    function bountyReserve() external view returns (address);
    function MIN_STAKE() external view returns (uint256);
    function minStake() external view returns (uint256);
    function DRIP_DURATION() external view returns (uint64);
    function totalStaked() external view returns (uint128);
    function rewardPerTokenStored() external view returns (uint256);
    function periodFinish() external view returns (uint64);
    function rewardRate() external view returns (uint128);
    function lastUpdateTime() external view returns (uint64);
    function totalNotified() external view returns (uint128);
    function totalClaimed() external view returns (uint128);
    function staked(address) external view returns (uint128);
    function userRPT(address) external view returns (uint256);
    function rewards(address) external view returns (uint128);
    function rewardPerToken() external view returns (uint256);
    function earned(address) external view returns (uint256);
    function stake(uint256) external;
    function unstake(uint256) external;
    function claim() external;
    function notifyReward() external payable;
    function sweepSurplus() external;
}

interface IBountyReserveMin {
    function successor() external view returns (address);
    function candidate() external view returns (address);
    function voteStart() external view returns (uint64);
    function tally() external view returns (uint128);
    function electionId() external view returns (uint64);
    function seatStaking() external view returns (address);
    function feeRouter() external view returns (address);
    function proposer() external view returns (address);
    function bondAmount() external view returns (uint128);
    function failedElections() external view returns (uint64);
    function lockedWeight(address) external view returns (uint256);
    function quorumRequired() external view returns (uint256);
    function currentBond() external view returns (uint256);
    function voteLock(address) external view returns (uint256);
    function proposeSuccessor(address) external payable;
    function voteSuccessor(address) external;
    function finalizeSuccessor() external;
}

/// @dev Plain well-behaved ERC-20 mock (no hooks, exact ERC20 semantics).
contract MockToken {
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        require(balanceOf[msg.sender] >= amount, "bal");
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        return true;
    }

    function approve(address sp, uint256 amount) external returns (bool) {
        allowance[msg.sender][sp] = amount;
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        require(allowance[from][msg.sender] >= amount, "allow");
        require(balanceOf[from] >= amount, "bal");
        allowance[from][msg.sender] -= amount;
        balanceOf[from] -= amount;
        balanceOf[to] += amount;
        return true;
    }
}

/// @dev Hostile token with pathological transfer/transferFrom/balanceOf modes.
/// mode: 0 well-behaved | 1 transferFrom/transfer false | 2 dirty bool 2
/// 3 short return (16B) | 4 revert-with-data | 5 no-move true
/// 6 balance-increase on transfer (custody underflow)
/// 7 balanceOf reverts with data | 8 balanceOf short return
contract HostileToken {
    uint256 public mode;
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    constructor(uint256 m) {
        mode = m;
    }

    function setMode(uint256 m) external {
        mode = m;
    }

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function approve(address sp, uint256 amount) external returns (bool) {
        allowance[msg.sender][sp] = amount;
        return true;
    }

    function _dirtyOrShort(uint256 m) internal pure returns (bool hit) {
        if (m == 2) {
            assembly {
                mstore(0, 2)
                return(0, 32)
            }
        }
        if (m == 3) {
            assembly {
                mstore(0, 1)
                return(0, 16)
            }
        }
        return false;
    }

    function _maybeRevert(uint256 m) internal pure {
        if (m == 4) {
            assembly {
                mstore(0, 0xdeadbeef00000000000000000000000000000000000000000000000000000000)
                revert(0, 32)
            }
        }
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        uint256 m = mode;
        _maybeRevert(m);
        if (_dirtyOrShort(m)) return true; // unreachable when assembly returns
        if (m == 1) return false;
        if (m == 5) return true; // no-move
        if (m == 6) {
            balanceOf[msg.sender] += amount; // balance INCREASES
            return true;
        }
        require(balanceOf[msg.sender] >= amount, "bal");
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        uint256 m = mode;
        _maybeRevert(m);
        if (_dirtyOrShort(m)) return true;
        if (m == 1) return false;
        if (m == 5) return true;
        require(allowance[from][msg.sender] >= amount, "allow");
        require(balanceOf[from] >= amount, "bal");
        allowance[from][msg.sender] -= amount;
        balanceOf[from] -= amount;
        balanceOf[to] += amount;
        return true;
    }

    function balanceOf2(address who) external view returns (uint256) {
        return balanceOf[who];
    }

    fallback() external {
        // balanceOf(address) 0x70a08231: hostile variants by mode
        if (msg.sig == 0x70a08231) {
            uint256 m = mode;
            if (m == 7) {
                assembly {
                    mstore(0, 0xdeadbeef00000000000000000000000000000000000000000000000000000000)
                    revert(0, 32)
                }
            }
            if (m == 8) {
                assembly {
                    mstore(0, 1)
                    return(0, 16)
                }
            }
            (address who) = abi.decode(msg.data[4:], (address));
            uint256 b = balanceOf[who];
            assembly {
                mstore(0, b)
                return(0, 32)
            }
        }
        revert("nope");
    }
}

/// @dev Per-side vote-lock oracle mock mirroring BountyReserve.lockedWeight
///      high-level semantics: returns 0 at/after unlock time. Hostile modes:
///      mode 0 normal | 1 revert-with-data | 2 short return (16B) |
///      3 extra returndata (64B: word0 valid weight, word1 garbage — the
///      bounded one-word copy must ignore the extra).
contract MockBountyReserve {
    uint256 public mode;
    uint256 public lockedAmt;
    uint64 public unlockAt;

    function setMode(uint256 m) external {
        mode = m;
    }

    function setLocked(uint256 amt, uint64 unlock) external {
        lockedAmt = amt;
        unlockAt = unlock;
    }

    fallback() external {
        // lockedWeight(address) 0x9bdd0ba6 only; anything else reverts empty
        if (bytes4(msg.data) != bytes4(0x9bdd0ba6)) {
            assembly {
                revert(0, 0)
            }
        }
        uint256 m = mode;
        if (m == 1) {
            assembly {
                mstore(0, 0xdeadbeef00000000000000000000000000000000000000000000000000000000)
                revert(0, 32)
            }
        }
        if (m == 2) {
            assembly {
                mstore(0, 1)
                return(0, 16)
            }
        }
        uint256 w = block.timestamp >= uint256(unlockAt) ? 0 : lockedAmt;
        if (m == 3) {
            assembly {
                mstore(0, w)
                mstore(32, 0xffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff)
                return(0, 64)
            }
        }
        assembly {
            mstore(0, w)
            return(0, 32)
        }
    }
}

/// @dev Claim-receiver / sweep-target that reverts on plain ETH (no receive).
contract RevertingReceiver {
    // no receive/fallback payable — plain ETH send reverts
}

/// @dev FeeRouter mock whose receive() reenters sweepSurplus. The inner
///      sweep must fail (balance already reduced to obligations mid-call)
///      and the revert must be swallowed so the outer sweep succeeds once.
contract ReentrantSweepRouter {
    IStakingMin public staking;
    bool public innerReverted;
    uint256 public entries;

    function setStaking(IStakingMin s) external {
        staking = s;
    }

    receive() external payable {
        entries += 1;
        (bool ok,) = address(staking).call(abi.encodeWithSignature("sweepSurplus()"));
        if (!ok) innerReverted = true;
    }
}

contract SeatStakingDiffTest is Test {
    uint256 internal constant MIN_STAKE = 0.1e18;
    uint64 internal constant DRIP = 2592000;
    bytes32 internal constant SURPLUS_SWEPT_TOPIC =
        bytes32(0x130c3c7016d3de04cc3b470a5035d0a485a4529fbc747ec705b2806468d39486);

    struct Side {
        IStakingMin staking;
        MockToken token;
        address router;
        MockBountyReserve reserve;
    }

    Side internal refSide;
    Side internal huffSide;

    // extra per-side addresses that must normalize like the primary sides
    // in log comparison (fresh pairs deployed by _deployPairWithRouters
    // inside individual tests — e.g. reverting/reentrant routers — emit
    // from THEIR staking/router contracts, not the setUp pair).
    mapping(address => bool) internal normExtraStaking;
    mapping(address => bool) internal normExtraRouter;

    // canonical sentinels both sides normalize to (address(uint160) form)
    address internal constant NORM_TOKEN = address(uint160(0xaa001));
    address internal constant NORM_VEST = address(uint160(0xaa002));
    address internal constant NORM_ROUTER = address(uint160(0xaa003));

    event Staked(address indexed who, uint256 amount);
    event Unstaked(address indexed who, uint256 amount);
    event Claimed(address indexed who, uint256 amount);
    event RewardNotified(uint256 value, uint128 rate);
    event SurplusSwept(uint256 amount);

    function setUp() public {
        refSide.router = makeAddr("refRouter");
        huffSide.router = makeAddr("huffRouter");
        refSide.token = new MockToken();
        huffSide.token = new MockToken();
        refSide.reserve = new MockBountyReserve();
        huffSide.reserve = new MockBountyReserve();
        refSide.staking = IStakingMin(address(
            new SeatStaking(
                address(refSide.token), refSide.router, MIN_STAKE, address(refSide.reserve)
            )
        ));
        huffSide.staking =
            _deployHuff(address(huffSide.token), huffSide.router, MIN_STAKE, address(huffSide.reserve));
    }

    // ------------------------------------------------------------------
    // Huff deployment from artifact
    // ------------------------------------------------------------------
    function _creationCode() internal view returns (bytes memory) {
        string memory hexStr = vm.readFile("SeatStaking.creation.bin");
        return _parseHex(hexStr);
    }

    function _runtimeTemplate() internal view returns (bytes memory) {
        string memory hexStr = vm.readFile("SeatStaking.runtime.bin");
        return _parseHex(hexStr);
    }

    function _bountyCreationCode() internal view returns (bytes memory) {
        string memory hexStr = vm.readFile("BountyReserve.creation.bin");
        return _parseHex(hexStr);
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

    function _deployHuffRaw(bytes memory rawArgs) internal returns (address deployed) {
        bytes memory init = abi.encodePacked(_creationCode(), rawArgs);
        assembly {
            deployed := create(0, add(init, 0x20), mload(init))
        }
    }

    /// @dev Deploy Huff staking with raw 128-byte ctor words (allows dirty
    ///      high bits / wrong lengths in the words).
    function _deployHuffCtorWords(bytes32 w0, bytes32 w1, bytes32 w2, bytes32 w3)
        internal
        returns (address deployed)
    {
        bytes memory init = abi.encodePacked(_creationCode(), w0, w1, w2, w3);
        assembly {
            deployed := create(0, add(init, 0x20), mload(init))
        }
    }

    /// @dev Deploy Huff staking funding the constructor with `value` wei.
    function _deployHuffWithValue(bytes memory rawArgs, uint256 value) internal returns (address deployed) {
        bytes memory init = abi.encodePacked(_creationCode(), rawArgs);
        assembly {
            deployed := create(value, add(init, 0x20), mload(init))
        }
    }

    function _deployHuff(address tok, address rtr, uint256 mn, address rsv) internal returns (IStakingMin) {
        address d = _deployHuffRaw(abi.encode(tok, rtr, mn, rsv));
        require(d != address(0), "huff deploy failed");
        return IStakingMin(d);
    }

    // ------------------------------------------------------------------
    // log comparison with per-side normalization (topics AND emitter)
    // ------------------------------------------------------------------
    function _normAddrWord(bytes32 w, bool isRef) internal view returns (bytes32) {
        address a = address(uint160(uint256(w)));
        if (a == address(refSide.token) || a == address(huffSide.token)) {
            return bytes32(uint256(uint160(NORM_TOKEN)));
        }
        if (a == address(refSide.staking) || a == address(huffSide.staking) || normExtraStaking[a]) {
            return bytes32(uint256(uint160(NORM_VEST)));
        }
        if (a == refSide.router || a == huffSide.router || normExtraRouter[a]) {
            return bytes32(uint256(uint160(NORM_ROUTER)));
        }
        return w;
    }

    function _assertLogsEq(Vm.Log[] memory logsR, Vm.Log[] memory logsH) internal view {
        assertEq(logsR.length, logsH.length, "log count mismatch");
        for (uint256 i = 0; i < logsR.length; i++) {
            assertEq(logsR[i].topics.length, logsH[i].topics.length, "topic count");
            for (uint256 j = 0; j < logsR[i].topics.length; j++) {
                bytes32 tR = logsR[i].topics[j];
                bytes32 tH = logsH[i].topics[j];
                if (j > 0) {
                    // indexed params may embed per-side addresses
                    tR = _normAddrWord(tR, true);
                    tH = _normAddrWord(tH, false);
                }
                assertEq(tR, tH, "topic mismatch");
            }
            assertEq(logsR[i].data, logsH[i].data, "log data mismatch");
            bytes32 eR = _normAddrWord(bytes32(uint256(uint160(logsR[i].emitter))), true);
            bytes32 eH = _normAddrWord(bytes32(uint256(uint160(logsH[i].emitter))), false);
            assertEq(eR, eH, "emitter mismatch");
        }
    }

    // ------------------------------------------------------------------
    // helpers: run the same call on both sides, compare outcomes
    // ------------------------------------------------------------------
    function _bothView(bytes memory data) internal returns (bytes memory rR, bytes memory rH) {
        (bool okR, bytes memory rr) = address(refSide.staking).staticcall(data);
        (bool okH, bytes memory rh) = address(huffSide.staking).staticcall(data);
        assertEq(okR, okH, "view success mismatch");
        if (okR) assertEq(rr, rh, "view returndata mismatch");
        return (rr, rh);
    }

    function _bothCall(address sender, bytes memory data, uint256 value)
        internal
        returns (bool okR, bool okH)
    {
        vm.deal(sender, address(sender).balance + value + 1 ether);
        vm.prank(sender);
        (okR,) = address(refSide.staking).call{value: value}(data);
        vm.prank(sender);
        (okH,) = address(huffSide.staking).call{value: value}(data);
        assertEq(okR, okH, "success mismatch");
    }

    function _bothCallLogs(address sender, bytes memory data, uint256 value)
        internal
        returns (bool okR, bool okH)
    {
        vm.deal(sender, address(sender).balance + value + 1 ether);
        vm.recordLogs();
        vm.prank(sender);
        (okR,) = address(refSide.staking).call{value: value}(data);
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        vm.recordLogs();
        vm.prank(sender);
        (okH,) = address(huffSide.staking).call{value: value}(data);
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        assertEq(okR, okH, "success mismatch");
        _assertLogsEq(logsR, logsH);
    }

    function _assertStateEq() internal {
        assertEq(
            uint256(refSide.staking.totalStaked()),
            uint256(huffSide.staking.totalStaked()),
            "totalStaked"
        );
        assertEq(refSide.staking.rewardPerTokenStored(), huffSide.staking.rewardPerTokenStored(), "rptStored");
        assertEq(uint256(refSide.staking.periodFinish()), uint256(huffSide.staking.periodFinish()), "pf");
        assertEq(uint256(refSide.staking.rewardRate()), uint256(huffSide.staking.rewardRate()), "rate");
        assertEq(
            uint256(refSide.staking.lastUpdateTime()),
            uint256(huffSide.staking.lastUpdateTime()),
            "lut"
        );
        assertEq(
            uint256(refSide.staking.totalNotified()),
            uint256(huffSide.staking.totalNotified()),
            "totalNotified"
        );
        assertEq(
            uint256(refSide.staking.totalClaimed()),
            uint256(huffSide.staking.totalClaimed()),
            "totalClaimed"
        );
        assertEq(refSide.staking.rewardPerToken(), huffSide.staking.rewardPerToken(), "rpt view");
    }

    function _assertUserEq(address ru, address hu) internal {
        assertEq(
            uint256(refSide.staking.staked(ru)), uint256(huffSide.staking.staked(hu)), "staked"
        );
        assertEq(refSide.staking.userRPT(ru), huffSide.staking.userRPT(hu), "userRPT");
        assertEq(
            uint256(refSide.staking.rewards(ru)), uint256(huffSide.staking.rewards(hu)), "rewards"
        );
    }

    function _fundUserBoth(address ru, address hu, uint256 amount) internal {
        refSide.token.mint(ru, amount);
        huffSide.token.mint(hu, amount);
        vm.prank(ru);
        refSide.token.approve(address(refSide.staking), type(uint256).max);
        vm.prank(hu);
        huffSide.token.approve(address(huffSide.staking), type(uint256).max);
    }

    /// @dev Same-user stake on both sides (same address => log comparison
    ///      valid across sides).
    function _stakeBothSame(address u, uint256 amt) internal {
        vm.prank(u);
        refSide.staking.stake(amt);
        vm.prank(u);
        huffSide.staking.stake(amt);
    }

    function _fundNotify(uint256 v) internal {
        vm.deal(refSide.router, v + 1 ether);
        vm.deal(huffSide.router, v + 1 ether);
    }

    function _notifyBoth(uint256 v) internal returns (bool okR, bool okH) {
        _fundNotify(v);
        vm.recordLogs();
        vm.prank(refSide.router);
        (okR,) = address(refSide.staking).call{value: v}(abi.encodeWithSignature("notifyReward()"));
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        vm.recordLogs();
        vm.prank(huffSide.router);
        (okH,) = address(huffSide.staking).call{value: v}(abi.encodeWithSignature("notifyReward()"));
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        assertEq(okR, okH, "notify success mismatch");
        _assertLogsEq(logsR, logsH);
    }

    // ==================================================================
    // Constructor matrix
    // ==================================================================
    function test_ctor_valid() public {
        assertEq(huffSide.staking.minStake(), MIN_STAKE);
        assertEq(huffSide.staking.MIN_STAKE(), MIN_STAKE);
        assertEq(uint256(huffSide.staking.DRIP_DURATION()), uint256(DRIP));
        assertEq(huffSide.staking.seatToken(), address(huffSide.token));
        assertEq(huffSide.staking.feeRouter(), huffSide.router);
        assertEq(uint256(huffSide.staking.totalStaked()), 0);
        // bountyReserve getter, each side pointing at its own reserve
        assertEq(huffSide.staking.bountyReserve(), address(huffSide.reserve), "huff reserve getter");
        assertEq(refSide.staking.bountyReserve(), address(refSide.reserve), "ref reserve getter");
        // deployed code = runtime template ++ args128
        bytes memory dep = address(huffSide.staking).code;
        bytes memory rt = _runtimeTemplate();
        assertEq(dep.length, rt.length + 128, "deployed len = template + 128");
        for (uint256 i = 0; i < rt.length; i++) {
            assertEq(uint256(uint8(dep[i])), uint256(uint8(rt[i])), "template prefix byte");
        }
        // exact trailer bytes: word0 token | word1 router | word2 minStake | word3 reserve
        bytes memory want = abi.encode(
            address(huffSide.token), huffSide.router, MIN_STAKE, address(huffSide.reserve)
        );
        assertEq(want.length, 128, "abi encode len sanity");
        for (uint256 i = 0; i < 128; i++) {
            assertEq(uint256(uint8(dep[rt.length + i])), uint256(uint8(want[i])), "trailer byte mismatch");
        }
    }

    function test_ctor_minStake_exact_equality() public {
        address tok = address(huffSide.token);
        address rtr = huffSide.router;
        address rsv = address(huffSide.reserve);
        // off by one reverts (Huff side)
        assertEq(_deployHuffRaw(abi.encode(tok, rtr, MIN_STAKE + 1, rsv)), address(0), "mn+1");
        assertEq(_deployHuffRaw(abi.encode(tok, rtr, MIN_STAKE - 1, rsv)), address(0), "mn-1");
        assertEq(_deployHuffRaw(abi.encode(tok, rtr, 1e18, rsv)), address(0), "1e18 placeholder");
        assertEq(_deployHuffRaw(abi.encode(tok, rtr, 0, rsv)), address(0), "zero");
        // reference rejects too
        vm.expectRevert();
        new SeatStaking(tok, rtr, MIN_STAKE + 1, rsv);
        vm.expectRevert();
        new SeatStaking(tok, rtr, MIN_STAKE - 1, rsv);
    }

    function test_ctor_zero_each_arg() public {
        address tok = address(huffSide.token);
        address rtr = huffSide.router;
        address rsv = address(huffSide.reserve);
        // zero seatToken / router / reserve, Huff side
        assertEq(_deployHuffRaw(abi.encode(address(0), rtr, MIN_STAKE, rsv)), address(0), "zero token");
        assertEq(_deployHuffRaw(abi.encode(tok, address(0), MIN_STAKE, rsv)), address(0), "zero router");
        assertEq(_deployHuffRaw(abi.encode(tok, rtr, MIN_STAKE, address(0))), address(0), "zero reserve");
        // reference rejects each as well
        vm.expectRevert();
        new SeatStaking(address(0), rtr, MIN_STAKE, rsv);
        vm.expectRevert();
        new SeatStaking(tok, address(0), MIN_STAKE, rsv);
        vm.expectRevert();
        new SeatStaking(tok, rtr, MIN_STAKE, address(0));
    }

    function test_ctor_dirty_high_bits_each_address() public {
        uint256 dirtyBit = uint256(1) << 255;
        bytes32 tokW = bytes32(uint256(uint160(address(huffSide.token))));
        bytes32 rtrW = bytes32(uint256(uint160(huffSide.router)));
        bytes32 mnW = bytes32(MIN_STAKE);
        bytes32 rsvW = bytes32(uint256(uint160(address(huffSide.reserve))));
        // dirty token high bits
        assertEq(
            _deployHuffCtorWords(bytes32(uint256(tokW) | dirtyBit), rtrW, mnW, rsvW),
            address(0),
            "dirty token"
        );
        // dirty router high bits
        assertEq(
            _deployHuffCtorWords(tokW, bytes32(uint256(rtrW) | dirtyBit), mnW, rsvW),
            address(0),
            "dirty router"
        );
        // dirty reserve high bits
        assertEq(
            _deployHuffCtorWords(tokW, rtrW, mnW, bytes32(uint256(rsvW) | dirtyBit)),
            address(0),
            "dirty reserve"
        );
        // sanity: clean words deploy fine
        assertTrue(_deployHuffCtorWords(tokW, rtrW, mnW, rsvW) != address(0), "clean deploys");
    }

    function test_ctor_callvalue_reverts() public {
        // Huff side: funded create with value must fail (return address(0))
        vm.deal(address(this), 2 ether);
        bytes memory args = abi.encode(
            address(huffSide.token), huffSide.router, MIN_STAKE, address(huffSide.reserve)
        );
        assertEq(_deployHuffWithValue(args, 1 ether), address(0), "huff ctor accepted value");
        // control: zero-value deploy of the same init succeeds
        assertTrue(_deployHuffRaw(args) != address(0), "zero-value control deploys");
        // reference side: ctor with value reverts too. The reference ctor is
        // NOT payable, so `new ...{value}` is a compile error; deploy the
        // reference creation bytecode with a funded low-level create instead
        // (same deployer-vs-constructor callvalue rule either way).
        bytes memory rinit = abi.encodePacked(
            type(SeatStaking).creationCode,
            abi.encode(address(refSide.token), refSide.router, MIN_STAKE, address(refSide.reserve))
        );
        address rdep;
        assembly {
            rdep := create(1000000000000000000, add(rinit, 0x20), mload(rinit))
        }
        assertEq(rdep, address(0), "reference ctor accepted value");
        // control: zero-value reference deploy succeeds
        assembly {
            rdep := create(0, add(rinit, 0x20), mload(rinit))
        }
        assertTrue(rdep != address(0), "reference zero-value control deploys");
    }

    // ==================================================================
    // Dispatcher / receive rules
    // ==================================================================
    function test_empty_calldata_reverts() public {
        vm.deal(address(this), 2 ether);
        (bool okR,) = address(refSide.staking).call{value: 1 ether}("");
        (bool okH,) = address(huffSide.staking).call{value: 1 ether}("");
        assertFalse(okR, "ref plain eth reverts");
        assertFalse(okH, "huff plain eth reverts");
        (okR,) = address(refSide.staking).call("");
        (okH,) = address(huffSide.staking).call("");
        assertFalse(okR);
        assertFalse(okH);
    }

    function test_short_calldata_reverts() public {
        for (uint256 len = 1; len <= 3; len++) {
            bytes memory cd = new bytes(len);
            cd[0] = 0x38;
            (bool okR,) = address(refSide.staking).call(cd);
            (bool okH,) = address(huffSide.staking).call(cd);
            assertFalse(okR, "ref 1-3B");
            assertFalse(okH, "huff 1-3B");
        }
    }

    function test_unknown_selector_reverts() public {
        (bool okR,) = address(refSide.staking).call(hex"deadbeef");
        (bool okH,) = address(huffSide.staking).call(hex"deadbeef");
        assertFalse(okR);
        assertFalse(okH);
    }

    function test_value_to_nonpayable_reverts() public {
        // stake with value
        (bool okR,) = address(refSide.staking).call{value: 1}(
            abi.encodeWithSignature("stake(uint256)", MIN_STAKE)
        );
        (bool okH,) = address(huffSide.staking).call{value: 1}(
            abi.encodeWithSignature("stake(uint256)", MIN_STAKE)
        );
        assertFalse(okR);
        assertFalse(okH);
        // claim with value
        (okR,) = address(refSide.staking).call{value: 1}(abi.encodeWithSignature("claim()"));
        (okH,) = address(huffSide.staking).call{value: 1}(abi.encodeWithSignature("claim()"));
        assertFalse(okR);
        assertFalse(okH);
        // sweepSurplus with value
        (okR,) = address(refSide.staking).call{value: 1}(abi.encodeWithSignature("sweepSurplus()"));
        (okH,) = address(huffSide.staking).call{value: 1}(abi.encodeWithSignature("sweepSurplus()"));
        assertFalse(okR, "ref sweep value reverts");
        assertFalse(okH, "huff sweep value reverts");
        // view with value
        (okR,) = address(refSide.staking).call{value: 1}(abi.encodeWithSignature("totalStaked()"));
        (okH,) = address(huffSide.staking).call{value: 1}(abi.encodeWithSignature("totalStaked()"));
        assertFalse(okR);
        assertFalse(okH);
    }

    function test_notify_value_allowed() public {
        // notifyReward is the only payable fn: exact 4-byte calldata, value ok
        (bool okR, bool okH) = _notifyBoth(30 ether);
        assertTrue(okR && okH, "notify with value succeeds");
        _assertStateEq();
    }

    // ==================================================================
    // Stake/unstake basics
    // ==================================================================
    function test_stake_below_min_reverts() public {
        address ru = makeAddr("ru1");
        address hu = makeAddr("hu1");
        _fundUserBoth(ru, hu, 1 ether);
        (bool okR, bool okH) = _bothCall(ru, abi.encodeWithSignature("stake(uint256)", MIN_STAKE - 1), 0);
        assertFalse(okR);
        assertFalse(okH);
    }

    function test_stake_exactly_min() public {
        address ru = makeAddr("ru2");
        address hu = makeAddr("hu2");
        _fundUserBoth(ru, hu, 1 ether);
        vm.prank(ru);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("stake(uint256)", MIN_STAKE));
        vm.prank(hu);
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("stake(uint256)", MIN_STAKE));
        // NOTE: senders differ per side (distinct addrs) — success must match
        assertEq(okR, okH, "stake success mismatch");
        assertTrue(okR, "stake exactly min succeeds");
        assertEq(uint256(refSide.staking.totalStaked()), uint256(huffSide.staking.totalStaked()));
        _assertUserEq(ru, hu);
    }

    function test_stake_u128max_plus_one_reverts() public {
        address ru = makeAddr("ru3");
        address hu = makeAddr("hu3");
        _fundUserBoth(ru, hu, 1e18 * 1e18);
        uint256 big = uint256(type(uint128).max) + 1;
        vm.prank(ru);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("stake(uint256)", big));
        vm.prank(hu);
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("stake(uint256)", big));
        assertFalse(okR, "ref big reverts");
        assertFalse(okH, "huff big reverts");
    }

    function test_stake_unstake_roundtrip() public {
        address ru = makeAddr("ru4");
        address hu = makeAddr("hu4");
        _fundUserBoth(ru, hu, 10 ether);
        // stake
        vm.prank(ru);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("stake(uint256)", 4 ether));
        vm.prank(hu);
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("stake(uint256)", 4 ether));
        assertEq(okR, okH);
        assertTrue(okR);
        // custody check on mock balances
        assertEq(refSide.token.balanceOf(address(refSide.staking)), huffSide.token.balanceOf(address(huffSide.staking)), "custody bal");
        // unstake half
        vm.prank(ru);
        (okR,) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 2 ether));
        vm.prank(hu);
        (okH,) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 2 ether));
        assertEq(okR, okH);
        assertTrue(okR);
        _assertUserEq(ru, hu);
        _assertStateEq();
        // unstake more than staked reverts
        vm.prank(ru);
        (okR,) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 3 ether));
        vm.prank(hu);
        (okH,) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 3 ether));
        assertFalse(okR, "ref over-unstake reverts");
        assertFalse(okH, "huff over-unstake reverts");
        // unstake 0 reverts
        vm.prank(ru);
        (okR,) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 0));
        vm.prank(hu);
        (okH,) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 0));
        assertFalse(okR);
        assertFalse(okH);
    }

    // ==================================================================
    // EXPLICIT vote-lock tests (SR-1)
    // ==================================================================
    function test_votelock_full_unstake_reverts() public {
        address u = makeAddr("vlUser1");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 4 ether);
        // lock all 4 ether until future
        uint64 unlock = uint64(block.timestamp + 28 days);
        refSide.reserve.setLocked(4 ether, unlock);
        huffSide.reserve.setLocked(4 ether, unlock);
        vm.prank(u);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 4 ether));
        vm.prank(u);
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 4 ether));
        assertFalse(okR, "ref full unstake locked reverts");
        assertFalse(okH, "huff full unstake locked reverts");
    }

    function test_votelock_partial_below_locked_reverts() public {
        address u = makeAddr("vlUser2");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 4 ether);
        uint64 unlock = uint64(block.timestamp + 28 days);
        refSide.reserve.setLocked(3 ether, unlock);
        huffSide.reserve.setLocked(3 ether, unlock);
        // unstaking 2 leaves 2 < locked 3 -> revert
        vm.prank(u);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 2 ether));
        vm.prank(u);
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 2 ether));
        assertFalse(okR, "ref partial-below-locked reverts");
        assertFalse(okH, "huff partial-below-locked reverts");
    }

    function test_votelock_exact_boundary_ok() public {
        address u = makeAddr("vlUser3");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 4 ether);
        uint64 unlock = uint64(block.timestamp + 28 days);
        refSide.reserve.setLocked(3 ether, unlock);
        huffSide.reserve.setLocked(3 ether, unlock);
        // unstaking exactly 1 leaves remaining == locked -> allowed
        (bool okR, bool okH) =
            _bothCallLogs(u, abi.encodeWithSignature("unstake(uint256)", 1 ether), 0);
        assertTrue(okR && okH, "exact boundary unstake succeeds");
        assertEq(uint256(refSide.staking.staked(u)), 3 ether, "ref remaining == locked");
        assertEq(uint256(huffSide.staking.staked(u)), 3 ether, "huff remaining == locked");
    }

    function test_votelock_boundary_minus_one_reverts() public {
        address u = makeAddr("vlUser4");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 4 ether);
        uint64 unlock = uint64(block.timestamp + 28 days);
        refSide.reserve.setLocked(3 ether, unlock);
        huffSide.reserve.setLocked(3 ether, unlock);
        // unstaking 1 ether + 1 wei leaves remaining == locked - 1 -> revert
        vm.prank(u);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1 ether + 1));
        vm.prank(u);
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1 ether + 1));
        assertFalse(okR, "ref locked-1 reverts");
        assertFalse(okH, "huff locked-1 reverts");
    }

    function test_votelock_excess_unstakes() public {
        address u = makeAddr("vlUser5");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 4 ether);
        uint64 unlock = uint64(block.timestamp + 28 days);
        refSide.reserve.setLocked(4 ether, unlock);
        huffSide.reserve.setLocked(4 ether, unlock);
        // stake MORE after the lock was set: the excess is not locked
        _stakeBothSame(u, 2 ether);
        // unstaking the excess (2 ether) leaves exactly the locked 4 -> ok
        (bool okR, bool okH) =
            _bothCallLogs(u, abi.encodeWithSignature("unstake(uint256)", 2 ether), 0);
        assertTrue(okR && okH, "excess unstake succeeds");
        assertEq(uint256(refSide.staking.staked(u)), 4 ether);
        assertEq(uint256(huffSide.staking.staked(u)), 4 ether);
        // but 1 wei more reverts
        vm.prank(u);
        (okR,) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1));
        vm.prank(u);
        (okH,) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1));
        assertFalse(okR);
        assertFalse(okH);
    }

    function test_votelock_unlocks_after_window() public {
        address u = makeAddr("vlUser6");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 4 ether);
        uint64 unlock = uint64(block.timestamp + 28 days);
        refSide.reserve.setLocked(4 ether, unlock);
        huffSide.reserve.setLocked(4 ether, unlock);
        // still locked one second before unlock
        vm.warp(uint256(unlock) - 1);
        vm.prank(u);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 4 ether));
        vm.prank(u);
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 4 ether));
        assertFalse(okR, "ref still locked before unlock");
        assertFalse(okH, "huff still locked before unlock");
        // warp exactly to unlock: lockedWeight returns 0, full unstake ok
        vm.warp(uint256(unlock));
        (okR, okH) = _bothCallLogs(u, abi.encodeWithSignature("unstake(uint256)", 4 ether), 0);
        assertTrue(okR && okH, "unstake all after unlock");
        assertEq(uint256(refSide.staking.staked(u)), 0);
        assertEq(uint256(huffSide.staking.staked(u)), 0);
        _assertStateEq();
    }

    function test_votelock_check_before_settle_state_unchanged() public {
        address u = makeAddr("vlUser7");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 2 ether);
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        vm.warp(block.timestamp + 5 days);
        uint64 unlock = uint64(block.timestamp + 28 days);
        refSide.reserve.setLocked(2 ether, unlock);
        huffSide.reserve.setLocked(2 ether, unlock);
        // snapshot raw state both sides (rptStored, packed slot2, user rewards)
        bytes32 r1pre = vm.load(address(refSide.staking), bytes32(uint256(1)));
        bytes32 r2pre = vm.load(address(refSide.staking), bytes32(uint256(2)));
        bytes32 h1pre = vm.load(address(huffSide.staking), bytes32(uint256(1)));
        bytes32 h2pre = vm.load(address(huffSide.staking), bytes32(uint256(2)));
        uint256 rewardsRpre = uint256(refSide.staking.rewards(u));
        uint256 rewardsHpre = uint256(huffSide.staking.rewards(u));
        uint256 rptViewPre = refSide.staking.rewardPerToken();
        // locked unstake reverts -> NOTHING may change (check is before settle)
        vm.prank(u);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 2 ether));
        vm.prank(u);
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 2 ether));
        assertFalse(okR);
        assertFalse(okH);
        assertEq(vm.load(address(refSide.staking), bytes32(uint256(1))), r1pre, "ref rptStored unchanged");
        assertEq(vm.load(address(refSide.staking), bytes32(uint256(2))), r2pre, "ref slot2 unchanged");
        assertEq(vm.load(address(huffSide.staking), bytes32(uint256(1))), h1pre, "huff rptStored unchanged");
        assertEq(vm.load(address(huffSide.staking), bytes32(uint256(2))), h2pre, "huff slot2 unchanged");
        assertEq(uint256(refSide.staking.rewards(u)), rewardsRpre, "ref rewards unchanged");
        assertEq(uint256(huffSide.staking.rewards(u)), rewardsHpre, "huff rewards unchanged");
        assertEq(refSide.staking.rewardPerToken(), rptViewPre, "ref rpt view unchanged");
        _assertStateEq();
    }

    // ------------------------------------------------------------------
    // Hostile reserve matrix
    // ------------------------------------------------------------------
    function test_hostile_reserve_revert_data_bubbles_verbatim() public {
        address u = makeAddr("hrUser1");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 2 ether);
        refSide.reserve.setMode(1);
        huffSide.reserve.setMode(1);
        vm.prank(u);
        (bool okR, bytes memory rdR) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1 ether));
        vm.prank(u);
        (bool okH, bytes memory rdH) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1 ether));
        assertFalse(okR, "ref reverts");
        assertFalse(okH, "huff reverts");
        // bubbled callee revert data must match verbatim (not empty!)
        assertEq(rdR, rdH, "bubbled reserve revert data must match verbatim");
        assertEq(rdR.length, 32, "bubble len 32");
        assertEq(bytes32(rdR), bytes32(uint256(0xdeadbeef) << 224), "bubble content");
    }

    function test_hostile_reserve_short_return_reverts() public {
        address u = makeAddr("hrUser2");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 2 ether);
        refSide.reserve.setMode(2); // 16-byte return on success path
        huffSide.reserve.setMode(2);
        vm.prank(u);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1 ether));
        vm.prank(u);
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1 ether));
        assertFalse(okR, "ref short return reverts");
        assertFalse(okH, "huff short return reverts");
    }

    function test_hostile_reserve_extra_returndata_ignored() public {
        address u = makeAddr("hrUser3");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 4 ether);
        // mode 3: 64-byte return, word0 = valid weight (0 here), word1 garbage
        refSide.reserve.setMode(3);
        huffSide.reserve.setMode(3);
        // weight 0 -> unstake must succeed despite the extra garbage word
        (bool okR, bool okH) =
            _bothCallLogs(u, abi.encodeWithSignature("unstake(uint256)", 1 ether), 0);
        assertTrue(okR && okH, "extra 64B returndata ignored, unstake succeeds");
        // now set a REAL lock via word0 (mode 3 honors lockedAmt in word0)
        uint64 unlock = uint64(block.timestamp + 28 days);
        refSide.reserve.setLocked(4 ether, unlock);
        huffSide.reserve.setLocked(4 ether, unlock);
        vm.prank(u);
        (okR,) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1 ether));
        vm.prank(u);
        (okH,) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1 ether));
        assertFalse(okR, "ref locked with 64B return reverts");
        assertFalse(okH, "huff locked with 64B return reverts");
    }

    function test_hostile_reserve_locked_above_2e128_reverts_unstake() public {
        address u = makeAddr("hrUser4");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 2 ether);
        // locked far above any plausible stake — uint256 compare, no dirty check
        uint256 hugeLocked = uint256(1) << 200;
        uint64 unlock = uint64(block.timestamp + 28 days);
        refSide.reserve.setLocked(hugeLocked, unlock);
        huffSide.reserve.setLocked(hugeLocked, unlock);
        vm.prank(u);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1));
        vm.prank(u);
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1));
        assertFalse(okR, "ref locked>2^128 reverts");
        assertFalse(okH, "huff locked>2^128 reverts");
        // and even max uint256 lock must be handled without reverting in the decode
        refSide.reserve.setLocked(type(uint256).max, unlock);
        huffSide.reserve.setLocked(type(uint256).max, unlock);
        vm.prank(u);
        (okR,) = address(refSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1));
        vm.prank(u);
        (okH,) = address(huffSide.staking).call(abi.encodeWithSignature("unstake(uint256)", 1));
        assertFalse(okR, "ref max lock reverts");
        assertFalse(okH, "huff max lock reverts");
    }

    function test_eoa_reserve_reverts_unstake() public {
        // fresh staking pair whose reserve is an EOA (extcodesize == 0):
        // high-level call semantics revert empty BOTH sides.
        address eoaR = makeAddr("eoaReserveR");
        address eoaH = makeAddr("eoaReserveH");
        MockToken tr = new MockToken();
        MockToken th = new MockToken();
        IStakingMin sr = IStakingMin(address(
            new SeatStaking(address(tr), refSide.router, MIN_STAKE, eoaR)
        ));
        IStakingMin sh = _deployHuff(address(th), huffSide.router, MIN_STAKE, eoaH);
        address u = makeAddr("eoaUser");
        tr.mint(u, 1 ether);
        th.mint(u, 1 ether);
        vm.prank(u);
        tr.approve(address(sr), type(uint256).max);
        vm.prank(u);
        th.approve(address(sh), type(uint256).max);
        vm.prank(u);
        sr.stake(1 ether);
        vm.prank(u);
        sh.stake(1 ether);
        vm.prank(u);
        (bool okR,) = address(sr).call(abi.encodeWithSignature("unstake(uint256)", 1 ether));
        vm.prank(u);
        (bool okH,) = address(sh).call(abi.encodeWithSignature("unstake(uint256)", 1 ether));
        assertFalse(okR, "ref EOA reserve reverts unstake");
        assertFalse(okH, "huff EOA reserve reverts unstake");
    }

    // ==================================================================
    // Drip math exactness
    // ==================================================================
    function test_notify_rate_exact() public {
        _notifyBoth(30 ether);
        _assertStateEq();
        // rate exactly 30e18/2592000
        assertEq(uint256(refSide.staking.rewardRate()), (30 ether) / DRIP, "exact rate ref");
    }

    function test_earned_exact_half_period() public {
        address ru = makeAddr("ruE");
        address hu = makeAddr("huE");
        _fundUserBoth(ru, hu, 10 ether);
        // stake first
        vm.prank(ru);
        refSide.staking.stake(2 ether);
        vm.prank(hu);
        huffSide.staking.stake(2 ether);
        vm.warp(block.timestamp + 10);
        _notifyBoth(30 ether);
        uint256 nt = block.timestamp;
        // warp exactly half the drip
        vm.warp(nt + DRIP / 2);
        uint256 eR = refSide.staking.earned(ru);
        uint256 eH = huffSide.staking.earned(hu);
        assertEq(eR, eH, "earned mismatch half period");
        // exactness vs hand-computed chain: rpt_inc = rate*dt*1e18/total (floor);
        // earned = bal*rpt/1e18 (floor)
        uint256 rate = (30 ether) / DRIP;
        uint256 rptInc = (rate * (DRIP / 2) * 1e18) / (2 ether);
        uint256 expect = (2 ether * rptInc) / 1e18;
        assertEq(eR, expect, "earned exactness vs reference model");
    }

    function test_drip_capped_at_periodFinish() public {
        address ru = makeAddr("ruC");
        address hu = makeAddr("huC");
        _fundUserBoth(ru, hu, 10 ether);
        vm.prank(ru);
        refSide.staking.stake(2 ether);
        vm.prank(hu);
        huffSide.staking.stake(2 ether);
        vm.warp(block.timestamp + 5);
        _notifyBoth(30 ether);
        uint256 nt = block.timestamp;
        // warp way past the end
        vm.warp(nt + DRIP + 60 days);
        uint256 eR = refSide.staking.earned(ru);
        uint256 eH = huffSide.staking.earned(hu);
        assertEq(eR, eH, "earned mismatch past end");
        assertTrue(eR <= 30 ether, "solvency: cannot exceed notified");
    }

    function test_rollforward_midperiod() public {
        address ru = makeAddr("ruR");
        address hu = makeAddr("huR");
        _fundUserBoth(ru, hu, 10 ether);
        vm.prank(ru);
        refSide.staking.stake(2 ether);
        vm.prank(hu);
        huffSide.staking.stake(2 ether);
        vm.warp(block.timestamp + 3);
        _notifyBoth(30 ether);
        uint256 nt = block.timestamp;
        // mid-period second notify: leftover rolls forward
        vm.warp(nt + 10 days);
        _notifyBoth(12 ether);
        _assertStateEq();
        uint256 rate = uint256(refSide.staking.rewardRate());
        // expected: (12e18 + remaining*oldRate)/2592000 where remaining = pf - now
        assertTrue(rate > (12 ether) / DRIP, "rollforward rate boosted");
        // warp past end, compare exact earned
        vm.warp(block.timestamp + DRIP + 1 days);
        assertEq(refSide.staking.earned(ru), huffSide.staking.earned(hu), "earned after rollforward");
    }

    function test_notify_dust_reverts() public {
        // value below DRIP -> rate rounds to 0 -> revert on expired period
        _notifyBoth(100); // 100 wei << 2592000
        // both should have reverted; verify no state written
        assertEq(uint256(refSide.staking.rewardRate()), 0);
        assertEq(uint256(huffSide.staking.rewardRate()), 0);
    }

    function test_notify_from_nonrouter_reverts() public {
        address nR = makeAddr("nR");
        address nH = makeAddr("nH");
        vm.deal(nR, 2 ether);
        vm.deal(nH, 2 ether);
        vm.prank(nR);
        (bool okR,) = address(refSide.staking).call{value: 1 ether}(abi.encodeWithSignature("notifyReward()"));
        vm.prank(nH);
        (bool okH,) = address(huffSide.staking).call{value: 1 ether}(abi.encodeWithSignature("notifyReward()"));
        assertFalse(okR, "ref non-router reverts");
        assertFalse(okH, "huff non-router reverts");
    }

    function test_notify_zero_value_midperiod_matches() public {
        // notify 30 first, then 0 mid-period: leftover-only rate matches both sides
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        vm.warp(block.timestamp + 5 days);
        _notifyBoth(0);
        _assertStateEq();
    }

    // ==================================================================
    // Drip-pause tests (SR-5)
    // ==================================================================
    function test_drippause_notify_empty_warp_stake_pf_shift() public {
        // notify while empty, warp 10d, then stake: periodFinish must shift
        // forward by exactly the empty elapsed time — emission does not burn.
        vm.warp(block.timestamp + 2);
        (bool okR, bool okH) = _notifyBoth(30 ether);
        assertTrue(okR && okH);
        uint256 pfBeforeR = uint256(refSide.staking.periodFinish());
        uint256 pfBeforeH = uint256(huffSide.staking.periodFinish());
        uint256 notifyT = block.timestamp;
        vm.warp(notifyT + 10 days);
        address u = makeAddr("dpUser1");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 2 ether);
        uint256 pfAfterR = uint256(refSide.staking.periodFinish());
        uint256 pfAfterH = uint256(huffSide.staking.periodFinish());
        assertEq(pfAfterR - pfBeforeR, 10 days, "ref pf shifted by exact empty elapsed");
        assertEq(pfAfterH - pfBeforeH, 10 days, "huff pf shifted by exact empty elapsed");
        // raw slot 0x02 consistency on the Huff side: pf | rate<<64 | lut<<192
        bytes32 s2 = vm.load(address(huffSide.staking), bytes32(uint256(2)));
        uint256 pf = uint256(s2) & type(uint64).max;
        uint256 lut = uint256(s2) >> 192;
        assertEq(pf, pfAfterH, "raw slot2 pf matches getter");
        assertEq(lut, block.timestamp, "lut advanced to now after settle");
        // earned exact vs reference model: drip RESUMED, no burn — 5 more
        // days of accrual at the original rate.
        vm.warp(block.timestamp + 5 days);
        uint256 eR = refSide.staking.earned(u);
        uint256 eH = huffSide.staking.earned(u);
        assertEq(eR, eH, "earned match after pause");
        uint256 rate = uint256(refSide.staking.rewardRate());
        uint256 rptInc = (rate * 5 days * 1e18) / (2 ether);
        uint256 expect = (2 ether * rptInc) / 1e18;
        assertEq(eR, expect, "earned exact: resumed drip, zero empty burn");
        _assertStateEq();
    }

    function test_drippause_empty_beyond_periodFinish() public {
        // empty warp PAST periodFinish: shift is capped at pf, entire drip
        // survives; staking later accrues the full 30-day emission.
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        uint256 pfBeforeR = uint256(refSide.staking.periodFinish());
        uint256 notifyT = block.timestamp;
        vm.warp(notifyT + DRIP + 20 days);
        address u = makeAddr("dpUser2");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 2 ether);
        uint256 pfAfterR = uint256(refSide.staking.periodFinish());
        // shift == exactly DRIP (lut advanced to old pf, so capped-lut = whole period)
        assertEq(pfAfterR - pfBeforeR, uint256(DRIP), "ref pf shifted by full drip length");
        assertEq(pfAfterR, uint256(refSide.staking.periodFinish()), "sanity");
        _assertStateEq();
        // accrue 5 days: exact resumed-drip math matches reference model
        vm.warp(block.timestamp + 5 days);
        uint256 eR = refSide.staking.earned(u);
        uint256 eH = huffSide.staking.earned(u);
        assertEq(eR, eH, "earned match beyond-pf pause");
        uint256 rate = uint256(refSide.staking.rewardRate());
        uint256 rptInc = (rate * 5 days * 1e18) / (2 ether);
        uint256 expect = (2 ether * rptInc) / 1e18;
        assertEq(eR, expect, "full drip survived empty beyond-pf");
    }

    function test_drippause_unstake_all_mid_drip_restake() public {
        // unstake-all mid-drip -> empty warp -> restake: pf shifts, no burn.
        address u = makeAddr("dpUser3");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 2 ether);
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        // mid-drip: unstake everything
        vm.warp(block.timestamp + 6 days);
        (bool okR, bool okH) = _bothCallLogs(u, abi.encodeWithSignature("unstake(uint256)", 2 ether), 0);
        assertTrue(okR && okH);
        assertEq(uint256(refSide.staking.totalStaked()), 0, "empty now");
        uint256 pfAtEmptyR = uint256(refSide.staking.periodFinish());
        // empty warp 8 days (still inside the drip window)
        vm.warp(block.timestamp + 8 days);
        // restake: settle shifts pf forward by the empty elapsed
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 1 ether);
        uint256 pfAfterR = uint256(refSide.staking.periodFinish());
        assertEq(pfAfterR - pfAtEmptyR, 8 days, "ref pf shifted by empty elapsed");
        assertEq(
            uint256(huffSide.staking.periodFinish()) - pfAtEmptyR,
            8 days,
            "huff pf shifted by empty elapsed"
        );
        // no burn: accrue exactly rate*dt after restake
        vm.warp(block.timestamp + 4 days);
        uint256 eR = refSide.staking.earned(u);
        uint256 eH = huffSide.staking.earned(u);
        assertEq(eR, eH, "earned match restake");
        _assertStateEq();
    }

    function test_drippause_notify_while_empty_midperiod_rolls_on_shifted_pf() public {
        // notify while empty -> warp -> notify again while STILL empty
        // mid-period: the settle inside notifyReward shifts pf first, so the
        // roll-forward leftover is computed against the SHIFTED periodFinish.
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        uint256 pfBeforeR = uint256(refSide.staking.periodFinish());
        vm.warp(block.timestamp + 10 days);
        // second notify while empty: settle(0) shifts pf by 10d, THEN the
        // roll-forward uses remaining = shiftedPf - now
        (bool okR, bool okH) = _notifyBoth(12 ether);
        assertTrue(okR && okH);
        _assertStateEq();
        // exact rate check vs reference model with shifted-pf semantics:
        // shifted pf = pfBefore + 10d; at notify time (notifyT+10d),
        // remaining = shiftedPf - now = (pfBefore + 10d) - (notifyT + 10d)
        //           = pfBefore - notifyT = DRIP - 2 (the original full
        //           remaining at notify time... i.e. nothing has burned).
        uint256 notifyT = block.timestamp; // second notify timestamp
        uint256 remaining = (pfBeforeR + 10 days) - notifyT;
        uint256 rate0 = (30 ether) / DRIP;
        uint256 leftover = remaining * rate0;
        uint256 expectRate = (12 ether + leftover) / DRIP;
        assertEq(uint256(refSide.staking.rewardRate()), expectRate, "ref roll-forward on shifted pf exact");
        assertEq(uint256(huffSide.staking.rewardRate()), expectRate, "huff roll-forward on shifted pf exact");
        // no emission was lost: leftover covers the whole first notify
        assertTrue(leftover > 29 ether, "almost nothing burned");
    }

    function test_drippause_repeated_empty_settles_shift_incrementally() public {
        // repeated settle-while-empty cycles shift pf incrementally; total
        // shift accumulates exactly.
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        uint256 pf0R = uint256(refSide.staking.periodFinish());
        address u = makeAddr("dpUser5");
        _fundUserBoth(u, u, 10 ether);
        // cycle 1: stake+unstake immediately (empty again), warp 3d
        _stakeBothSame(u, MIN_STAKE);
        (bool okR, bool okH) = _bothCallLogs(u, abi.encodeWithSignature("unstake(uint256)", MIN_STAKE), 0);
        assertTrue(okR && okH);
        vm.warp(block.timestamp + 3 days);
        // cycle 2: settle via stake (shift #1 lands here), unstake, warp 4d
        _stakeBothSame(u, MIN_STAKE);
        uint256 pfMidR = uint256(refSide.staking.periodFinish());
        assertEq(pfMidR - pf0R, 3 days, "first incremental shift exact");
        (okR, okH) = _bothCallLogs(u, abi.encodeWithSignature("unstake(uint256)", MIN_STAKE), 0);
        assertTrue(okR && okH);
        vm.warp(block.timestamp + 4 days);
        // cycle 3: settle via stake again (shift #2 lands)
        _stakeBothSame(u, MIN_STAKE);
        uint256 pfEndR = uint256(refSide.staking.periodFinish());
        assertEq(pfEndR - pf0R, 7 days, "cumulative incremental shifts exact");
        assertEq(
            uint256(huffSide.staking.periodFinish()) - pf0R,
            7 days,
            "huff cumulative shifts exact"
        );
        _assertStateEq();
    }

    // ==================================================================
    // First-staker backlog (updated to SR-5 paused semantics)
    // ==================================================================
    function test_first_staker_backlog_paused() public {
        // notify with zero staked, warp 15d, then stake. HARDENED: the drip
        // PAUSES while empty — pf shifts forward, nothing burns. The first
        // staker still has zero backlog (userRPT starts at current rpt), and
        // post-stake accrual follows the resumed drip exactly.
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        uint256 pfBeforeR = uint256(refSide.staking.periodFinish());
        vm.warp(block.timestamp + 15 days);
        address ru = makeAddr("ruFS");
        address hu = makeAddr("huFS");
        _fundUserBoth(ru, hu, 10 ether);
        vm.prank(ru);
        refSide.staking.stake(2 ether);
        vm.prank(hu);
        huffSide.staking.stake(2 ether);
        assertEq(
            uint256(refSide.staking.periodFinish()) - pfBeforeR,
            15 days,
            "pf shifted by empty elapsed"
        );
        // immediately after staking: zero backlog
        assertEq(refSide.staking.earned(ru), 0, "ref no backlog");
        assertEq(huffSide.staking.earned(hu), 0, "huff no backlog");
        // warp 1 day: only post-stake drip, exact vs reference model
        vm.warp(block.timestamp + 1 days);
        assertEq(refSide.staking.earned(ru), huffSide.staking.earned(hu), "post-stake drip match");
        uint256 rate = uint256(refSide.staking.rewardRate());
        uint256 rptInc = (rate * 1 days * 1e18) / (2 ether);
        uint256 expect = (2 ether * rptInc) / 1e18;
        assertEq(refSide.staking.earned(ru), expect, "post-stake drip exact (paused, not burned)");
    }

    // ==================================================================
    // Flash-stake (§9.4): stake+claim same block earns nothing
    // ==================================================================
    function test_flash_stake() public {
        address ru = makeAddr("ruFL");
        address hu = makeAddr("huFL");
        _fundUserBoth(ru, hu, 10 ether);
        vm.prank(ru);
        refSide.staking.stake(1 ether);
        vm.prank(hu);
        huffSide.staking.stake(1 ether);
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        // same block: stake then claim — tiny/zero accrual
        vm.prank(ru);
        refSide.staking.stake(1 ether);
        vm.prank(ru);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("claim()"));
        vm.prank(hu);
        huffSide.staking.stake(1 ether);
        vm.prank(hu);
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("claim()"));
        assertEq(okR, okH, "flash claim success match");
    }

    // ==================================================================
    // Claim flow
    // ==================================================================
    function test_claim_exact_amount() public {
        address ru = makeAddr("ruCL");
        address hu = makeAddr("huCL");
        _fundUserBoth(ru, hu, 10 ether);
        vm.prank(ru);
        refSide.staking.stake(2 ether);
        vm.prank(hu);
        huffSide.staking.stake(2 ether);
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        vm.warp(block.timestamp + 10 days);
        uint256 eR = refSide.staking.earned(ru);
        uint256 balBeforeR = ru.balance;
        vm.prank(ru);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("claim()"));
        uint256 balBeforeH = hu.balance;
        vm.prank(hu);
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("claim()"));
        assertEq(okR, okH);
        assertTrue(okR);
        // both users got exactly the same delta (EOA receivers, gas-free via prank)
        assertEq(ru.balance - balBeforeR, hu.balance - balBeforeH, "claim delta match");
        assertTrue(hu.balance - balBeforeH > 0, "claim nonzero");
        assertEq(ru.balance - balBeforeR, eR, "claim == earned snapshot");
        // totalClaimed ledger updated both sides
        assertEq(uint256(refSide.staking.totalClaimed()), ru.balance - balBeforeR, "ref totalClaimed exact");
        assertEq(uint256(huffSide.staking.totalClaimed()), hu.balance - balBeforeH, "huff totalClaimed exact");
        // second claim reverts
        vm.prank(ru);
        (okR,) = address(refSide.staking).call(abi.encodeWithSignature("claim()"));
        vm.prank(hu);
        (okH,) = address(huffSide.staking).call(abi.encodeWithSignature("claim()"));
        assertFalse(okR, "ref second claim reverts");
        assertFalse(okH, "huff second claim reverts");
    }

    // ==================================================================
    // Sweep tests (slot 0x06 ledger, SR-5 sweep)
    // ==================================================================
    function test_sweep_no_surplus_reverts() public {
        // zero balance, zero obligations -> no strict surplus
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        assertFalse(okR, "ref empty no-surplus reverts");
        assertFalse(okH, "huff empty no-surplus reverts");
        // after a notify, the balance IS the obligation: still no surplus
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        (okR,) = address(refSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        (okH,) = address(huffSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        assertFalse(okR, "ref notified-only no-surplus reverts");
        assertFalse(okH, "huff notified-only no-surplus reverts");
        // nothing moved: staking balances still hold the full obligation.
        assertEq(address(refSide.staking).balance, 30 ether, "ref obligation intact");
        assertEq(address(huffSide.staking).balance, 30 ether, "huff obligation intact");
        assertEq(refSide.router.balance, huffSide.router.balance, "router balances match");
    }

    function test_sweep_forced_eth_exact() public {
        uint256 forced = 3 ether;
        vm.deal(address(refSide.staking), forced);
        vm.deal(address(huffSide.staking), forced);
        uint256 rbR = refSide.router.balance;
        uint256 rbH = huffSide.router.balance;
        address u = makeAddr("sweeper1");
        vm.recordLogs();
        vm.prank(u);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        vm.recordLogs();
        vm.prank(u);
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        assertTrue(okR && okH, "sweep succeeds");
        _assertLogsEq(logsR, logsH);
        // exactly one SurplusSwept with the exact forced amount, correct topic0
        assertEq(logsR.length, 1, "one log");
        assertEq(uint256(logsR[0].topics[0]), uint256(SURPLUS_SWEPT_TOPIC), "topic0 SurplusSwept");
        assertEq(logsR[0].topics.length, 1, "no indexed params");
        assertEq(abi.decode(logsR[0].data, (uint256)), forced, "swept exact forced amount");
        assertEq(refSide.router.balance - rbR, forced, "ref router got exact");
        assertEq(huffSide.router.balance - rbH, forced, "huff router got exact");
        assertEq(address(refSide.staking).balance, 0, "ref drained");
        assertEq(address(huffSide.staking).balance, 0, "huff drained");
    }

    function test_sweep_partial_claim_obligations() public {
        // obligations = totalNotified - totalClaimed; only the excess above
        // the remaining obligation is swept.
        address u = makeAddr("swUser2");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 2 ether);
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        vm.warp(block.timestamp + 10 days);
        // user claims half-way-through-the-drip accrual
        vm.prank(u);
        (bool cR,) = address(refSide.staking).call(abi.encodeWithSignature("claim()"));
        vm.prank(u);
        (bool cH,) = address(huffSide.staking).call(abi.encodeWithSignature("claim()"));
        assertTrue(cR && cH, "claim ok");
        uint256 obligations = uint256(refSide.staking.totalNotified()) - uint256(refSide.staking.totalClaimed());
        assertTrue(obligations > 0, "unclaimed obligation remains");
        // forced 1 ether on top
        uint256 forced = 1 ether;
        vm.deal(address(refSide.staking), address(refSide.staking).balance + forced);
        vm.deal(address(huffSide.staking), address(huffSide.staking).balance + forced);
        uint256 rbR = refSide.router.balance;
        uint256 rbH = huffSide.router.balance;
        vm.recordLogs();
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        vm.recordLogs();
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        assertTrue(okR && okH, "sweep succeeds");
        _assertLogsEq(logsR, logsH);
        // exactly the forced amount is swept — obligations untouched
        assertEq(abi.decode(logsR[0].data, (uint256)), forced, "swept exactly the forced surplus");
        assertEq(refSide.router.balance - rbR, forced, "ref router exact");
        assertEq(huffSide.router.balance - rbH, forced, "huff router exact");
        assertEq(address(refSide.staking).balance, obligations, "ref obligations remain in contract");
        assertEq(address(huffSide.staking).balance, obligations, "huff obligations remain in contract");
        // sweeping again reverts: no surplus left
        (okR,) = address(refSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        (okH,) = address(huffSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        assertFalse(okR);
        assertFalse(okH);
    }

    function test_sweep_rounding_dust_never_swept() public {
        // after full drip + full claim, rate-rounding residue stays inside
        // obligations (notified - claimed) — balance == obligations, sweep
        // must revert, dust is never swept.
        address u = makeAddr("swUser3");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 2 ether);
        vm.warp(block.timestamp + 2);
        _notifyBoth(7.777 ether);
        // past end of drip: everything claimable has accrued
        vm.warp(block.timestamp + DRIP + 1 days);
        vm.prank(u);
        (bool cR,) = address(refSide.staking).call(abi.encodeWithSignature("claim()"));
        vm.prank(u);
        (bool cH,) = address(huffSide.staking).call(abi.encodeWithSignature("claim()"));
        assertTrue(cR && cH, "claim ok");
        uint256 obligations = uint256(refSide.staking.totalNotified()) - uint256(refSide.staking.totalClaimed());
        // balance exactly equals obligations (rounding residue included)
        assertEq(address(refSide.staking).balance, obligations, "ref balance == obligations");
        assertEq(address(huffSide.staking).balance, obligations, "huff balance == obligations");
        assertEq(
            uint256(huffSide.staking.totalNotified()) - uint256(huffSide.staking.totalClaimed()),
            obligations,
            "huff ledger agrees"
        );
        // sweep reverts both sides: no strict surplus even though balance nonzero
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        assertFalse(okR, "ref dust sweep reverts");
        assertFalse(okH, "huff dust sweep reverts");
        // balances unchanged
        assertEq(address(refSide.staking).balance, obligations, "ref dust untouched");
        assertEq(address(huffSide.staking).balance, obligations, "huff dust untouched");
    }

    function test_sweep_trailing_calldata_reverts() public {
        bytes memory cd = bytes.concat(abi.encodeWithSignature("sweepSurplus()"), hex"00");
        (bool okR,) = address(refSide.staking).call(cd);
        (bool okH,) = address(huffSide.staking).call(cd);
        assertFalse(okR, "ref sweep trailing reverts");
        assertFalse(okH, "huff sweep trailing reverts");
    }

    function test_sweep_with_value_reverts() public {
        vm.deal(address(this), 2 ether);
        (bool okR,) = address(refSide.staking).call{value: 1}(abi.encodeWithSignature("sweepSurplus()"));
        (bool okH,) = address(huffSide.staking).call{value: 1}(abi.encodeWithSignature("sweepSurplus()"));
        assertFalse(okR, "ref sweep value reverts");
        assertFalse(okH, "huff sweep value reverts");
    }

    function test_sweep_reverting_feerouter() public {
        // per-side DISTINCT reverting routers (RevertingReceiver has no
        // receive): the sweep call fails -> sweep reverts empty both sides,
        // balances unchanged, no events.
        RevertingReceiver rr = new RevertingReceiver();
        RevertingReceiver rh = new RevertingReceiver();
        (IStakingMin sr, IStakingMin sh,,) = _deployPairWithRouters(address(rr), address(rh));
        vm.deal(address(sr), 2 ether);
        vm.deal(address(sh), 2 ether);
        vm.recordLogs();
        (bool okR,) = address(sr).call(abi.encodeWithSignature("sweepSurplus()"));
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        vm.recordLogs();
        (bool okH,) = address(sh).call(abi.encodeWithSignature("sweepSurplus()"));
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        assertFalse(okR, "ref reverting-router sweep reverts");
        assertFalse(okH, "huff reverting-router sweep reverts");
        assertEq(logsR.length, 0, "no ref events");
        assertEq(logsH.length, 0, "no huff events");
        assertEq(address(sr).balance, 2 ether, "ref balance unchanged");
        assertEq(address(sh).balance, 2 ether, "huff balance unchanged");
    }

    function test_sweep_reentrant_feerouter() public {
        // reentrant router: receive() reenters sweepSurplus. The inner sweep
        // MUST fail (balance already reduced mid-transfer / no surplus) and
        // the router swallows it; outer succeeds exactly once, exact amount,
        // exactly one SurplusSwept event.
        ReentrantSweepRouter rr = new ReentrantSweepRouter();
        ReentrantSweepRouter rh = new ReentrantSweepRouter();
        (IStakingMin sr, IStakingMin sh,,) = _deployPairWithRouters(address(rr), address(rh));
        rr.setStaking(sr);
        rh.setStaking(sh);
        uint256 forced = 2 ether;
        vm.deal(address(sr), forced);
        vm.deal(address(sh), forced);
        vm.recordLogs();
        (bool okR,) = address(sr).call(abi.encodeWithSignature("sweepSurplus()"));
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        vm.recordLogs();
        (bool okH,) = address(sh).call(abi.encodeWithSignature("sweepSurplus()"));
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        assertTrue(okR && okH, "outer sweep succeeds");
        _assertLogsEq(logsR, logsH);
        assertEq(logsR.length, 1, "exactly one SurplusSwept event");
        assertEq(logsR[0].topics[0], SURPLUS_SWEPT_TOPIC, "ref event is SurplusSwept");
        assertEq(logsH[0].topics[0], SURPLUS_SWEPT_TOPIC, "huff event is SurplusSwept");
        assertEq(logsR[0].emitter, address(sr), "ref emitter is its staking contract");
        assertEq(logsH[0].emitter, address(sh), "huff emitter is its staking contract");
        assertEq(logsR[0].data, logsH[0].data, "event data identical both sides");
        assertEq(abi.decode(logsR[0].data, (uint256)), forced, "exact amount swept once");
        assertTrue(rr.innerReverted(), "ref inner reentry reverted");
        assertTrue(rh.innerReverted(), "huff inner reentry reverted");
        assertEq(address(rr).balance, forced, "ref router received exact");
        assertEq(address(rh).balance, forced, "huff router received exact");
        assertEq(address(sr).balance, 0, "ref drained once");
        assertEq(address(sh).balance, 0, "huff drained once");
    }

    function test_raw_slot6_sweep_ledger() public {
        // slot 0x06: totalNotified uint128 (bits 0-127) | totalClaimed (128-255)
        address u = makeAddr("swUser6");
        _fundUserBoth(u, u, 10 ether);
        _stakeBothSame(u, 2 ether);
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        // after notify: slot6 low == 30 ether, high == 0
        bytes32 s6 = vm.load(address(huffSide.staking), bytes32(uint256(6)));
        assertEq(uint256(s6) & type(uint128).max, 30 ether, "slot6 notified low 128");
        assertEq(uint256(s6) >> 128, 0, "slot6 claimed zero pre-claim");
        assertEq(uint256(refSide.staking.totalNotified()), 30 ether, "ref getter agrees");
        // claim partial accrual
        vm.warp(block.timestamp + 10 days);
        vm.prank(u);
        (bool cH,) = address(huffSide.staking).call(abi.encodeWithSignature("claim()"));
        assertTrue(cH);
        vm.prank(u);
        (bool cR,) = address(refSide.staking).call(abi.encodeWithSignature("claim()"));
        assertTrue(cR);
        uint256 claimed = uint256(huffSide.staking.totalClaimed());
        assertTrue(claimed > 0, "claimed nonzero");
        s6 = vm.load(address(huffSide.staking), bytes32(uint256(6)));
        assertEq(uint256(s6) & type(uint128).max, 30 ether, "slot6 notified unchanged by claim");
        assertEq(uint256(s6) >> 128, claimed, "slot6 claimed high 128 exact");
        // sweep does not touch the ledger
        vm.deal(address(refSide.staking), address(refSide.staking).balance + 1 ether);
        vm.deal(address(huffSide.staking), address(huffSide.staking).balance + 1 ether);
        (bool okR,) = address(refSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        (bool okH,) = address(huffSide.staking).call(abi.encodeWithSignature("sweepSurplus()"));
        assertTrue(okR && okH, "sweep ok");
        bytes32 s6post = vm.load(address(huffSide.staking), bytes32(uint256(6)));
        assertEq(s6post, s6, "slot6 unchanged by sweep");
        _assertStateEq();
    }

    /// @dev Deploy a fresh per-side staking pair with custom routers (and
    ///      fresh per-side tokens + zero-lock reserves).
    function _deployPairWithRouters(address rRouter, address hRouter)
        internal
        returns (IStakingMin sr, IStakingMin sh, MockToken tr, MockToken th)
    {
        tr = new MockToken();
        th = new MockToken();
        MockBountyReserve rr = new MockBountyReserve();
        MockBountyReserve rh = new MockBountyReserve();
        sr = IStakingMin(address(new SeatStaking(address(tr), rRouter, MIN_STAKE, address(rr))));
        sh = _deployHuff(address(th), hRouter, MIN_STAKE, address(rh));
        // register for emitter/topic log normalization (does not weaken
        // assertions: both sides still normalize to the SAME sentinel, so
        // emitter equality, count, data and ordering are all preserved).
        normExtraStaking[address(sr)] = true;
        normExtraStaking[address(sh)] = true;
        normExtraRouter[rRouter] = true;
        normExtraRouter[hRouter] = true;
    }

    // ==================================================================
    // Integration: Huff staking + Huff BountyReserve, circular nonce-map
    // ==================================================================
    function test_integration_huff_huff_circular_vote_lock() public {
        // Deployer is the test contract: creations inside this test use
        // consecutive nonces, so both circular addresses are predictable
        // via the CREATE nonce map.
        MockToken tok = new MockToken();
        address router = makeAddr("intRouter");
        uint64 n = vm.getNonce(address(this));
        address predictedStaking = computeCreateAddress(address(this), uint256(n));
        address predictedReserve = computeCreateAddress(address(this), uint256(n) + 1);
        // 1. deploy Huff SeatStaking embedding the PREDICTED reserve address
        bytes memory init = abi.encodePacked(
            _creationCode(), abi.encode(address(tok), router, MIN_STAKE, predictedReserve)
        );
        address staking;
        assembly {
            staking := create(0, add(init, 0x20), mload(init))
        }
        require(staking != address(0), "huff staking deploy failed");
        assertEq(staking, predictedStaking, "staking address == nonce-map prediction");
        // 2. deploy Huff BountyReserve embedding the ACTUAL staking address
        bytes memory rinit = abi.encodePacked(_bountyCreationCode(), abi.encode(staking, router));
        address reserve;
        assembly {
            reserve := create(0, add(rinit, 0x20), mload(rinit))
        }
        require(reserve != address(0), "huff reserve deploy failed");
        assertEq(reserve, predictedReserve, "reserve address == nonce-map prediction");
        // cross-pointing getters
        assertEq(IStakingMin(staking).bountyReserve(), reserve, "staking -> reserve");
        assertEq(IBountyReserveMin(reserve).seatStaking(), staking, "reserve -> staking");
        assertEq(IBountyReserveMin(reserve).feeRouter(), router, "reserve router");

        // ---- vote-lock flow through the REAL Huff reserve ----
        address voter = makeAddr("intVoter");
        address proposer = makeAddr("intProposer");
        address cand = makeAddr("intSuccessor");
        tok.mint(voter, 100 ether);
        vm.prank(voter);
        tok.approve(staking, type(uint256).max);
        // stake 60 MNST (>= quorum floor 53.55e18)
        vm.prank(voter);
        IStakingMin(staking).stake(60 ether);
        // propose with the exact 0.222 ether bond
        vm.deal(proposer, 1 ether);
        vm.prank(proposer);
        IBountyReserveMin(reserve).proposeSuccessor{value: 0.222 ether}(cand);
        uint64 vs = IBountyReserveMin(reserve).voteStart();
        assertTrue(vs != 0, "election opened");
        assertEq(uint256(IBountyReserveMin(reserve).bondAmount()), 0.222 ether, "bond escrowed");
        // vote: weight 60 MNST >= quorum floor 53.55 MNST
        assertEq(IBountyReserveMin(reserve).lockedWeight(voter), 0, "no lock before vote");
        vm.prank(voter);
        IBountyReserveMin(reserve).voteSuccessor(cand);
        assertEq(IBountyReserveMin(reserve).lockedWeight(voter), 60 ether, "lock == voted weight");
        assertEq(uint256(IBountyReserveMin(reserve).tally()), 60 ether, "tally exact");
        assertTrue(IBountyReserveMin(reserve).tally() >= IBountyReserveMin(reserve).quorumRequired(), "quorum met");
        // full unstake reverts (locked)
        vm.prank(voter);
        (bool ok,) = staking.call(abi.encodeWithSignature("unstake(uint256)", 60 ether));
        assertFalse(ok, "full unstake reverts while vote-locked");
        // stake +10, unstake 10 succeeds (excess over the lock)
        vm.prank(voter);
        IStakingMin(staking).stake(10 ether);
        vm.prank(voter);
        (ok,) = staking.call(abi.encodeWithSignature("unstake(uint256)", 10 ether));
        assertTrue(ok, "unstake of excess succeeds");
        assertEq(uint256(IStakingMin(staking).staked(voter)), 60 ether, "back to exactly locked");
        // unstake 1 more reverts (would drop below locked)
        vm.prank(voter);
        (ok,) = staking.call(abi.encodeWithSignature("unstake(uint256)", 1));
        assertFalse(ok, "1 wei below lock reverts");
        // warp +14d: finalize window opens, finalize succeeds
        vm.warp(uint256(vs) + 14 days);
        IBountyReserveMin(reserve).finalizeSuccessor();
        assertEq(IBountyReserveMin(reserve).successor(), cand, "successor finalized");
        // unstake STILL reverts: the lock runs to voteStart + 28d
        vm.prank(voter);
        (ok,) = staking.call(abi.encodeWithSignature("unstake(uint256)", 60 ether));
        assertFalse(ok, "still locked after finalize");
        // warp to exactly voteStart + 28d: lock expired, unstake all succeeds
        vm.warp(uint256(vs) + 28 days);
        assertEq(IBountyReserveMin(reserve).lockedWeight(voter), 0, "lock expired at +28d");
        vm.prank(voter);
        (ok,) = staking.call(abi.encodeWithSignature("unstake(uint256)", 60 ether));
        assertTrue(ok, "unstake all after lock expiry");
        assertEq(uint256(IStakingMin(staking).staked(voter)), 0, "fully unstaked");
    }

    // ==================================================================
    // Malformed calldata
    // ==================================================================
    function test_stake_trailing_bytes_revert() public {
        address ru = makeAddr("ruM1");
        address hu = makeAddr("huM1");
        _fundUserBoth(ru, hu, 1 ether);
        bytes memory cd = bytes.concat(abi.encodeWithSignature("stake(uint256)", MIN_STAKE), hex"00");
        vm.prank(ru);
        (bool okR,) = address(refSide.staking).call(cd);
        vm.prank(hu);
        (bool okH,) = address(huffSide.staking).call(cd);
        assertFalse(okR, "ref trailing reverts");
        assertFalse(okH, "huff trailing reverts");
    }

    function test_claim_trailing_bytes_revert() public {
        bytes memory cd = bytes.concat(abi.encodeWithSignature("claim()"), hex"00");
        (bool okR,) = address(refSide.staking).call(cd);
        (bool okH,) = address(huffSide.staking).call(cd);
        assertFalse(okR);
        assertFalse(okH);
    }

    function test_views_trailing_bytes_ok() public {
        bytes memory cd = bytes.concat(abi.encodeWithSignature("totalStaked()"), hex"deadbeef");
        (bool okR, bytes memory rr) = address(refSide.staking).staticcall(cd);
        (bool okH, bytes memory rh) = address(huffSide.staking).staticcall(cd);
        assertEq(okR, okH, "view trailing success");
        assertTrue(okR, "views ignore trailing");
        assertEq(rr, rh, "view trailing data");
        // new plain getters also ignore trailing calldata
        bytes memory cdN = bytes.concat(abi.encodeWithSignature("totalNotified()"), hex"deadbeef");
        (okR, rr) = address(refSide.staking).staticcall(cdN);
        (okH, rh) = address(huffSide.staking).staticcall(cdN);
        assertTrue(okR && okH, "totalNotified ignores trailing");
        assertEq(rr, rh, "totalNotified trailing data");
        bytes memory cdC = bytes.concat(abi.encodeWithSignature("totalClaimed()"), hex"beef");
        (okR, rr) = address(refSide.staking).staticcall(cdC);
        (okH, rh) = address(huffSide.staking).staticcall(cdC);
        assertTrue(okR && okH, "totalClaimed ignores trailing");
        assertEq(rr, rh, "totalClaimed trailing data");
        // bountyReserve getter ignores trailing; per-side addresses differ,
        // compare each against its own reserve
        bytes memory cdB = bytes.concat(abi.encodeWithSignature("bountyReserve()"), hex"00ff");
        (okR, rr) = address(refSide.staking).staticcall(cdB);
        (okH, rh) = address(huffSide.staking).staticcall(cdB);
        assertTrue(okR && okH, "bountyReserve ignores trailing");
        assertEq(abi.decode(rr, (address)), address(refSide.reserve), "ref bountyReserve value");
        assertEq(abi.decode(rh, (address)), address(huffSide.reserve), "huff bountyReserve value");
    }

    function test_dirty_address_reverts() public {
        // dirty high bits in address arg of staked/earned/userRPT/rewards
        bytes32 dirty = bytes32(uint256(uint160(makeAddr("x"))) | (uint256(1) << 255));
        bytes memory cd = bytes.concat(hex"98807d84", dirty);
        (bool okR,) = address(refSide.staking).staticcall(cd);
        (bool okH,) = address(huffSide.staking).staticcall(cd);
        assertFalse(okR, "ref dirty reverts");
        assertFalse(okH, "huff dirty reverts");
    }

    function test_truncated_earned_reverts() public {
        bytes memory cd = bytes.concat(hex"008cc262", new bytes(10));
        (bool okR,) = address(refSide.staking).staticcall(cd);
        (bool okH,) = address(huffSide.staking).staticcall(cd);
        assertFalse(okR);
        assertFalse(okH);
    }

    // ==================================================================
    // Raw Huff slot assertions
    // ==================================================================
    function test_raw_slot_packing() public {
        address hu = makeAddr("ruSL");
        _fundUserBoth(hu, hu, 10 ether);
        vm.prank(hu);
        huffSide.staking.stake(2 ether);
        vm.warp(block.timestamp + 2);
        vm.deal(huffSide.router, 31 ether);
        vm.prank(huffSide.router);
        huffSide.staking.notifyReward{value: 30 ether}();
        // slot0: totalStaked in low 128, spare high bits zero
        bytes32 s0 = vm.load(address(huffSide.staking), bytes32(0));
        assertEq(uint256(s0) >> 128, 0, "slot0 spare bits zero");
        assertEq(uint256(s0) & type(uint128).max, 2 ether, "slot0 low 128");
        // slot2 packing: pf | rate<<64 | lut<<192
        bytes32 s2 = vm.load(address(huffSide.staking), bytes32(uint256(2)));
        uint256 pf = uint256(s2) & type(uint64).max;
        uint256 rate = (uint256(s2) >> 64) & type(uint128).max;
        uint256 lut = uint256(s2) >> 192;
        assertEq(pf, lut + DRIP, "pf = lut + DRIP");
        assertEq(rate, (30 ether) / DRIP, "rate exact");
        // mapping slot: staked[hu] = keccak256(abi.encode(hu, 3))
        bytes32 mslot = keccak256(abi.encode(hu, uint256(3)));
        bytes32 mv = vm.load(address(huffSide.staking), mslot);
        assertEq(uint256(mv), 2 ether, "mapping raw slot");
    }

    // ==================================================================
    // Hostile token matrix
    // ==================================================================
    function _deployHostileBoth(uint256 mode) internal returns (HostileToken tr, HostileToken th, IStakingMin sr, IStakingMin sh) {
        tr = new HostileToken(mode);
        th = new HostileToken(mode);
        // reference with hostile token
        sr = IStakingMin(address(
            new SeatStaking(address(tr), refSide.router, MIN_STAKE, address(refSide.reserve))
        ));
        sh = _deployHuff(address(th), huffSide.router, MIN_STAKE, address(huffSide.reserve));
    }

    function test_hostile_transferFrom_false() public {
        (HostileToken tr, HostileToken th, IStakingMin sr, IStakingMin sh) = _deployHostileBoth(1);
        address ru = makeAddr("ruH1");
        address hu = makeAddr("huH1");
        tr.mint(ru, 1 ether);
        th.mint(hu, 1 ether);
        vm.prank(ru);
        tr.approve(address(sr), type(uint256).max);
        vm.prank(hu);
        th.approve(address(sh), type(uint256).max);
        vm.prank(ru);
        (bool okR,) = address(sr).call(abi.encodeWithSignature("stake(uint256)", MIN_STAKE));
        vm.prank(hu);
        (bool okH,) = address(sh).call(abi.encodeWithSignature("stake(uint256)", MIN_STAKE));
        assertFalse(okR, "ref false xferFrom reverts");
        assertFalse(okH, "huff false xferFrom reverts");
    }

    function test_hostile_dirty_bool() public {
        (HostileToken tr, HostileToken th, IStakingMin sr, IStakingMin sh) = _deployHostileBoth(2);
        address ru = makeAddr("ruH2");
        address hu = makeAddr("huH2");
        tr.mint(ru, 1 ether);
        th.mint(hu, 1 ether);
        vm.prank(ru);
        tr.approve(address(sr), type(uint256).max);
        vm.prank(hu);
        th.approve(address(sh), type(uint256).max);
        vm.prank(ru);
        (bool okR,) = address(sr).call(abi.encodeWithSignature("stake(uint256)", MIN_STAKE));
        vm.prank(hu);
        (bool okH,) = address(sh).call(abi.encodeWithSignature("stake(uint256)", MIN_STAKE));
        assertEq(okR, okH, "dirty bool success match");
    }

    function test_hostile_short_return() public {
        (HostileToken tr, HostileToken th, IStakingMin sr, IStakingMin sh) = _deployHostileBoth(3);
        address ru = makeAddr("ruH3");
        address hu = makeAddr("huH3");
        tr.mint(ru, 1 ether);
        th.mint(hu, 1 ether);
        vm.prank(ru);
        tr.approve(address(sr), type(uint256).max);
        vm.prank(hu);
        th.approve(address(sh), type(uint256).max);
        vm.prank(ru);
        (bool okR,) = address(sr).call(abi.encodeWithSignature("stake(uint256)", MIN_STAKE));
        vm.prank(hu);
        (bool okH,) = address(sh).call(abi.encodeWithSignature("stake(uint256)", MIN_STAKE));
        assertEq(okR, okH, "short return success match");
    }

    function test_hostile_revert_data_bubble() public {
        (HostileToken tr, HostileToken th, IStakingMin sr, IStakingMin sh) = _deployHostileBoth(4);
        address ru = makeAddr("ruH4");
        address hu = makeAddr("huH4");
        tr.mint(ru, 1 ether);
        th.mint(hu, 1 ether);
        vm.prank(ru);
        tr.approve(address(sr), type(uint256).max);
        vm.prank(hu);
        th.approve(address(sh), type(uint256).max);
        vm.prank(ru);
        (bool okR, bytes memory rdR) = address(sr).call(abi.encodeWithSignature("stake(uint256)", MIN_STAKE));
        vm.prank(hu);
        (bool okH, bytes memory rdH) = address(sh).call(abi.encodeWithSignature("stake(uint256)", MIN_STAKE));
        assertFalse(okR);
        assertFalse(okH);
        assertEq(rdR, rdH, "bubbled revert data must match verbatim");
    }

    function test_hostile_nomove_custody() public {
        (HostileToken tr, HostileToken th, IStakingMin sr, IStakingMin sh) = _deployHostileBoth(5);
        address ru = makeAddr("ruH5");
        address hu = makeAddr("huH5");
        tr.mint(ru, 1 ether);
        th.mint(hu, 1 ether);
        vm.prank(ru);
        tr.approve(address(sr), type(uint256).max);
        vm.prank(hu);
        th.approve(address(sh), type(uint256).max);
        vm.prank(ru);
        (bool okR,) = address(sr).call(abi.encodeWithSignature("stake(uint256)", MIN_STAKE));
        vm.prank(hu);
        (bool okH,) = address(sh).call(abi.encodeWithSignature("stake(uint256)", MIN_STAKE));
        assertFalse(okR, "ref no-move custody reverts");
        assertFalse(okH, "huff no-move custody reverts");
    }

    // ==================================================================
    // Multi-user pro-rata + notify/settle fuzz-ish sequence
    // ==================================================================
    function test_two_stakers_prorata() public {
        address r1 = makeAddr("r1");
        address h1 = makeAddr("h1");
        address r2 = makeAddr("r2");
        address h2 = makeAddr("h2");
        _fundUserBoth(r1, h1, 10 ether);
        _fundUserBoth(r2, h2, 10 ether);
        vm.prank(r1);
        refSide.staking.stake(3 ether);
        vm.prank(h1);
        huffSide.staking.stake(3 ether);
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        // second joins mid-period
        vm.warp(block.timestamp + 10 days);
        vm.prank(r2);
        refSide.staking.stake(1 ether);
        vm.prank(h2);
        huffSide.staking.stake(1 ether);
        // no backlog for late joiner
        assertEq(refSide.staking.earned(r2), huffSide.staking.earned(h2), "late joiner immediate");
        vm.warp(block.timestamp + 20 days);
        assertEq(refSide.staking.earned(r1), huffSide.staking.earned(h1), "u1 end");
        assertEq(refSide.staking.earned(r2), huffSide.staking.earned(h2), "u2 end");
        _assertStateEq();
    }

    function test_notify_after_expiry_rollover() public {
        address ru = makeAddr("ruX");
        address hu = makeAddr("huX");
        _fundUserBoth(ru, hu, 10 ether);
        vm.prank(ru);
        refSide.staking.stake(1 ether);
        vm.prank(hu);
        huffSide.staking.stake(1 ether);
        vm.warp(block.timestamp + 2);
        _notifyBoth(30 ether);
        // let it fully expire then notify again — fresh rate, no leftover
        vm.warp(block.timestamp + DRIP + 10 days);
        _notifyBoth(60 ether);
        _assertStateEq();
        assertEq(uint256(refSide.staking.rewardRate()), (60 ether) / DRIP, "fresh rate exact");
    }

    // ==================================================================
    // Fuzz: op-sequence differential fuzz (stake/unstake/claim/notify/
    // sweep/setLocked/warp/forced-ETH). Success/failure equality is the
    // invariant even at edges; logs, balances and full state compared.
    // Must pass at --fuzz-runs 1000.
    // ==================================================================
    function testFuzz_op_sequence(uint256 seed) public {
        address u = makeAddr("fzUser");
        vm.deal(u, 100 ether);
        _fundUserBoth(u, u, 200 ether);
        uint256 ops = 20;
        for (uint256 i = 0; i < ops; i++) {
            uint256 x = uint256(keccak256(abi.encode(seed, i)));
            uint256 op = x % 8;
            if (op == 0) {
                // stake: 0.05 .. ~100 ether (below-min edges included)
                uint256 amt = (x % 100 ether) / 20 + 1;
                _bothCallLogs(u, abi.encodeWithSignature("stake(uint256)", amt), 0);
            } else if (op == 1) {
                // unstake: 1 wei .. ~100 ether (overdraw edges included)
                uint256 amt = (x / 256) % 100 ether + 1;
                _bothCallLogs(u, abi.encodeWithSignature("unstake(uint256)", amt), 0);
            } else if (op == 2) {
                _bothCallLogs(u, abi.encodeWithSignature("claim()"), 0);
            } else if (op == 3) {
                // notify: 0 .. 5 ether (dust-revert edges included)
                uint256 v = (x / 256) % (5 ether);
                _notifyBoth(v);
            } else if (op == 4) {
                _bothCallLogs(u, abi.encodeWithSignature("sweepSurplus()"), 0);
            } else if (op == 5) {
                // setLocked: mostly sane amounts/unlocks; sometimes huge
                // (>2^128) amounts; sometimes unlock = 0 (never locked).
                uint256 amt = (x / 256) % 150 ether;
                if ((x >> 200) % 4 == 0) amt += uint256(1) << 130;
                uint64 unlock;
                if ((x >> 128) % 4 == 0) {
                    unlock = 0;
                } else {
                    unlock = uint64(block.timestamp + (x / 65536) % 40 days + 1);
                }
                refSide.reserve.setLocked(amt, unlock);
                huffSide.reserve.setLocked(amt, unlock);
            } else if (op == 6) {
                // warp: 1s .. 4d per op; ~20 ops => well under ~40d cumulative
                vm.warp(block.timestamp + (x / 256) % (4 days) + 1);
            } else {
                // forced ETH: 1 wei .. 1 ether straight onto the contract
                uint256 v = (x / 256) % (1 ether) + 1;
                vm.deal(address(refSide.staking), address(refSide.staking).balance + v);
                vm.deal(address(huffSide.staking), address(huffSide.staking).balance + v);
            }
            _assertStateEq();
            assertEq(
                address(refSide.staking).balance,
                address(huffSide.staking).balance,
                "staking eth balance"
            );
            assertEq(refSide.router.balance, huffSide.router.balance, "router eth balance");
        }
        // terminal user-state equality
        assertEq(uint256(refSide.staking.staked(u)), uint256(huffSide.staking.staked(u)), "final staked");
        assertEq(refSide.staking.earned(u), huffSide.staking.earned(u), "final earned");
    }

    // ==================================================================
    // Fuzz: single-release exactness over (stake, notify, warp)
    // ==================================================================
    function testFuzz_single_cycle_exact(uint96 stakeAmt, uint96 notifyAmt, uint32 warpTo) public {
        vm.assume(stakeAmt >= MIN_STAKE && stakeAmt < 1e24);
        vm.assume(notifyAmt > DRIP && notifyAmt < 1e22);
        vm.assume(warpTo > 0 && warpTo < 200 days);
        address ru = makeAddr("fuzzR");
        address hu = makeAddr("fuzzH");
        _fundUserBoth(ru, hu, uint256(stakeAmt) * 2);
        vm.prank(ru);
        refSide.staking.stake(stakeAmt);
        vm.prank(hu);
        huffSide.staking.stake(stakeAmt);
        vm.warp(block.timestamp + 2);
        _notifyBoth(notifyAmt);
        vm.warp(block.timestamp + warpTo);
        assertEq(refSide.staking.earned(ru), huffSide.staking.earned(hu), "fuzz earned mismatch");
        _assertStateEq();
    }
}
