// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

// Differential tests: Huff FounderVesting (creation bytecode read from
// FounderVesting.creation.bin, compiled by pinned hnc — see input/README.md)
// vs Solidity reference ref/reference/FounderVesting.sol.
// Same inputs -> same success/failure, same returndata on success, same
// logs (topics+data), same balances / raw slot state.
// Known intentional divergence: revert DATA (reference has reason strings
// and overflow panics, Huff reverts empty) EXCEPT bubbled callee revert
// data, which must match verbatim. Success/failure, returndata, logs,
// balances and slots must match.
// Per-side mocks have DISTINCT addresses (shared-EOA double-pay bug class).

import "forge-std/Test.sol";
import "ref/reference/FounderVesting.sol";

interface IVestingMin {
    function beneficiary() external view returns (address);
    function seatToken() external view returns (address);
    function startTime() external view returns (uint64);
    function VESTING_DURATION() external view returns (uint64);
    function vestingDuration() external view returns (uint64);
    function ethReleased() external view returns (uint128);
    function seatReleased() external view returns (uint128);
    function totalEthReceived() external view returns (uint256);
    function totalSeatReceived() external view returns (uint256);
    function vestedEth() external view returns (uint256);
    function vestedSeat() external view returns (uint256);
    function release() external;
}

/// @dev Plain well-behaved ERC-20 mock (no hooks, exact ERC20 semantics).
contract MockSeatToken {
    string public constant name = "MockSeat";
    string public constant symbol = "MST";
    uint8 public constant decimals = 18;

    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;
    uint256 public totalSupply;

    event Transfer(address indexed from, address indexed to, uint256 value);
    event Approval(address indexed owner, address indexed spender, uint256 value);

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
        totalSupply += amount;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        require(balanceOf[msg.sender] >= amount, "bal");
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        emit Transfer(msg.sender, to, amount);
        return true;
    }

    function approve(address sp, uint256 amount) external returns (bool) {
        allowance[msg.sender][sp] = amount;
        emit Approval(msg.sender, sp, amount);
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        require(allowance[from][msg.sender] >= amount, "allow");
        require(balanceOf[from] >= amount, "bal");
        allowance[from][msg.sender] -= amount;
        balanceOf[from] -= amount;
        balanceOf[to] += amount;
        emit Transfer(from, to, amount);
        return true;
    }
}

/// @dev Hostile token: configurable pathological behaviors for balanceOf
///      and transfer. mode values:
///      0 = well behaved (real ledger moves, returns true)
///      1 = balanceOf reverts with data 0xdeadbeef...("hostile balof")
///      2 = balanceOf returns 16 bytes (short)
///      3 = transfer returns dirty bool 2
///      4 = transfer returns false
///      5 = transfer returns true but never moves balance (no-move)
///      6 = transfer INCREASES vesting balance (custody sub underflow)
///      7 = balanceOf returns 64 bytes (extra returndata, must be ignored)
///      8 = transfer reverts with data ("hostile xfer")
contract HostileToken {
    uint256 public mode;
    mapping(address => uint256) public balanceOf;
    bytes public revertData;

    constructor(uint256 mode_) {
        mode = mode_;
        revertData = hex"deadbeef0123456789";
    }

    function setMode(uint256 m) external {
        mode = m;
    }

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        uint256 m = mode;
        if (m == 8) {
            assembly {
                revert(0, 8) // first 8 bytes of revertData region are zeros;
            }
            // not reached
        }
        if (m == 3) {
            // dirty bool: return word 2 via assembly
            assembly {
                mstore(0, 2)
                return(0, 32)
            }
        }
        if (m == 4) return false;
        if (m == 5) return true; // no move
        if (m == 6) {
            balanceOf[msg.sender] += amount; // increase instead of decrease
            return true;
        }
        // well behaved (and mode 0): move if funded, else still succeed if 0
        if (balanceOf[msg.sender] >= amount) {
            balanceOf[msg.sender] -= amount;
            balanceOf[to] += amount;
        } else {
            revert("bal");
        }
        return true;
    }

    // custom revert with data for mode 8 handled in fallback-style wrapper:
    function transferRevertData(address, uint256) external {
        bytes memory d = revertData;
        assembly {
            revert(add(d, 0x20), mload(d))
        }
    }
}

/// @dev Hostile token shell for revert-with-data paths: reverting balanceOf
///      and transfer, exact revert data control.
contract RevertingToken {
    bytes public data;
    mapping(address => uint256) public balanceOf;

    constructor(bytes memory d) {
        data = d;
    }

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function transfer(address, uint256) external returns (bool) {
        bytes memory d = data;
        assembly {
            revert(add(d, 0x20), mload(d))
        }
    }
}

/// @dev Token whose balanceOf reverts with data.
contract RevertingBalOfToken {
    bytes public data;

    constructor(bytes memory d) {
        data = d;
    }

    function balanceOf(address) external view returns (uint256) {
        bytes memory d = data;
        assembly {
            revert(add(d, 0x20), mload(d))
        }
    }

    function transfer(address, uint256) external pure returns (bool) {
        return true;
    }
}

/// @dev Token with short (16-byte) balanceOf returndata.
contract ShortBalOfToken {
    function balanceOf(address) external pure returns (uint256) {
        assembly {
            mstore(0, 0)
            return(0, 16)
        }
    }

    function transfer(address, uint256) external pure returns (bool) {
        return true;
    }
}

/// @dev Token with extra-long (64-byte) balanceOf returndata — must be
///      ignored; the first word is the balance.
contract LongBalOfToken {
    mapping(address => uint256) public balanceOf;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        require(balanceOf[msg.sender] >= amount, "bal");
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        return true;
    }
}

/// @dev Variant of the above whose balanceOf returns 64 bytes. Separate
///      contract because Solidity can't overload balanceOf.
contract LongRetToken {
    mapping(address => uint256) internal bal;

    function mint(address to, uint256 amount) external {
        bal[to] += amount;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        require(bal[msg.sender] >= amount, "bal");
        bal[msg.sender] -= amount;
        bal[to] += amount;
        return true;
    }

    fallback() external {
        // balanceOf(address): echo a 64-byte returndata: word0 = balance,
        // word1 = 0xffff... junk that must be ignored.
        address who = abi.decode(msg.data[4:], (address));
        uint256 b = bal[who];
        assembly {
            mstore(0, b)
            mstore(32, 0xffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff)
            return(0, 64)
        }
    }
}

/// @dev Beneficiary mock: records ETH, can revert on receive, can reenter
///      release() once (disarmed before the inner call). Records its token
///      balance at the moment the ETH callback fires (BUG-9 ordering probe).
contract MockBeneficiary {
    bool public revertReceive;
    uint256 public receivedTotal;
    uint256 public receivedCount;
    address public reenterTarget;
    bool public armed;
    bool public innerOk;
    uint256 public innerCount;
    uint256 public ethBalanceAtCallback;
    uint256 public seatBalanceAtCallback;
    address public tokenProbe;

    function setRevertReceive(bool v) external {
        revertReceive = v;
    }

    function armReenter(address target, address token) external {
        reenterTarget = target;
        tokenProbe = token;
        armed = true;
    }

    receive() external payable {
        require(!revertReceive, "ben revert");
        receivedTotal += msg.value;
        receivedCount++;
        ethBalanceAtCallback = address(this).balance;
        if (tokenProbe != address(0)) {
            (bool ok, bytes memory ret) = tokenProbe.staticcall(
                abi.encodeWithSignature("balanceOf(address)", address(this))
            );
            if (ok && ret.length >= 32) {
                seatBalanceAtCallback = abi.decode(ret, (uint256));
            }
        }
        if (armed) {
            armed = false; // disarm BEFORE the inner call
            innerCount++;
            (bool ok2, ) = reenterTarget.call(abi.encodeWithSignature("release()"));
            innerOk = ok2;
        }
    }
}

/// @dev Force-feeds ETH to a target via selfdestruct (bypasses receive()).
contract Forcer {
    constructor(address target) payable {
        selfdestruct(payable(target));
    }
}

contract FounderVestingDiffTest is Test {
    uint64 internal constant START = 1798156800; // 2026-12-25
    uint64 internal constant DUR = 78883200;
    uint256 internal constant ALLOC = 107 ether;
    bytes32 internal constant RELEASED_TOPIC =
        0xd5840651550c173a8bf246eede440a59253bc61eadb2e8887168faad2fad631d;

    struct Side {
        IVestingMin vesting;
        MockSeatToken token;
        MockBeneficiary ben;
    }

    Side internal refSide;
    Side internal huffSide;

    // ---- Huff deployment from artifact ------------------------------------

    function _creationCode() internal view returns (bytes memory) {
        string memory hexStr = vm.readFile("FounderVesting.creation.bin");
        return _parseHex(hexStr);
    }

    function _runtimeTemplate() internal view returns (bytes memory) {
        string memory hexStr = vm.readFile("FounderVesting.runtime.bin");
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

    function _deployHuff(address ben_, address token_, uint64 start_, uint64 dur_) internal returns (address) {
        return _deployHuffRaw(abi.encode(ben_, token_, start_, dur_));
    }

    function _deployBoth() internal {
        _deployBoth(START);
    }

    function _deployBoth(uint64 start_) internal {
        refSide.token = new MockSeatToken();
        huffSide.token = new MockSeatToken();
        refSide.ben = new MockBeneficiary();
        huffSide.ben = new MockBeneficiary();
        refSide.vesting = IVestingMin(address(new FounderVesting(
            address(refSide.ben), address(refSide.token), start_, DUR
        )));
        address h = _deployHuff(address(huffSide.ben), address(huffSide.token), start_, DUR);
        require(h != address(0), "huff deploy failed");
        huffSide.vesting = IVestingMin(h);
        // fund both identically: 107 MNST
        refSide.token.mint(address(refSide.vesting), ALLOC);
        huffSide.token.mint(address(huffSide.vesting), ALLOC);
    }

    function setUp() public {
        vm.warp(START - 1000);
        _deployBoth();
    }

    // ---- differential core --------------------------------------------------

    /// @dev executes the same call on both sides at the SAME timestamp,
    ///      compares success, returndata (on success), logs (topics+data),
    ///      then asserts same state. Per-side mock addresses are normalized
    ///      out of comparisons by only comparing mock INTERNAL counters.
    function _both(bytes memory data) internal returns (bool ok) {
        return _both(data, 0);
    }

    function _both(bytes memory data, uint256 value) internal returns (bool ok) {
        uint256 ts = block.timestamp;
        vm.deal(address(this), value);
        vm.warp(ts);
        vm.recordLogs();
        (bool okR, bytes memory retR) = address(refSide.vesting).call{value: value}(data);
        Vm.Log[] memory logsR = vm.getRecordedLogs();

        vm.deal(address(this), value);
        vm.warp(ts);
        vm.recordLogs();
        (bool okH, bytes memory retH) = address(huffSide.vesting).call{value: value}(data);
        Vm.Log[] memory logsH = vm.getRecordedLogs();

        assertEq(okH, okR, "success mismatch");
        if (okR) assertEq(retH, retR, "returndata mismatch");
        _assertLogsEq(logsR, logsH);
        _assertSameState();
        return okR;
    }

    /// @dev log comparison with per-side normalization: token/beneficiary/
    ///      vesting addresses differ across sides. Topics that are a per-side
    ///      contract address are compared against the OTHER side's counterpart
    ///      rather than the same-side value. Data compared verbatim EXCEPT
    ///      when it embeds a per-side address (Transfer events: indexed
    ///      topics only for our mocks).
    // canonical sentinels both sides normalize to
    address internal constant NORM_TOKEN = address(uint160(0xaa001));
    address internal constant NORM_BEN = address(uint160(0xaa002));
    address internal constant NORM_VEST = address(uint160(0xaa003));

    function _assertLogsEq(Vm.Log[] memory logsR, Vm.Log[] memory logsH) internal {
        assertEq(logsH.length, logsR.length, "log count mismatch");
        for (uint256 i = 0; i < logsR.length; i++) {
            assertEq(logsH[i].topics.length, logsR[i].topics.length, "topic count");
            // emitter normalization: token/vesting/beneficiary contracts
            // differ per side; anything else compares verbatim
            bytes32 eR = _normAddrWord(bytes32(uint256(uint160(logsR[i].emitter))));
            bytes32 eH = _normAddrWord(bytes32(uint256(uint160(logsH[i].emitter))));
            assertEq(eH, eR, "emitter mismatch");
            for (uint256 j = 0; j < logsR[i].topics.length; j++) {
                bytes32 tR = _normAddrWord(logsR[i].topics[j]);
                bytes32 tH = _normAddrWord(logsH[i].topics[j]);
                assertEq(tH, tR, "topic mismatch");
            }
            // data: our mocks never embed addresses in event data;
            // Released carries only amounts — verbatim comparison
            assertEq(logsH[i].data, logsR[i].data, "log data mismatch");
        }
    }

    /// @dev maps any per-side contract address (either side's token,
    ///      beneficiary or vesting) to the canonical sentinel; everything
    ///      else passes through unchanged.
    function _normAddrWord(bytes32 t) internal view returns (bytes32) {
        address a = address(uint160(uint256(t)));
        if (a == address(refSide.token) || a == address(huffSide.token)) {
            return bytes32(uint256(uint160(NORM_TOKEN)));
        }
        if (a == address(refSide.ben) || a == address(huffSide.ben)) {
            return bytes32(uint256(uint160(NORM_BEN)));
        }
        if (a == address(refSide.vesting) || a == address(huffSide.vesting)) {
            return bytes32(uint256(uint160(NORM_VEST)));
        }
        return t;
    }

    function _assertSameState() internal {
        IVestingMin r = refSide.vesting;
        IVestingMin h = huffSide.vesting;
        assertEq(h.ethReleased(), r.ethReleased(), "ethReleased");
        assertEq(h.seatReleased(), r.seatReleased(), "seatReleased");
        assertEq(address(h).balance, address(r).balance, "vesting balance");
        assertEq(huffSide.token.balanceOf(address(h)), refSide.token.balanceOf(address(r)), "vesting seat bal");
        assertEq(huffSide.token.balanceOf(address(huffSide.ben)), refSide.token.balanceOf(address(refSide.ben)), "ben seat bal");
        assertEq(huffSide.ben.receivedTotal(), refSide.ben.receivedTotal(), "ben receivedTotal");
        assertEq(huffSide.ben.receivedCount(), refSide.ben.receivedCount(), "ben receivedCount");
        assertEq(address(huffSide.ben).balance, address(refSide.ben).balance, "ben eth balance");
        // Huff raw slot assertions (spec §3.5):
        assertEq(
            vm.load(address(h), bytes32(uint256(0))),
            bytes32(uint256(h.ethReleased()) | (uint256(h.seatReleased()) << 128)),
            "huff slot0 packing"
        );
        assertEq(
            vm.load(address(h), bytes32(uint256(1))),
            bytes32(uint256(h.startTime())),
            "huff slot1 startTime"
        );
    }

    // ---- helpers ------------------------------------------------------------

    function _releaseData() internal pure returns (bytes memory) {
        return abi.encodeWithSignature("release()");
    }

    function _fundEthBoth(uint256 amount) internal {
        vm.deal(address(this), amount * 2);
        (bool ok1, ) = address(refSide.vesting).call{value: amount}("");
        require(ok1);
        (bool ok2, ) = address(huffSide.vesting).call{value: amount}("");
        require(ok2);
    }

    function _forceEthBoth(uint256 amount) internal {
        vm.deal(address(this), amount * 2);
        new Forcer{value: amount}(address(refSide.vesting));
        new Forcer{value: amount}(address(huffSide.vesting));
    }

    function _donateSeatBoth(uint256 amount) internal {
        refSide.token.mint(address(refSide.vesting), amount);
        huffSide.token.mint(address(huffSide.vesting), amount);
    }

    // =========================================================================
    // 1. Constructor: getters, deployed-code shape, raw slots
    // =========================================================================

    function test_ctor_getters_and_shape() public {
        IVestingMin h = huffSide.vesting;
        IVestingMin r = refSide.vesting;
        assertEq(h.beneficiary(), address(huffSide.ben));
        assertEq(r.beneficiary(), address(refSide.ben));
        assertEq(h.seatToken(), address(huffSide.token));
        assertEq(h.startTime(), START);
        assertEq(h.VESTING_DURATION(), DUR);
        assertEq(h.vestingDuration(), DUR);
        assertEq(r.vestingDuration(), DUR);
        assertEq(h.ethReleased(), 0);
        assertEq(h.seatReleased(), 0);
        // deployed code = runtime template ++ 128-byte args trailer
        bytes memory rt = _runtimeTemplate();
        bytes memory expected = abi.encodePacked(
            rt, abi.encode(address(huffSide.ben), address(huffSide.token), uint256(START), uint256(DUR))
        );
        assertEq(address(h).code, expected, "deployed code shape");
        // raw slot 0x01 = startTime, spare bits zero
        assertEq(vm.load(address(h), bytes32(uint256(1))), bytes32(uint256(START)));
        assertEq(vm.load(address(h), bytes32(uint256(0))), bytes32(0));
    }

    // =========================================================================
    // 2. Constructor revert matrix
    // =========================================================================

    function test_ctor_reverts_zero_beneficiary() public {
        assertEq(_deployHuff(address(0), address(huffSide.token), START, DUR), address(0));
    }

    function test_ctor_reverts_dirty_beneficiary() public {
        bytes memory dirty = abi.encodePacked(
            bytes32(uint256(uint160(address(huffSide.ben))) | (uint256(1) << 200)),
            bytes32(uint256(uint160(address(huffSide.token)))),
            bytes32(uint256(START)),
            bytes32(uint256(DUR))
        );
        assertEq(_deployHuffRaw(dirty), address(0));
    }

    function test_ctor_reverts_zero_token() public {
        assertEq(_deployHuff(address(huffSide.ben), address(0), START, DUR), address(0));
    }

    function test_ctor_reverts_dirty_token() public {
        bytes memory dirty = abi.encodePacked(
            bytes32(uint256(uint160(address(huffSide.ben)))),
            bytes32(uint256(uint160(address(huffSide.token))) | (uint256(1) << 255)),
            bytes32(uint256(START)),
            bytes32(uint256(DUR))
        );
        assertEq(_deployHuffRaw(dirty), address(0));
    }

    function test_ctor_reverts_dirty_startTime() public {
        // high bits set above bit 63
        bytes memory dirty = abi.encodePacked(
            bytes32(uint256(uint160(address(huffSide.ben)))),
            bytes32(uint256(uint160(address(huffSide.token)))),
            bytes32(uint256(START) | (uint256(1) << 64)),
            bytes32(uint256(DUR))
        );
        assertEq(_deployHuffRaw(dirty), address(0));
    }

    function test_ctor_startTime_zero_allowed() public {
        address dep = _deployHuff(address(huffSide.ben), address(huffSide.token), 0, DUR);
        assertTrue(dep != address(0), "startTime 0 must deploy");
        assertEq(IVestingMin(dep).startTime(), 0);
        // reference agrees
        FounderVesting rv = new FounderVesting(address(refSide.ben), address(refSide.token), 0, DUR);
        assertEq(rv.startTime(), 0);
    }

    function test_ctor_startTime_max_uint64() public {
        address dep = _deployHuff(address(huffSide.ben), address(huffSide.token), type(uint64).max, DUR);
        assertTrue(dep != address(0));
        assertEq(IVestingMin(dep).startTime(), type(uint64).max);
    }

    function test_ctor_duration_matrix() public {
        assertEq(_deployHuff(address(huffSide.ben), address(huffSide.token), START, DUR + 1), address(0), "dur+1");
        assertEq(_deployHuff(address(huffSide.ben), address(huffSide.token), START, DUR - 1), address(0), "dur-1");
        assertEq(_deployHuff(address(huffSide.ben), address(huffSide.token), START, 0), address(0), "dur 0");
        // dirty-high duration word: numerically equal low bits but junk above
        bytes memory dirty = abi.encodePacked(
            bytes32(uint256(uint160(address(huffSide.ben)))),
            bytes32(uint256(uint160(address(huffSide.token)))),
            bytes32(uint256(START)),
            bytes32(uint256(DUR) | (uint256(1) << 200))
        );
        assertEq(_deployHuffRaw(dirty), address(0), "dirty duration");
        // reference agrees on wrong duration
        vm.expectRevert();
        new FounderVesting(address(refSide.ben), address(refSide.token), START, DUR + 1);
    }


    function test_ctor_callvalue_reverts_funded() public {
        vm.deal(address(this), 1 ether);
        bytes memory init = abi.encodePacked(
            _creationCode(),
            abi.encode(address(huffSide.ben), address(huffSide.token), START, DUR)
        );
        address deployed;
        uint256 size = init.length;
        assembly {
            let p := add(init, 0x20)
            deployed := create(1, p, size)
        }
        assertEq(deployed, address(0), "ctor with 1 wei must revert");
    }

    // =========================================================================
    // 3. receive() / dispatcher rules
    // =========================================================================

    function test_receive_plain_eth() public {
        _both("", 1 ether);
        // direct value transfer without going through _both prank semantics:
        assertEq(address(refSide.vesting).balance, 1 ether);
        assertEq(address(huffSide.vesting).balance, 1 ether);
    }

    function test_receive_large_eth() public {
        _both("", 500 ether);
    }

    function test_short_calldata_reverts() public {
        _both(hex"38");
        _both(hex"38af");
        _both(hex"38af3e");
    }

    function test_unknown_selector_reverts() public {
        _both(hex"deadbeef");
        _both(hex"deadbeef", 1 ether); // unknown + value
    }

    function test_value_to_views_reverts() public {
        _both(abi.encodeWithSignature("vestedEth()"), 1 wei);
        _both(abi.encodeWithSignature("beneficiary()"), 1 ether);
        _both(abi.encodeWithSignature("release()"), 1 wei);
    }

    function test_views_trailing_bytes_ok() public {
        // trailing bytes ignored on views — compare raw calls
        uint256 ts = block.timestamp;
        vm.warp(ts);
        (bool okR, bytes memory rR) = address(refSide.vesting).call(abi.encodePacked(abi.encodeWithSignature("vestedSeat()"), hex"00112233"));
        vm.warp(ts);
        (bool okH, bytes memory rH) = address(huffSide.vesting).call(abi.encodePacked(abi.encodeWithSignature("vestedSeat()"), hex"00112233"));
        assertEq(okH, okR);
        assertTrue(okR, "trailing view bytes must succeed");
        assertEq(rH, rR);
    }

    function test_release_trailing_bytes_reverts() public {
        _both(abi.encodePacked(abi.encodeWithSignature("release()"), hex"00"));
        _both(abi.encodePacked(abi.encodeWithSignature("release()"), hex"00112233445566778899aabb"));
    }

    function test_truncated_views_revert() public {
        // 1-3 byte calldata hits dispatcher length rule
        _both(hex"38");
        _both(hex"c8");
    }

    // =========================================================================
    // 4. Vesting curve exactness
    // =========================================================================

    function _expectReleaseAt(uint64 ts, uint256 ethFunded, uint256 seatFunded, uint256 alreadyPaidE, uint256 alreadyPaidS)
        internal
        returns (uint256 expE, uint256 expS)
    {
        // compute exact expectation from reference semantics
        uint256 total = ethFunded + alreadyPaidE;
        uint256 totalS = seatFunded + alreadyPaidS;
        uint256 elapsed = ts > START ? ts - START : 0;
        uint256 vE = elapsed >= DUR ? total : (total * elapsed) / DUR;
        uint256 vS = elapsed >= DUR ? totalS : (totalS * elapsed) / DUR;
        expE = vE > alreadyPaidE ? vE - alreadyPaidE : 0;
        expS = vS > alreadyPaidS ? vS - alreadyPaidS : 0;
    }

    function test_vesting_curve_zero_before_start() public {
        _fundEthBoth(1 ether);
        vm.warp(START - 1);
        // release before start: success, Released(0,0)
        bool ok = _both(_releaseData());
        assertTrue(ok, "release before start must succeed");
        assertEq(huffSide.ben.receivedCount(), 0, "no eth moved before start");
    }

    function test_vesting_at_start() public {
        _fundEthBoth(1 ether);
        vm.warp(START);
        _both(_releaseData());
    }

    function test_vesting_half_exact() public {
        _fundEthBoth(1 ether);
        uint64 ts = START + DUR / 2;
        vm.warp(ts);
        (uint256 expE, uint256 expS) = _expectReleaseAt(ts, 1 ether, ALLOC, 0, 0);
        assertEq(expS, ALLOC / 2, "test invariant: half of 107 MNST");
        // capture logs to verify exact amounts
        vm.recordLogs();
        (bool okR,) = address(refSide.vesting).call(_releaseData());
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        vm.warp(ts);
        vm.recordLogs();
        (bool okH,) = address(huffSide.vesting).call(_releaseData());
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        assertTrue(okR && okH);
        _assertLogsEq(logsR, logsH);
        // first log = Released event (before token Transfer logs)
        (uint256 pe, uint256 ps) = abi.decode(logsR[0].data, (uint256, uint256));
        assertEq(pe, expE, "exact payEth");
        assertEq(ps, expS, "exact paySeat");
        assertEq(ps, 53.5 ether, "exactly half of 107 MNST");
        _assertSameState();
    }

    function test_vesting_end_minus_one() public {
        _fundEthBoth(1 ether);
        vm.warp(START + DUR - 1);
        _both(_releaseData());
        // not fully vested: residual dust remains
        assertTrue(huffSide.token.balanceOf(address(huffSide.vesting)) > 0, "residual seat at end-1");
    }

    function test_vesting_at_end_full() public {
        _fundEthBoth(1 ether);
        vm.warp(START + DUR);
        _both(_releaseData());
        assertEq(huffSide.token.balanceOf(address(huffSide.vesting)), 0, "all seats out at end");
        assertEq(address(huffSide.vesting).balance, 0, "all eth out at end");
        assertEq(huffSide.vesting.seatReleased(), ALLOC);
        assertEq(huffSide.vesting.ethReleased(), 1 ether);
    }

    function test_vesting_after_end() public {
        _fundEthBoth(1 ether);
        vm.warp(START + DUR + 365 days);
        _both(_releaseData());
        assertEq(huffSide.token.balanceOf(address(huffSide.vesting)), 0);
    }

    function test_second_release_after_end_idempotent() public {
        _fundEthBoth(1 ether);
        vm.warp(START + DUR);
        _both(_releaseData());
        // second release: 0/0, event still emitted, success
        vm.recordLogs();
        (bool okR,) = address(refSide.vesting).call(_releaseData());
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        vm.recordLogs();
        (bool okH,) = address(huffSide.vesting).call(_releaseData());
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        assertTrue(okR && okH);
        _assertLogsEq(logsR, logsH);
        assertEq(logsR.length, 1, "only Released event, no transfers");
        (uint256 pe, uint256 ps) = abi.decode(logsR[0].data, (uint256, uint256));
        assertEq(pe, 0);
        assertEq(ps, 0);
    }

    function test_topup_donation_revests_same_schedule() public {
        _fundEthBoth(1 ether);
        vm.warp(START + DUR / 2);
        _both(_releaseData());
        // donate more tokens mid-vesting — they vest on the SAME schedule
        // (immediately half-vested, since schedule is wall-clock)
        _donateSeatBoth(ALLOC);
        _fundEthBoth(2 ether);
        vm.warp(START + DUR / 2 + 1000);
        _both(_releaseData());
        vm.warp(START + DUR);
        _both(_releaseData());
        assertEq(huffSide.token.balanceOf(address(huffSide.vesting)), 0, "everything out at end incl donation");
        assertEq(huffSide.vesting.seatReleased(), ALLOC * 2);
        assertEq(huffSide.vesting.ethReleased(), 3 ether);
    }

    function test_forced_eth_vests() public {
        _forceEthBoth(1 ether);
        vm.warp(START + DUR);
        _both(_releaseData());
        assertEq(huffSide.vesting.ethReleased(), 1 ether, "forced eth vested out");
    }

    // =========================================================================
    // 5. BUG-9 regression: reentrant beneficiary at half-vesting
    // =========================================================================

    function test_bug9_reentrant_beneficiary_half() public {
        _fundEthBoth(1 ether);
        uint64 ts = START + DUR / 2;
        vm.warp(ts);
        // arm reentrancy on both beneficiaries
        refSide.ben.armReenter(address(refSide.vesting), address(refSide.token));
        huffSide.ben.armReenter(address(huffSide.vesting), address(huffSide.token));
        vm.recordLogs();
        (bool okR,) = address(refSide.vesting).call(_releaseData());
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        vm.warp(ts);
        vm.recordLogs();
        (bool okH,) = address(huffSide.vesting).call(_releaseData());
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        assertTrue(okR && okH, "release with reentrant ben must succeed");
        _assertLogsEq(logsR, logsH);
        // exactly half extracted — no more
        assertEq(huffSide.vesting.seatReleased(), 53.5 ether, "exactly half seats");
        assertEq(huffSide.vesting.ethReleased(), 0.5 ether, "exactly half eth");
        // inner release succeeded and emitted Released(0,0)
        assertTrue(huffSide.ben.innerOk(), "inner release succeeds");
        assertEq(huffSide.ben.innerCount(), 1, "exactly one reentry");
        assertEq(refSide.ben.innerCount(), 1);
        // nested Released(0,0) observable: logs contain two Released events;
        // the second one (from the reentrant call) is 0/0
        uint256 releasedCount = 0;
        for (uint256 i = 0; i < logsR.length; i++) {
            if (logsR[i].topics[0] == RELEASED_TOPIC) {
                releasedCount++;
                if (releasedCount == 2) {
                    (uint256 pe, uint256 ps) = abi.decode(logsR[i].data, (uint256, uint256));
                    assertEq(pe, 0, "nested payEth 0");
                    assertEq(ps, 0, "nested paySeat 0");
                }
            }
        }
        assertEq(releasedCount, 2, "two Released events (outer + nested)");
        // seat balance already moved when ETH callback fires (ordering probe):
        // beneficiary's seat balance at callback == full half-payment
        assertEq(huffSide.ben.seatBalanceAtCallback(), 53.5 ether, "seats moved before eth callback");
        assertEq(huffSide.ben.seatBalanceAtCallback(), refSide.ben.seatBalanceAtCallback(), "ref same ordering");
        _assertSameState();
    }

    // =========================================================================
    // 6. Beneficiary ETH-revert -> whole release reverts
    // =========================================================================

    function test_beneficiary_eth_revert_full_rollback() public {
        _fundEthBoth(1 ether);
        vm.warp(START + DUR / 2);
        refSide.ben.setRevertReceive(true);
        huffSide.ben.setRevertReceive(true);
        bool ok = _both(_releaseData());
        assertFalse(ok, "release must fail when beneficiary rejects eth");
        // state unchanged: counters zero, balances intact
        assertEq(huffSide.vesting.ethReleased(), 0);
        assertEq(huffSide.vesting.seatReleased(), 0);
        assertEq(huffSide.token.balanceOf(address(huffSide.vesting)), ALLOC, "seats rolled back");
        assertEq(address(huffSide.vesting).balance, 1 ether, "eth rolled back");
    }

    // =========================================================================
    // 7. Hostile token matrix — fresh pairs per case
    // =========================================================================

    function _deployBothWithToken(address tokenR, address tokenH) internal {
        refSide.token = MockSeatToken(address(0)); // placeholder, unused
        huffSide.token = MockSeatToken(address(0));
        refSide.ben = new MockBeneficiary();
        huffSide.ben = new MockBeneficiary();
        refSide.vesting = IVestingMin(address(new FounderVesting(
            address(refSide.ben), tokenR, START, DUR
        )));
        address h = _deployHuff(address(huffSide.ben), tokenH, START, DUR);
        require(h != address(0), "huff deploy failed");
        huffSide.vesting = IVestingMin(h);
    }

    /// @dev compare success/failure only (no shared-state assert — tokens differ in kind)
    function _bothLight(bytes memory data) internal returns (bool okR, bytes memory retR, bool okH, bytes memory retH) {
        uint256 ts = block.timestamp;
        vm.recordLogs();
        (okR, retR) = address(refSide.vesting).call(data);
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        vm.warp(ts);
        vm.recordLogs();
        (okH, retH) = address(huffSide.vesting).call(data);
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        assertEq(okH, okR, "success mismatch");
        if (okR) {
            assertEq(retH, retR, "returndata mismatch");
            assertEq(logsH.length, logsR.length, "log count");
            for (uint256 i = 0; i < logsR.length; i++) {
                assertEq(logsH[i].topics.length, logsR[i].topics.length);
                for (uint256 j = 0; j < logsR[i].topics.length; j++) {
                    assertEq(logsH[i].topics[j], logsR[i].topics[j]);
                }
                assertEq(logsH[i].data, logsR[i].data);
            }
        }
    }

    function test_hostile_balof_revert_bubbles_verbatim() public {
        bytes memory revdata = abi.encodeWithSignature("Error(string)", "hostile balof");
        RevertingBalOfToken tr = new RevertingBalOfToken(revdata);
        RevertingBalOfToken th = new RevertingBalOfToken(revdata);
        _deployBothWithToken(address(tr), address(th));
        // vestedSeat must fail both sides; returndata must bubble verbatim
        uint256 ts = block.timestamp;
        (bool okR, bytes memory retR) = address(refSide.vesting).call(abi.encodeWithSignature("vestedSeat()"));
        vm.warp(ts);
        (bool okH, bytes memory retH) = address(huffSide.vesting).call(abi.encodeWithSignature("vestedSeat()"));
        assertFalse(okR, "ref must revert");
        assertFalse(okH, "huff must revert");
        assertEq(retH, retR, "bubbled revert data must match verbatim");
        assertEq(retR, revdata, "ref bubbles token revert data");
        // totalSeatReceived same
        (okR, retR) = address(refSide.vesting).call(abi.encodeWithSignature("totalSeatReceived()"));
        vm.warp(ts);
        (okH, retH) = address(huffSide.vesting).call(abi.encodeWithSignature("totalSeatReceived()"));
        assertFalse(okR);
        assertFalse(okH);
        assertEq(retH, retR);
        // release also fails both
        (bool okR2,) = address(refSide.vesting).call(_releaseData());
        vm.warp(ts);
        (bool okH2,) = address(huffSide.vesting).call(_releaseData());
        assertEq(okH2, okR2);
        assertFalse(okR2);
    }

    function test_hostile_balof_short_return() public {
        ShortBalOfToken tr = new ShortBalOfToken();
        ShortBalOfToken th = new ShortBalOfToken();
        _deployBothWithToken(address(tr), address(th));
        (bool okR,) = address(refSide.vesting).call(abi.encodeWithSignature("vestedSeat()"));
        uint256 ts = block.timestamp;
        vm.warp(ts);
        (bool okH,) = address(huffSide.vesting).call(abi.encodeWithSignature("vestedSeat()"));
        assertEq(okH, okR);
        assertFalse(okR, "short balanceOf return must revert");
    }

    function test_hostile_transfer_dirty_bool() public {
        HostileToken tr = new HostileToken(3);
        HostileToken th = new HostileToken(3);
        _deployBothWithToken(address(tr), address(th));
        tr.mint(address(refSide.vesting), ALLOC);
        th.mint(address(huffSide.vesting), ALLOC);
        _fundEthBoth(1 ether);
        vm.warp(START + DUR / 2);
        (bool okR,) = address(refSide.vesting).call(_releaseData());
        uint256 ts = block.timestamp;
        vm.warp(ts);
        (bool okH,) = address(huffSide.vesting).call(_releaseData());
        assertEq(okH, okR, "dirty bool success match");
        assertFalse(okR, "dirty bool must revert");
    }

    function test_hostile_transfer_false() public {
        HostileToken tr = new HostileToken(4);
        HostileToken th = new HostileToken(4);
        _deployBothWithToken(address(tr), address(th));
        tr.mint(address(refSide.vesting), ALLOC);
        th.mint(address(huffSide.vesting), ALLOC);
        vm.warp(START + DUR / 2);
        (bool okR,) = address(refSide.vesting).call(_releaseData());
        uint256 ts = block.timestamp;
        vm.warp(ts);
        (bool okH,) = address(huffSide.vesting).call(_releaseData());
        assertEq(okH, okR);
        assertFalse(okR, "false transfer must revert");
    }

    function test_hostile_transfer_no_move_custody() public {
        HostileToken tr = new HostileToken(5);
        HostileToken th = new HostileToken(5);
        _deployBothWithToken(address(tr), address(th));
        tr.mint(address(refSide.vesting), ALLOC);
        th.mint(address(huffSide.vesting), ALLOC);
        vm.warp(START + DUR / 2);
        (bool okR,) = address(refSide.vesting).call(_releaseData());
        uint256 ts = block.timestamp;
        vm.warp(ts);
        (bool okH,) = address(huffSide.vesting).call(_releaseData());
        assertEq(okH, okR);
        assertFalse(okR, "no-move true must revert (custody)");
    }

    function test_hostile_balance_increase_underflow() public {
        HostileToken tr = new HostileToken(6);
        HostileToken th = new HostileToken(6);
        _deployBothWithToken(address(tr), address(th));
        tr.mint(address(refSide.vesting), ALLOC);
        th.mint(address(huffSide.vesting), ALLOC);
        vm.warp(START + DUR / 2);
        (bool okR,) = address(refSide.vesting).call(_releaseData());
        uint256 ts = block.timestamp;
        vm.warp(ts);
        (bool okH,) = address(huffSide.vesting).call(_releaseData());
        assertEq(okH, okR);
        assertFalse(okR, "balance increase must revert (checked sub)");
    }

    function test_hostile_extra_returndata_ignored() public {
        LongRetToken tr = new LongRetToken();
        LongRetToken th = new LongRetToken();
        _deployBothWithToken(address(tr), address(th));
        tr.mint(address(refSide.vesting), ALLOC);
        th.mint(address(huffSide.vesting), ALLOC);
        _fundEthBoth(1 ether);
        vm.warp(START + DUR / 2);
        // vestedSeat should work — extra word ignored
        (bool okR, bytes memory retR) = address(refSide.vesting).call(abi.encodeWithSignature("vestedSeat()"));
        uint256 ts = block.timestamp;
        vm.warp(ts);
        (bool okH, bytes memory retH) = address(huffSide.vesting).call(abi.encodeWithSignature("vestedSeat()"));
        assertTrue(okR && okH, "extra returndata must be accepted");
        assertEq(retH, retR);
        // release succeeds too
        (bool okR2,) = address(refSide.vesting).call(_releaseData());
        vm.warp(ts);
        (bool okH2,) = address(huffSide.vesting).call(_releaseData());
        assertEq(okH2, okR2);
        assertTrue(okR2, "release succeeds with long returndata token");
    }

    function test_hostile_eoa_token_extcodesize() public {
        address eoaR = makeAddr("eoaTokenR");
        address eoaH = makeAddr("eoaTokenH");
        _deployBothWithToken(eoaR, eoaH);
        (bool okR,) = address(refSide.vesting).call(abi.encodeWithSignature("vestedSeat()"));
        uint256 ts = block.timestamp;
        vm.warp(ts);
        (bool okH,) = address(huffSide.vesting).call(abi.encodeWithSignature("vestedSeat()"));
        assertEq(okH, okR, "EOA token success match");
        assertFalse(okR, "EOA token must revert (extcodesize)");
    }

    function test_hostile_transfer_revert_bubbles() public {
        // token whose transfer reverts with data — release bubbles it
        bytes memory revdata = abi.encodeWithSignature("Error(string)", "xfer no");
        RevertingToken tr = new RevertingToken(revdata);
        RevertingToken th = new RevertingToken(revdata);
        _deployBothWithToken(address(tr), address(th));
        tr.mint(address(refSide.vesting), ALLOC);
        th.mint(address(huffSide.vesting), ALLOC);
        vm.warp(START + DUR / 2);
        (bool okR, bytes memory retR) = address(refSide.vesting).call(_releaseData());
        uint256 ts = block.timestamp;
        vm.warp(ts);
        (bool okH, bytes memory retH) = address(huffSide.vesting).call(_releaseData());
        assertEq(okH, okR);
        assertFalse(okR, "transfer revert must propagate");
        assertEq(retH, retR, "bubbled transfer revert data verbatim");
        assertEq(retR, revdata);
    }

    // =========================================================================
    // 8. Overflow edges
    // =========================================================================

    function test_truncation_cast_over_2pow128() public {
        // deal > 2^128 wei, warp past end, release: uint128(payEth) truncates,
        // event emits untruncated; counter = truncated; eth paid = full payEth
        uint256 huge = uint256(type(uint128).max) + 5 ether + 7;
        _fundEthBoth(huge);
        _donateSeatBoth(0);
        vm.warp(START + DUR);
        vm.recordLogs();
        (bool okR,) = address(refSide.vesting).call(_releaseData());
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        (bool okH,) = address(huffSide.vesting).call(_releaseData());
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        assertEq(okH, okR, "truncation path success match");
        if (okR) {
            _assertLogsEq(logsR, logsH);
            // counter truncated mod 2^128
            uint128 expectTrunc = uint128(huge);
            assertEq(refSide.vesting.ethReleased(), expectTrunc, "ref truncated counter");
            assertEq(huffSide.vesting.ethReleased(), refSide.vesting.ethReleased(), "huff counter matches");
            (uint256 pe, ) = abi.decode(logsR[0].data, (uint256, uint256));
            assertEq(pe, huge, "event carries untruncated payEth");
            // beneficiary received full huge amount
            assertEq(address(refSide.ben).balance, huge, "ref ben got full");
            assertEq(address(huffSide.ben).balance, huge, "huff ben got full");
        }
        _assertSameState();
    }

    function test_mul_overflow_mid_vesting() public {
        // huge dealt balance: total*elapsed overflows at mid-vesting.
        // total = max/2 exactly: at elapsed = DUR/2 the product is
        // (max/2)*(DUR/2) ~ 2^253.4 * 2^26.2 >> 2^256 — true overflow —
        // while totalEthReceived (total + ethReleased == total + 0)
        // itself does not overflow.
        uint256 huge = type(uint256).max / 2;
        _fundEthBoth(huge);
        vm.warp(START + DUR / 2);
        (bool okR,) = address(refSide.vesting).call(abi.encodeWithSignature("vestedEth()"));
        uint256 ts = block.timestamp;
        vm.warp(ts);
        (bool okH,) = address(huffSide.vesting).call(abi.encodeWithSignature("vestedEth()"));
        assertEq(okH, okR, "mul overflow success match");
        assertFalse(okR, "total*elapsed overflow must revert mid-vesting");
    }

    function test_checked_add_eth_overflow() public {
        // vm.deal vesting near 2^256 and stored released nonzero -> totalEthReceived overflows
        _fundEthBoth(1 ether);
        vm.warp(START + DUR);
        _both(_releaseData());
        assertGt(uint256(huffSide.vesting.ethReleased()), 0);
        // now force huge balance
        vm.deal(address(refSide.vesting), type(uint256).max);
        vm.deal(address(huffSide.vesting), type(uint256).max);
        (bool okR,) = address(refSide.vesting).call(abi.encodeWithSignature("totalEthReceived()"));
        uint256 ts = block.timestamp;
        vm.warp(ts);
        (bool okH,) = address(huffSide.vesting).call(abi.encodeWithSignature("totalEthReceived()"));
        assertEq(okH, okR, "checked add success match");
        assertFalse(okR, "balance + released overflow must revert");
    }

    function test_ethReleased_near_max_overflow() public {
        // seed released counters near uint128 max on both sides via their own layouts.
        // Huff layout: slot0 = ethReleased | seatReleased<<128.
        // Reference Solidity layout: ethReleased slot 0, seatReleased slot 1 (uint128 each, own slots).
        // verify reference layout assumption first
        _fundEthBoth(1 ether);
        // set Huff slot0
        uint128 nearMax = type(uint128).max - 100;
        vm.store(address(huffSide.vesting), bytes32(uint256(0)), bytes32(uint256(nearMax)));
        // reference: ethReleased is the first declared state var (slot 0),
        // seatReleased slot 1 — verify by reading back through getter
        vm.store(address(refSide.vesting), bytes32(uint256(0)), bytes32(uint256(nearMax)));
        assertEq(refSide.vesting.ethReleased(), nearMax, "ref slot0 is ethReleased");
        assertEq(huffSide.vesting.ethReleased(), nearMax, "huff slot0 low is ethReleased");
        // deal small balance so vestedEth (at end) = balance + released slightly exceeds uint128 max
        vm.deal(address(refSide.vesting), 200);
        vm.deal(address(huffSide.vesting), 200);
        vm.warp(START + DUR);
        // totalEth = 200 + (max-100) = max + 100 -> vested = total (end); payEth = 100+200... 
        // payEth = vested - released = 300. cast fine. NOT overflow. Instead test the ADD overflow:
        // ethReleased + uint128(payEth) overflows when payEth pushes sum past max:
        // set payEth large: deal > 200 wei so payEth > 100
        vm.deal(address(refSide.vesting), 1 ether);
        vm.deal(address(huffSide.vesting), 1 ether);
        (bool okR,) = address(refSide.vesting).call(_releaseData());
        uint256 ts = block.timestamp;
        vm.warp(ts);
        (bool okH,) = address(huffSide.vesting).call(_releaseData());
        assertEq(okH, okR, "u128 add overflow success match");
        assertFalse(okR, "checked uint128 add overflow must revert");
    }

    // =========================================================================
    // 9. Fuzz: single-release exactness over (fundEth, warpTo)
    // =========================================================================

    function testFuzz_single_release_exact(uint96 fundEth, uint32 warpDelta) public {
        fundEth = uint96(bound(fundEth, 0, 1000 ether));
        warpDelta = uint32(bound(warpDelta, 0, uint32(DUR) + 100000));
        _deployBoth();
        if (fundEth > 0) _fundEthBoth(fundEth);
        uint64 ts = START + warpDelta;
        vm.warp(ts);
        _both(_releaseData());
    }

    function testFuzz_op_sequence(uint8[12] calldata ops, uint32[12] calldata args) public {
        _deployBoth();
        uint64 ts = START - 100;
        vm.warp(ts);
        for (uint256 i = 0; i < 12; i++) {
            uint8 op = ops[i] % 5;
            uint32 a = args[i];
            if (op == 0) {
                // warp forward up to 30 days
                ts += uint64(a % 30 days);
                vm.warp(ts);
            } else if (op == 1) {
                uint256 amt = uint256(a % 5 ether) + 1;
                _fundEthBoth(amt);
            } else if (op == 2) {
                uint256 amt = uint256(a % 50 ether) + 1;
                _donateSeatBoth(amt);
            } else if (op == 3) {
                _both(_releaseData());
            } else {
                // view consistency checks at this instant
                uint256 now2 = block.timestamp;
                vm.warp(now2);
                (bool okR, bytes memory rR) = address(refSide.vesting).call(abi.encodeWithSignature("vestedEth()"));
                vm.warp(now2);
                (bool okH, bytes memory rH) = address(huffSide.vesting).call(abi.encodeWithSignature("vestedEth()"));
                assertEq(okH, okR);
                if (okR) assertEq(rH, rR, "vestedEth view");
                vm.warp(now2);
                (okR, rR) = address(refSide.vesting).call(abi.encodeWithSignature("vestedSeat()"));
                vm.warp(now2);
                (okH, rH) = address(huffSide.vesting).call(abi.encodeWithSignature("vestedSeat()"));
                assertEq(okH, okR);
                if (okR) assertEq(rH, rR, "vestedSeat view");
            }
        }
        // final release at end
        vm.warp(START + DUR + 1);
        _both(_releaseData());
    }
}
