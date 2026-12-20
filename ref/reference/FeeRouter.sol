// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

/// @title FeeRouter — ModelNet Stage 0 reference implementation
/// @notice Spec §6.1, amended by Wolf ruling 2026-12-19. Receives all fee
///         flow (sponsorship 3%, donations, swept surplus), splits on a
///         permissionless crank by the hardcoded decay schedule
///         40/25/15/10/5:
///           founder  X%         — founderGross, PULL as founderClaimable
///                                 (10.71% of this slice goes to MDINU)
///           depth    (100-X)%   — REMAINDER, PUSHED to LiquiditySeeder
///                                 receive(). Never loops back into fees.
///         Reserve share = 0%, staking reward share = 0% (ruling
///         2026-12-19). Depth ETH pairs into burned LP while the 222-seat
///         carve lasts, then buyback-burns MNST inside LiquiditySeeder.
///
/// STORAGE LAYOUT (normative; Solidity and Huff match exactly):
///   slot 0x00: founderClaimable uint128 (LSB) | lastDistribute uint64
///   slot 0x01: pendingFees      uint128 (internal ledger, NEVER
///              address(this).balance, §9.6)
///   slot 0x02: mdinuClaimable   uint128
///
/// Exactness invariant (A111): founderGross + depth == bal exactly; the
/// depth share is the REMAINDER and absorbs all rounding dust.

contract FeeRouter {
    // ------------------------------------------------------------------
    // Immutables — all hardcoded bytecode constants in the Huff build.
    // ------------------------------------------------------------------

    /// @dev Founder multisig (2-of-3, three devices, all Wolf's; LOCKED
    ///      composition 2026-12-10, address pinned at deploy).
    ///      Funds can only ever flow to this address; compromise/loss is an
    ///      operational risk with no contract fix (§9.10).
    address public immutable founder;

    /// @dev LiquiditySeeder sibling — receives the pushed depth share via
    ///      its receive() ledger. It pairs into burned LP while the
    ///      222-seat carve lasts, then buyback-burns MNST.
    address public immutable seeder;

    /// @dev Decay boundary timestamps, pinned at deploy (constructor-pinned
    ///      convention; canonical deploy bounds: 1861380000 / 1955988000 /
    ///      2113840800 / 2587140000 = Dec-25 18:00 UTC anniversaries 2028/2031/
    ///      2036/2051). Schedule: x = 40 while t < bound[0],
    ///      25 while t < bound[1], 15 while t < bound[2], 10 while t < bound[3],
    ///      5 thereafter. X is monotone non-increasing, X <= 40 forever (§8.11).
    uint64 public immutable decayBound0;
    uint64 public immutable decayBound1;
    uint64 public immutable decayBound2;
    uint64 public immutable decayBound3;

    /// @dev MDINU treasury accumulator (LOCKED 2026-12-12, ECONOMICS
    ///      §6.1): 10.71% of the FOUNDER slice diverted at source.
    ///      Compile-time constant split; purchases are off-protocol
    ///      policy (MDINU is Solana, ModelNet settles ETH). Pull-claim
    ///      like founder share. Address pinned at deploy (multisig-
    ///      controlled accumulator).
    address public immutable mdinuTreasury;
    uint256 public constant MDINU_BPS_OF_FOUNDER = 1071; // 10.71%

    // ------------------------------------------------------------------
    // Storage — packed exactly as in the Huff build.
    // ------------------------------------------------------------------

    /// @dev slot 0x00 low: founder share accumulated, pull-claimable.
    uint128 public founderClaimable;

    /// @dev slot 0x00 high: last distribute crank timestamp (informational).
    uint64 public lastDistribute;

    /// @dev slot 0x01: internal fee ledger. Incremented in receive() by
    ///      msg.value — NEVER derived from address(this).balance (§9.6:
    ///      forced ETH must stay inert). Century bound: total fee flow is
    ///      bounded by supply-scale economics, far under 2^128.
    uint128 public pendingFees;

    /// @dev slot 0x02: MDINU treasury share accumulated, pull-claimable.
    uint128 public mdinuClaimable;

    // ------------------------------------------------------------------
    // Events (§7 surface)
    // ------------------------------------------------------------------
    event Distributed(uint256 founder, uint256 depth);
    event FounderClaimed(uint256 amount);
    event MdinuAccrued(uint256 amount);
    event MdinuClaimed(uint256 amount);
    event SurplusSwept(uint256 amount);

    /// @param _founder      founder multisig address (pinned at deploy).
    /// @param _seeder       LiquiditySeeder sibling (depth share sink).
    /// @param _mdinuTreasury MDINU treasury accumulator.
    /// @param _decayBounds  four boundary timestamps (see decayBounds above).
    constructor(
        address _founder,
        address _seeder,
        address _mdinuTreasury,
        uint64[4] memory _decayBounds
    ) {
        require(_founder != address(0), "zero founder");
        require(_seeder != address(0), "zero seeder");
        require(_mdinuTreasury != address(0), "zero mdinu treasury");
        // Decay bounds must be strictly ascending (A157, BUG-8): misordered
        // bounds silently delay/accelerate decay. Correct config unaffected.
        require(
            _decayBounds[0] > 0 && _decayBounds[0] < _decayBounds[1]
                && _decayBounds[1] < _decayBounds[2]
                && _decayBounds[2] < _decayBounds[3],
            "decay bounds order"
        );
        founder = _founder;
        seeder = _seeder;
        mdinuTreasury = _mdinuTreasury;
        decayBound0 = _decayBounds[0];
        decayBound1 = _decayBounds[1];
        decayBound2 = _decayBounds[2];
        decayBound3 = _decayBounds[3];
    }

    /// @dev Only meaningful inflow is the SponsorshipVault 3% fee, but anyone
    ///      may donate; donations split identically (§6.1). Accounting is the
    ///      internal ledger increment — forced ETH that bypasses receive()
    ///      never enters pendingFees and stays inert until sweepSurplus().
    receive() external payable {
        pendingFees += uint128(msg.value);
    }

    /// @notice Founder share percentage at time t — hardcoded decay
    ///         40/25/15/10/5 on the pinned boundary timestamps.
    function founderSharePct(uint64 t) public view returns (uint256) {
        if (t < decayBound0) return 40;
        if (t < decayBound1) return 25;
        if (t < decayBound2) return 15;
        if (t < decayBound3) return 10;
        return 5;
    }

    /// @notice Permissionless crank. Splits the entire pending ledger.
    ///         distribute() spam is griefing-free: caller pays gas, the
    ///         function is idempotent (§9.13).
    function distribute() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        uint256 bal = uint256(pendingFees);
        if (bal == 0) return; // nothing to do; idempotent

        uint256 x = founderSharePct(uint64(block.timestamp));

        // Split. Exactness (A111): the depth share is the remainder, so
        // founderGross + depthShare == bal exactly. Rounding is round-down
        // on the founder slice — dust lands in the depth share, matching
        // the old remainder doctrine.
        uint256 founderGross = (bal * x) / 100;
        // MDINU pick: 10.71% of founder slice, floor; founder keeps rest.
        // Funded only by the founder slice (§6.1).
        uint256 mdinuShare = (founderGross * MDINU_BPS_OF_FOUNDER) / 10000;
        uint256 founderShare = founderGross - mdinuShare;
        uint256 depthShare = bal - founderGross;

        // --- Effects BEFORE interactions (CEI) ---
        pendingFees = 0;
        founderClaimable += uint128(founderShare);
        mdinuClaimable += uint128(mdinuShare);
        lastDistribute = uint64(block.timestamp);

        emit Distributed(founderShare, depthShare);
        if (mdinuShare > 0) emit MdinuAccrued(mdinuShare);

        // --- Interaction last. Seeder is a hardcoded sibling; all ledger
        //     state is already final, so reentrancy is moot. ---
        if (depthShare > 0) {
            (bool ok, ) = seeder.call{value: depthShare}("");
            require(ok, "depth push failed");
        }
    }

    /// @notice Permissionless trigger paying the hardcoded founder address.
    ///         Founder share is PULL, never pushed in distribute(): a
    ///         reverting founder contract must not brick fee distribution
    ///         for everyone else (§6.1). Anyone may trigger; funds can only
    ///         go to the hardcoded address.
    function claimFounder() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        uint128 amount = founderClaimable;
        require(amount > 0, "nothing to claim");

        // CEI: zeroed before the send.
        founderClaimable = 0;
        emit FounderClaimed(amount);

        (bool ok, ) = founder.call{value: amount}("");
        require(ok, "founder send failed");
    }

    /// @notice §9.6 sweep adapted to the router itself: surplus = balance
    ///         minus ALL ledger obligations (pending fees + founder pull +
    ///         MDINU pull). Since this IS the FeeRouter, "sweeping" means
    ///         moving the surplus into pendingFees — it joins the normal
    ///         split on the next crank. Permissionless.
    function sweepSurplus() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        uint256 obligations = uint256(pendingFees) +
            uint256(founderClaimable) +
            uint256(mdinuClaimable);
        uint256 bal = address(this).balance;
        require(bal > obligations, "no surplus");
        uint256 surplus = bal - obligations;
        pendingFees += uint128(surplus);
        emit SurplusSwept(surplus);
    }

    /// @notice Permissionless trigger paying MDINU treasury accumulator.
    function claimMdinu() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        uint128 amount = mdinuClaimable;
        require(amount > 0, "nothing to claim");
        mdinuClaimable = 0;
        emit MdinuClaimed(amount);
        (bool ok, ) = mdinuTreasury.call{value: amount}("");
        require(ok, "mdinu send failed");
    }

    // founderClaimable() and pendingFees() are auto-generated getters (§7).
}
