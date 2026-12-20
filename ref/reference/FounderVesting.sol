// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

interface ISeatToken {
    function balanceOf(address) external view returns (uint256);
    function transfer(address to, uint256 amount) external returns (bool);
}

/// @title FounderVesting — ModelNet Stage 0 reference implementation
/// @notice Spec §6.2. Linear vesting of the founder allocation (107 MNST
///         plus any ETH sent here) from auction start, no cliff — "cliffs
///         are dump events; linear is a salary." Unvested assets cannot move;
///         that is the entire point.
///
/// HUFF STORAGE LAYOUT (§3.5, normative for Huff; Solidity approximates):
///   slot 0x00: ethReleased  uint128 (LSB) | seatReleased uint128
///   slot 0x01: startTime    uint64 (constructor)
///   Totals received are DERIVED, never stored:
///       totalEthReceived  = address(this).balance + ethReleased
///       totalSeatReceived = token.balanceOf(this) + seatReleased
///   §3.5: "No trusted 'total allocation' variable to desync."
///
/// PURE-SINK EXCEPTION (documented): this contract is the ONE place where
/// address(this).balance-based accounting is correct-by-design. Every other
/// contract uses internal ledgers because forced ETH must stay inert (§9.6).
/// Here forced ETH is HARMLESS-AND-BENEFICIAL: it simply vests to the
/// beneficiary on the same linear schedule. There is no ledger obligation
/// to desync — whatever arrives is, by definition, part of the vesting
/// pool. Same for MNST donations.
///
/// CONSTRUCTOR CONVENTION EXTENSION (noted per assignment): the shared
/// wiring lists constructor(beneficiary, seatToken, vestingDurationSeconds),
/// but vesting runs "linear from auction start" (§6.2) — startTime is the
/// AUCTION launch time, not the vesting contract's deployment time. Since
/// deployment-order circularity makes auction-start impossible to read
/// on-chain at construction, startTime is accepted as an explicit fourth
/// constructor argument, pinned in the same ceremony that pins the auction.
contract FounderVesting {
    // ------------------------------------------------------------------
    // Immutables
    // ------------------------------------------------------------------

    /// @dev Beneficiary = founder multisig, the SAME multisig as
    ///      the FeeRouter fee address (§12.2). Hardcoded; key risk is
    ///      operational, no contract fix (§9.10).
    address public immutable beneficiary;

    /// @dev MNST seat token (plain ERC-20, no hooks — §9.2).
    ISeatToken public immutable seatToken;

    /// @dev Vesting start = auction launch timestamp (pinned at deploy,
    ///      canonical deploy 1798221600 = 2026-12-25 18:00 UTC / 12:00 CST).
    uint64 public immutable startTime;

    /// @dev Vesting duration, calendar-exact LOCKED (Wolf 2026-12-12):
    ///      78,883,200 seconds = 913 days. From launch 2026-12-25 00:00 UTC
    ///      the founder allocation is fully vested 2029-06-25 00:00 UTC.
    uint64 public constant VESTING_DURATION = 78_883_200;
    uint64 public immutable vestingDuration;

    // ------------------------------------------------------------------
    // Storage — mirrors §3.5 slot 0x00.
    // ------------------------------------------------------------------

    uint128 public ethReleased;
    uint128 public seatReleased;

    // ------------------------------------------------------------------
    event Released(uint256 ethAmount, uint256 seatAmount);

    /// @dev ETH inflow ledger-free per §3.5: totals are derived as
    ///      balance + ethReleased. The auction pushes the 35% founder share
    ///      into this contract per buy — without a payable receive those
    ///      buys would revert. Forced ETH is harmless by design: it simply
    ///      vests on the same schedule (spec §3.5 "totals derived").
    receive() external payable {}

    /// @param _beneficiary   founder multisig (pinned at deploy).
    /// @param _seatToken     MNST token address.
    /// @param _startTime     auction launch timestamp (convention extension —
    ///                       see file header).
    /// @param _vestingDurationSeconds  must equal VESTING_DURATION
    ///                       (78,883,200, LOCKED); enforced below so the
    ///                       placeholder value can never ship.
    constructor(
        address _beneficiary,
        address _seatToken,
        uint64 _startTime,
        uint64 _vestingDurationSeconds
    ) {
        require(_beneficiary != address(0), "zero beneficiary");
        require(_seatToken != address(0), "zero token");
        require(_vestingDurationSeconds == VESTING_DURATION, "duration!=78883200");
        beneficiary = _beneficiary;
        seatToken = ISeatToken(_seatToken);
        startTime = _startTime;
        vestingDuration = _vestingDurationSeconds;
    }

    // ------------------------------------------------------------------
    // Derived totals — the pure-sink accounting described in the header.
    // ------------------------------------------------------------------

    function totalEthReceived() public view returns (uint256) {
        return address(this).balance + uint256(ethReleased);
    }

    function totalSeatReceived() public view returns (uint256) {
        return seatToken.balanceOf(address(this)) + uint256(seatReleased);
    }

    // ------------------------------------------------------------------
    // Views (§7 surface)
    // ------------------------------------------------------------------

    function vestedEth() public view returns (uint256) {
        return _vested(totalEthReceived());
    }

    function vestedSeat() public view returns (uint256) {
        return _vested(totalSeatReceived());
    }

    /// @dev Linear schedule: vested = total * min(elapsed, duration)/duration.
    ///      Round DOWN — protocol-favorable: unvested never exceeds linear
    ///      schedule (invariant §8.6: release rate never exceeds linear).
    function _vested(uint256 total) internal view returns (uint256) {
        uint256 elapsed = block.timestamp > startTime
            ? block.timestamp - startTime
            : 0;
        if (elapsed >= vestingDuration) return total;
        return (total * elapsed) / vestingDuration;
    }

    // ------------------------------------------------------------------

    /// @notice Permissionless release; pays only the hardcoded beneficiary.
    ///         Handles ETH and MNST in one crank. Re-cranks are cheap and
    ///         idempotent (§9.13).
    function release() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        uint256 vestedE = vestedEth();
        uint256 vestedS = vestedSeat();

        uint256 payEth = vestedE > ethReleased ? vestedE - uint256(ethReleased) : 0;
        uint256 paySeat = vestedS > seatReleased ? vestedS - uint256(seatReleased) : 0;

        // --- Effects first (CEI): released counters final before any send.
        //     Invariant §8.6: ethReleased <= totalEthReceived holds because
        //     payEth = vested - released where vested <= total by construction.
        if (payEth > 0) ethReleased += uint128(payEth);
        if (paySeat > 0) seatReleased += uint128(paySeat);

        emit Released(payEth, paySeat);

        // --- Interactions last: SEAT FIRST, then ETH (BUG-9, adversary
        // reentrancy lane 2026-12-12). Totals are derived (balance +
        // released). With ETH sent first, the beneficiary callback fired
        // while seatReleased was already incremented but seats had not
        // moved: totalSeatReceived double-counted and reentrant release()
        // extracted 80.25 of 107 MNST at half-vesting instead of 53.5.
        // Seat-first: plain ERC-20 has no callback, and by the time the
        // ETH callback fires both derived totals are consistent (seat
        // balance down + seatReleased up; ETH balance down by call value
        // + ethReleased up), so reentrant release() computes 0 / 0.
        if (paySeat > 0) {
            uint256 seatBalBefore = seatToken.balanceOf(address(this));
            require(seatToken.transfer(beneficiary, paySeat), "seat transfer failed");
            // Custody delta (A131): no-move token returning true reverts.
            require(
                seatBalBefore - seatToken.balanceOf(address(this)) == paySeat,
                "seat custody"
            );
        }
        if (payEth > 0) {
            (bool ok, ) = beneficiary.call{value: payEth}("");
            require(ok, "eth send failed");
        }
    }
}
