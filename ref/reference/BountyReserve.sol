// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

interface IBountySeatStaking {
    function staked(address) external view returns (uint128);
    function totalStaked() external view returns (uint128);
}

/// @title BountyReserve — ModelNet Stage 0 reference implementation
/// @notice Spec §6.3. Endowment for Stage-1+ replication bounties:
///         accumulates 35% of auction proceeds plus the freed (80-X)% fee
///         share. Successor mechanism LOCKED by Wolf 2026-12-12: capped
///         staked-vote migration — "treasury cannot be stranded, that's a
///         thedao event." Pure-endowment alternative is CLOSED.
///         Locked shape: vote weighted by staked MNST, stake must still be
///         present at finalize (staked-at-finalize), 90-day timelock before
///         first release, bytecode rate cap on migration drain.
///         Locked parameters (Wolf 2026-12-12): quorum 20% of snapshot
///         staked supply, 14-day vote window + 14-day finalize window,
///         release cap 2% of window-start balance per 30 days
///         (~21.5%/year max bleed with no inflows, in public).
///         HARDENING (Wolf locked 2026-12-13, SECURITY_REVIEW_DEC13
///         SR-1/2/3/4): absolute quorum floor, vote-lock (voted stake
///         cannot unstake until finalize window ends, enforced by
///         SeatStaking via lockedWeight), escalating proposal bond
///         (refundable on finalize / quorum-met expiry, slashed to the
///         reserve on sub-quorum expiry; sub-quorum elections expire at
///         vote-window end, not +28d), and NO voter-set scan at
///         finalize (lock invariant => tally is exact; SR-4 loop gone).
///         Exact floor/bond numbers PROPOSED pending Wolf lock:
///         floor 53.55 MNST (5% of 1071 supply), bond base 0.222 ETH
///         doubling per consecutive failed election, cap 16x.
///
/// HUFF STORAGE LAYOUT (§3.7, normative for Huff; Solidity approximates):
///   slot 0x00: totalReceived uint128 (LSB) | totalReleased uint128
///   slot 0x01: successor     address(160)  | successorSetTime uint64
///   slot 0x02: windowStart   uint64 (LSB)  | releasedThisWindow uint128
///   slot 0x03: candidate     address(160)  | voteStart uint64
///   slot 0x04: tally         uint128 (PROVISIONAL voted weight) |
///              electionId    uint64
///   mapping voted: base 0x05, nested
///              keccak256(addr, keccak256(electionId, 0x05)) -> uint128
///              (weight cast; keyed by election so prior elections can
///              never block or replay into a fresh one)
///   slot 0x06: windowStartBalance uint128 | totalStakedSnapshot uint128
///   slot 0x07: proposer address | failedElections uint64
///   slot 0x08: bondAmount uint128 | pendingRefundTotal uint128
///   mapping bondRefunds: base 0x09, addr -> uint128 (pull refunds)
///   mapping voteLock: base 0x0A, addr -> uint256 packed
///              (lockedAmount uint128 LSB | unlockTime uint64)
contract BountyReserve {
    // ------------------------------------------------------------------
    // Constants (locked)
    // ------------------------------------------------------------------

    /// @dev Timelock between successor finalization and first release.
    ///      LOCKED 90 days (Wolf 2026-12-12).
    uint64 public constant SUCCESSOR_TIMELOCK = 90 days;

    /// @dev Rolling window length for the release cap. LOCKED 2026-12-12.
    uint64 public constant WINDOW_DURATION = 30 days;

    /// @dev Release cap: 2% of the window-start reserve balance per rolling
    ///      30-day window. Bytecode constant; no vote can raise it.
    ///      LOCKED 2026-12-12.
    ///      Max bleed with zero inflows: 1 - 0.98^12 ~= 21.5%/year.
    uint256 public constant WINDOW_CAP_NUMERATOR = 2; // percent of 100

    /// @dev Vote parameters LOCKED 2026-12-12: quorum 20% of snapshot;
    ///      14-day vote window + separate 14-day finalize window.
    uint256 public constant QUORUM_PCT = 20; // of snapshot totalStaked
    uint64 public constant VOTE_WINDOW = 14 days;
    uint64 public constant FINALIZE_WINDOW = 14 days;

    /// @dev HARDENING constants — mechanism LOCKED by Wolf 2026-12-13,
    ///      exact values PROPOSED pending his lock (one question):
    ///      QUORUM_FLOOR 53.55 MNST = 5% of 1071 supply. Rationale: a
    ///      successor controls the treasury forever; capture must always
    ///      require >=5% of ALL seats staked-and-locked voting, even in
    ///      launch week / quiet periods when snapshot quorum is dust
    ///      (SR-2). 10% was rejected: century participation death could
    ///      make migration impossible = stranded treasury (thedao).
    ///      BOND_BASE 0.222 ETH = one seat at target price; doubles per
    ///      consecutive sub-quorum election, capped 16x (3.552 ETH):
    ///      grief-blocking replacement for 84d costs escalating slashed
    ///      bonds (SR-3), honest proposer is refunded on finalize.
    uint256 public constant QUORUM_FLOOR = 53.55e18;
    uint256 public constant BOND_BASE = 0.222 ether;
    uint256 public constant BOND_MAX_SHIFT = 4; // cap 16x base

    // ------------------------------------------------------------------
    // Immutables
    // ------------------------------------------------------------------

    /// @dev FeeRouter sibling — receives swept surplus (§9.6).
    address public immutable feeRouter;

    /// @dev SeatStaking sibling — staked-weight source for the successor vote.
    IBountySeatStaking public immutable seatStaking;

    // ------------------------------------------------------------------
    // Storage — mirrors §3.7 core slots.
    // ------------------------------------------------------------------

    /// @dev slot 0x00. Invariant §8.8: totalReleased <= totalReceived.
    uint128 public totalReceived;
    uint128 public totalReleased;

    /// @dev slot 0x01.
    address public successor;
    uint64 public successorSetTime;

    /// @dev slot 0x02 — rolling-window bookkeeping. windowStart is the
    ///      timestamp the current window opened; releasedThisWindow the
    ///      amount released since. The CAP BASIS is the reserve balance at
    ///      the moment the window opened (windowStartBalance), so mid-window
    ///      releases cannot erode their own cap basis.
    uint64 public windowStart;
    uint128 public releasedThisWindow;

    // ------------------------------------------------------------------
    // Events (§7 surface)
    // ------------------------------------------------------------------
    event SuccessorProposed(address indexed candidate, uint64 voteStart);
    event SuccessorVoted(address indexed voter, address indexed candidate, uint128 weight);
    event SuccessorFinalized(address indexed successor, uint64 setTime);
    event Released(address indexed successor, uint256 amount);
    event SurplusSwept(uint256 amount);
    event BondSlashed(address indexed proposer, uint256 amount);
    event BondRefundable(address indexed proposer, uint256 amount);
    event BondClaimed(address indexed proposer, uint256 amount);

    /// @param _seatStaking SeatStaking sibling (weight oracle for the vote).
    constructor(address _seatStaking, address _feeRouter) {
        // Shared wiring convention lists constructor(address seatStaking);
        // feeRouter is additionally needed for the §9.6 sweep target —
        // documented constructor extension, consistent with the lane-wide
        // pattern of hardcoded siblings.
        require(_seatStaking != address(0), "zero staking");
        require(_feeRouter != address(0), "zero feeRouter");
        seatStaking = IBountySeatStaking(_seatStaking);
        feeRouter = _feeRouter;
    }

    /// @dev Ledger-only accounting (§9.6): forced ETH that bypasses receive()
    ///      never enters totalReceived and stays inert until swept.
    receive() external payable {
        totalReceived += uint128(msg.value);
    }

    /// @notice Reserve balance per the internal ledger — NEVER
    ///         address(this).balance (§7: balance() view is the ledger).
    function balance() public view returns (uint256) {
        return uint256(totalReceived) - uint256(totalReleased);
    }

    /// @notice Successor-only, rate-capped release (§6.3).
    ///         Requirements: successor set, 90-day timelock expired, and the
    ///         rolling 30-day window cap (2% of window-start balance).
    function release(uint256 amount) external {
        require(msg.data.length == 36, "calldata length"); // A158 canonical
        require(msg.sender == successor, "not successor");
        require(successor != address(0), "no successor");
        require(
            block.timestamp >= uint256(successorSetTime) + SUCCESSOR_TIMELOCK,
            "timelock"
        );
        require(amount > 0, "zero amount");

        // --- Rolling window bookkeeping ---
        // Window rollover: once 30 days have passed since windowStart, a new
        // window opens NOW with the CURRENT ledger balance as its cap basis.
        if (block.timestamp >= uint256(windowStart) + WINDOW_DURATION) {
            windowStart = uint64(block.timestamp);
            releasedThisWindow = 0;
            windowStartBalance = uint128(balance());
        }
        // Cap: cumulative releases in this window <= 2% of the balance at
        // window start. Round-down on the cap is protocol-favorable.
        uint256 cap = (uint256(windowStartBalance) * WINDOW_CAP_NUMERATOR) / 100;
        require(uint256(releasedThisWindow) + amount <= cap, "window cap");

        // Invariant §8.8 guard: totalReleased <= totalReceived. CEI effects.
        require(amount <= balance(), "exceeds reserve");
        releasedThisWindow += uint128(amount);
        totalReleased += uint128(amount);

        emit Released(msg.sender, amount);

        // --- Interaction last ---
        (bool ok, ) = msg.sender.call{value: amount}("");
        require(ok, "eth send failed");
    }

    /// @notice §9.6 sweep: forced ETH is inert surplus because accounting is
    ///         the ledger. Permissionless; surplus goes to FeeRouter, where
    ///         it joins pendingFees and is re-split — NOTE the documented
    ///         loop: a fraction of swept reserve surplus returns to the
    ///         reserve as part of future distribute() cranks. This is the
    ///         spec-directed behavior (§9.6: sweep to FeeRouter), accepted.
    function sweepSurplus() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        uint256 ledger = uint256(totalReceived) - uint256(totalReleased);
        // Bond held + pending bond refunds are obligations, not surplus.
        uint256 obligations = ledger + uint256(bondAmount)
            + uint256(pendingRefundTotal);
        uint256 bal = address(this).balance;
        require(bal > obligations, "no surplus");
        uint256 surplus = bal - obligations;
        (bool ok, ) = feeRouter.call{value: surplus}("");
        require(ok, "sweep failed");
        emit SurplusSwept(surplus);
    }

    // ===================== SUCCESSOR MECHANISM (LOCKED shape) =================
    // Wolf 2026-12-12: capped staked-vote migration, 90-day timelock, rate
    // cap, staked-at-finalize. Treasury cannot be stranded.
    //
    // HARDENED 2026-12-13 (SR-1/2/3/4). How capture is prevented:
    //  * proposeSuccessor (exact bond) snapshots totalStaked; quorum =
    //    max(20% snapshot, QUORUM_FLOOR) — denominator cannot shrink,
    //    and dust-participation capture is impossible (SR-2).
    //  * voteSuccessor locks the voted stake until finalize-window end;
    //    SeatStaking enforces lockedWeight on unstake. Flash stake
    //    cannot exit to repay a loan (SR-1); tally is exact, so
    //    finalize needs no voter scan (SR-4).
    //  * Sub-quorum elections die at vote-window end; bond slashed to
    //    reserve, next bond doubles (cap 16x). Junk-blocking the
    //    replacement election escalates in cost every 14d (SR-3).
    //    Quorum-met-but-unfinalized and finalized bonds are refundable
    //    via claimBond (pull; ETH-rejecting proposer blocks nothing).
    //  * Replacement: fresh election any time after prior closes;
    //    90-day timelock + 2%/30d cap bound either choice.
    //  * Replay: finalize closes the election; votes keyed by
    //    electionId cannot replay.

    /// @dev slot 0x03/0x04 vote state.
    address public candidate;
    uint64 public voteStart;
    uint128 public tally; // exact voted weight (lock invariant, see below)
    uint64 public electionId;
    /// @dev Weight cast, keyed by electionId (see layout note above).
    mapping(uint64 => mapping(address => uint128)) public voted;
    /// @dev slot 0x06: cap basis + quorum snapshot.
    uint128 public windowStartBalance;
    uint128 public totalStakedSnapshot;
    /// @dev slot 0x07/0x08: proposal bond state.
    address public proposer;
    uint64 public failedElections;
    uint128 public bondAmount;
    uint128 public pendingRefundTotal;
    /// @dev Pull-pattern bond refunds (a proposer that rejects ETH can
    ///      never block finalize/expiry).
    mapping(address => uint128) public bondRefunds;
    /// @dev Vote-lock per voter, packed amount|unlockTime. Conservative
    ///      merge across elections: amount=max, unlock=max (may over-lock
    ///      a smaller later vote until the earlier unlock; disclosed).
    mapping(address => uint256) public voteLock;

    /// @notice Weight of `who` currently locked by voting. SeatStaking
    ///         refuses unstakes that would drop stake below this until
    ///         the finalize window ends — this is what kills the
    ///         two-instant flash capture (SR-1): flash-borrowed stake
    ///         cannot exit to repay the loan for 28 days from voteStart.
    function lockedWeight(address who) public view returns (uint256) {
        uint256 packed = voteLock[who];
        uint64 unlock = uint64(packed >> 128);
        if (block.timestamp >= unlock) return 0;
        return uint128(packed);
    }

    /// @notice Effective tally. With vote-lock enforced by SeatStaking,
    ///         stakedNow >= weightCast for every voter until after the
    ///         finalize window, so tally is EXACT — no voter-set scan
    ///         (SR-4 finalize DoS removed structurally).
    function effectiveTally() public view returns (uint256) {
        return tally;
    }

    /// @notice Quorum: max(ceil(20% of snapshot), QUORUM_FLOOR).
    function quorumRequired() public view returns (uint256) {
        uint256 pct = (uint256(totalStakedSnapshot) * QUORUM_PCT + 99) / 100;
        return pct > QUORUM_FLOOR ? pct : QUORUM_FLOOR;
    }

    /// @notice Bond required for the next proposal: base doubling per
    ///         consecutive failed (sub-quorum) election, capped 16x.
    function currentBond() public view returns (uint256) {
        uint256 shift = failedElections > BOND_MAX_SHIFT
            ? BOND_MAX_SHIFT
            : failedElections;
        return BOND_BASE << shift;
    }

    /// @dev Settle the previous election's bond when it is displaced:
    ///      quorum was met but nobody finalized -> refundable (honest);
    ///      sub-quorum -> slashed into the reserve ledger, failure
    ///      counter increments (next bond doubles).
    function _settleBond() internal {
        if (bondAmount == 0) return;
        if (tally >= quorumRequired()) {
            bondRefunds[proposer] += bondAmount;
            pendingRefundTotal += bondAmount;
            emit BondRefundable(proposer, bondAmount);
        } else {
            totalReceived += bondAmount;
            failedElections += 1;
            emit BondSlashed(proposer, bondAmount);
        }
        bondAmount = 0;
    }

    /// @notice Crank: settle + clear an expired election so the next
    ///         bond amount is known exactly before proposing.
    function settleExpiredElection() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        require(candidate != address(0), "no election");
        require(
            block.timestamp >= uint256(voteStart) + VOTE_WINDOW,
            "election active"
        );
        require(
            tally < quorumRequired()
                || block.timestamp
                    >= uint256(voteStart) + VOTE_WINDOW + FINALIZE_WINDOW,
            "election active"
        );
        _settleBond();
        candidate = address(0);
        voteStart = 0;
        tally = 0;
        totalStakedSnapshot = 0;
    }

    /// @notice Open an election. Permissionless, bond required (>=
    ///         Active election: vote window always blocks overwrite;
    ///         finalize window blocks only if quorum is met (a
    ///         sub-quorum election is dead at vote-window end and can
    ///         be displaced immediately, bond slashed — SR-3).
    function proposeSuccessor(address who) external payable {
        require(msg.data.length == 36, "calldata length"); // A158 canonical
        require(who != address(0), "zero candidate");
        if (candidate != address(0)) {
            require(
                block.timestamp >= uint256(voteStart) + VOTE_WINDOW,
                "election active"
            );
            require(
                tally < quorumRequired()
                    || block.timestamp
                        >= uint256(voteStart) + VOTE_WINDOW + FINALIZE_WINDOW,
                "election active"
            );
            _settleBond();
        }
        // >= bond: caller cannot know if displacing a failed election
        // doubles the bond inside this same call; excess is refundable.
        require(msg.value >= currentBond(), "bond");
        uint128 snapshot = seatStaking.totalStaked();
        require(snapshot > 0, "nothing staked");
        electionId += 1;
        candidate = who;
        voteStart = uint64(block.timestamp);
        tally = 0;
        totalStakedSnapshot = snapshot;
        proposer = msg.sender;
        bondAmount = uint128(currentBond());
        if (msg.value > bondAmount) {
            uint128 excess = uint128(msg.value - bondAmount);
            bondRefunds[msg.sender] += excess;
            pendingRefundTotal += excess;
        }
        emit SuccessorProposed(who, voteStart);
    }

    /// @notice Cast staked weight, vote window only, one vote per
    ///         election. Voting LOCKS the voted stake in SeatStaking
    ///         until voteStart + 28 days (finalize window end).
    function voteSuccessor(address forCandidate) external {
        require(msg.data.length == 36, "calldata length"); // A158 canonical
        require(forCandidate == candidate, "wrong candidate");
        require(voteStart != 0, "no election");
        require(block.timestamp < uint256(voteStart) + VOTE_WINDOW, "window closed");
        require(voted[electionId][msg.sender] == 0, "already voted");

        uint128 weight = seatStaking.staked(msg.sender);
        require(weight > 0, "no staked weight");

        voted[electionId][msg.sender] = weight;
        tally += weight;

        uint64 unlock = voteStart + VOTE_WINDOW + FINALIZE_WINDOW;
        uint256 packed = voteLock[msg.sender];
        uint128 oldAmt = uint128(packed);
        uint64 oldUnlock = uint64(packed >> 128);
        if (block.timestamp >= oldUnlock) oldAmt = 0;
        uint128 lockAmt = weight > oldAmt ? weight : oldAmt;
        uint64 lockUntil = unlock > oldUnlock ? unlock : oldUnlock;
        voteLock[msg.sender] =
            uint256(lockAmt) | (uint256(lockUntil) << 128);

        emit SuccessorVoted(msg.sender, forCandidate, weight);
    }

    /// @notice Finalize after vote window, within finalize window.
    ///         Tally (exact under vote-lock) must meet quorum incl.
    ///         floor. Bond becomes refundable; failure counter resets.
    function finalizeSuccessor() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        require(voteStart != 0, "no election");
        require(
            block.timestamp >= uint256(voteStart) + VOTE_WINDOW,
            "vote still open"
        );
        require(
            block.timestamp < uint256(voteStart) + VOTE_WINDOW + FINALIZE_WINDOW,
            "finalize window closed"
        );
        require(effectiveTally() >= quorumRequired(), "no quorum");

        successor = candidate;
        successorSetTime = uint64(block.timestamp);
        windowStart = 0;
        releasedThisWindow = 0;
        windowStartBalance = 0;

        emit SuccessorFinalized(candidate, uint64(block.timestamp));

        // Honest finalize: bond refundable (pull), escalation resets.
        if (bondAmount > 0) {
            bondRefunds[proposer] += bondAmount;
            pendingRefundTotal += bondAmount;
            emit BondRefundable(proposer, bondAmount);
            bondAmount = 0;
        }
        failedElections = 0;

        candidate = address(0);
        voteStart = 0;
        tally = 0;
        totalStakedSnapshot = 0;
    }

    /// @notice Pull a refunded proposal bond.
    function claimBond() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        uint128 amount = bondRefunds[msg.sender];
        require(amount > 0, "no bond refund");
        bondRefunds[msg.sender] = 0;
        pendingRefundTotal -= amount;
        emit BondClaimed(msg.sender, amount);
        (bool ok, ) = msg.sender.call{value: amount}("");
        require(ok, "eth send failed");
    }
    // =================== END SUCCESSOR MECHANISM ==================
}
