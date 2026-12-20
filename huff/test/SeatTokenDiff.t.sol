// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;
// Differential tests: Huff SeatToken (creation bytecode read from
// ../SeatToken.creation.bin, compiled by pinned hnc — see ../TOOLCHAIN.md)
// vs Solidity reference ../../ref/reference/SeatToken.sol.
// Same inputs -> same success/failure, same returndata on success, same
// logs (topics+data, emitter normalized), same balances/allowances.
// Known intentional divergence: revert DATA (reference has reason strings,
// Huff reverts empty). Success/failure must still match exactly.
// Seeder carve LOCKED 222e18 (Wolf 2026-12-12): both implementations
// revert on any other carve; allocations auction 742e18 / vesting 107e18 /
// seeder 222e18.

import "forge-std/Test.sol";
import "ref/reference/SeatToken.sol";

interface IERC20Min {
    function name() external view returns (string memory);
    function symbol() external view returns (string memory);
    function decimals() external view returns (uint8);
    function totalSupply() external view returns (uint256);
    function balanceOf(address) external view returns (uint256);
    function allowance(address, address) external view returns (uint256);
    function transfer(address, uint256) external returns (bool);
    function approve(address, uint256) external returns (bool);
    function transferFrom(address, address, uint256) external returns (bool);
}

contract SeatTokenDiffTest is Test {
    address internal auction = makeAddr("auction");
    address internal vesting = makeAddr("vesting");
    address internal seeder = makeAddr("seeder");
    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");
    address internal carol = makeAddr("carol");

    IERC20Min internal refT;
    IERC20Min internal huffT;

    // ---- Huff deployment from artifact ------------------------------------
    function _creationCode() internal view returns (bytes memory) {
        string memory hexStr = vm.readFile("SeatToken.creation.bin");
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

    function _deployHuff(address a, address v, address s, uint256 carve) internal returns (address deployed) {
        bytes memory init = abi.encodePacked(_creationCode(), abi.encode(a, v, s, carve));
        assembly {
            deployed := create(0, add(init, 0x20), mload(init))
        }
    }

    function _deployBoth(address a, address v, address s, uint256 carve) internal {
        refT = IERC20Min(address(new SeatToken(a, v, s, carve)));
        address h = _deployHuff(a, v, s, carve);
        require(h != address(0), "huff deploy failed");
        huffT = IERC20Min(h);
    }

    function setUp() public {
        _deployBoth(auction, vesting, seeder, 222e18);
        // Fund alice/bob identically on both from auction inventory.
        _both(auction, abi.encodeCall(IERC20Min.transfer, (alice, 50e18)));
        _both(auction, abi.encodeCall(IERC20Min.transfer, (bob, 10e18)));
    }

    // ---- differential core --------------------------------------------------
    /// @dev Run identical calldata from identical sender on both; compare
    ///      success, returndata (on success), logs, and full actor state.
    function _both(address sender, bytes memory data) internal returns (bool ok) {
        return _bothValue(sender, data, 0);
    }

    function _bothValue(address sender, bytes memory data, uint256 value) internal returns (bool ok) {
        vm.deal(sender, value);
        vm.recordLogs();
        vm.prank(sender);
        (bool okR, bytes memory retR) = address(refT).call{value: value}(data);
        Vm.Log[] memory logsR = vm.getRecordedLogs();

        vm.deal(sender, value);
        vm.recordLogs();
        vm.prank(sender);
        (bool okH, bytes memory retH) = address(huffT).call{value: value}(data);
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

    function _assertSameState() internal view {
        address[7] memory actors = [auction, vesting, seeder, alice, bob, carol, address(0)];
        assertEq(huffT.totalSupply(), refT.totalSupply(), "totalSupply");
        for (uint256 i = 0; i < actors.length; i++) {
            assertEq(huffT.balanceOf(actors[i]), refT.balanceOf(actors[i]), "balance mismatch");
            for (uint256 j = 0; j < actors.length; j++) {
                assertEq(
                    huffT.allowance(actors[i], actors[j]),
                    refT.allowance(actors[i], actors[j]),
                    "allowance mismatch"
                );
            }
        }
    }

    // ---- constructor ---------------------------------------------------------
    function test_ctor_allocations() public {
        // setUp carve = 222e18 (locked); alice/bob funded from auction.
        assertEq(huffT.totalSupply(), 1071e18);
        assertEq(huffT.balanceOf(auction), 742e18 - 60e18);
        assertEq(huffT.balanceOf(vesting), 107e18);
        assertEq(huffT.balanceOf(seeder), 222e18);
        _assertSameState();
    }

    function test_ctor_carve_edges() public {
        // Every carve != 222e18 must revert on BOTH implementations:
        // Huff create returns address(0); reference reverts "carve!=222".
        // Reference expectRevert matches the exact reason-string payload.
        bytes memory carveErr = abi.encodeWithSignature("Error(string)", "carve!=222");
        uint256[10] memory bad = [
            uint256(0), 1, 221e18, 222e18 - 1, 222e18 + 1, 223e18,
            963e18, 964e18, 964e18 + 1, type(uint256).max
        ];
        for (uint256 i = 0; i < bad.length; i++) {
            assertEq(_deployHuff(auction, vesting, seeder, bad[i]), address(0), "huff accepted bad carve");
            vm.expectRevert(carveErr);
            new SeatToken(auction, vesting, seeder, bad[i]);
        }
        // 222e18 succeeds on both with seeder 222e18 / auction 742e18.
        _deployBoth(auction, vesting, seeder, 222e18);
        _assertSameState();
        assertEq(huffT.balanceOf(seeder), 222e18);
        assertEq(huffT.balanceOf(auction), 742e18);
    }

    function test_ctor_overlapping_addresses() public {
        // Reference overwrites sequentially auction -> vesting -> seeder.
        _deployBoth(alice, alice, bob, 222e18);
        _assertSameState();
        assertEq(huffT.balanceOf(alice), 107e18); // vesting overwrote auction 742e18
        _deployBoth(alice, bob, alice, 222e18);
        _assertSameState();
        assertEq(huffT.balanceOf(alice), 222e18); // seeder overwrote auction
        _deployBoth(alice, alice, alice, 222e18);
        _assertSameState();
        assertEq(huffT.balanceOf(alice), 222e18);
    }

    function test_ctor_reverts() public {
        // Zero-address cases use carve 222e18 so the zero-address guard is
        // what is exercised (not masked by the carve guard). Each must fail
        // to deploy on Huff; reference reverts in constructor.
        assertEq(_deployHuff(address(0), vesting, seeder, 222e18), address(0));
        assertEq(_deployHuff(auction, address(0), seeder, 222e18), address(0));
        assertEq(_deployHuff(auction, vesting, address(0), 222e18), address(0));
        // >964e18 still reverts on both, now via the carve!=222 guard.
        assertEq(_deployHuff(auction, vesting, seeder, 964e18 + 1), address(0));
        vm.expectRevert();
        new SeatToken(address(0), vesting, seeder, 222e18);
        vm.expectRevert();
        new SeatToken(auction, address(0), seeder, 222e18);
        vm.expectRevert();
        new SeatToken(auction, vesting, address(0), 222e18);
        vm.expectRevert();
        new SeatToken(auction, vesting, seeder, 964e18 + 1);
    }

    function test_ctor_logs() public {
        vm.recordLogs();
        address h = _deployHuff(auction, vesting, seeder, 222e18);
        Vm.Log[] memory logsH = vm.getRecordedLogs();
        vm.recordLogs();
        new SeatToken(auction, vesting, seeder, 222e18);
        Vm.Log[] memory logsR = vm.getRecordedLogs();
        assertTrue(h != address(0));
        assertEq(logsH.length, 3);
        assertEq(logsH.length, logsR.length);
        for (uint256 i = 0; i < 3; i++) {
            assertEq(logsH[i].topics[0], logsR[i].topics[0]);
            assertEq(logsH[i].topics[1], logsR[i].topics[1]);
            assertEq(logsH[i].topics[2], logsR[i].topics[2]);
            assertEq(logsH[i].data, logsR[i].data);
        }
    }

    // ---- metadata / views ------------------------------------------------------
    function test_metadata() public {
        _both(alice, abi.encodeCall(IERC20Min.name, ()));
        _both(alice, abi.encodeCall(IERC20Min.symbol, ()));
        _both(alice, abi.encodeCall(IERC20Min.decimals, ()));
        _both(alice, abi.encodeCall(IERC20Min.totalSupply, ()));
        assertEq(huffT.name(), "ModelNet Seat");
        assertEq(huffT.symbol(), "MNST");
        assertEq(huffT.decimals(), 18);
    }

    // ---- transfer ---------------------------------------------------------------
    function test_transfer_paths() public {
        assertTrue(_both(alice, abi.encodeCall(IERC20Min.transfer, (bob, 1e18))));
        assertTrue(_both(alice, abi.encodeCall(IERC20Min.transfer, (alice, 5e18)))); // self
        assertTrue(_both(alice, abi.encodeCall(IERC20Min.transfer, (bob, 0)))); // zero
        assertTrue(_both(carol, abi.encodeCall(IERC20Min.transfer, (bob, 0)))); // zero bal, zero amt
        assertFalse(_both(alice, abi.encodeCall(IERC20Min.transfer, (address(0), 1))));
        assertFalse(_both(alice, abi.encodeCall(IERC20Min.transfer, (bob, 1000e18)))); // insufficient
        assertFalse(_both(carol, abi.encodeCall(IERC20Min.transfer, (bob, 1))));
        uint256 bal = refT.balanceOf(alice);
        assertTrue(_both(alice, abi.encodeCall(IERC20Min.transfer, (bob, bal)))); // drain exact
        assertEq(huffT.balanceOf(alice), 0);
    }

    // ---- approve / transferFrom ---------------------------------------------------
    function test_approve_paths() public {
        assertTrue(_both(alice, abi.encodeCall(IERC20Min.approve, (bob, 7e18))));
        assertEq(huffT.allowance(alice, bob), 7e18);
        assertTrue(_both(alice, abi.encodeCall(IERC20Min.approve, (bob, 0)))); // reset
        assertFalse(_both(alice, abi.encodeCall(IERC20Min.approve, (address(0), 1))));
        assertTrue(_both(alice, abi.encodeCall(IERC20Min.approve, (bob, type(uint256).max))));
    }

    function test_transferFrom_finite() public {
        _both(alice, abi.encodeCall(IERC20Min.approve, (bob, 7e18)));
        assertTrue(_both(bob, abi.encodeCall(IERC20Min.transferFrom, (alice, carol, 3e18))));
        assertEq(huffT.allowance(alice, bob), 4e18); // decremented, Approval logged (checked in _both)
        assertFalse(_both(bob, abi.encodeCall(IERC20Min.transferFrom, (alice, carol, 5e18)))); // > allowance
        assertTrue(_both(bob, abi.encodeCall(IERC20Min.transferFrom, (alice, carol, 4e18))));
        assertEq(huffT.allowance(alice, bob), 0);
    }

    function test_transferFrom_infinite() public {
        _both(alice, abi.encodeCall(IERC20Min.approve, (bob, type(uint256).max)));
        // _both compares log count: no Approval event on infinite path.
        assertTrue(_both(bob, abi.encodeCall(IERC20Min.transferFrom, (alice, carol, 3e18))));
        assertEq(huffT.allowance(alice, bob), type(uint256).max);
    }

    function test_transferFrom_edges() public {
        _both(alice, abi.encodeCall(IERC20Min.approve, (bob, 100e18)));
        assertFalse(_both(bob, abi.encodeCall(IERC20Min.transferFrom, (alice, address(0), 1))));
        assertFalse(_both(bob, abi.encodeCall(IERC20Min.transferFrom, (alice, carol, 51e18)))); // > balance
        assertTrue(_both(bob, abi.encodeCall(IERC20Min.transferFrom, (alice, alice, 1e18)))); // self
        // from == 0, amount 0, no allowance needed
        assertTrue(_both(bob, abi.encodeCall(IERC20Min.transferFrom, (address(0), carol, 0))));
        assertFalse(_both(bob, abi.encodeCall(IERC20Min.transferFrom, (address(0), carol, 1))));
        // no allowance at all
        assertFalse(_both(carol, abi.encodeCall(IERC20Min.transferFrom, (alice, carol, 1))));
        assertTrue(_both(carol, abi.encodeCall(IERC20Min.transferFrom, (alice, carol, 0))));
    }

    // ---- dispatcher hardening -------------------------------------------------------
    function test_dispatcher_reverts() public {
        assertFalse(_both(alice, hex"deadbeef")); // unknown selector
        assertFalse(_both(alice, hex"")); // empty calldata (no receive)
        assertFalse(_both(alice, hex"a905")); // < 4 bytes
        // transfer selector, truncated args
        assertFalse(_both(alice, abi.encodePacked(IERC20Min.transfer.selector, uint256(1))));
        assertFalse(_both(alice, abi.encodePacked(IERC20Min.balanceOf.selector)));
        // dirty address (high bytes set)
        bytes memory dirty = abi.encodePacked(
            IERC20Min.transfer.selector, bytes32(uint256(1) << 200 | uint256(uint160(bob))), uint256(1)
        );
        assertFalse(_both(alice, dirty));
        // ETH attached to a non-payable function / plain send
        assertFalse(_bothValue(alice, abi.encodeCall(IERC20Min.transfer, (bob, 1)), 1 wei));
        assertFalse(_bothValue(alice, hex"", 1 wei));
    }

    function test_extra_trailing_calldata_rejected() public {
        // Solidity 0.8.26 reference ABI decoder requires EXACT calldata
        // length; Huff must match (found by differential test, round 2).
        bytes memory data = abi.encodePacked(abi.encodeCall(IERC20Min.transfer, (bob, 1e18)), hex"cafe");
        assertFalse(_both(alice, data));
        // Views ignore trailing calldata in the reference; state-changing
        // functions require exact length (probed 2026-12-12).
        assertTrue(_both(alice, abi.encodePacked(abi.encodeCall(IERC20Min.name, ()), hex"00")));
        assertTrue(_both(alice, abi.encodePacked(abi.encodeCall(IERC20Min.balanceOf, (alice)), hex"00")));
        assertFalse(_both(alice, abi.encodePacked(abi.encodeCall(IERC20Min.approve, (bob, 1)), hex"00")));
        assertFalse(_both(alice, abi.encodePacked(abi.encodeCall(IERC20Min.transferFrom, (alice, bob, 1)), hex"00")));
    }

    // ---- storage layout (spec §3.1) ---------------------------------------------------
    function test_huff_storage_layout() public view {
        assertEq(uint256(vm.load(address(huffT), bytes32(0))), 1071e18);
        bytes32 balSlot = keccak256(abi.encode(alice, uint256(1)));
        assertEq(uint256(vm.load(address(huffT), balSlot)), huffT.balanceOf(alice));
        // allowance slot per spec literal formula (owner outer) — set one first in another test;
        // here both zero, slot must read zero and no stray slot 1/2 scalars exist.
        assertEq(uint256(vm.load(address(huffT), bytes32(uint256(1)))), 0);
        assertEq(uint256(vm.load(address(huffT), bytes32(uint256(2)))), 0);
    }

    function test_huff_allowance_slot() public {
        _both(alice, abi.encodeCall(IERC20Min.approve, (bob, 7e18)));
        bytes32 slot = keccak256(abi.encode(alice, keccak256(abi.encode(bob, uint256(2)))));
        assertEq(uint256(vm.load(address(huffT), slot)), 7e18);
    }

    // ---- fuzz: random op sequences ------------------------------------------------------
    function testFuzz_op_sequence(uint256 seed) public {
        address[5] memory actors = [auction, alice, bob, carol, vesting];
        uint256 s = seed;
        for (uint256 i = 0; i < 24; i++) {
            s = uint256(keccak256(abi.encode(s, i)));
            address sender = actors[s % 5];
            address x = actors[(s >> 8) % 5];
            address y = actors[(s >> 16) % 5];
            uint256 amt = (s >> 24) % 120e18;
            if ((s >> 32) % 16 == 0) amt = type(uint256).max;
            uint256 op = (s >> 40) % 3;
            if (op == 0) _both(sender, abi.encodeCall(IERC20Min.transfer, (x, amt)));
            else if (op == 1) _both(sender, abi.encodeCall(IERC20Min.approve, (x, amt)));
            else _both(sender, abi.encodeCall(IERC20Min.transferFrom, (x, y, amt)));
        }
    }

    function testFuzz_ctor_carve(uint256 carve) public {
        // Arbitrary carve across the full uint256 range: 222e18 succeeds
        // on both with identical state; anything else reverts on both —
        // Huff create returns address(0), reference constructor reverts.
        if (carve == 222e18) {
            _deployBoth(auction, vesting, seeder, carve);
            _assertSameState();
            assertEq(huffT.balanceOf(seeder), 222e18);
            assertEq(huffT.balanceOf(auction), 742e18);
        } else {
            assertEq(_deployHuff(auction, vesting, seeder, carve), address(0));
            try this._newRef(auction, vesting, seeder, carve) {
                revert("reference accepted bad carve");
            } catch {}
        }
    }

    /// @dev External wrapper so try/catch captures constructor reverts
    ///      inside the fuzz test without expectRevert branch awkwardness.
    function _newRef(address a, address v, address s, uint256 carve) external returns (SeatToken) {
        return new SeatToken(a, v, s, carve);
    }
}
