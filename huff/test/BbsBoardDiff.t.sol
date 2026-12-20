// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;
import "forge-std/Test.sol";
import "ref/reference/BbsBoard.sol";

contract MockSeat { mapping(address => uint256) public bal;
    function set(address a, uint256 v) external { bal[a] = v; }
    function balanceOf(address a) external view returns (uint256) { return bal[a]; } }

contract BbsBoardDiffTest is Test {
    address sysop = address(0x5150);
    address alice = address(0xA11CE);
    address bob = address(0xB0B);
    MockSeat seat;
    function setUp() public { seat = new MockSeat(); vm.warp(1_800_000_000); }

    function _huff(bytes32 id, uint256 gate, address sy, address tok, uint256 minSeat, uint256 cd)
        internal returns (BbsBoard) {
        bytes memory init = abi.encodePacked(
            vm.parseBytes(vm.readFile("BbsBoard.creation.bin")),
            abi.encode(id, gate, sy, tok, minSeat, cd));
        address d; assembly { d := create(0, add(init, 0x20), mload(init)) }
        require(d != address(0), "huff deploy");
        return BbsBoard(d);
    }
    function _both(uint256 gate, uint256 cd) internal returns (BbsBoard r, BbsBoard h) {
        r = new BbsBoard(bytes32("ann"), gate, sysop, address(seat), 0.1 ether, cd);
        h = _huff(bytes32("ann"), gate, sysop, address(seat), 0.1 ether, cd);
    }
    function _payload() internal pure returns (bytes memory) {
        return abi.encode("Anonymous", "hello", "citizens >greentext");
    }
    function _tryPost(BbsBoard b, address who, bytes memory p) internal returns (bool) {
        vm.prank(who);
        (bool ok, ) = address(b).call(abi.encodeWithSignature("post(bytes32,bytes)", bytes32(uint256(7)), p));
        return ok;
    }

    function testGettersMatch() public {
        (BbsBoard r, BbsBoard h) = _both(2, 60);
        assertEq(h.boardId(), r.boardId()); assertEq(h.gateMode(), r.gateMode());
        assertEq(h.sysop(), r.sysop()); assertEq(h.seatToken(), r.seatToken());
        assertEq(h.minSeat(), r.minSeat()); assertEq(h.cooldown(), r.cooldown());
    }
    function testOpenPostEventAndGas() public {
        (BbsBoard r, BbsBoard h) = _both(0, 0);
        bytes memory p = abi.encode("Anonymous", "subj", string(new bytes(240)));
        vm.recordLogs(); assertTrue(_tryPost(h, alice, p));
        Vm.Log[] memory logs = vm.getRecordedLogs();
        assertEq(logs.length, 1);
        assertEq(logs[0].topics[0], keccak256("Post(address,bytes32,bytes)"));
        assertEq(address(uint160(uint256(logs[0].topics[1]))), alice);
        assertEq(abi.decode(logs[0].data, (bytes)), p);
        uint256 g = gasleft(); vm.prank(alice); h.post(bytes32(uint256(1)), p);
        emit log_named_uint("huff post gas ~280B payload (excl 21k base)", g - gasleft());
        g = gasleft(); vm.prank(alice); r.post(bytes32(uint256(1)), p);
        emit log_named_uint("ref post gas ~280B payload (excl 21k base)", g - gasleft());
    }
    function testSysopGate() public {
        (BbsBoard r, BbsBoard h) = _both(1, 0);
        assertFalse(_tryPost(r, alice, _payload())); assertFalse(_tryPost(h, alice, _payload()));
        assertTrue(_tryPost(r, sysop, _payload())); assertTrue(_tryPost(h, sysop, _payload()));
    }
    function testSeatGate() public {
        (BbsBoard r, BbsBoard h) = _both(2, 0);
        assertFalse(_tryPost(r, alice, _payload())); assertFalse(_tryPost(h, alice, _payload()));
        seat.set(alice, 0.1 ether - 1);
        assertFalse(_tryPost(h, alice, _payload()));
        seat.set(alice, 0.1 ether);
        assertTrue(_tryPost(r, alice, _payload())); assertTrue(_tryPost(h, alice, _payload()));
    }
    function testCooldown() public {
        (BbsBoard r, BbsBoard h) = _both(0, 60);
        assertTrue(_tryPost(r, alice, _payload())); assertTrue(_tryPost(h, alice, _payload()));
        assertEq(h.lastPostAt(alice), r.lastPostAt(alice));
        assertFalse(_tryPost(r, alice, _payload())); assertFalse(_tryPost(h, alice, _payload()));
        assertTrue(_tryPost(h, bob, _payload()));
        vm.warp(block.timestamp + 60);
        assertTrue(_tryPost(r, alice, _payload())); assertTrue(_tryPost(h, alice, _payload()));
    }
    function testSizeCapsAndValue() public {
        (BbsBoard r, BbsBoard h) = _both(0, 0);
        assertFalse(_tryPost(r, alice, "")); assertFalse(_tryPost(h, alice, ""));
        bytes memory big = new bytes(2049);
        assertFalse(_tryPost(r, alice, big)); assertFalse(_tryPost(h, alice, big));
        bytes memory max = new bytes(2048);
        assertTrue(_tryPost(r, alice, max)); assertTrue(_tryPost(h, alice, max));
        vm.deal(alice, 1 ether); vm.prank(alice);
        (bool ok, ) = address(h).call{value: 1}(abi.encodeWithSignature("post(bytes32,bytes)", bytes32(0), _payload()));
        assertFalse(ok);
    }
    function testBadConstructor() public {
        bytes memory init = abi.encodePacked(vm.parseBytes(vm.readFile("BbsBoard.creation.bin")),
            abi.encode(bytes32("x"), uint256(3), sysop, address(seat), uint256(1), uint256(0)));
        address d; assembly { d := create(0, add(init, 0x20), mload(init)) }
        assertEq(d, address(0));
        vm.expectRevert(); new BbsBoard(bytes32("x"), 3, sysop, address(seat), 1, 0);
    }
    function testFuzzGateParity(uint256 gateSeed, uint256 balSeed, uint8 whoSeed) public {
        uint256 gate = gateSeed % 3;
        (BbsBoard r, BbsBoard h) = _both(gate, 0);
        address who = whoSeed % 3 == 0 ? sysop : (whoSeed % 3 == 1 ? alice : bob);
        seat.set(who, balSeed % (0.3 ether));
        assertEq(_tryPost(r, who, _payload()), _tryPost(h, who, _payload()));
    }
}
