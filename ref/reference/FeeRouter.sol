// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

/// @title FeeRouter — ModelNet Stage 0 reference implementation
/// @notice Spec §6.1. Receives all fee flow (sponsorship 3%, donations,
///         swept surplus), splits on a permissionless crank by the hardcoded
///         decay schedule 40/25/15/10/5:
///           founder  X%   — stays as founderClaimable (PULL)
///           reserve  (80-X)% — PUSHED to BountyReserve
///           staking  remainder (20% modulo rounding) — PUSHED to
///                    SeatStaking.notifyReward, or held in stakingAccrued
///                    when totalStaked == 0 (§9.7 / DEC12 omission-4).
///
/// HUFF STORAGE LAYOUT (§3.4, normative for Huff; Solidity approximates):
///   slot 0x00: founderClaimable uint128 (LSB) | reserveClaimable uint128
///              [reserveClaimable unused in the push design — reserved]
///   slot 0x01: stakingAccrued   uint128 (LSB) | lastDistribute uint64
///   slot 0x02: pendingFees      uint128 (DEC12 omission-1 allocation —
///              internal ledger, NEVER address(this).balance, §9.6)
///   Slot 0xF0 reserved reentrancy guard; unused — all functions CEI-clean.
///
/// Exactness invariant (A111): founder + reserve + staking == bal exactly;
/// the staking share is the REMAINDER and absorbs all rounding dust.

interface ISeatStaking {
    function notifyReward() external payable;
    function totalStaked() external view returns (uint128);
}

contract FeeRouter {
    // ------------------------------------------------------------------
    // Immutables — all hardcoded bytecode constants in the Huff build.
    // ------------------------------------------------------------------

    /// @dev Founder multisig (2-of-3, three devices, all Wolf's; LOCKED
    ///      composition 2026-12-10, address pinned at deploy).
    ///      Funds can only ever flow to this address; compromise/loss is an
    ///      operational risk with no contract fix (§9.10).
    address public immutable founder;

    /// @dev BountyReserve sibling — receives pushed reserve share.
    address public immutable reserve;

    /// @dev SeatStaking sibling — receives pushed staking share via
    ///      notifyReward{value}() which starts/refreshes the 30-day drip.
    address public immutable staking;

    /// @dev Decay boundary timestamps, pinned at deploy (constructor-pinned
    ///      convention; defaults in lane notes: 1861315200 / 1955923200 /
    ///      2113776000 / 2587075200 = the Dec-25 anniversaries 2028/2031/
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
    // Storage — mirrors §3.4.
    // ------------------------------------------------------------------

    /// @dev slot 0x00 low: founder share accumulated, pull-claimable.
    uint128 public founderClaimable;

    /// @dev slot 0x01 low: staking share held back while totalStaked == 0.
    ///      Retried on every later distribute() crank (DEC12 omission-4:
    ///      FeeRouter-held queue, one ledger, no new staking-slot needed).
    uint128 public stakingAccrued;

    /// @dev slot 0x01 high: last distribute crank timestamp (informational).
    uint64 public lastDistribute;

    /// @dev slot 0x02: internal fee ledger. Incremented in receive() by
    ///      msg.value — NEVER derived from address(this).balance (§9.6:
    ///      forced ETH must stay inert). Century bound: total fee flow is
    ///      bounded by supply-scale economics, far under 2^128.
    uint128 public pendingFees;

    /// @dev slot 0x03 low: MDINU treasury share accumulated, pull-claimable.
    uint128 public mdinuClaimable;

    // ------------------------------------------------------------------
    // Events (§7 surface)
    // ------------------------------------------------------------------
    event Distributed(uint256 founder, uint256 reserve, uint256 staking);
    event FounderClaimed(uint256 amount);
    event MdinuAccrued(uint256 amount);
    event MdinuClaimed(uint256 amount);
    event SurplusSwept(uint256 amount);

    /// @param _founder      founder multisig address (pinned at deploy).
    /// @param _reserve      BountyReserve sibling.
    /// @param _staking      SeatStaking sibling.
    /// @param _decayBounds  four boundary timestamps (see decayBounds above).
    constructor(
        address _founder,
        address _reserve,
        address _staking,
        address _mdinuTreasury,
        uint64[4] memory _decayBounds
    ) {
        require(_founder != address(0), "zero founder");
        require(_reserve != address(0), "zero reserve");
        require(_staking != address(0), "zero staking");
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
        reserve = _reserve;
        staking = _staking;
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

    /// @notice Permissionless crank. Splits the entire pending ledger plus
    ///         any previously accrued-but-undeliverable staking share.
    ///         distribute() spam is griefing-free: caller pays gas, the
    ///         function is idempotent (§9.13).
    function distribute() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        uint256 bal = uint256(pendingFees);
        uint256 accrued = uint256(stakingAccrued);
        if (bal == 0 && accrued == 0) return; // nothing to do; idempotent

        uint256 x = founderSharePct(uint64(block.timestamp));

        // Split of NEW pending fees. Exactness (A111): the staking share is
        // the remainder, so founder + reserveShare + stakingShare == bal
        // exactly. Rounding is round-down on the two computed shares — dust
        // lands in the staking share, protocol-favorable.
        uint256 founderGross = (bal * x) / 100;
        // MDINU pick: 10.71% of founder slice, floor; founder keeps rest.
        // Reserve/staking untouched (funded by founder, §6.1).
        uint256 mdinuShare = (founderGross * MDINU_BPS_OF_FOUNDER) / 10000;
        uint256 founderShare = founderGross - mdinuShare;
        uint256 reserveShare = (bal * (80 - x)) / 100; // freed share → reserve
        uint256 stakingShare = bal - founderGross - reserveShare;

        // The accrued backlog joins this period's staking share. It does NOT
        // get re-split — it was already split in a prior crank.
        uint256 stakingOut = stakingShare + accrued;

        // --- Effects BEFORE interactions (CEI) ---
        pendingFees = 0;
        stakingAccrued = 0;
        founderClaimable += uint128(founderShare);
        mdinuClaimable += uint128(mdinuShare);
        lastDistribute = uint64(block.timestamp);

        // §9.7 / DEC12 omission-4: if nobody is staked, do NOT notify —
        // notifyReward would divide a rate across zero stakers (and the
        // rewards would either brick or be stolen by the first dust staker).
        // Hold the share in stakingAccrued; a later crank retries delivery.
        // Dust hold (A145, BUG-1): notifyReward reverts when the drip rate
        // would truncate to zero (stakingOut < 30 days in wei = 2,592,000).
        // Delivering dust therefore bricked the WHOLE distribute (founder
        // and reserve shares included) until more fees arrived. Hold dust
        // in stakingAccrued like the no-stakers case; it joins the next
        // crank. No economics change: same split, later delivery.
        bool deliverStaking = stakingOut >= 30 days &&
            ISeatStaking(staking).totalStaked() > 0;

        if (!deliverStaking) {
            stakingAccrued = uint128(stakingOut);
        }

        emit Distributed(founderShare, reserveShare, deliverStaking ? stakingOut : 0);
        if (mdinuShare > 0) emit MdinuAccrued(mdinuShare);

        // --- Interactions last. Both targets are hardcoded sibling
        //     contracts, never user-controlled; reentrancy is nevertheless
        //     moot because all ledger state is already final. ---
        if (reserveShare > 0) {
            (bool ok, ) = reserve.call{value: reserveShare}("");
            require(ok, "reserve push failed");
        }
        if (deliverStaking) {
            ISeatStaking(staking).notifyReward{value: stakingOut}();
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
    ///         staking backlog). Since this IS the FeeRouter, "sweeping"
    ///         means moving the surplus into pendingFees — it joins the
    ///         normal split on the next crank. Permissionless.
    function sweepSurplus() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        uint256 obligations = uint256(pendingFees) +
            uint256(founderClaimable) +
            uint256(mdinuClaimable) +
            uint256(stakingAccrued);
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
