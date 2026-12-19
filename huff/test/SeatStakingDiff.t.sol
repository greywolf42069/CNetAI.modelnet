// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

// Differential tests: Huff SeatStaking (creation bytecode read from
// SeatStaking.creation.bin, compiled by pinned hnc) vs Solidity
// reference ref/reference/SeatStaking.sol.
// Same inputs -> same success/failure, same returndata on success, same
// logs (topics+data, per-side addresses normalized), same balances /
// raw slot state. Known intentional divergence: revert DATA (reference
// has reason strings and overflow panics, Huff reverts empty) EXCEPT
// bubbled callee revert data, which must match verbatim.
//
// Genesis surface (Wolf rulings 2026-12-18/19): NO voting at all,
// BountyReserve deleted (reserve share 0%), staking reward share 0%.
// SeatStaking is custody only: 2-arg constructor (seatToken,
// minStakeWad), 64-byte trailer, stake/unstake with balance-delta
// custody checks, staked/totalStaked for forum gating and future
// host-pay multiplier accounting. No reward accumulator, drip, claim,
// notify, sweep, ETH path, or lockup of any kind; host pay ships
// later after audit as its own stage, not in genesis. The old
// reward/voting/reserve selectors are asserted to revert on BOTH
// implementations below.

import "forge-std/Test.sol";
import "ref/reference/SeatStaking.sol";

interface IStakingMin {
    function seatToken() external view returns (address);
    function MIN_STAKE() external view returns (uint256);
    function minStake() external view returns (uint256);
    function totalStaked() external view returns (uint128);
    function staked(address) external view returns (uint128);
    function stake(uint256) external;
    function unstake(uint256) external;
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
    mapping(address => uint256) internal _bal;
    mapping(address => mapping(address => uint256)) public allowance;

    function balanceOf(address who) external view returns (uint256) {
        if (mode == 7) {
            assembly {
                mstore(0, 0xdeadbeef00000000000000000000000000000000000000000000000000000000)
                revert(0, 32)
            }
        }
        if (mode == 8) {
            assembly {
                mstore(0, 1)
                return(0, 16)
            }
        }
        return _bal[who];
    }

    constructor(uint256 m) {
        mode = m;
    }

    function setMode(uint256 m) external {
        mode = m;
    }

    function mint(address to, uint256 amount) external {
        _bal[to] += amount;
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
            _bal[msg.sender] += amount; // balance INCREASES
            return true;
        }
        require(_bal[msg.sender] >= amount, "bal");
        _bal[msg.sender] -= amount;
        _bal[to] += amount;
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        uint256 m = mode;
        _maybeRevert(m);
        if (_dirtyOrShort(m)) return true;
        if (m == 1) return false;
        if (m == 5) return true;
        require(allowance[from][msg.sender] >= amount, "allow");
        require(_bal[from] >= amount, "bal");
        allowance[from][msg.sender] -= amount;
        _bal[from] -= amount;
        _bal[to] += amount;
        return true;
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
            uint256 b = _bal[who];
            assembly {
                mstore(0, b)
                return(0, 32)
            }
        }
        revert("nope");
    }
}

contract SeatStakingDiffTest is Test {
    uint256 internal constant MIN_STAKE = 0.1e18;

    struct Side {
        IStakingMin staking;
        MockToken token;
    }

    Side internal refSide;
    Side internal huffSide;

    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");

    event Staked(address indexed who, uint256 amount);
    event Unstaked(address indexed who, uint256 amount);

    function setUp() public {
        refSide.token = new MockToken();
        huffSide.token = new MockToken();
        refSide.staking = IStakingMin(address(new SeatStaking(address(refSide.token), MIN_STAKE)));
        huffSide.staking = _deployHuff(address(huffSide.token), MIN_STAKE);
    }

    // ------------------------------------------------------------------
    // Huff deployment from artifact
    // ------------------------------------------------------------------
    function _creationCode() internal view returns (bytes memory) {
        return _parseHex(vm.readFile("SeatStaking.creation.bin"));
    }

    function _runtimeTemplate() internal view returns (bytes memory) {
        return _parseHex(vm.readFile("SeatStaking.runtime.bin"));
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

    function _deployHuffRawValue(bytes memory rawArgs, uint256 value) internal returns (address deployed) {
        bytes memory init = abi.encodePacked(_creationCode(), rawArgs);
        assembly {
            deployed := create(value, add(init, 0x20), mload(init))
        }
    }

    function _deployHuff(address tok, uint256 mn) internal returns (IStakingMin) {
        address d = _deployHuffRaw(abi.encode(tok, mn));
        require(d != address(0), "huff deploy failed");
        return IStakingMin(d);
    }

    // ------------------------------------------------------------------
    // Differential core: same call both sides, compare outcome + logs
    // (emitter normalized; indexed topics are user addresses, identical
    // on both sides by construction) + state.
    // ------------------------------------------------------------------
    function _both(address sender, bytes memory data) internal returns (bool ok) {
        return _both(sender, data, 0);
    }

    function _both(address sender, bytes memory data, uint256 value) internal returns (bool ok) {
        vm.deal(sender, value + 1 ether);
        vm.recordLogs();
        vm.prank(sender);
        (bool okR, bytes memory retR) = address(refSide.staking).call{value: value}(data);
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        vm.deal(sender, value + 1 ether);
        vm.recordLogs();
        vm.prank(sender);
        (bool okH, bytes memory retH) = address(huffSide.staking).call{value: value}(data);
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

    function _assertStateEq() internal view {
        assertEq(
            uint256(huffSide.staking.totalStaked()),
            uint256(refSide.staking.totalStaked()),
            "totalStaked"
        );
        assertEq(
            uint256(huffSide.staking.staked(alice)),
            uint256(refSide.staking.staked(alice)),
            "staked alice"
        );
        assertEq(
            uint256(huffSide.staking.staked(bob)),
            uint256(refSide.staking.staked(bob)),
            "staked bob"
        );
        // custody: staking token balance == totalStaked on both sides
        assertEq(
            huffSide.token.balanceOf(address(huffSide.staking)),
            uint256(huffSide.staking.totalStaked()),
            "huff custody"
        );
        assertEq(
            refSide.token.balanceOf(address(refSide.staking)),
            uint256(refSide.staking.totalStaked()),
            "ref custody"
        );
        assertEq(
            huffSide.token.balanceOf(alice), refSide.token.balanceOf(alice), "alice token bal"
        );
        assertEq(huffSide.token.balanceOf(bob), refSide.token.balanceOf(bob), "bob token bal");
        // no ETH ever enters or leaves staking
        assertEq(address(huffSide.staking).balance, 0, "huff eth balance");
        assertEq(address(refSide.staking).balance, 0, "ref eth balance");
        // Huff raw slots: slot0 totalStaked; mapping at keccak256(addr,1)
        assertEq(
            vm.load(address(huffSide.staking), bytes32(0)),
            bytes32(uint256(huffSide.staking.totalStaked())),
            "huff slot0"
        );
        bytes32 aliceSlot = keccak256(abi.encode(alice, uint256(1)));
        assertEq(
            vm.load(address(huffSide.staking), aliceSlot),
            bytes32(uint256(huffSide.staking.staked(alice))),
            "huff staked slot"
        );
    }

    function _fund(address u, uint256 amount) internal {
        refSide.token.mint(u, amount);
        huffSide.token.mint(u, amount);
        vm.prank(u);
        refSide.token.approve(address(refSide.staking), type(uint256).max);
        vm.prank(u);
        huffSide.token.approve(address(huffSide.staking), type(uint256).max);
    }

    function _stakeData(uint256 amt) internal pure returns (bytes memory) {
        return abi.encodeCall(IStakingMin.stake, (amt));
    }

    function _unstakeData(uint256 amt) internal pure returns (bytes memory) {
        return abi.encodeCall(IStakingMin.unstake, (amt));
    }

    // ==================================================================
    // Constructor matrix (2-arg, 64-byte trailer)
    // ==================================================================
    function test_ctor_valid() public view {
        assertEq(huffSide.staking.minStake(), MIN_STAKE);
        assertEq(huffSide.staking.MIN_STAKE(), MIN_STAKE);
        assertEq(refSide.staking.minStake(), MIN_STAKE);
        assertEq(refSide.staking.MIN_STAKE(), MIN_STAKE);
        assertEq(huffSide.staking.seatToken(), address(huffSide.token));
        assertEq(refSide.staking.seatToken(), address(refSide.token));
        assertEq(uint256(huffSide.staking.totalStaked()), 0);
        assertEq(uint256(huffSide.staking.staked(alice)), 0);
        // deployed code = runtime template + 64-byte immutable trailer
        assertEq(
            address(huffSide.staking).code.length,
            _runtimeTemplate().length + 64,
            "huff deployed codesize"
        );
    }

    function test_ctor_minStake_exact_equality() public {
        address tok = address(refSide.token);
        assertEq(_deployHuffRaw(abi.encode(tok, MIN_STAKE + 1)), address(0));
        assertEq(_deployHuffRaw(abi.encode(tok, MIN_STAKE - 1)), address(0));
        assertEq(_deployHuffRaw(abi.encode(tok, uint256(0))), address(0));
        vm.expectRevert();
        new SeatStaking(tok, MIN_STAKE + 1);
        vm.expectRevert();
        new SeatStaking(tok, MIN_STAKE - 1);
        vm.expectRevert();
        new SeatStaking(tok, 0);
    }

    function test_ctor_zero_token() public {
        assertEq(_deployHuffRaw(abi.encode(address(0), MIN_STAKE)), address(0));
        vm.expectRevert();
        new SeatStaking(address(0), MIN_STAKE);
    }

    function test_ctor_dirty_high_bits_token() public {
        bytes32 dirtyTok = bytes32((uint256(1) << 200) | uint256(uint160(address(refSide.token))));
        bytes memory args = abi.encodePacked(dirtyTok, bytes32(MIN_STAKE));
        assertEq(_deployHuffRaw(args), address(0), "huff dirty token deployed");
        bytes memory initRef = abi.encodePacked(type(SeatStaking).creationCode, args);
        address deployedRef;
        assembly {
            deployedRef := create(0, add(initRef, 0x20), mload(initRef))
        }
        assertEq(deployedRef, address(0), "ref dirty token deployed");
    }

    function test_ctor_callvalue_reverts() public {
        vm.deal(address(this), 2 ether);
        bytes memory args = abi.encode(address(refSide.token), MIN_STAKE);
        assertEq(_deployHuffRawValue(args, 1 ether), address(0), "huff payable ctor");
        bytes memory initRef = abi.encodePacked(type(SeatStaking).creationCode, args);
        address deployedRef;
        assembly {
            deployedRef := create(1000000000000000000, add(initRef, 0x20), mload(initRef))
        }
        assertEq(deployedRef, address(0), "ref payable ctor");
    }

    // ==================================================================
    // Dispatcher / calldata discipline
    // ==================================================================
    function test_empty_calldata_reverts() public {
        assertFalse(_both(alice, hex""));
        assertFalse(_both(alice, hex"", 1 ether)); // no receive(): ETH refused
    }

    function test_short_calldata_reverts() public {
        assertFalse(_both(alice, hex"aa"));
        assertFalse(_both(alice, hex"aabb"));
        assertFalse(_both(alice, hex"aabbcc"));
    }

    function test_unknown_selector_reverts() public {
        assertFalse(_both(alice, hex"deadbeef"));
        assertFalse(_both(alice, abi.encodeWithSignature("nonexistent()")));
    }

    function test_value_to_nonpayable_reverts() public {
        _fund(alice, 10 ether);
        assertFalse(_both(alice, _stakeData(1 ether), 1 wei));
        assertFalse(_both(alice, _unstakeData(1 ether), 1 wei));
        assertFalse(_both(alice, abi.encodeCall(IStakingMin.totalStaked, ()), 1 wei));
    }

    function test_old_reward_voting_reserve_surfaces_revert() public {
        // Staking share 0%, no voting, no reserve: every former reward /
        // drip / claim / notify / sweep / vote-lock / reserve getter
        // must revert on BOTH implementations.
        string[14] memory sigs = [
            "claim()",
            "notifyReward()",
            "sweepSurplus()",
            "earned(address)",
            "rewardPerToken()",
            "rewardPerTokenStored()",
            "periodFinish()",
            "rewardRate()",
            "lastUpdateTime()",
            "totalNotified()",
            "totalClaimed()",
            "feeRouter()",
            "bountyReserve()",
            "lockedWeight(address)"
        ];
        for (uint256 i = 0; i < sigs.length; i++) {
            bytes memory data = bytes(sigs[i]).length > 7
                && keccak256(bytes(sigs[i])) != keccak256(bytes("claim()"))
                ? abi.encodeWithSignature(sigs[i], alice)
                : abi.encodeWithSignature(sigs[i]);
            // address-arg sigs get an arg word; no-arg sigs get none.
            // Either way the selector is unknown to both dispatchers.
            assertFalse(_both(alice, data), sigs[i]);
        }
        assertFalse(_both(alice, abi.encodeWithSignature("notifyReward()"), 1 ether));
        assertFalse(_both(alice, abi.encodeWithSignature("DRIP_DURATION()")));
        assertFalse(_both(alice, abi.encodeWithSignature("userRPT(address)", alice)));
        assertFalse(_both(alice, abi.encodeWithSignature("rewards(address)", alice)));
    }

    function test_stake_unstake_trailing_bytes_revert() public {
        _fund(alice, 10 ether);
        assertFalse(_both(alice, abi.encodePacked(_stakeData(1 ether), hex"00")));
        assertTrue(_both(alice, _stakeData(1 ether)));
        assertFalse(_both(alice, abi.encodePacked(_unstakeData(1 ether), hex"00")));
        // truncated stake calldata reverts
        bytes memory full = _stakeData(1 ether);
        bytes memory t35 = new bytes(35);
        for (uint256 i = 0; i < 35; i++) t35[i] = full[i];
        assertFalse(_both(alice, t35));
    }

    function test_views_trailing_bytes_ok() public {
        assertTrue(_both(alice, abi.encodePacked(abi.encodeCall(IStakingMin.totalStaked, ()), hex"00")));
        assertTrue(_both(alice, abi.encodePacked(abi.encodeCall(IStakingMin.minStake, ()), hex"00")));
        assertTrue(_both(alice, abi.encodePacked(abi.encodeCall(IStakingMin.MIN_STAKE, ()), hex"00")));
        assertTrue(
            _both(alice, abi.encodePacked(abi.encodeCall(IStakingMin.staked, (alice)), hex"00"))
        );
        // seatToken() differs per side; check success + own token per side
        bytes memory data = abi.encodePacked(abi.encodeCall(IStakingMin.seatToken, ()), hex"00");
        (bool okR, bytes memory retR) = address(refSide.staking).staticcall(data);
        (bool okH, bytes memory retH) = address(huffSide.staking).staticcall(data);
        assertTrue(okR && okH, "seatToken trailing");
        assertEq(abi.decode(retR, (address)), address(refSide.token));
        assertEq(abi.decode(retH, (address)), address(huffSide.token));
    }

    function test_staked_dirty_address_reverts() public {
        bytes memory dirty = abi.encodePacked(
            IStakingMin.staked.selector, bytes32((uint256(1) << 200) | uint256(uint160(alice)))
        );
        assertFalse(_both(alice, dirty));
        // truncated staked(address) reverts
        bytes memory full = abi.encodeCall(IStakingMin.staked, (alice));
        bytes memory t35 = new bytes(35);
        for (uint256 i = 0; i < 35; i++) t35[i] = full[i];
        assertFalse(_both(alice, t35));
    }

    // ==================================================================
    // Stake / unstake custody
    // ==================================================================
    function test_stake_below_min_reverts() public {
        _fund(alice, 10 ether);
        assertFalse(_both(alice, _stakeData(0)));
        assertFalse(_both(alice, _stakeData(MIN_STAKE - 1)));
        assertEq(uint256(refSide.staking.totalStaked()), 0);
    }

    function test_stake_exactly_min() public {
        _fund(alice, 10 ether);
        assertTrue(_both(alice, _stakeData(MIN_STAKE)));
        assertEq(uint256(refSide.staking.staked(alice)), MIN_STAKE);
        assertEq(uint256(refSide.staking.totalStaked()), MIN_STAKE);
    }

    function test_stake_u128max_plus_one_reverts() public {
        _fund(alice, type(uint256).max / 2);
        assertFalse(_both(alice, _stakeData(uint256(type(uint128).max) + 1)));
        assertEq(uint256(refSide.staking.totalStaked()), 0);
    }

    function test_stake_unstake_roundtrip() public {
        _fund(alice, 10 ether);
        _fund(bob, 10 ether);
        assertTrue(_both(alice, _stakeData(3 ether)));
        assertTrue(_both(bob, _stakeData(2 ether)));
        assertEq(uint256(refSide.staking.totalStaked()), 5 ether);
        // unstake anytime, partial then full; no lockup, no rewards owed
        assertTrue(_both(alice, _unstakeData(1 ether)));
        assertEq(uint256(refSide.staking.staked(alice)), 2 ether);
        assertTrue(_both(alice, _unstakeData(2 ether)));
        assertTrue(_both(bob, _unstakeData(2 ether)));
        assertEq(uint256(refSide.staking.totalStaked()), 0);
        assertEq(refSide.token.balanceOf(alice), 10 ether);
        assertEq(refSide.token.balanceOf(bob), 10 ether);
    }

    function test_unstake_reverts() public {
        _fund(alice, 10 ether);
        assertFalse(_both(alice, _unstakeData(0)));
        assertFalse(_both(alice, _unstakeData(1 ether))); // nothing staked
        assertTrue(_both(alice, _stakeData(1 ether)));
        assertFalse(_both(alice, _unstakeData(1 ether + 1))); // overdraw
        assertFalse(_both(bob, _unstakeData(1 ether))); // not bob's stake
        assertEq(uint256(refSide.staking.staked(alice)), 1 ether);
    }

    function test_stake_without_balance_or_allowance_reverts() public {
        // alice funded on neither side
        assertFalse(_both(alice, _stakeData(1 ether)));
        // balance but no allowance
        refSide.token.mint(alice, 5 ether);
        huffSide.token.mint(alice, 5 ether);
        assertFalse(_both(alice, _stakeData(1 ether)));
        assertEq(uint256(refSide.staking.totalStaked()), 0);
    }

    function test_no_rewards_accrue_over_time() public {
        // Pure staking earns zero: warp far forward, unstake returns
        // exactly the principal, contract holds no ETH to distribute.
        _fund(alice, 10 ether);
        assertTrue(_both(alice, _stakeData(4 ether)));
        vm.warp(block.timestamp + 3650 days);
        assertTrue(_both(alice, _unstakeData(4 ether)));
        assertEq(refSide.token.balanceOf(alice), 10 ether, "principal only");
        assertEq(address(refSide.staking).balance, 0);
    }

    function test_two_stakers_independent() public {
        _fund(alice, 10 ether);
        _fund(bob, 10 ether);
        assertTrue(_both(alice, _stakeData(6 ether)));
        assertTrue(_both(bob, _stakeData(1 ether)));
        assertTrue(_both(bob, _unstakeData(1 ether)));
        assertEq(uint256(refSide.staking.staked(alice)), 6 ether);
        assertEq(uint256(refSide.staking.totalStaked()), 6 ether);
    }

    // ==================================================================
    // Hostile token matrix (custody balance-delta checks)
    // ==================================================================
    function _deployHostilePair(uint256 mode)
        internal
        returns (IStakingMin sr, IStakingMin sh, HostileToken tr, HostileToken th)
    {
        tr = new HostileToken(mode);
        th = new HostileToken(mode);
        sr = IStakingMin(address(new SeatStaking(address(tr), MIN_STAKE)));
        sh = _deployHuff(address(th), MIN_STAKE);
        tr.mint(alice, 100 ether);
        th.mint(alice, 100 ether);
        vm.prank(alice);
        tr.approve(address(sr), type(uint256).max);
        vm.prank(alice);
        th.approve(address(sh), type(uint256).max);
    }

    function _hostileStake(uint256 mode) internal returns (bool okR, bool okH) {
        (IStakingMin sr, IStakingMin sh,,) = _deployHostilePair(mode);
        vm.prank(alice);
        (okR,) = address(sr).call(_stakeData(1 ether));
        vm.prank(alice);
        (okH,) = address(sh).call(_stakeData(1 ether));
        assertEq(okH, okR, "hostile stake success mismatch");
        assertEq(uint256(sh.totalStaked()), uint256(sr.totalStaked()), "hostile totalStaked");
        assertEq(uint256(sh.staked(alice)), uint256(sr.staked(alice)), "hostile staked");
    }

    function test_hostile_transferFrom_false() public {
        (bool okR, bool okH) = _hostileStake(1);
        assertFalse(okR);
        assertFalse(okH);
    }

    function test_hostile_dirty_bool() public {
        (bool okR, bool okH) = _hostileStake(2);
        assertFalse(okR);
        assertFalse(okH);
    }

    function test_hostile_short_return() public {
        (bool okR, bool okH) = _hostileStake(3);
        assertFalse(okR);
        assertFalse(okH);
    }

    function test_hostile_revert_data_bubble() public {
        (IStakingMin sr, IStakingMin sh,,) = _deployHostilePair(4);
        vm.prank(alice);
        (bool okR, bytes memory retR) = address(sr).call(_stakeData(1 ether));
        vm.prank(alice);
        (bool okH, bytes memory retH) = address(sh).call(_stakeData(1 ether));
        assertFalse(okR);
        assertFalse(okH);
        // bubbled callee revert data matches verbatim (documented exception)
        assertEq(retH, retR, "bubbled revert data");
    }

    function test_hostile_nomove_custody() public {
        (bool okR, bool okH) = _hostileStake(5);
        assertFalse(okR, "no-move transferFrom must fail custody check");
        assertFalse(okH);
    }

    function test_hostile_balanceOf_reverts() public {
        (bool okR, bool okH) = _hostileStake(7);
        assertFalse(okR);
        assertFalse(okH);
    }

    function test_hostile_balanceOf_short_return() public {
        (bool okR, bool okH) = _hostileStake(8);
        assertFalse(okR);
        assertFalse(okH);
    }

    function test_hostile_unstake_modes() public {
        // stake well-behaved, then flip the token hostile for unstake
        for (uint256 mode = 1; mode <= 6; mode++) {
            (IStakingMin sr, IStakingMin sh, HostileToken tr, HostileToken th) =
                _deployHostilePair(0);
            vm.prank(alice);
            sr.stake(2 ether);
            vm.prank(alice);
            sh.stake(2 ether);
            tr.setMode(mode);
            th.setMode(mode);
            vm.prank(alice);
            (bool okR,) = address(sr).call(_unstakeData(1 ether));
            vm.prank(alice);
            (bool okH,) = address(sh).call(_unstakeData(1 ether));
            assertEq(okH, okR, "hostile unstake success mismatch");
            assertEq(uint256(sh.totalStaked()), uint256(sr.totalStaked()), "hostile unstake total");
            assertEq(uint256(sh.staked(alice)), uint256(sr.staked(alice)), "hostile unstake staked");
        }
    }

    // ==================================================================
    // Fuzz
    // ==================================================================
    function testFuzz_op_sequence(uint256 seed) public {
        _fund(alice, 1000 ether);
        _fund(bob, 1000 ether);
        uint256 s = seed;
        for (uint256 i = 0; i < 12; i++) {
            s = uint256(keccak256(abi.encode(s, i)));
            uint256 op = s % 4;
            address u = (s >> 8) % 2 == 0 ? alice : bob;
            uint256 amt = ((s >> 16) % 5 ether) + 1;
            if (op == 0) {
                _both(u, _stakeData(amt));
            } else if (op == 1) {
                _both(u, _unstakeData(amt));
            } else if (op == 2) {
                vm.warp(block.timestamp + ((s >> 24) % 365 days));
                _both(u, abi.encodeCall(IStakingMin.totalStaked, ()));
            } else {
                _both(u, abi.encodeCall(IStakingMin.staked, (u)));
            }
        }
    }

    function testFuzz_stake_unstake_exact(uint96 stakeAmt, uint96 unstakeAmt) public {
        uint256 amt = bound(uint256(stakeAmt), MIN_STAKE, 1000 ether);
        _fund(alice, 1000 ether);
        assertTrue(_both(alice, _stakeData(amt)));
        uint256 out = bound(uint256(unstakeAmt), 0, amt);
        if (out == 0) {
            assertFalse(_both(alice, _unstakeData(0)));
        } else {
            assertTrue(_both(alice, _unstakeData(out)));
        }
        assertEq(uint256(refSide.staking.staked(alice)), amt - out);
        assertEq(refSide.token.balanceOf(alice), 1000 ether - amt + out);
    }
}
