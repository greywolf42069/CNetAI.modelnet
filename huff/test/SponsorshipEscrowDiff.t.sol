// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

// Differential tests: Huff SponsorshipEscrow (creation bytecode read from
// SponsorshipEscrow.creation.bin, compiled by pinned hnc — see input/README.md)
// vs Solidity reference ref/reference/SponsorshipVault.sol.
// NOTE: the Huff deliverable is named SponsorshipEscrow per lane order; the
// reference contract is SponsorshipVault. ABI/semantics are identical.
// Same inputs -> same success/failure, same returndata on success, same
// logs (topics+data), same ledger state / mock state / balances.
// Known intentional divergence: revert DATA (reference has reason strings
// and overflow panics, Huff reverts empty). Success/failure must still
// match exactly; revert data is NEVER compared.

import "forge-std/Test.sol";
import "ref/reference/SponsorshipVault.sol";

interface IVaultMin {
    function ESCROW_CAP() external view returns (uint256);
    function FEE_NUMERATOR() external view returns (uint256);
    function LOCK_DURATION() external view returns (uint64);
    function MIN_DEPOSIT() external view returns (uint256);
    function artifactTotal(bytes32) external view returns (uint128 amount, uint64 lastDepositTime);
    function escrowCap() external view returns (uint256);
    function feeRouter() external view returns (address);
    function positionOf(address, bytes32) external view returns (uint128 amount, uint64 unlockTime);
    function sponsor(bytes32 artifactId, string calldata manifestURI) external payable;
    function sweepSurplus() external;
    function totalEscrow() external view returns (uint128);
    function totalFeesPaid() external view returns (uint128);
    function withdraw(bytes32 artifactId) external;
}

/// @dev Mock feeRouter receiver: receive() records totals, can revert, can
///      reenter (armed target+data, DISARMED before the inner call).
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

/// @dev Reentrant withdrawer: sponsors through the vault, then on payout
///      (receive) reenters withdraw once. The inner withdraw must fail
///      (position already zeroed) and the outer must succeed — pays once.
contract ReentrantWithdrawer {
    IVaultMin public vault;
    bytes32 public artifact;
    bool public armed;
    bool public innerOk;
    uint256 public innerCount;

    constructor(IVaultMin v) {
        vault = v;
    }

    function doSponsor(bytes32 art, string memory uri) external payable {
        artifact = art;
        vault.sponsor{value: msg.value}(art, uri);
    }

    function arm() external {
        armed = true;
    }

    function doWithdraw() external {
        vault.withdraw(artifact);
    }

    receive() external payable {
        if (armed) {
            armed = false; // disarm BEFORE the inner call
            innerCount++;
            try vault.withdraw(artifact) {
                innerOk = true;
            } catch {
                innerOk = false;
            }
        }
    }
}

/// @dev Plain reverting receiver: withdraw payout reverts, position intact.
contract RevertingReceiver {
    IVaultMin public vault;
    bytes32 public artifact;

    constructor(IVaultMin v) {
        vault = v;
    }

    function doSponsor(bytes32 art, string memory uri) external payable {
        artifact = art;
        vault.sponsor{value: msg.value}(art, uri);
    }

    function doWithdraw() external {
        vault.withdraw(artifact);
    }

    receive() external payable {
        revert("no thanks");
    }
}

contract SponsorshipEscrowDiffTest is Test {
    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");
    address internal carol = makeAddr("carol");

    bytes32 internal constant ART1 = keccak256("artifact1");
    bytes32 internal constant ART2 = keccak256("artifact2");
    bytes32 internal constant ART3 = keccak256("artifact3");

    uint256 internal constant CAP = 500 ether;
    uint256 internal constant MIN_DEP = 0.005 ether;
    uint64 internal constant LOCK = 111 days;

    struct Side {
        IVaultMin vault;
        MockReceiver router;
    }

    Side internal refSide;
    Side internal huffSide;

    /// @dev tracked (sponsor, artifact) pairs for positionOf comparison.
    struct Pair {
        address sponsor;
        bytes32 artifact;
    }
    Pair[] internal trackedPairs;
    bytes32[] internal trackedArtifacts;

    // ---- Huff deployment from artifact ------------------------------------

    function _creationCode() internal view returns (bytes memory) {
        string memory hexStr = vm.readFile("SponsorshipEscrow.creation.bin");
        return _parseHex(hexStr);
    }

    function _runtimeTemplateLen() internal view returns (uint256) {
        string memory hexStr = vm.readFile("SponsorshipEscrow.runtime.bin");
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

    function _deployHuff(address feeRouter_, uint256 cap_) internal returns (address deployed) {
        bytes memory init = abi.encodePacked(_creationCode(), abi.encode(feeRouter_, cap_));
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
        delete trackedPairs;
        delete trackedArtifacts;
        refSide.router = new MockReceiver();
        huffSide.router = new MockReceiver();
        refSide.vault = IVaultMin(address(new SponsorshipVault(address(refSide.router), CAP)));
        address h = _deployHuff(address(huffSide.router), CAP);
        require(h != address(0), "huff deploy failed");
        huffSide.vault = IVaultMin(h);
    }

    function setUp() public {
        vm.warp(1_800_000_000);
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
        (bool okR, bytes memory retR) = address(refSide.vault).call{value: value}(data);
        Vm.Log[] memory logsR = vm.getRecordedLogs();

        vm.deal(sender, value);
        vm.recordLogs();
        vm.prank(sender);
        (bool okH, bytes memory retH) = address(huffSide.vault).call{value: value}(data);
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

    function _track(address sponsor, bytes32 artifact) internal {
        trackedPairs.push(Pair(sponsor, artifact));
    }

    function _trackArtifact(bytes32 artifact) internal {
        trackedArtifacts.push(artifact);
    }

    function _assertSameState() internal {
        IVaultMin r = refSide.vault;
        IVaultMin h = huffSide.vault;
        assertEq(h.totalEscrow(), r.totalEscrow(), "totalEscrow");
        assertEq(h.totalFeesPaid(), r.totalFeesPaid(), "totalFeesPaid");
        assertEq(address(h).balance, address(r).balance, "vault balance");
        // feeRouter per-side mock accounting
        assertEq(huffSide.router.receivedTotal(), refSide.router.receivedTotal(), "router receivedTotal");
        assertEq(huffSide.router.receivedCount(), refSide.router.receivedCount(), "router receivedCount");
        assertEq(address(huffSide.router).balance, address(refSide.router).balance, "router balance");
        // tracked positions / artifacts
        for (uint256 i = 0; i < trackedPairs.length; i++) {
            (uint128 aR, uint64 uR) = r.positionOf(trackedPairs[i].sponsor, trackedPairs[i].artifact);
            (uint128 aH, uint64 uH) = h.positionOf(trackedPairs[i].sponsor, trackedPairs[i].artifact);
            assertEq(aH, aR, "position amount");
            assertEq(uH, uR, "position unlock");
        }
        for (uint256 i = 0; i < trackedArtifacts.length; i++) {
            (uint128 aR, uint64 tR) = r.artifactTotal(trackedArtifacts[i]);
            (uint128 aH, uint64 tH) = h.artifactTotal(trackedArtifacts[i]);
            assertEq(aH, aR, "artifact amount");
            assertEq(tH, tR, "artifact lastDepositTime");
        }
        // Huff raw slot assertions against spec §3.3 (huff getters only):
        // slot0 = totalEscrow | totalFeesPaid << 128
        assertEq(
            vm.load(address(h), bytes32(uint256(0))),
            bytes32(uint256(h.totalEscrow()) | (uint256(h.totalFeesPaid()) << 128)),
            "huff slot0 packing"
        );
        for (uint256 i = 0; i < trackedArtifacts.length; i++) {
            bytes32 artSlot = keccak256(abi.encode(trackedArtifacts[i], uint256(1)));
            (uint128 aH, uint64 tH) = h.artifactTotal(trackedArtifacts[i]);
            assertEq(
                vm.load(address(h), artSlot),
                bytes32(uint256(aH) | (uint256(tH) << 128)),
                "huff artifact slot packing"
            );
        }
        for (uint256 i = 0; i < trackedPairs.length; i++) {
            bytes32 inner = keccak256(abi.encode(trackedPairs[i].artifact, uint256(2)));
            bytes32 posSlot = keccak256(abi.encode(trackedPairs[i].sponsor, inner));
            (uint128 aH, uint64 uH) = h.positionOf(trackedPairs[i].sponsor, trackedPairs[i].artifact);
            assertEq(
                vm.load(address(h), posSlot),
                bytes32(uint256(aH) | (uint256(uH) << 128)),
                "huff position slot packing"
            );
        }
    }

    // ---- helpers ------------------------------------------------------------

    function _sponsorData(bytes32 artifact, string memory uri) internal pure returns (bytes memory) {
        return abi.encodeCall(IVaultMin.sponsor, (artifact, uri));
    }

    /// @dev canonical encoding built by hand (identical to encodeCall output)
    function _sponsorDataManual(bytes32 artifact, bytes memory uri) internal pure returns (bytes memory) {
        uint256 paddedLen = ((uri.length + 31) / 32) * 32;
        bytes memory body = new bytes(paddedLen);
        for (uint256 i = 0; i < uri.length; i++) body[i] = uri[i];
        return abi.encodePacked(
            IVaultMin.sponsor.selector,
            artifact,
            uint256(0x40),
            uri.length,
            body
        );
    }

    function _withdrawData(bytes32 artifact) internal pure returns (bytes memory) {
        return abi.encodeCall(IVaultMin.withdraw, (artifact));
    }

    function _sweepData() internal pure returns (bytes memory) {
        return abi.encodeCall(IVaultMin.sweepSurplus, ());
    }

    function _forceBoth(uint256 amount) internal {
        vm.deal(address(this), amount * 2);
        new Forcer{value: amount}(address(refSide.vault));
        new Forcer{value: amount}(address(huffSide.vault));
    }

    // =========================================================================
    // 1. Constructor getters / constants / codesize
    // =========================================================================

    function test_ctor_getters() public {
        IVaultMin h = huffSide.vault;
        IVaultMin r = refSide.vault;
        assertEq(h.ESCROW_CAP(), CAP);
        assertEq(h.escrowCap(), CAP);
        assertEq(r.escrowCap(), CAP);
        assertEq(h.FEE_NUMERATOR(), 3);
        assertEq(h.LOCK_DURATION(), LOCK);
        assertEq(h.MIN_DEPOSIT(), MIN_DEP);
        // per-side feeRouter identity (NOT diffed across sides)
        assertEq(h.feeRouter(), address(huffSide.router));
        assertEq(r.feeRouter(), address(refSide.router));
        assertEq(h.totalEscrow(), 0);
        assertEq(h.totalFeesPaid(), 0);
        // deployed code = runtime template + 64-byte immutable trailer
        assertEq(address(h).code.length, _runtimeTemplateLen() + 64, "huff deployed codesize");
    }

    // =========================================================================
    // 2. Constructor reverts
    // =========================================================================

    function test_ctor_reverts_zero_feeRouter() public {
        assertEq(_deployHuff(address(0), CAP), address(0));
    }

    function test_ctor_reverts_dirty_feeRouter() public {
        bytes memory dirtyArgs = abi.encodePacked(
            bytes32(uint256(uint160(address(huffSide.router))) | (uint256(1) << 200)),
            bytes32(CAP)
        );
        assertEq(_deployHuffRaw(dirtyArgs), address(0));
    }

    function test_ctor_reverts_bad_cap() public {
        assertEq(_deployHuff(address(huffSide.router), 0), address(0), "cap 0");
        assertEq(_deployHuff(address(huffSide.router), 499 ether), address(0), "cap 499");
        assertEq(_deployHuff(address(huffSide.router), 501 ether), address(0), "cap 501");
        assertEq(_deployHuff(address(huffSide.router), type(uint256).max), address(0), "cap max");
    }

    function test_ctor_reverts_dirty_cap_word() public {
        // cap numerically == 500 ether but with a high bit set (dirty word)
        bytes memory dirtyArgs = abi.encodePacked(
            bytes32(uint256(uint160(address(huffSide.router)))),
            bytes32(CAP | (uint256(1) << 255))
        );
        assertEq(_deployHuffRaw(dirtyArgs), address(0));
    }

    function test_ctor_ref_reverts_match() public {
        vm.expectRevert();
        new SponsorshipVault(address(0), CAP);
        vm.expectRevert();
        new SponsorshipVault(address(refSide.router), 499 ether);
        // reference deploy with correct args succeeds (sanity)
        SponsorshipVault okVault = new SponsorshipVault(address(refSide.router), CAP);
        assertEq(okVault.escrowCap(), CAP);
    }

    // =========================================================================
    // 3. sponsor happy paths
    // =========================================================================

    function test_sponsor_min_deposit_exact() public {
        _track(alice, ART1);
        _trackArtifact(ART1);
        uint256 v = MIN_DEP;
        uint256 fee = (v * 3) / 100;
        uint256 net = v - fee;
        assertTrue(_both(alice, _sponsorData(ART1, "ipfs://min"), v), "sponsor failed");
        assertEq(huffSide.vault.totalEscrow(), net, "net exact wei");
        assertEq(huffSide.vault.totalFeesPaid(), fee, "fee exact wei");
        (uint128 amt, uint64 unlock) = huffSide.vault.positionOf(alice, ART1);
        assertEq(amt, net);
        assertEq(unlock, uint64(block.timestamp) + LOCK);
    }

    function test_sponsor_one_ether() public {
        _track(alice, ART1);
        _trackArtifact(ART1);
        assertTrue(_both(alice, _sponsorData(ART1, "ipfs://one"), 1 ether));
        assertEq(huffSide.vault.totalEscrow(), 0.97 ether);
        assertEq(huffSide.vault.totalFeesPaid(), 0.03 ether);
    }

    function test_sponsor_odd_wei_fee_floor() public {
        _track(bob, ART2);
        _trackArtifact(ART2);
        // odd wei value where value*3/100 has a nonzero remainder
        uint256 v = MIN_DEP + 7; // 5e15+7 wei; fee = floor
        uint256 fee = (v * 3) / 100;
        uint256 net = v - fee;
        assertTrue(_both(bob, _sponsorData(ART2, "odd"), v));
        assertEq(huffSide.vault.totalEscrow(), net, "net");
        assertEq(huffSide.vault.totalFeesPaid(), fee, "fee floor rounding");
        assertEq(net + fee, v, "no dust loss");
    }

    function test_sponsor_empty_uri() public {
        _track(alice, ART1);
        _trackArtifact(ART1);
        assertTrue(_both(alice, _sponsorData(ART1, ""), MIN_DEP));
    }

    function test_sponsor_long_uri() public {
        _track(alice, ART1);
        _trackArtifact(ART1);
        // > 32 bytes and > 1KB, non-word-aligned length
        bytes memory long37 = new bytes(37);
        for (uint256 i = 0; i < 37; i++) long37[i] = bytes1(uint8(65 + (i % 26)));
        assertTrue(_both(alice, _sponsorDataManual(ART1, long37), 1 ether), "37-byte uri");
        bytes memory big = new bytes(1117);
        for (uint256 i = 0; i < 1117; i++) big[i] = bytes1(uint8((i * 7 + 3) % 256));
        assertTrue(_both(alice, _sponsorDataManual(ART2, big), 1 ether), ">1KB uri");
        _trackArtifact(ART2);
    }

    function test_sponsor_binary_uri_bytes() public {
        _track(carol, ART3);
        _trackArtifact(ART3);
        // invalid UTF-8 and embedded zeros are fine
        bytes memory bin = new bytes(40);
        bin[0] = 0xff;
        bin[1] = 0xfe;
        bin[2] = 0x00;
        bin[3] = 0x00;
        for (uint256 i = 4; i < 40; i++) bin[i] = bytes1(uint8(i));
        assertTrue(_both(carol, _sponsorDataManual(ART3, bin), MIN_DEP));
    }

    function test_sponsor_unicode_uri() public {
        _track(alice, ART1);
        _trackArtifact(ART1);
        assertTrue(_both(alice, _sponsorData(ART1, unicode"ipfs://🎨/é_manifest"), 1 ether));
    }

    function test_sponsor_garbage_artifact_ids() public {
        _track(alice, bytes32(0));
        _trackArtifact(bytes32(0));
        bytes32 maxArt = bytes32(type(uint256).max);
        _track(bob, maxArt);
        _trackArtifact(maxArt);
        assertTrue(_both(alice, _sponsorData(bytes32(0), "zero-artifact"), MIN_DEP));
        assertTrue(_both(bob, _sponsorData(maxArt, "max-artifact"), MIN_DEP));
    }

    function test_sponsor_event_data_exact() public {
        // _both already compares topics+data byte-exact across sides,
        // including the dynamic string tail. Here: assert the ref layout.
        bytes memory uri = "ipfs://exact-event";
        _both(alice, _sponsorDataManual(ART1, uri), 1 ether);
        // rebuild expected data and compare against a fresh direct call's log
        vm.recordLogs();
        vm.deal(alice, 1 ether);
        vm.prank(alice);
        (bool ok, ) = address(huffSide.vault).call{value: 1 ether}(_sponsorDataManual(ART2, uri));
        assertTrue(ok);
        Vm.Log[] memory logs = vm.getRecordedLogs();
        assertEq(logs.length, 1);
        assertEq(logs[0].topics.length, 3);
        assertEq(logs[0].topics[0], bytes32(0xd47946d1378639564baf0ac416167dc261e63c8607c52f22898fc6d31e49afe3));
        assertEq(logs[0].topics[1], ART2);
        assertEq(logs[0].topics[2], bytes32(uint256(uint160(alice))));
        uint256 fee = (1 ether * 3) / 100;
        uint256 net = 1 ether - fee;
        assertEq(logs[0].data, abi.encode(net, fee, string(uri)));
    }

    function test_sponsor_fee_forwarded_to_router() public {
        _both(alice, _sponsorData(ART1, "fee-check"), 1 ether);
        assertEq(huffSide.router.receivedTotal(), 0.03 ether);
        assertEq(huffSide.router.receivedCount(), 1);
    }

    // =========================================================================
    // 4. sponsor reverts
    // =========================================================================

    function test_sponsor_reverts_below_min_by_1wei() public {
        assertFalse(_both(alice, _sponsorData(ART1, "x"), MIN_DEP - 1));
    }

    function test_sponsor_reverts_zero_value() public {
        assertFalse(_both(alice, _sponsorData(ART1, "x"), 0));
    }

    function test_sponsor_cap_exceeded() public {
        _track(alice, ART1);
        _trackArtifact(ART1);
        // fill near the cap: net of a 200 ether deposit = 194 ether
        assertTrue(_both(alice, _sponsorData(ART1, "f1"), 200 ether));
        assertTrue(_both(alice, _sponsorData(ART1, "f2"), 200 ether));
        // totalEscrow = 388 ether; room = 112 ether net.
        // exceed: deposit 120 ether -> net 116.4 > 112
        assertFalse(_both(alice, _sponsorData(ART1, "bust"), 120 ether), "cap bust should revert");
        // exact cap fill: need net exactly 112 ether -> value v with v - 3v/100 = 112e18.
        // v = 112e18 * 100 / 97 exact division exists only if no remainder; pick v so that
        // net = v - floor(3v/100) == 112 ether exactly.
        uint256 denom = 97;
        uint256 v = (112 ether * 100) / denom; // floor; adjust
        while (v - (v * 3) / 100 < 112 ether) v++;
        require(v - (v * 3) / 100 == 112 ether, "no exact v");
        assertTrue(_both(alice, _sponsorData(ART1, "exact-cap"), v), "exact cap should succeed");
        assertEq(huffSide.vault.totalEscrow(), CAP);
        // now exceed by 1 wei of net: min deposit pushes over
        assertFalse(_both(alice, _sponsorData(ART2, "one-over"), MIN_DEP), "1 wei over cap");
    }

    function test_sponsor_reverts_noncanonical_offset() public {
        bytes memory cd = abi.encodePacked(
            IVaultMin.sponsor.selector,
            ART1,
            uint256(0x20), // non-canonical: would point into artifactId
            uint256(1),
            bytes32(uint256(0x78) << 248) // "x"
        );
        assertFalse(_both(alice, cd, MIN_DEP), "offset 0x20");
        bytes memory cd2 = abi.encodePacked(
            IVaultMin.sponsor.selector,
            ART1,
            uint256(0x60), // non-canonical even though layout "valid" past it
            uint256(1),
            bytes32(uint256(0x78) << 248)
        );
        assertFalse(_both(alice, cd2, MIN_DEP), "offset 0x60");
    }

    function test_sponsor_reverts_trailing_byte() public {
        bytes memory cd = abi.encodePacked(_sponsorData(ART1, "x"), bytes1(0x00));
        assertFalse(_both(alice, cd, MIN_DEP));
    }

    function test_sponsor_reverts_truncated_string() public {
        // canonical claims L=5 but only 1 byte of string data present
        bytes memory cd = abi.encodePacked(
            IVaultMin.sponsor.selector,
            ART1,
            uint256(0x40),
            uint256(5),
            bytes32(uint256(0x78) << 248)
        );
        // drop the last 4 bytes of the (padded) string word: total len now
        // 100 + 28 != 100 + 32
        bytes memory trunc = new bytes(cd.length - 4);
        for (uint256 i = 0; i < trunc.length; i++) trunc[i] = cd[i];
        assertFalse(_both(alice, trunc, MIN_DEP), "truncated");
    }

    function test_sponsor_reverts_lying_length() public {
        // L=33 but only one 32-byte string word present
        bytes memory cd = abi.encodePacked(
            IVaultMin.sponsor.selector,
            ART1,
            uint256(0x40),
            uint256(33),
            bytes32(uint256(0x78) << 248)
        );
        assertFalse(_both(alice, cd, MIN_DEP));
    }

    function test_sponsor_reverts_huge_length() public {
        bytes memory cd = abi.encodePacked(
            IVaultMin.sponsor.selector,
            ART1,
            uint256(0x40),
            type(uint256).max
        );
        assertFalse(_both(alice, cd, MIN_DEP), "max L");
        bytes memory cd2 = abi.encodePacked(
            IVaultMin.sponsor.selector,
            ART1,
            uint256(0x40),
            type(uint256).max - 31 // overflow territory for (L+31)
        );
        assertFalse(_both(alice, cd2, MIN_DEP), "L = max-31");
    }

    function test_sponsor_dirty_padding_succeeds() public {
        _track(alice, ART1);
        _trackArtifact(ART1);
        // final string word's padding bytes dirty (0xaa): must SUCCEED and
        // the emitted event must carry ZEROED padding — _both's byte-exact
        // log-data comparison against the reference proves it.
        bytes memory body = new bytes(32);
        body[0] = bytes1(0x61); // "a"
        body[1] = bytes1(0x62); // "b"
        for (uint256 i = 2; i < 32; i++) body[i] = bytes1(0xaa); // dirty padding
        bytes memory cd = abi.encodePacked(
            IVaultMin.sponsor.selector,
            ART1,
            uint256(0x40),
            uint256(2),
            body
        );
        assertTrue(_both(alice, cd, MIN_DEP), "dirty padding should succeed");
    }

    function test_sponsor_reverts_when_feeRouter_reverts() public {
        _track(alice, ART1);
        _trackArtifact(ART1);
        refSide.router.setRevertReceive(true);
        huffSide.router.setRevertReceive(true);
        assertFalse(_both(alice, _sponsorData(ART1, "x"), 1 ether), "should revert");
        // state unchanged
        assertEq(huffSide.vault.totalEscrow(), 0);
        assertEq(huffSide.vault.totalFeesPaid(), 0);
        (uint128 amt, ) = huffSide.vault.positionOf(alice, ART1);
        assertEq(amt, 0);
    }

    // =========================================================================
    // 5. Top-up re-lock
    // =========================================================================

    function test_topup_relocks_whole_position() public {
        _track(alice, ART1);
        _trackArtifact(ART1);
        assertTrue(_both(alice, _sponsorData(ART1, "first"), 1 ether));
        uint64 unlock1 = uint64(block.timestamp) + LOCK;
        ( , uint64 u1) = huffSide.vault.positionOf(alice, ART1);
        assertEq(u1, unlock1);

        // warp 100 days, top up: whole position re-locks to now + 111 days
        vm.warp(block.timestamp + 100 days);
        assertTrue(_both(alice, _sponsorData(ART1, "topup"), 1 ether));
        uint64 unlock2 = uint64(block.timestamp) + LOCK;
        (uint128 amt, uint64 u2) = huffSide.vault.positionOf(alice, ART1);
        assertEq(u2, unlock2, "re-locked");
        assertEq(amt, 2 * 0.97 ether, "whole position");

        // warp to ORIGINAL unlock: withdraw must revert (still locked)
        vm.warp(unlock1);
        assertFalse(_both(alice, _withdrawData(ART1)), "original unlock must fail");

        // warp to NEW unlock: succeeds, full amount
        vm.warp(unlock2);
        uint256 balBefore = alice.balance;
        assertTrue(_both(alice, _withdrawData(ART1)), "new unlock succeeds");
        (amt, u2) = huffSide.vault.positionOf(alice, ART1);
        assertEq(amt, 0);
        assertEq(alice.balance, balBefore + 2 * 0.97 ether, "full amount paid");
    }

    // =========================================================================
    // 6. withdraw
    // =========================================================================

    function _seedPosition(address who, bytes32 art, uint256 v) internal {
        _track(who, art);
        _trackArtifact(art);
        assertTrue(_both(who, _sponsorData(art, "seed"), v));
    }

    function test_withdraw_before_unlock_reverts() public {
        _seedPosition(alice, ART1, 1 ether);
        assertFalse(_both(alice, _withdrawData(ART1)));
        vm.warp(block.timestamp + LOCK - 1);
        assertFalse(_both(alice, _withdrawData(ART1)), "unlock - 1");
    }

    function test_withdraw_at_exact_unlock_succeeds() public {
        _seedPosition(alice, ART1, 1 ether);
        vm.warp(block.timestamp + LOCK);
        uint256 balBefore = alice.balance;
        assertTrue(_both(alice, _withdrawData(ART1)));
        assertEq(alice.balance, balBefore + 0.97 ether);
    }

    function test_withdraw_no_position_reverts() public {
        assertFalse(_both(alice, _withdrawData(ART1)));
    }

    function test_withdraw_other_sponsor_untouched() public {
        _seedPosition(alice, ART1, 1 ether);
        _seedPosition(bob, ART1, 2 ether);
        vm.warp(block.timestamp + LOCK);
        assertTrue(_both(alice, _withdrawData(ART1)));
        (uint128 amtB, ) = huffSide.vault.positionOf(bob, ART1);
        assertEq(amtB, 2 ether - 0.06 ether, "bob position untouched");
        (uint128 amtT, ) = huffSide.vault.artifactTotal(ART1);
        assertEq(amtT, uint128(2 ether - 0.06 ether), "artifact keeps bob's share");
    }

    function test_withdraw_double_reverts() public {
        _seedPosition(alice, ART1, 1 ether);
        vm.warp(block.timestamp + LOCK);
        assertTrue(_both(alice, _withdrawData(ART1)));
        assertFalse(_both(alice, _withdrawData(ART1)), "double withdraw");
    }

    function test_withdraw_decrements_and_preserves_lastDepositTime() public {
        _seedPosition(alice, ART1, 1 ether);
        (uint128 aBefore, uint64 tBefore) = huffSide.vault.artifactTotal(ART1);
        uint128 teBefore = huffSide.vault.totalEscrow();
        vm.warp(block.timestamp + LOCK);
        assertTrue(_both(alice, _withdrawData(ART1)));
        (uint128 aAfter, uint64 tAfter) = huffSide.vault.artifactTotal(ART1);
        assertEq(aAfter, aBefore - 0.97 ether, "artifact decremented");
        assertEq(tAfter, tBefore, "lastDepositTime preserved");
        assertEq(huffSide.vault.totalEscrow(), teBefore - 0.97 ether, "totalEscrow decremented");
    }

    function test_withdraw_reentrant_pays_once() public {
        // contract sponsors then withdraws; on payout reenters withdraw.
        ReentrantWithdrawer rwR = new ReentrantWithdrawer(refSide.vault);
        ReentrantWithdrawer rwH = new ReentrantWithdrawer(huffSide.vault);
        vm.deal(address(this), 2 ether);
        rwR.doSponsor{value: 1 ether}(ART1, "reenter");
        rwH.doSponsor{value: 1 ether}(ART1, "reenter");
        rwR.arm();
        rwH.arm();
        vm.warp(block.timestamp + LOCK);
        rwR.doWithdraw();
        rwH.doWithdraw();
        // inner withdraw failed in both (position already zeroed)
        assertEq(rwH.innerOk(), rwR.innerOk(), "inner result match");
        assertFalse(rwH.innerOk(), "inner withdraw must fail");
        assertEq(address(rwH).balance, address(rwR).balance, "balance match");
        assertEq(address(rwH).balance, 0.97 ether, "pays exactly once");
        (uint128 amtH, ) = huffSide.vault.positionOf(address(rwH), ART1);
        (uint128 amtR, ) = refSide.vault.positionOf(address(rwR), ART1);
        assertEq(amtH, amtR);
        assertEq(amtH, 0);
        assertEq(huffSide.vault.totalEscrow(), refSide.vault.totalEscrow());
    }

    function test_withdraw_reverting_receiver_position_intact() public {
        RevertingReceiver rrR = new RevertingReceiver(refSide.vault);
        RevertingReceiver rrH = new RevertingReceiver(huffSide.vault);
        vm.deal(address(this), 2 ether);
        rrR.doSponsor{value: 1 ether}(ART1, "revertout");
        rrH.doSponsor{value: 1 ether}(ART1, "revertout");
        vm.warp(block.timestamp + LOCK);
        vm.expectRevert();
        rrR.doWithdraw();
        vm.expectRevert();
        rrH.doWithdraw();
        // position intact on both
        (uint128 amtH, uint64 uH) = huffSide.vault.positionOf(address(rrH), ART1);
        (uint128 amtR, uint64 uR) = refSide.vault.positionOf(address(rrR), ART1);
        assertEq(amtH, amtR);
        assertEq(uH, uR);
        assertEq(amtH, 0.97 ether, "position intact");
        assertEq(huffSide.vault.totalEscrow(), refSide.vault.totalEscrow());
    }

    // =========================================================================
    // 7. Multi sponsor/artifact accounting identity
    // =========================================================================

    function test_multi_sponsor_artifact_identity() public {
        address[3] memory who = [alice, bob, carol];
        bytes32[3] memory arts = [ART1, ART2, ART3];
        uint256 sum = 0;
        for (uint256 i = 0; i < 3; i++) {
            for (uint256 j = 0; j < 3; j++) {
                uint256 v = MIN_DEP + (i * 3 + j) * 0.01337 ether + (i + j);
                _track(who[i], arts[j]);
                _trackArtifact(arts[j]);
                assertTrue(_both(who[i], _sponsorData(arts[j], "m"), v));
                sum += v - (v * 3) / 100;
            }
        }
        assertEq(huffSide.vault.totalEscrow(), sum, "sum == totalEscrow");
        // withdraw one position: identity still holds
        vm.warp(block.timestamp + LOCK);
        (uint128 amt, ) = huffSide.vault.positionOf(bob, ART2);
        assertTrue(_both(bob, _withdrawData(ART2)));
        assertEq(huffSide.vault.totalEscrow(), sum - amt, "identity holds after withdraw");
        // artifact totals per-artifact match sums of positions (spot check ART1)
        uint128 sArt1 = 0;
        for (uint256 i = 0; i < 3; i++) {
            (uint128 a, ) = huffSide.vault.positionOf(who[i], ART1);
            sArt1 += a;
        }
        (uint128 atArt1, ) = huffSide.vault.artifactTotal(ART1);
        assertEq(atArt1, sArt1, "artifact total == sum of positions");
    }

    // =========================================================================
    // 8. sweepSurplus
    // =========================================================================

    function test_sweep_no_surplus_reverts() public {
        assertFalse(_both(alice, _sweepData()));
        _seedPosition(alice, ART1, 1 ether);
        assertFalse(_both(alice, _sweepData()), "escrowed balance is not surplus");
    }

    function test_sweep_forced_eth() public {
        _forceBoth(1 ether);
        assertTrue(_both(alice, _sweepData()));
        assertEq(huffSide.router.receivedTotal(), 1 ether, "surplus swept to router");
    }

    function test_sweep_with_escrow_outstanding_only_surplus() public {
        _seedPosition(alice, ART1, 1 ether);
        _forceBoth(0.5 ether);
        assertTrue(_both(alice, _sweepData()));
        assertEq(huffSide.router.receivedTotal(), 0.03 ether + 0.5 ether, "fees + surplus");
        assertEq(address(huffSide.vault).balance, 0.97 ether, "escrow remains");
    }

    function test_sweep_trailing_bytes_succeed() public {
        // asymmetry: sweepSurplus has NO length check in the reference
        _forceBoth(0.25 ether);
        bytes memory cd = abi.encodePacked(_sweepData(), bytes4(0xdeadbeef));
        assertTrue(_both(alice, cd), "trailing-byte sweep must succeed both");
    }

    function test_sweep_value_reverts() public {
        assertFalse(_both(alice, _sweepData(), 1 wei));
    }

    function test_sweep_reverts_when_router_reverts() public {
        _forceBoth(1 ether);
        refSide.router.setRevertReceive(true);
        huffSide.router.setRevertReceive(true);
        assertFalse(_both(alice, _sweepData()));
        assertEq(address(huffSide.vault).balance, 1 ether, "surplus unswept");
    }

    function test_sweep_balance_below_escrow_reverts() public {
        _seedPosition(alice, ART1, 1 ether);
        // deal vault balance BELOW totalEscrow on both sides
        uint128 te = refSide.vault.totalEscrow();
        vm.deal(address(refSide.vault), uint256(te) - 1);
        vm.deal(address(huffSide.vault), uint256(te) - 1);
        assertFalse(_both(alice, _sweepData()), "balance < totalEscrow reverts");
    }

    function test_sweep_event_after_call_reentrant_observer() public {
        // arm the router to reenter sweepSurplus during the sweep payout.
        // Order in reference/huff: CALL first, THEN emit. The reentrant
        // sweep observes zero surplus (already sent) and must fail; the
        // outer succeeds and emits one SurplusSwept. _both log comparison
        // covers the event ordering only indirectly, but the key state
        // (mock counters, balances, log count/data equality across sides)
        // is exactly matched here.
        _forceBoth(1 ether);
        refSide.router.armReenter(address(refSide.vault), _sweepData());
        huffSide.router.armReenter(address(huffSide.vault), _sweepData());
        assertTrue(_both(alice, _sweepData()));
        assertFalse(refSide.router.innerOk(), "reentrant sweep must fail (surplus gone)");
        assertFalse(huffSide.router.innerOk(), "reentrant sweep must fail (surplus gone)");
    }

    // =========================================================================
    // 9. Malformed calldata / value rules
    // =========================================================================

    function test_malformed_empty_calldata_reverts() public {
        assertFalse(_both(alice, ""));
    }

    function test_malformed_short_calldata_reverts() public {
        assertFalse(_both(alice, hex"01"), "1 byte");
        assertFalse(_both(alice, hex"0102"), "2 bytes");
        assertFalse(_both(alice, hex"010203"), "3 bytes");
    }

    function test_malformed_unknown_selector_reverts() public {
        assertFalse(_both(alice, hex"deadbeef"));
    }

    function test_value_to_withdraw_reverts() public {
        assertFalse(_both(alice, _withdrawData(ART1), 1 wei));
    }

    function test_value_to_views_reverts() public {
        assertFalse(_both(alice, abi.encodeCall(IVaultMin.totalEscrow, ()), 1 wei), "totalEscrow");
        assertFalse(_both(alice, abi.encodeCall(IVaultMin.artifactTotal, (ART1)), 1 wei), "artifactTotal");
        assertFalse(_both(alice, abi.encodeCall(IVaultMin.feeRouter, ()), 1 wei), "feeRouter");
    }

    function test_withdraw_trailing_byte_reverts() public {
        _seedPosition(alice, ART1, 1 ether);
        vm.warp(block.timestamp + LOCK);
        bytes memory cd = abi.encodePacked(_withdrawData(ART1), bytes1(0x00));
        assertFalse(_both(alice, cd), "withdraw exact-36 rule");
    }

    function test_positionOf_dirty_address_reverts() public {
        bytes32 dirtySponsor = bytes32(uint256(uint160(alice)) | (uint256(1) << 200));
        bytes memory cd = abi.encodePacked(
            IVaultMin.positionOf.selector,
            dirtySponsor,
            ART1
        );
        assertFalse(_both(alice, cd));
    }

    function test_views_truncated_revert_trailing_ok() public {
        // positionOf truncated (67 bytes: missing 1 byte of artifact word)
        bytes memory po = abi.encodeCall(IVaultMin.positionOf, (alice, ART1));
        bytes memory poTrunc = new bytes(po.length - 1);
        for (uint256 i = 0; i < poTrunc.length; i++) poTrunc[i] = po[i];
        assertFalse(_both(alice, poTrunc), "positionOf truncated");
        // artifactTotal truncated
        bytes memory at = abi.encodeCall(IVaultMin.artifactTotal, (ART1));
        bytes memory atTrunc = new bytes(at.length - 5);
        for (uint256 i = 0; i < atTrunc.length; i++) atTrunc[i] = at[i];
        assertFalse(_both(alice, atTrunc), "artifactTotal truncated");
        // trailing bytes on views are ignored: success both, same returndata
        assertTrue(_both(alice, abi.encodePacked(po, bytes7(0xdeadbeefdeadbe))), "positionOf trailing");
        assertTrue(_both(alice, abi.encodePacked(at, bytes3(0x010203))), "artifactTotal trailing");
    }

    // =========================================================================
    // 10. Fuzz
    // =========================================================================

    function testFuzz_sponsor(uint256 value, uint256 uriLen, bytes32 artifactSeed) public {
        value = bound(value, 0, 600 ether); // cap path included
        uriLen = bound(uriLen, 0, 200);
        bytes32 art = keccak256(abi.encodePacked("fuzz", artifactSeed));
        bytes memory uri = new bytes(uriLen);
        for (uint256 i = 0; i < uriLen; i++) uri[i] = bytes1(uint8(uint256(keccak256(abi.encode(artifactSeed, i))) % 256));
        _track(alice, art);
        _trackArtifact(art);
        vm.warp(1_800_000_000 + (uint256(artifactSeed) % 1000 days));
        _both(alice, _sponsorDataManual(art, uri), value);
    }

    function testFuzz_sequence(uint256 seed) public {
        address[3] memory who = [alice, bob, carol];
        bytes32[3] memory arts = [ART1, ART2, ART3];
        uint256 v = seed;
        for (uint256 op = 0; op < 12; op++) {
            v = uint256(keccak256(abi.encode(v, op)));
            uint256 kind = v % 5;
            address sender = who[v % 3];
            bytes32 art = arts[(v >> 8) % 3];
            if (kind == 0) {
                // sponsor: value 0 .. 600 ether
                uint256 val = bound(v >> 16, 0, 600 ether);
                uint256 uriLen = (v >> 32) % 65;
                bytes memory uri = new bytes(uriLen);
                for (uint256 i = 0; i < uriLen; i++) uri[i] = bytes1(uint8((v >> (i % 24)) & 0xff));
                _track(sender, art);
                _trackArtifact(art);
                _both(sender, _sponsorDataManual(art, uri), val);
            } else if (kind == 1) {
                _both(sender, _withdrawData(art));
            } else if (kind == 2) {
                vm.warp(block.timestamp + ((v >> 16) % 200 days));
            } else if (kind == 3) {
                _both(sender, _sweepData());
            } else {
                // force ETH (small, bounded)
                uint256 amt = (v >> 16) % 1 ether;
                if (amt > 0) {
                    _forceBoth(amt);
                    _assertSameState();
                }
            }
        }
    }
}
