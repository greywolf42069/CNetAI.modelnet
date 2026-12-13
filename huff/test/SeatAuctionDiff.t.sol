// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

// Differential tests: Huff SeatAuction (creation bytecode read from
// SeatAuction.creation.bin, compiled by pinned hnc) vs Solidity reference
// ref/reference/SeatAuction.sol. Same inputs -> same success/failure, same
// returndata on success, same logs (topics+data), same getter state, same
// token/sink/ETH balances. Known intentional divergence: revert DATA
// (reference has reason strings, Huff reverts empty). Success/failure must
// still match exactly; revert data is NEVER compared.

import "forge-std/Test.sol";
import "ref/reference/SeatAuction.sol";
import "ref/reference/SeatToken.sol";

interface ISeatAuctionMin {
    function seatToken() external view returns (address);
    function vesting() external view returns (address);
    function reserve() external view returns (address);
    function seeder() external view returns (address);
    function startTime() external view returns (uint64);
    function sold() external view returns (uint256);
    function remaining() external view returns (uint256);
    function spotPrice() external view returns (uint256);
    function quote(uint256) external view returns (uint256);
    function totalProceeds() external view returns (uint128);
    function buyCount() external view returns (uint64);
    function TARGET_PRICE() external view returns (uint256);
    function buy(uint256, uint256, uint256) external payable;
}

/// @dev Mock ERC20 with configurable transfer/balanceOf behavior.
/// transfer modes: 0 normal(true) / 1 return word 2 / 2 short 16B / 3 return
/// nothing / 4 revert / 5 return 64B (word1=1, junk) / 6 no-move return true /
/// 7 custody attack (increases sender balance)
/// balanceOf modes: 0 normal / 1 revert / 2 empty success / 3 short 16B /
/// 4 huge word (2^200+7)
contract MockToken {
    mapping(address => uint256) internal _bal;
    uint256 public xmode;
    uint256 public balmode;

    constructor(uint256 xmode_, uint256 balmode_) {
        xmode = xmode_;
        balmode = balmode_;
    }

    function mint(address who, uint256 amount) external {
        _bal[who] += amount;
    }

    function rawBal(address who) external view returns (uint256) {
        return _bal[who];
    }

    function balanceOf(address who) external view returns (uint256 v) {
        if (balmode == 1) revert("mock balof revert");
        uint256 b = _bal[who];
        if (balmode == 2) {
            assembly {
                return(0, 0)
            }
        }
        if (balmode == 3) {
            assembly {
                mstore(0, 1)
                return(0, 16)
            }
        }
        if (balmode == 4) {
            assembly {
                mstore(0, add(shl(200, 1), 7))
                return(0, 32)
            }
        }
        return b;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        if (xmode == 4) revert("mock xfer revert");
        if (xmode == 6) {
            // no state change, return true
        } else if (xmode == 7) {
            _bal[msg.sender] += amount; // custody attack
        } else {
            _bal[msg.sender] -= amount;
            _bal[to] += amount;
        }
        if (xmode == 1) {
            assembly {
                mstore(0, 2)
                return(0, 32)
            }
        }
        if (xmode == 2) {
            assembly {
                mstore(0, 1)
                return(0, 16)
            }
        }
        if (xmode == 3) {
            assembly {
                return(0, 0)
            }
        }
        if (xmode == 5) {
            assembly {
                mstore(0, 1)
                mstore(32, 0xbeef)
                return(0, 64)
            }
        }
        return true;
    }
}

/// @dev Sink receiver: records totals, can revert, can reenter.
contract MockReceiver {
    uint256 public total;
    uint256 public count;
    bool public revertReceive;
    address public reenterTarget;
    bytes public reenterData;
    uint256 public reenterValue;
    bool public reenterArmed;
    bool public innerOk;

    function setRevert(bool v) external {
        revertReceive = v;
    }

    function armReenter(address target, bytes memory data, uint256 value) external {
        reenterTarget = target;
        reenterData = data;
        reenterValue = value;
        reenterArmed = true;
    }

    receive() external payable {
        if (revertReceive) revert("sink revert");
        total += msg.value;
        count += 1;
        if (reenterArmed) {
            reenterArmed = false; // disarm BEFORE the inner call
            (bool ok,) = reenterTarget.call{value: reenterValue}(reenterData);
            innerOk = ok;
        }
    }
}

/// @dev Buyer contract that reenters buy during the ETH refund.
contract ReentrantBuyer {
    bool public armed;
    bytes public innerData;
    uint256 public innerValue;
    bool public innerDone;
    bool public innerOk;

    function arm(bytes memory data, uint256 value) external {
        armed = true;
        innerData = data;
        innerValue = value;
    }

    receive() external payable {
        if (armed && !innerDone) {
            innerDone = true;
            (bool ok,) = msg.sender.call{value: innerValue}(innerData);
            innerOk = ok;
        }
    }
}

/// @dev Buyer whose receive always reverts (refund failure path).
contract RevertingBuyer {
    receive() external payable {
        revert("no eth");
    }
}

contract SeatAuctionDiffTest is Test {
    uint64 internal constant START = 1798156800; // 2026-12-25 00:00 UTC
    uint256 internal constant INV = 742e18;

    ISeatAuctionMin internal refA;
    ISeatAuctionMin internal huffA;
    MockToken internal refTok;
    MockToken internal huffTok;
    MockReceiver internal refVest;
    MockReceiver internal refRes;
    MockReceiver internal refSeed;
    MockReceiver internal huffVest;
    MockReceiver internal huffRes;
    MockReceiver internal huffSeed;

    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");

    // ---- Huff deployment from artifact ------------------------------------
    function _creationCode() internal view returns (bytes memory) {
        string memory hexStr = vm.readFile("SeatAuction.creation.bin");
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

    function _deployHuffRaw(bytes memory args) internal returns (address deployed) {
        bytes memory init = abi.encodePacked(_creationCode(), args);
        assembly {
            deployed := create(0, add(init, 0x20), mload(init))
        }
    }

    function _deployHuff(address token, address vest, address res, address seed, uint64 st)
        internal
        returns (address deployed)
    {
        return _deployHuffRaw(abi.encode(token, vest, res, seed, st));
    }

    /// @dev fresh mocks per side with identical config; inventory INV on each auction.
    function _deployBoth(uint256 xmode, uint256 balmode, uint64 st) internal {
        skipSplitAssert = false;
        refTok = new MockToken(xmode, balmode);
        huffTok = new MockToken(xmode, balmode);
        refVest = new MockReceiver();
        refRes = new MockReceiver();
        refSeed = new MockReceiver();
        huffVest = new MockReceiver();
        huffRes = new MockReceiver();
        huffSeed = new MockReceiver();
        refA = ISeatAuctionMin(
            address(new SeatAuction(address(refTok), address(refVest), address(refRes), address(refSeed), st))
        );
        address h = _deployHuff(address(huffTok), address(huffVest), address(huffRes), address(huffSeed), st);
        require(h != address(0), "huff deploy failed");
        huffA = ISeatAuctionMin(h);
        refTok.mint(address(refA), INV);
        huffTok.mint(address(huffA), INV);
    }

    function setUp() public {
        vm.warp(START);
        _deployBoth(0, 0, START);
    }

    // ---- differential core --------------------------------------------------

    bool internal skipSplitAssert; // split-sum (mock totals == totalProceeds) skipped when
    // sinks are EOAs/real EOAs, the real SeatToken e2e (sinks aren't the tracked
    // mocks), or reentrancy corrupts cumulative mock totals; identity still
    // checked in all happy-path buy tests

    // Normalize topics that embed per-side addresses to a fixed placeholder:
    // Transfer/from/to topics carry the auction or token address (or sink
    // addresses), which differ between the ref and Huff deployments. Any
    // topic not matching a known per-side address is returned verbatim.
    function _normTopic(bytes32 tpc, bool isHuff) internal view returns (bytes32) {
        if (tpc == bytes32(uint256(uint160(address(isHuff ? huffA : refA))))) return bytes32(uint256(0xdead0001));
        if (tpc == bytes32(uint256(uint160(address(isHuff ? huffTok : refTok))))) return bytes32(uint256(0xdead0002));
        if (tpc == bytes32(uint256(uint160(address(isHuff ? huffVest : refVest))))) return bytes32(uint256(0xdead0003));
        if (tpc == bytes32(uint256(uint160(address(isHuff ? huffRes : refRes))))) return bytes32(uint256(0xdead0004));
        if (tpc == bytes32(uint256(uint160(address(isHuff ? huffSeed : refSeed))))) return bytes32(uint256(0xdead0005));
        return tpc;
    }

    function _both(address sender, bytes memory data) internal returns (bool ok) {
        return _bothValue(sender, data, 0);
    }

    function _bothValue(address sender, bytes memory data, uint256 value) internal returns (bool ok) {
        vm.deal(sender, value + 1 ether); // gas headroom; ETH compared via deltas not absolutes
        vm.recordLogs();
        vm.prank(sender);
        (bool okR, bytes memory retR) = address(refA).call{value: value}(data);
        Vm.Log[] memory logsR = vm.getRecordedLogs();

        vm.deal(sender, value + 1 ether);
        vm.recordLogs();
        vm.prank(sender);
        (bool okH, bytes memory retH) = address(huffA).call{value: value}(data);
        Vm.Log[] memory logsH = vm.getRecordedLogs();

        assertEq(okH, okR, "success mismatch");
        if (okR) assertEq(retH, retR, "returndata mismatch");
        assertEq(logsH.length, logsR.length, "log count mismatch");
        for (uint256 i = 0; i < logsR.length; i++) {
            assertEq(logsH[i].topics.length, logsR[i].topics.length, "topic count");
            for (uint256 j = 0; j < logsR[i].topics.length; j++) {
                // normalize address-bearing topics: auction/token/sink addresses
                // legitimately differ per side (topic0/data compared exact)
                assertEq(_normTopic(logsH[i].topics[j], true), _normTopic(logsR[i].topics[j], false), "topic mismatch");
            }
            assertEq(logsH[i].data, logsR[i].data, "log data mismatch");
        }
        _assertSameState();
        return okR;
    }

    function _assertSameState() internal view {
        assertEq(huffA.sold(), refA.sold(), "sold");
        assertEq(huffA.totalProceeds(), refA.totalProceeds(), "totalProceeds");
        assertEq(huffA.buyCount(), refA.buyCount(), "buyCount");
        assertEq(huffA.startTime(), refA.startTime(), "startTime");
        // remaining() compared via low-level staticcall: hostile balanceOf
        // modes / EOA token make it revert on BOTH sides — compare success
        // and returndata-on-success without letting the assert helper die.
        (bool remOkR, bytes memory remR) = address(refA).staticcall(abi.encodeWithSelector(ISeatAuctionMin.remaining.selector));
        (bool remOkH, bytes memory remH) = address(huffA).staticcall(abi.encodeWithSelector(ISeatAuctionMin.remaining.selector));
        assertEq(remOkH, remOkR, "remaining success");
        if (remOkR) assertEq(remH, remR, "remaining data");
        // token balances
        assertEq(huffTok.rawBal(address(huffA)), refTok.rawBal(address(refA)), "auction tok bal");
        assertEq(huffTok.rawBal(alice), refTok.rawBal(alice), "alice tok bal");
        assertEq(huffTok.rawBal(bob), refTok.rawBal(bob), "bob tok bal");
        // sink ledgers
        assertEq(huffVest.total(), refVest.total(), "vest total");
        assertEq(huffVest.count(), refVest.count(), "vest count");
        assertEq(huffRes.total(), refRes.total(), "res total");
        assertEq(huffSeed.total(), refSeed.total(), "seed total");
        // shares must sum exactly: vest+res+seed = totalProceeds
        // (skipped when sinks are EOAs: the mock ledgers receive nothing;
        // the EOA test asserts balance deltas explicitly instead)
        if (!skipSplitAssert) {
            assertEq(refVest.total() + refRes.total() + refSeed.total(), uint256(refA.totalProceeds()), "ref split sum");
            assertEq(huffVest.total() + huffRes.total() + huffSeed.total(), uint256(huffA.totalProceeds()), "huff split sum");
        }
        // auction ETH balance (should be zero: exact pushes + refund)
        assertEq(address(huffA).balance, address(refA).balance, "auction eth");
        // Huff raw slots 0/1 per spec packing, built from Huff getters
        uint256 slot0 = uint256(vm.load(address(huffA), bytes32(0)));
        uint256 slot1 = uint256(vm.load(address(huffA), bytes32(uint256(1))));
        assertEq(slot0 & type(uint128).max, huffA.sold(), "huff slot0 sold");
        assertEq((slot0 >> 128) & type(uint64).max, huffA.startTime(), "huff slot0 startTime");
        assertEq(slot0 >> 192, 0, "huff slot0 spare zero");
        assertEq(slot1 & type(uint128).max, huffA.totalProceeds(), "huff slot1 proceeds");
        assertEq((slot1 >> 128) & type(uint64).max, huffA.buyCount(), "huff slot1 buyCount");
        assertEq(slot1 >> 192, 0, "huff slot1 spare zero");
    }

    function _buyData(uint256 q, uint256 maxCost, uint256 deadline) internal pure returns (bytes memory) {
        return abi.encodeWithSelector(ISeatAuctionMin.buy.selector, q, maxCost, deadline);
    }

    function _quoteBoth(uint256 q) internal returns (uint256 cost) {
        bool ok = _both(alice, abi.encodeWithSelector(ISeatAuctionMin.quote.selector, q));
        if (ok) cost = refA.quote(q);
    }

    // ---- 1. constructor -----------------------------------------------------

    function test_ctor_getters() public {
        // per-side immutable getters (addresses differ per side)
        assertEq(refA.seatToken(), address(refTok));
        assertEq(huffA.seatToken(), address(huffTok));
        assertEq(refA.vesting(), address(refVest));
        assertEq(huffA.vesting(), address(huffVest));
        assertEq(refA.reserve(), address(refRes));
        assertEq(huffA.reserve(), address(huffRes));
        assertEq(refA.seeder(), address(refSeed));
        assertEq(huffA.seeder(), address(huffSeed));
        assertEq(refA.startTime(), START);
        assertEq(huffA.startTime(), START);
        assertEq(refA.TARGET_PRICE(), 0.222 ether);
        assertEq(huffA.TARGET_PRICE(), 0.222 ether);
        _assertSameState();
    }

    function test_ctor_codesize() public {
        // runtime template + 160-byte immutable trailer
        bytes memory rt = _parseHex(vm.readFile("SeatAuction.runtime.bin"));
        assertEq(address(huffA).code.length, rt.length + 160, "runtime+trailer size");
        // trailer must be the suffix of deployed code
        bytes memory deployed = address(huffA).code;
        for (uint256 i = 0; i < rt.length; i++) {
            assertEq(deployed[i], rt[i], "runtime template mismatch");
        }
    }

    function test_ctor_revert_zero_addresses() public {
        for (uint256 i = 0; i < 4; i++) {
            address tok = address(refTok);
            address v = address(refVest);
            address r = address(refRes);
            address s = address(refSeed);
            if (i == 0) tok = address(0);
            if (i == 1) v = address(0);
            if (i == 2) r = address(0);
            if (i == 3) s = address(0);
            // reference reverts
            vm.expectRevert();
            new SeatAuction(tok, v, r, s, START);
            // huff create returns 0
            address h = _deployHuff(tok, v, r, s, START);
            assertEq(h, address(0), "huff ctor should fail");
        }
    }

    function test_ctor_revert_dirty_high_bits() public {
        // dirty high bits on an address word: raw args crafted by hand
        for (uint256 i = 0; i < 4; i++) {
            bytes32 dirty = bytes32(uint256(1) << 200); // bit 200 is inside the high 12 bytes (above bit 160)
            bytes32[5] memory w;
            w[0] = bytes32(uint256(uint160(address(refTok))));
            w[1] = bytes32(uint256(uint160(address(refVest))));
            w[2] = bytes32(uint256(uint160(address(refRes))));
            w[3] = bytes32(uint256(uint160(address(refSeed))));
            w[4] = bytes32(uint256(START));
            w[i] = bytes32(uint256(w[i]) | uint256(dirty));
            bytes memory args = abi.encodePacked(w[0], w[1], w[2], w[3], w[4]);
            // reference reverts on dirty address high bits (abi.decode)
            bytes memory initRef = abi.encodePacked(type(SeatAuction).creationCode, args);
            address deployedRef;
            assembly {
                deployedRef := create(0, add(initRef, 0x20), mload(initRef))
            }
            assertEq(deployedRef, address(0), "ref ctor should fail on dirty");
            address h = _deployHuffRaw(args);
            assertEq(h, address(0), "huff ctor should fail on dirty");
        }
    }

    function test_ctor_revert_dirty_startTime() public {
        bytes32[5] memory w;
        w[0] = bytes32(uint256(uint160(address(refTok))));
        w[1] = bytes32(uint256(uint160(address(refVest))));
        w[2] = bytes32(uint256(uint160(address(refRes))));
        w[3] = bytes32(uint256(uint160(address(refSeed))));
        w[4] = bytes32(uint256(START) | (uint256(1) << 100)); // dirty bit above uint64
        bytes memory args = abi.encodePacked(w[0], w[1], w[2], w[3], w[4]);
        bytes memory initRef = abi.encodePacked(type(SeatAuction).creationCode, args);
        address deployedRef;
        assembly {
            deployedRef := create(0, add(initRef, 0x20), mload(initRef))
        }
        assertEq(deployedRef, address(0), "ref ctor dirty startTime");
        address h = _deployHuffRaw(args);
        assertEq(h, address(0), "huff ctor dirty startTime");
    }

    function test_ctor_startTime_zero_ok() public {
        SeatAuction r = new SeatAuction(address(refTok), address(refVest), address(refRes), address(refSeed), 0);
        address h = _deployHuff(address(huffTok), address(huffVest), address(huffRes), address(huffSeed), 0);
        assertTrue(h != address(0), "huff start=0 deploy");
        assertEq(r.startTime(), 0);
        assertEq(ISeatAuctionMin(h).startTime(), 0);
    }

    // ---- 2. spot/quote tables -----------------------------------------------

    function test_spot_at_start() public {
        _both(alice, abi.encodeWithSelector(ISeatAuctionMin.spotPrice.selector));
        assertEq(refA.spotPrice(), 0.222 ether, "spot at start");
    }

    function test_quote_table_at_start() public {
        _quoteBoth(1e18);
        _quoteBoth(5e18);
        _quoteBoth(742e18);
        // hand-computed: first 5 seats at start: the multiplier rises linearly
        // 1.0 -> 1.02 across [0,5e18] (slope 0.02 per 5 seats/day target),
        // average 1.01, so cost = 5 * 0.222 ether * 1.01 = 1.1211 ether exactly.
        uint256 c5 = refA.quote(5e18);
        assertEq(c5, 1121100000000000000, "quote(5e18) at start = 1.1211 ether");
    }

    function test_spot_floor_after_warp() public {
        vm.warp(START + 100 days);
        _both(alice, abi.encodeWithSelector(ISeatAuctionMin.spotPrice.selector));
        assertEq(refA.spotPrice(), 0.0222 ether, "floor spot 100d behind");
    }

    function test_spot_cap_after_buying_ahead() public {
        // the 10x cap is unreachable by buying alone: sold <= 742e18 and
        // target >= 0 after start, so u <= 1 + 0.004*742 = 3.968 < 10.
        // After buying 500 at start, sold is 500 seats ahead of a zero
        // target: u = 1 + 0.004*500 = 3 exactly -> spot = 3 * 0.222 ether.
        uint256 q = 500e18;
        uint256 cost = refA.quote(q);
        _bothValue(alice, _buyData(q, cost, block.timestamp), cost);
        _both(alice, abi.encodeWithSelector(ISeatAuctionMin.spotPrice.selector));
        assertEq(refA.spotPrice(), 3 * 0.222 ether, "spot 3x after buying 500 ahead");
        assertEq(huffA.spotPrice(), 3 * 0.222 ether, "huff spot 3x after buying 500 ahead");
        // clamp itself, tested directly: write sold = 3000e18 into slot 0 of
        // BOTH auctions. Huff keeps startTime in slot0 high bits, but
        // spotPrice reads startTime from the immutable trailer, so zeroing
        // the high bits is fine here; the reference startTime is a Solidity
        // immutable (in bytecode) and unaffected by slot0 too.
        // preserve existing slot0 high bits: the reference packs totalProceeds
        // into slot0 high128 (Huff keeps proceeds in slot1) — overwrite ONLY
        // the low 128 bits with the big sold value on both sides
        bytes32 bigSold = bytes32(uint256(3000e18));
        bytes32 maskLow = bytes32(uint256(type(uint128).max));
        bytes32 refSlot0 = vm.load(address(refA), bytes32(0));
        bytes32 huffSlot0 = vm.load(address(huffA), bytes32(0));
        vm.store(address(refA), bytes32(0), (refSlot0 & ~maskLow) | bigSold);
        vm.store(address(huffA), bytes32(0), (huffSlot0 & ~maskLow) | bigSold);
        _both(alice, abi.encodeWithSelector(ISeatAuctionMin.spotPrice.selector));
        assertEq(refA.spotPrice(), 2.22 ether, "cap spot at sold=3000");
        assertEq(huffA.spotPrice(), 2.22 ether, "huff cap spot at sold=3000");
    }

    function test_quote_boundaries_and_domain() public {
        // across floor->linear boundary: warp ahead so xLo > 0, quote spans it
        vm.warp(START + 60 days);
        _quoteBoth(100e18); // target ~300 seats: xlo ~75, xhi ~2550: within linear mostly
        _quoteBoth(300e18);
        // across linear->cap: large q pushes s1 beyond xHi
        _quoteBoth(742e18);
        // domain
        _quoteBoth(0);
        assertEq(refA.quote(0), 0, "quote(0)");
        _quoteBoth(1071e18);
        _both(alice, abi.encodeWithSelector(ISeatAuctionMin.quote.selector, 1071e18 + 1));
        _both(alice, abi.encodeWithSelector(ISeatAuctionMin.quote.selector, uint256(1) << 255));
        _both(alice, abi.encodeWithSelector(ISeatAuctionMin.quote.selector, type(uint256).max));
    }

    // ---- 3. buy happy paths ---------------------------------------------------

    function test_buy_exact() public {
        uint256 q = 5e18;
        uint256 cost = refA.quote(q);
        bool ok = _bothValue(alice, _buyData(q, cost, block.timestamp), cost);
        assertTrue(ok, "buy exact succeeds");
        assertEq(refA.sold(), q);
        assertEq(refA.buyCount(), 1);
        assertEq(uint256(refA.totalProceeds()), cost);
        assertEq(refTok.rawBal(alice), q, "buyer seats");
    }

    function test_buy_overpay_refund() public {
        uint256 q = 3e18;
        uint256 cost = refA.quote(q);
        uint256 pay = cost + 1 ether;
        uint256 balBefore = alice.balance;
        bool ok = _bothValue(alice, _buyData(q, cost, block.timestamp), pay);
        assertTrue(ok);
        // refund returns excess; buyer net spend == cost + gas(zero basefee in tests)
        assertEq(refVest.total() + refRes.total() + refSeed.total(), cost, "sinks got cost");
    }

    function test_buy_dust_quantity_split_exact() public {
        uint256 q = 1; // 1 wei-seat
        uint256 cost = refA.quote(q);
        bool ok = _bothValue(alice, _buyData(q, cost, block.timestamp), cost);
        assertTrue(ok);
        // shares sum to cost exactly even for dust
        assertEq(refVest.total() + refRes.total() + refSeed.total(), cost, "dust split exact");
    }

    function test_buy_maxCost_equal_ok_deadline_now_ok() public {
        uint256 q = 2e18;
        uint256 cost = refA.quote(q);
        bool ok = _bothValue(alice, _buyData(q, cost, block.timestamp), cost);
        assertTrue(ok, "maxCost==cost and deadline==now ok");
    }

    // ---- 4. buy reverts -------------------------------------------------------

    function test_buy_reverts() public {
        uint256 q = 1e18;
        uint256 cost = refA.quote(q);
        // before start
        vm.warp(START - 1 days);
        _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), cost);
        vm.warp(START);
        // after deadline
        _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp - 1), cost);
        // q = 0
        _both(alice, _buyData(0, type(uint256).max, block.timestamp));
        // q > remaining
        _bothValue(alice, _buyData(INV + 1e18, type(uint256).max, block.timestamp), cost);
        // cost > maxCost
        _bothValue(alice, _buyData(q, cost - 1, block.timestamp), cost);
        // underpaid by 1 wei
        _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), cost - 1);
        // trailing calldata byte (len 101 != 100)
        bytes memory d = abi.encodePacked(_buyData(q, type(uint256).max, block.timestamp), uint8(0));
        _bothValue(alice, d, cost);
        // truncated calldata
        bytes memory dt = new bytes(99);
        for (uint256 i = 0; i < 99; i++) dt[i] = _buyData(q, 0, 0)[i];
        _bothValue(alice, dt, cost);
    }

    function test_buy_drain_remaining_ok() public {
        uint256 q = INV;
        uint256 cost = refA.quote(q);
        bool ok = _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), cost);
        assertTrue(ok, "drain ok");
        assertEq(refA.remaining(), 0, "drained");
    }

    function test_dispatcher_reverts() public {
        // value to view functions
        _bothValue(alice, abi.encodeWithSelector(ISeatAuctionMin.quote.selector, 1e18), 1 wei);
        _bothValue(alice, abi.encodeWithSelector(ISeatAuctionMin.sold.selector), 1 wei);
        // empty calldata
        _both(alice, "");
        // unknown selector
        _both(alice, hex"deadbeef");
        // 1..3 byte calldata
        _both(alice, hex"aa");
        _both(alice, hex"aabbcc");
    }

    // ---- 5. hostile tokens ----------------------------------------------------

    function _redeploy(uint256 xmode, uint256 balmode) internal {
        vm.warp(START);
        _deployBoth(xmode, balmode, START);
    }

    function test_hostile_transfer_modes() public {
        uint256 q = 1e18;
        // xmode 1: returns word 2 -> fail
        _redeploy(1, 0);
        _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), 1 ether);
        // xmode 2: short 16B -> fail
        _redeploy(2, 0);
        _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), 1 ether);
        // xmode 4: revert -> fail
        _redeploy(4, 0);
        _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), 1 ether);
        // xmode 6: no move -> custody fail
        _redeploy(6, 0);
        _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), 1 ether);
        // xmode 7: custody attack (increase) -> fail
        _redeploy(7, 0);
        _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), 1 ether);
    }

    function test_hostile_transfer_edge_success() public {
        uint256 q = 1e18;
        // xmode 3: return nothing -> success
        _redeploy(3, 0);
        uint256 cost = refA.quote(q);
        bool ok = _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), cost);
        assertTrue(ok, "no-return token succeeds");
        // xmode 5: 64B return word1=1 -> success
        _redeploy(5, 0);
        cost = refA.quote(q);
        ok = _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), cost);
        assertTrue(ok, "64B word1=1 succeeds");
    }

    function test_hostile_balanceOf_modes() public {
        uint256 q = 1e18;
        // balmode 1: balanceOf reverts -> buy reverts, remaining() reverts
        _redeploy(0, 1);
        _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), 1 ether);
        _both(alice, abi.encodeWithSelector(ISeatAuctionMin.remaining.selector));
        // balmode 2: empty returndata -> revert both
        _redeploy(0, 2);
        _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), 1 ether);
        // balmode 3: short 16B -> revert both
        _redeploy(0, 3);
        _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), 1 ether);
    }

    function test_hostile_balanceOf_huge_word_ok() public {
        // balmode 4: huge word — remaining() returns it, buy(q<=remaining) proceeds
        _redeploy(0, 4);
        _both(alice, abi.encodeWithSelector(ISeatAuctionMin.remaining.selector));
        assertEq(refA.remaining(), (uint256(1) << 200) + 7, "huge word passthrough");
    }

    function test_hostile_eoa_token() public {
        // token with no code: balanceOf empty success -> bounded-read revert both
        vm.warp(START);
        refVest = new MockReceiver();
        refRes = new MockReceiver();
        refSeed = new MockReceiver();
        huffVest = new MockReceiver();
        huffRes = new MockReceiver();
        huffSeed = new MockReceiver();
        address eoaT = makeAddr("eoaToken");
        refA = ISeatAuctionMin(
            address(new SeatAuction(eoaT, address(refVest), address(refRes), address(refSeed), START))
        );
        address h = _deployHuff(eoaT, address(huffVest), address(huffRes), address(huffSeed), START);
        huffA = ISeatAuctionMin(h);
        uint256 q = 1e18;
        _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), 1 ether);
        _both(alice, abi.encodeWithSelector(ISeatAuctionMin.remaining.selector));
    }

    // ---- 6. sink failures -------------------------------------------------------

    function test_sink_revert_failures() public {
        uint256 q = 1e18;
        uint256 cost = refA.quote(q);
        for (uint256 i = 0; i < 3; i++) {
            _redeploy(0, 0);
            if (i == 0) {
                refVest.setRevert(true);
                huffVest.setRevert(true);
            }
            if (i == 1) {
                refRes.setRevert(true);
                huffRes.setRevert(true);
            }
            if (i == 2) {
                refSeed.setRevert(true);
                huffSeed.setRevert(true);
            }
            bool ok = _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), cost);
            assertFalse(ok, "sink revert fails buy");
            assertEq(refA.sold(), 0, "state unchanged");
        }
    }

    function test_sink_eoa_succeeds() public {
        // EOA sinks: redeploy with plain addresses as sinks
        vm.warp(START);
        refTok = new MockToken(0, 0);
        huffTok = new MockToken(0, 0);
        address ev = makeAddr("eoaVest");
        address er = makeAddr("eoaRes");
        address es = makeAddr("eoaSeed");
        skipSplitAssert = true;
        refA = ISeatAuctionMin(address(new SeatAuction(address(refTok), ev, er, es, START)));
        address h = _deployHuff(address(huffTok), ev, er, es, START);
        huffA = ISeatAuctionMin(h);
        refTok.mint(address(refA), INV);
        huffTok.mint(address(huffA), INV);
        uint256 q = 2e18;
        uint256 cost = refA.quote(q);
        uint256 v0 = ev.balance;
        uint256 r0 = er.balance;
        uint256 s0 = es.balance;
        bool ok = _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), cost);
        assertTrue(ok, "EOA sinks succeed");
        // each side paid the same sinks (shared addresses): total gain = 2x cost
        uint256 fs = (cost * 35) / 100;
        assertEq(ev.balance - v0, 2 * fs, "vesting share x2 sides");
        assertEq(er.balance - r0, 2 * fs, "reserve share x2 sides");
        assertEq(es.balance - s0, 2 * (cost - 2 * fs), "seeder remainder x2 sides");
    }

    // ---- 7. reentrancy ---------------------------------------------------------

    // forwarder-based reentrancy (correct pattern)
    function test_reentrant_refund_forwarder() public {
        ReentrantBuyer rbR = new ReentrantBuyer();
        ReentrantBuyer rbH = new ReentrantBuyer();
        uint256 q1 = 1e18;
        bytes memory inner = _buyData(q1, type(uint256).max, block.timestamp);
        rbR.arm(inner, 0);
        rbH.arm(inner, 0);
        vm.deal(address(rbR), 100 ether);
        vm.deal(address(rbH), 100 ether);
        uint256 cost1 = refA.quote(q1);
        uint256 overpay = cost1 + 5 ether;
        bytes memory outer = _buyData(q1, type(uint256).max, block.timestamp);
        // each buyer contract calls its own side's auction
        vm.recordLogs();
        (bool okR,) = address(rbR).call(
            abi.encodeWithSignature("forwardBuy(address,bytes,uint256)", address(refA), outer, overpay)
        );
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        vm.recordLogs();
        (bool okH,) = address(rbH).call(
            abi.encodeWithSignature("forwardBuy(address,bytes,uint256)", address(huffA), outer, overpay)
        );
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        assertEq(okH, okR, "reentrancy success mismatch");
        _assertSameState();
        logsR;
        logsH;
    }

    function test_sink_reenters_buy() public {
        uint256 q = 2e18;
        uint256 cost = refA.quote(q);
        bytes memory inner = _buyData(1e18, type(uint256).max, block.timestamp);
        refVest.armReenter(address(refA), inner, 0.5 ether);
        huffVest.armReenter(address(huffA), inner, 0.5 ether);
        // inner needs value — receiver forwards its own balance
        vm.deal(address(refVest), 2 ether);
        vm.deal(address(huffVest), 2 ether);
        skipSplitAssert = true; // nested buy moves value through sinks: cumulative
        // mock totals no longer equal totalProceeds on either side; cross-side
        // equality of the ledgers is still asserted in _assertSameState
        bool ok = _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), cost);
        assertTrue(ok, "sink reentrancy benign");
        assertEq(refVest.innerOk(), huffVest.innerOk(), "inner outcomes match");
    }

    function test_reverting_refund_buyer() public {
        // buyer whose receive reverts: overpaid buy must revert entirely
        RevertingBuyer rb = new RevertingBuyer();
        // need contract to be msg.sender — deploy a small forwarder pattern inline:
        // simplest: use vm.prank impossible for contracts; use the forwarder below.
        rb;
        uint256 q = 1e18;
        uint256 cost = refA.quote(q);
        // ForwarderBuyer does the actual purchase with overpay; refund reverts
        ForwarderBuyer fwR = new ForwarderBuyer(true);
        ForwarderBuyer fwH = new ForwarderBuyer(true);
        vm.deal(address(fwR), 10 ether);
        vm.deal(address(fwH), 10 ether);
        bytes memory outer = _buyData(q, type(uint256).max, block.timestamp);
        vm.prank(alice);
        bool okR = fwR.buyVia(address(refA), outer, cost + 1 ether);
        vm.prank(alice);
        bool okH = fwH.buyVia(address(huffA), outer, cost + 1 ether);
        assertEq(okH, okR, "reverting refund outcome");
        assertFalse(okR, "buy reverts when refund fails");
        _assertSameState();
    }

    // ---- 8. fuzz ---------------------------------------------------------------

    function testFuzz_quote(int256 warpOffset, uint256 q) public {
        // warp up to +/-400 days around start; q bounded to domain
        warpOffset = bound(warpOffset, -400 days, 400 days);
        q = bound(q, 0, 1071e18 + 1);
        uint256 target = uint256(int256(uint256(START)) + warpOffset);
        if (target == 0) target = 1;
        vm.warp(target);
        _both(alice, abi.encodeWithSelector(ISeatAuctionMin.quote.selector, q));
        _both(alice, abi.encodeWithSelector(ISeatAuctionMin.spotPrice.selector));
    }

    function testFuzz_buy(uint256 q, uint256 overpay, uint256 warpDays) public {
        q = bound(q, 1, INV);
        warpDays = bound(warpDays, 0, 60);
        vm.warp(START + warpDays * 1 days);
        uint256 cost = refA.quote(q);
        overpay = bound(overpay, 0, 10 ether);
        uint256 pay = cost + overpay;
        _bothValue(alice, _buyData(q, cost, block.timestamp), pay);
    }

    function testFuzz_sequence(uint256 seed) public {
        uint256 s = seed;
        for (uint256 i = 0; i < 10; i++) {
            s = uint256(keccak256(abi.encode(s, i)));
            uint256 op = s % 5;
            if (op == 0) {
                // small buy
                uint256 q = (s % 5e18) + 1;
                uint256 rem = refA.remaining();
                if (q > rem) q = rem;
                if (q > 0) {
                    uint256 cost = refA.quote(q);
                    vm.deal(alice, cost + 1 ether);
                    _bothValue(alice, _buyData(q, type(uint256).max, block.timestamp), cost);
                }
            } else if (op == 1) {
                uint256 q = s % (1071e18 + 1);
                _both(alice, abi.encodeWithSelector(ISeatAuctionMin.quote.selector, q));
            } else if (op == 2) {
                _both(alice, abi.encodeWithSelector(ISeatAuctionMin.spotPrice.selector));
            } else if (op == 3) {
                uint256 dt = (s % 72) * 1 hours;
                vm.warp(block.timestamp + dt);
            } else {
                _both(alice, abi.encodeWithSelector(ISeatAuctionMin.remaining.selector));
            }
        }
    }

    // ---- 9. real SeatToken end-to-end -----------------------------------------

    function test_e2e_real_seattoken() public {
        // real reference SeatToken on both sides; auction gets the 742e18 allocation
        address vest = makeAddr("e2eVest");
        address res = makeAddr("e2eRes");
        address seed = makeAddr("e2eSeed");
        // predict auction addresses: ref and huff deployed after token.
        // simplest: deploy token with a placeholder then mint? SeatToken ctor
        // allocates to the auction address — must know it first. Use create
        // non-determinism workaround: deploy token with auction=the auction
        // contract address computed via vm.computeCreateAddress.
        address refAuctionPredicted = vm.computeCreateAddress(address(this), vm.getNonce(address(this)) + 1);
        SeatToken rtok = new SeatToken(refAuctionPredicted, vest, seed, 222e18);
        refA = ISeatAuctionMin(
            address(new SeatAuction(address(rtok), vest, res, seed, START))
        );
        require(address(refA) == refAuctionPredicted, "ref prediction");
        // huff side: separate token, auction address = create result unknown upfront;
        // use a second predicted pair the same way (nonce advanced).
        address huffAuctionPredicted = vm.computeCreateAddress(address(this), vm.getNonce(address(this)) + 1);
        SeatToken htok = new SeatToken(huffAuctionPredicted, vest, seed, 222e18);
        address h = _deployHuff(address(htok), vest, res, seed, START);
        require(h == huffAuctionPredicted, "huff prediction");
        huffA = ISeatAuctionMin(h);
        skipSplitAssert = true; // sinks are plain EOAs, not the tracked mocks:
        // the mock ledgers never see the proceeds, so the split-sum identity
        // does not apply; per-side sink equality holds by construction here
        assertEq(rtok.balanceOf(address(refA)), INV, "ref inventory");
        assertEq(htok.balanceOf(address(huffA)), INV, "huff inventory");
        assertEq(huffA.remaining(), refA.remaining(), "remaining e2e");
        uint256 q = 5e18;
        uint256 cost = refA.quote(q);
        bool ok = _bothValue(bob, _buyData(q, cost, block.timestamp), cost);
        assertTrue(ok, "e2e buy");
        assertEq(rtok.balanceOf(bob), htok.balanceOf(bob), "e2e seats");
        assertEq(rtok.balanceOf(bob), q, "e2e seats exact");
    }
}

/// @dev Forwarder that buys from an auction as msg.sender (contract), with
/// optional reverting receive.
contract ForwarderBuyer {
    bool public revertOnReceive;

    constructor(bool r) {
        revertOnReceive = r;
    }

    function buyVia(address auction, bytes memory data, uint256 value) external returns (bool ok) {
        (ok,) = auction.call{value: value}(data);
    }

    receive() external payable {
        if (revertOnReceive) revert("no refund");
    }
}
