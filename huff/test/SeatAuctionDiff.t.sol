// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

// Differential tests: Huff SeatAuction (creation bytecode read from
// SeatAuction.creation.bin, compiled by pinned hnc — see ../TOOLCHAIN.md)
// vs Solidity reference ref/reference/SeatAuction.sol. Same inputs ->
// same success/failure, same returndata on success, same logs (topics+data),
// same getter state, same token/sink/ETH balances. Known intentional
// divergence: revert DATA (reference has reason strings, Huff reverts
// empty). Success/failure must still match exactly; revert data is NEVER
// compared.
//
// Genesis splits (Wolf ruling 2026-12-19): proceeds split per buy
// 35% FounderVesting / 65% remainder LiquiditySeeder; reserve share
// 0% (BountyReserve deleted, no reserve sink or getter).

import "forge-std/Test.sol";
import "ref/reference/SeatAuction.sol";
import "ref/reference/SeatToken.sol";

interface ISeatAuctionMin {
    function seatToken() external view returns (address);
    function vesting() external view returns (address);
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

/// @dev Buyer whose receive always reverts (refund failure path).
contract RevertingBuyer {
    receive() external payable {
        revert("no eth");
    }
}

/// @dev Buyer that reenters buy during the ETH refund.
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

contract SeatAuctionDiffTest is Test {
    uint64 internal constant START = 1798156800; // 2026-12-25 00:00 UTC
    uint256 internal constant INV = 742e18;

    ISeatAuctionMin internal refA;
    ISeatAuctionMin internal huffA;
    MockToken internal refTok;
    MockToken internal huffTok;
    MockReceiver internal refVest;
    MockReceiver internal refSeed;
    MockReceiver internal huffVest;
    MockReceiver internal huffSeed;

    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");

    // ---- Huff deployment from artifact ------------------------------------
    function _creationCode() internal view returns (bytes memory) {
        return _parseHex(vm.readFile("SeatAuction.creation.bin"));
    }

    function _runtimeTemplate() internal view returns (bytes memory) {
        return _parseHex(vm.readFile("SeatAuction.runtime.bin"));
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

    function _deployHuff(address token, address vest, address seed, uint64 st)
        internal
        returns (address deployed)
    {
        return _deployHuffRaw(abi.encode(token, vest, seed, st));
    }

    /// @dev fresh mocks per side with identical config; inventory INV on each auction.
    function _deployBoth(uint256 xmode, uint256 balmode, uint64 st) internal {
        refTok = new MockToken(xmode, balmode);
        huffTok = new MockToken(xmode, balmode);
        refVest = new MockReceiver();
        refSeed = new MockReceiver();
        huffVest = new MockReceiver();
        huffSeed = new MockReceiver();
        refA = ISeatAuctionMin(address(new SeatAuction(address(refTok), address(refVest), address(refSeed), st)));
        address h = _deployHuff(address(huffTok), address(huffVest), address(huffSeed), st);
        require(h != address(0), "huff deploy failed");
        huffA = ISeatAuctionMin(h);
        refTok.mint(address(refA), INV);
        huffTok.mint(address(huffA), INV);
    }

    function setUp() public {
        vm.warp(START);
        _deployBoth(0, 0, START);
    }

    function _normTopic(bytes32 tpc, bool isHuff) internal view returns (bytes32) {
        if (tpc == bytes32(uint256(uint160(address(isHuff ? huffA : refA))))) return bytes32(uint256(0xdead0001));
        if (tpc == bytes32(uint256(uint160(address(isHuff ? huffTok : refTok))))) return bytes32(uint256(0xdead0002));
        if (tpc == bytes32(uint256(uint160(address(isHuff ? huffVest : refVest))))) return bytes32(uint256(0xdead0003));
        if (tpc == bytes32(uint256(uint160(address(isHuff ? huffSeed : refSeed))))) return bytes32(uint256(0xdead0005));
        return tpc;
    }

    function _bothValue(address sender, bytes memory data, uint256 value) internal returns (bool ok) {
        vm.deal(sender, value + 1 ether);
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
                assertEq(_normTopic(logsH[i].topics[j], true), _normTopic(logsR[i].topics[j], false), "topic mismatch");
            }
            assertEq(logsH[i].data, logsR[i].data, "log data mismatch");
        }
        _assertSameState();
        return okR;
    }

    function _both(address sender, bytes memory data) internal returns (bool ok) {
        return _bothValue(sender, data, 0);
    }

    function _assertSameState() internal view {
        assertEq(huffA.sold(), refA.sold(), "sold");
        assertEq(huffA.totalProceeds(), refA.totalProceeds(), "totalProceeds");
        assertEq(huffA.buyCount(), refA.buyCount(), "buyCount");
        assertEq(huffA.startTime(), refA.startTime(), "startTime");
        (bool remOkR, bytes memory remR) =
            address(refA).staticcall(abi.encodeWithSelector(ISeatAuctionMin.remaining.selector));
        (bool remOkH, bytes memory remH) =
            address(huffA).staticcall(abi.encodeWithSelector(ISeatAuctionMin.remaining.selector));
        assertEq(remOkH, remOkR, "remaining success");
        if (remOkR) assertEq(remH, remR, "remaining data");
        assertEq(huffTok.rawBal(address(huffA)), refTok.rawBal(address(refA)), "auction tok bal");
        assertEq(huffTok.rawBal(alice), refTok.rawBal(alice), "alice tok bal");
        assertEq(huffTok.rawBal(bob), refTok.rawBal(bob), "bob tok bal");
        assertEq(huffVest.total(), refVest.total(), "vest total");
        assertEq(huffVest.count(), refVest.count(), "vest count");
        assertEq(huffSeed.total(), refSeed.total(), "seed total");
        assertEq(huffSeed.count(), refSeed.count(), "seed count");
        assertEq(address(refA).balance, 0, "ref auction balance");
        assertEq(address(huffA).balance, 0, "huff auction balance");
        assertEq(refVest.total() + refSeed.total(), uint256(refA.totalProceeds()), "ref split sum");
        assertEq(huffVest.total() + huffSeed.total(), uint256(huffA.totalProceeds()), "huff split sum");
    }

    function _buyData(uint256 q, uint256 maxCost, uint256 deadline) internal pure returns (bytes memory) {
        return abi.encodeCall(ISeatAuctionMin.buy, (q, maxCost, deadline));
    }

    // ==================================================================
    // Constructor / immutables
    // ==================================================================
    function test_ctor_valid_and_getters() public view {
        assertEq(refA.seatToken(), address(refTok));
        assertEq(huffA.seatToken(), address(huffTok));
        assertEq(refA.vesting(), address(refVest));
        assertEq(huffA.vesting(), address(huffVest));
        assertEq(refA.seeder(), address(refSeed));
        assertEq(huffA.seeder(), address(huffSeed));
        assertEq(refA.startTime(), START);
        assertEq(huffA.startTime(), START);
        assertEq(refA.TARGET_PRICE(), 222000000000000000);
        assertEq(huffA.TARGET_PRICE(), 222000000000000000);
        assertEq(huffA.sold(), 0);
        assertEq(huffA.totalProceeds(), 0);
        assertEq(huffA.buyCount(), 0);
        // deployed code = runtime template + 128-byte immutable trailer
        assertEq(address(huffA).code.length, _runtimeTemplate().length + 128, "trailer 128B");
        // removed reserve surface absent on both
        (bool okR,) = address(refA).staticcall(abi.encodeWithSignature("reserve()"));
        (bool okH,) = address(huffA).staticcall(abi.encodeWithSignature("reserve()"));
        assertFalse(okR && okH, "reserve getter removed");
        assertFalse(okR, "ref reserve absent");
        assertFalse(okH, "huff reserve absent");
    }

    function test_ctor_rejects_zero_dirty_and_value() public {
        address tok = address(refTok);
        address vest = address(refVest);
        address seed = address(refSeed);
        // zero args
        assertEq(_deployHuff(address(0), vest, seed, START), address(0));
        assertEq(_deployHuff(tok, address(0), seed, START), address(0));
        assertEq(_deployHuff(tok, vest, address(0), START), address(0));
        vm.expectRevert();
        new SeatAuction(address(0), vest, seed, START);
        vm.expectRevert();
        new SeatAuction(tok, address(0), seed, START);
        vm.expectRevert();
        new SeatAuction(tok, vest, address(0), START);
        // dirty high bits (raw word trailer)
        bytes32 dirty = bytes32((uint256(1) << 200) | uint256(uint160(tok)));
        assertEq(_deployHuffRaw(abi.encodePacked(dirty, abi.encode(vest, seed, START))), address(0));
        // callvalue
        vm.deal(address(this), 2 ether);
        bytes memory args = abi.encode(tok, vest, seed, START);
        bytes memory init = abi.encodePacked(_creationCode(), args);
        address d;
        assembly {
            d := create(1000000000000000000, add(init, 0x20), mload(init))
        }
        assertEq(d, address(0));
    }

    // ==================================================================
    // Pricing views + buy split
    // ==================================================================
    function test_spot_and_quote_match() public {
        uint64[6] memory times =
            [START, START + 1 days, START + 30 days, START + 365 days, START + 5 * 365 days, START + 100 * 365 days];
        for (uint256 i = 0; i < times.length; i++) {
            vm.warp(times[i]);
            assertEq(huffA.spotPrice(), refA.spotPrice(), "spotPrice");
            assertEq(huffA.quote(1e18), refA.quote(1e18), "quote 1");
            assertEq(huffA.quote(50e18), refA.quote(50e18), "quote 50");
            assertEq(huffA.quote(1071e18), refA.quote(1071e18), "quote max domain");
        }
        vm.expectRevert();
        refA.quote(1071e18 + 1);
        vm.expectRevert();
        huffA.quote(1071e18 + 1);
    }

    function test_buy_split_35_65_exact() public {
        uint256 cost = refA.quote(10e18);
        uint256 maxCost = cost;
        uint256 deadline = block.timestamp;
        assertTrue(_bothValue(alice, _buyData(10e18, maxCost, deadline), cost));
        assertEq(refVest.total(), (cost * 35) / 100, "ref founder 35%");
        assertEq(refSeed.total(), cost - (cost * 35) / 100, "ref seeder remainder");
        assertEq(huffVest.total(), refVest.total(), "huff vest == ref");
        assertEq(huffSeed.total(), refSeed.total(), "huff seed == ref");
        assertEq(huffVest.total() + huffSeed.total(), cost, "sum exact");
        assertEq(refTok.rawBal(alice), 10e18);
        assertEq(huffTok.rawBal(alice), 10e18);
        assertEq(refA.sold(), 10e18);
        assertEq(huffA.sold(), 10e18);
        assertEq(refA.buyCount(), 1);
        assertEq(huffA.buyCount(), 1);
    }

    function test_buy_refund_and_exact_value() public {
        uint256 cost = refA.quote(5e18);
        // overpay: refund succeeds, split is still exact
        assertTrue(_bothValue(alice, _buyData(5e18, cost, block.timestamp), cost + 1 ether));
        assertEq(refVest.total() + refSeed.total(), cost, "ref split exact after refund");
        assertEq(huffVest.total() + huffSeed.total(), cost, "huff split exact after refund");
        assertEq(refA.sold(), 5e18);
        assertEq(huffA.sold(), 5e18);
    }

    function test_buy_guards_differential() public {
        // before start
        vm.warp(START - 1);
        assertFalse(_both(alice, _buyData(1e18, 1 ether, START)));
        vm.warp(START);
        // zero qty
        assertFalse(_both(alice, _buyData(0, 1 ether, block.timestamp)));
        // deadline in past
        assertFalse(_both(alice, _buyData(1e18, 1 ether, block.timestamp - 1)));
        // quantity beyond inventory
        assertFalse(_both(alice, _buyData(INV + 1, type(uint256).max, block.timestamp)));
        // maxCost too low
        uint256 cost = refA.quote(1e18);
        assertFalse(_both(alice, _buyData(1e18, cost - 1, block.timestamp)));
        // underpay
        vm.deal(alice, 1 ether);
        vm.prank(alice);
        (bool okR,) = address(refA).call{value: cost - 1}(_buyData(1e18, cost, block.timestamp));
        vm.prank(alice);
        (bool okH,) = address(huffA).call{value: cost - 1}(_buyData(1e18, cost, block.timestamp));
        assertFalse(okR);
        assertFalse(okH);
        // trailing calldata rejected; quote accepts trailing bytes at exact length >= 0x24
        assertFalse(_both(alice, abi.encodePacked(_buyData(1e18, cost, block.timestamp), hex"00")));
        bytes memory qData = abi.encodePacked(abi.encodeCall(ISeatAuctionMin.quote, (1e18)), hex"00");
        (bool qOkR,) = address(refA).staticcall(qData);
        (bool qOkH,) = address(huffA).staticcall(qData);
        assertTrue(qOkR);
        assertTrue(qOkH);
        // truncated quote reverts on both
        assertFalse(_both(alice, abi.encodePacked(ISeatAuctionMin.quote.selector, bytes20(uint160(1)))));
    }

    function test_reverting_sink_bricks_buy_atomically() public {
        uint256 cost = refA.quote(1e18);
        refVest.setRevert(true);
        huffVest.setRevert(true);
        assertFalse(_bothValue(alice, _buyData(1e18, cost, block.timestamp), cost));
        assertEq(refA.sold(), 0);
        assertEq(huffA.sold(), 0);
        assertEq(refVest.total(), 0);
        assertEq(huffVest.total(), 0);
        // seeder sink failure also reverts atomically
        refVest.setRevert(false);
        huffVest.setRevert(false);
        refSeed.setRevert(true);
        huffSeed.setRevert(true);
        assertFalse(_bothValue(alice, _buyData(1e18, cost, block.timestamp), cost));
        assertEq(refA.sold(), 0);
        assertEq(huffA.sold(), 0);
    }

    function test_reverting_refund_receiver_reverts_buy() public {
        RevertingBuyer rbRef = new RevertingBuyer();
        RevertingBuyer rbHuff = new RevertingBuyer();
        uint256 cost = refA.quote(1e18);
        bytes memory data = _buyData(1e18, cost, block.timestamp);
        vm.deal(address(rbRef), cost + 1 ether);
        vm.prank(address(rbRef));
        (bool okR,) = address(refA).call{value: cost + 1 ether}(data);
        vm.deal(address(rbHuff), cost + 1 ether);
        vm.prank(address(rbHuff));
        (bool okH,) = address(huffA).call{value: cost + 1 ether}(data);
        assertFalse(okR);
        assertFalse(okH);
        assertEq(refA.sold(), 0);
        assertEq(huffA.sold(), 0);
    }

    function test_refund_reentrancy_same_state() public {
        ReentrantBuyer rb = new ReentrantBuyer();
        uint256 cost = refA.quote(2e18);
        // arm inner buy for the first refund using the same auction
        rb.arm(abi.encodeCall(ISeatAuctionMin.buy, (1e18, type(uint256).max, block.timestamp)), 1 ether);
        vm.deal(address(rb), cost + 1 ether);
        vm.prank(address(rb));
        (bool okR,) = address(refA).call{value: cost + 1 ether}(_buyData(2e18, cost, block.timestamp));
        assertTrue(okR);
        assertTrue(rb.innerOk());
        assertEq(refA.sold(), 3e18);
        // reset buyer for Huff side with the Huff cost (same math but native cost may match ref exactly)
        ReentrantBuyer rb2 = new ReentrantBuyer();
        uint256 costH = huffA.quote(2e18);
        rb2.arm(abi.encodeCall(ISeatAuctionMin.buy, (1e18, type(uint256).max, block.timestamp)), 1 ether);
        vm.deal(address(rb2), costH + 1 ether);
        vm.prank(address(rb2));
        (bool okH,) = address(huffA).call{value: costH + 1 ether}(_buyData(2e18, costH, block.timestamp));
        assertTrue(okH);
        assertTrue(rb2.innerOk());
        assertEq(huffA.sold(), 3e18);
        assertEq(refA.totalProceeds(), huffA.totalProceeds());
        assertEq(refVest.total(), huffVest.total());
        assertEq(refSeed.total(), huffSeed.total());
    }

    // ==================================================================
    // Hostile token matrix
    // ==================================================================
    function test_hostile_transfer_modes_differential() public {
        for (uint256 xm = 1; xm <= 7; xm++) {
            _deployBoth(xm, 0, START);
            uint256 cost = refA.quote(1e18);
            bool ok = _bothValue(alice, _buyData(1e18, cost, block.timestamp), cost);
            if (xm == 3 || xm == 5) {
                // empty returndata (USDT-style) and 64-byte returndata with
                // word0=1 are both accepted
                assertTrue(ok, "compatible returndata accepted");
            } else {
                assertFalse(ok, "hostile transfer rejected");
            }
        }
    }

    function test_hostile_balanceOf_modes_differential() public {
        for (uint256 bm = 1; bm <= 4; bm++) {
            _deployBoth(0, bm, START);
            uint256 cost = refA.quote(1e18);
            bool ok = _bothValue(alice, _buyData(1e18, cost, block.timestamp), cost);
            // modes 1..3 fail bounded balanceOf; mode 4 passes remaining()
            // but returns the same huge word on the custody re-read, so the
            // delta is zero and the buy reverts on both sides.
            assertFalse(ok, "hostile balanceOf rejected");
        }
    }

    // ==================================================================
    // Fuzz differential
    // ==================================================================
    function testFuzz_quote_matches(uint64 dt, uint256 q) public {
        vm.warp(START + uint256(dt % (100 * 365 days)));
        q = bound(q, 0, 1071e18);
        (bool okR, bytes memory rR) = address(refA).staticcall(abi.encodeCall(ISeatAuctionMin.quote, (q)));
        (bool okH, bytes memory rH) = address(huffA).staticcall(abi.encodeCall(ISeatAuctionMin.quote, (q)));
        assertEq(okH, okR, "quote success");
        if (okR) assertEq(rH, rR, "quote value");
    }

    function testFuzz_buy_split_exact(uint64 dt, uint96 qSeed, uint96 overpaySeed) public {
        vm.warp(START + uint256(dt % (100 * 365 days)));
        uint256 q = bound(uint256(qSeed), 1, 700e18);
        uint256 cost = refA.quote(q);
        uint256 overpay = bound(uint256(overpaySeed), 0, 1 ether);
        bool ok = _bothValue(alice, _buyData(q, cost, block.timestamp), cost + overpay);
        assertTrue(ok, "buy succeeds");
        uint256 founder = (cost * 35) / 100;
        assertEq(refVest.total(), founder, "35% floor");
        assertEq(refSeed.total(), cost - founder, "65% remainder");
        assertEq(huffVest.total(), founder, "huff 35%");
        assertEq(huffSeed.total(), cost - founder, "huff 65%");
        assertEq(huffA.sold(), q);
        assertEq(huffA.totalProceeds(), uint128(cost));
    }
}
