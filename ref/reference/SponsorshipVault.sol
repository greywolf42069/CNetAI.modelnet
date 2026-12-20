// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

/// @title SponsorshipVault — ModelNet Stage 0 reference implementation
/// @notice Spec §5. Permissionless sponsorship escrow: 3% fee to FeeRouter,
///         net escrowed per (sponsor, artifactId) with a 111-day lock.
///
/// HUFF STORAGE LAYOUT (§3.3, normative for the Huff build; Solidity packing
/// below is only an approximation, documented here per lane convention):
///   slot 0x00: totalEscrow    uint128 (LSB-first) | totalFeesPaid uint128
///   mapping artifactTotal: keccak256(artifactId, 0x01)
///       -> uint128 amount (LSB) | uint64 lastDepositTime | 64 spare
///   mapping position: keccak256(sponsor, keccak256(artifactId, 0x02))
///       -> uint128 amount (LSB) | uint64 unlockTime | 64 spare
///   Spare bits written zero / masked on read (A057). Slot 0xF0 reserved
///   for reentrancy guard — unused here because every function is CEI-clean
///   (proof obligation §9.2).
///
/// MASKING NOTE (A055): the Huff build must mask dirty high bits of any
/// address recovered from calldata/log-derived keys. In Solidity, msg.sender
/// is always a clean 160-bit value, so no explicit masking appears below.
interface IFeeRouter {
    // FeeRouter accepts plain ETH via receive(); no interface needed beyond
    // a low-level call with value. Declared for documentation only.
}

contract SponsorshipVault {
    // ------------------------------------------------------------------
    // Constants (locked 2026-12-10, never adjustable)
    // ------------------------------------------------------------------

    /// @dev Minimum deposit per sponsor() call. Bounds dust griefing (§9.13).
    uint256 public constant MIN_DEPOSIT = 0.005 ether;

    /// @dev Sponsorship fee: 3%, forwarded to FeeRouter in the same tx.
    ///      The fee is the non-recoverable spend that anchors the anti-wash
    ///      demand identity (§5.4). Coupled invariant with alpha <= 0.15 —
    ///      neither is independently adjustable, ever.
    uint256 public constant FEE_NUMERATOR = 3; // percent, fee = value*3/100

    /// @dev Lock duration per position. 111 days, locked parameter.
    uint64 public constant LOCK_DURATION = 111 days;

    // ------------------------------------------------------------------
    // Immutables
    // ------------------------------------------------------------------

    /// @dev Hardcoded sibling contract receiving the 3% fee and all
    ///      swept surplus. Bytecode constant in Huff; immutable here.
    address public immutable feeRouter;

    /// @dev Escrow cap on THIS vault's totalEscrow: 500 ETH LOCKED (Wolf
    ///      2026-12-12). Per-vault blast-radius cap; aggregate TVL across
    ///      future vaults is unlimited. Not overflow-load-bearing.
    uint256 public constant ESCROW_CAP = 500 ether;
    uint256 public immutable escrowCap;

    // ------------------------------------------------------------------
    // Storage — mirrors §3.3 layout in spirit; Solidity packs naturally.
    // ------------------------------------------------------------------

    /// @dev slot 0x00 low: total escrowed principal across all positions.
    uint128 public totalEscrow;

    /// @dev slot 0x00 high: cumulative fees forwarded to FeeRouter.
    ///      Anti-wash accounting (§5.4): only fees count as demand.
    uint128 public totalFeesPaid;

    struct Position {
        uint128 amount;     // escrowed principal (net of fee)
        uint64 unlockTime;  // now + 111 days, re-locked wholesale on top-up
    }

    /// @dev sponsor => artifactId => position. Nested mapping equivalent of
    ///      the Huff double-hash derivation keccak256(sponsor, keccak256(artifactId, 0x02)).
    mapping(address => mapping(bytes32 => Position)) internal positions;

    struct ArtifactTotal {
        uint128 amount;
        uint64 lastDepositTime;
    }

    /// @dev artifactId => aggregate escrow. Leaderboard is NOT stored on-chain;
    ///      indexers rank from Sponsored events (§3.3 note).
    mapping(bytes32 => ArtifactTotal) internal artifactTotals;

    // ------------------------------------------------------------------
    // Events — fee and net are separate fields per §5.4: Stage 1 must be
    // able to compute net-spend demand from genesis logs alone.
    // ------------------------------------------------------------------
    event Sponsored(
        bytes32 indexed artifactId,
        address indexed sponsor,
        uint128 net,
        uint128 fee,
        string manifestURI
    );
    event Withdrawn(bytes32 indexed artifactId, address indexed sponsor, uint128 amount);
    event SurplusSwept(uint256 amount);

    // ------------------------------------------------------------------

    /// @param _feeRouter  hardcoded FeeRouter sibling address.
    /// @param _escrowCapWei  must equal ESCROW_CAP (500 ether, LOCKED).
    constructor(address _feeRouter, uint256 _escrowCapWei) {
        require(_feeRouter != address(0), "zero feeRouter");
        feeRouter = _feeRouter;
        require(_escrowCapWei == ESCROW_CAP, "cap!=500eth");
        escrowCap = _escrowCapWei;
    }

    /// @notice Sponsor an artifact. Permissionless; first deposit creates the
    ///         artifact entry implicitly. Garbage artifactIds are allowed and
    ///         harmless (§5.1) — they escrow real ETH behind a meaningless hash.
    /// @param artifactId manifest content hash.
    /// @param manifestURI resolved off-chain only; never parsed by contracts.
    function sponsor(bytes32 artifactId, string calldata manifestURI) external payable {
        // A158 canonical encoding: offset word must be 0x40 and total length
        // exact for the string length. Non-canonical offsets the Solidity
        // decoder would follow are rejected; dirty padding in the final
        // string word is ignored (decoder behavior — Huff must match).
        {
            uint256 offsetWord;
            assembly { offsetWord := calldataload(36) }
            uint256 padded = ((bytes(manifestURI).length + 31) / 32) * 32;
            require(
                offsetWord == 0x40 && msg.data.length == 100 + padded,
                "calldata length"
            );
        }
        require(msg.value >= MIN_DEPOSIT, "below min deposit");

        // fee = msg.value * 3 / 100 — round DOWN (protocol-favorable: the
        // wei remainder stays in net escrow, which is withdrawable; fee exactness
        // is not a split-sum invariant here since fee+net == msg.value always).
        uint256 fee256 = (msg.value * FEE_NUMERATOR) / 100;
        uint256 net256 = msg.value - fee256; // exact remainder; no dust loss

        // Escrow cap check BEFORE any state change (500 ETH/vault LOCKED).
        require(uint256(totalEscrow) + net256 <= escrowCap, "escrow cap");

        // --- Effects (CEI: all state updated before the external call) ---
        // Casting safety: totalEscrow + net <= cap (500 ETH LOCKED),
        // far below 2^128.
        uint128 fee = uint128(fee256);
        uint128 net = uint128(net256);

        Position storage pos = positions[msg.sender][artifactId];
        pos.amount += net;
        // DISCLOSED BEHAVIOR (§5.2): whole-position re-lock on top-up.
        // Frontends must warn. Per-tranche locks rejected on storage cost.
        pos.unlockTime = uint64(block.timestamp) + LOCK_DURATION;

        ArtifactTotal storage at = artifactTotals[artifactId];
        at.amount += net;
        at.lastDepositTime = uint64(block.timestamp);

        totalEscrow += net;
        totalFeesPaid += fee;

        emit Sponsored(artifactId, msg.sender, net, fee, manifestURI);

        // --- Interaction: forward fee to FeeRouter in the SAME tx ---
        // A reverting FeeRouter must revert the whole sponsor call: the fee
        // and the escrow are one atomic accounting unit.
        (bool ok, ) = feeRouter.call{value: fee}("");
        require(ok, "fee transfer failed");
    }

    /// @notice Withdraw a fully-unlocked position. No partial withdrawals
    ///         (§5.3): withdraw-all and re-deposit if a smaller position is
    ///         wanted — the re-paid 3% is itself demand signal.
    function withdraw(bytes32 artifactId) external {
        require(msg.data.length == 36, "calldata length"); // A158 canonical
        Position storage pos = positions[msg.sender][artifactId];
        uint128 amount = pos.amount;
        require(amount > 0, "no position");
        require(block.timestamp >= pos.unlockTime, "still locked");

        // --- Effects FIRST (CEI, §5.3/§9.2): state zeroed before send. ---
        pos.amount = 0;
        pos.unlockTime = 0;
        artifactTotals[artifactId].amount -= amount;
        totalEscrow -= amount;

        emit Withdrawn(artifactId, msg.sender, amount);

        // --- Interaction last. Reentrancy is harmless even if it occurred:
        //     position is already zeroed; but CEI ordering makes it moot. ---
        (bool ok, ) = msg.sender.call{value: amount}("");
        require(ok, "eth send failed");
    }

    /// @notice §9.6 sweep: forced ETH (selfdestruct/coinbase/pre-funding) is
    ///         inert surplus — ledger accounting never depends on
    ///         address(this).balance. Anyone may sweep the surplus to FeeRouter.
    function sweepSurplus() external {
        uint256 surplus = address(this).balance - uint256(totalEscrow);
        require(surplus > 0, "no surplus");
        (bool ok, ) = feeRouter.call{value: surplus}("");
        require(ok, "sweep failed");
        emit SurplusSwept(surplus);
    }

    // ------------------------------------------------------------------
    // Views (§7 surface)
    // ------------------------------------------------------------------

    function positionOf(address sponsor_, bytes32 artifactId)
        external
        view
        returns (uint128 amount, uint64 unlockTime)
    {
        Position storage pos = positions[sponsor_][artifactId];
        return (pos.amount, pos.unlockTime);
    }

    function artifactTotal(bytes32 artifactId)
        external
        view
        returns (uint128 amount, uint64 lastDepositTime)
    {
        ArtifactTotal storage at = artifactTotals[artifactId];
        return (at.amount, at.lastDepositTime);
    }

    // totalEscrow() and totalFeesPaid() are auto-generated public getters.
}
