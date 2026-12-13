// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

interface IStakingBountyReserve {
    function lockedWeight(address) external view returns (uint256);
}

interface IStakingSeatToken {
    function balanceOf(address) external view returns (uint256);
    function transfer(address to, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
}

/// @title SeatStaking — ModelNet Stage 0 reference implementation
/// @notice Spec §3.6/§9.7/§1.3. Synthetix reward-per-token accumulator with
///         a 30-day drip. FeeRouter pushes the staking share of fees via
///         notifyReward{value}(), which sets a reward RATE — never an instant
///         accumulator jump — closing the flash-stake capture attack (§9.4).
///         No lockup EXCEPT vote-lock (hardening 2026-12-13, SR-1):
///         stake voted in a successor election cannot unstake below
///         BountyReserve.lockedWeight until finalize window ends.
///
/// HUFF STORAGE LAYOUT (§3.6, normative for Huff; Solidity approximates):
///   slot 0x00: totalStaked        uint128
///   slot 0x01: rewardPerTokenStored uint256 — OWN SLOT, never packed
///              (widened 2026-12-12, DEC12 proofs §3.6 century analysis:
///              at totalStaked near 1 wei, ~341 ETH of rewards overflows
///              uint128 and donation-bricks the accumulator)
///   slot 0x02: periodFinish uint64 (LSB) | rewardRate uint128 (wei/sec,
///              UNSCALED — scaled-1e18 overflows uint128 at ~880k ETH/period)
///              | lastUpdateTime uint64
///   mapping staked:   keccak256(addr, 0x03) -> uint128
///   mapping userRPT:  keccak256(addr, 0x04) -> uint256 (accumulator paid)
///   mapping rewards:  keccak256(addr, 0x05) -> uint128 (accrued, unclaimed)
///   slot 0x06: totalNotified uint128 | totalClaimed uint128 (sweep ledger)
///
/// CENTURY-PROOF ARITHMETIC RULES (DEC12_CORE_PROOFS, load-bearing):
///   1. rewardPerTokenStored is full uint256 and NEVER masked mid-computation.
///   2. rewardRate is UNSCALED wei/sec. earned() math runs in full 256-bit:
///      staked * (rpt - userRPT) / 1e18 fits comfortably because rpt grows
///      scaled-1e18 while rewardRate stays raw.
///   3. rewardPerToken uses 1e18 scaling.
///   4. totalStaked == 0 → rewardPerToken returns the stored value, no
///      division. (FeeRouter additionally never notifies then — §9.7 /
///      omission-4 — but the staking contract does not rely on that.)
contract SeatStaking {
    // ------------------------------------------------------------------
    // Constants / immutables
    // ------------------------------------------------------------------

    /// @dev Drip period — locked parameter, 30 days.
    uint64 public constant DRIP_DURATION = 30 days;

    /// @dev RPT scaling factor.
    uint256 private constant RPT_SCALE = 1e18;

    /// @dev MNST seat token. Plain ERC-20, no transfer hooks (§9.2).
    IStakingSeatToken public immutable seatToken;

    /// @dev Hardcoded FeeRouter — the ONLY permitted notifyReward caller.
    ///      This is the single caller-restricted function in Stage 0, and
    ///      the restriction is a bytecode constant, not an admin (§7).
    address public immutable feeRouter;

    /// @dev BountyReserve sibling — vote-lock oracle (SR-1 hardening).
    ///      Circular sibling addresses resolved by CREATE nonce-map
    ///      precomputation at deploy (both embed predicted addresses).
    IStakingBountyReserve public immutable bountyReserve;

    /// @dev Minimum stake per stake() call: 0.1 MNST LOCKED (Wolf
    ///      2026-12-12; supersedes the 1 MNST placeholder).
    ///      Post-widening of rewardPerTokenStored to uint256, the minimum is
    ///      no longer safety-critical (DEC12 proofs) — it remains as dust
    ///      griefing bounds (§9.13).
    uint256 public constant MIN_STAKE = 0.1e18;
    uint256 public immutable minStake;

    // ------------------------------------------------------------------
    // Storage — mirrors §3.6. Declaration order chosen so Solidity's natural
    // packing approximates the Huff slots: totalStaked (own region),
    // rewardPerTokenStored (own slot), then the packed triple.
    // ------------------------------------------------------------------

    /// @dev slot 0x00
    uint128 public totalStaked;

    /// @dev slot 0x01 — own slot, full width. Never pack anything beside it.
    uint256 public rewardPerTokenStored;

    /// @dev slot 0x02 triple.
    uint64 public periodFinish;
    uint128 public rewardRate; // wei/sec, UNSCALED — see header
    uint64 public lastUpdateTime;

    mapping(address => uint128) public staked;
    mapping(address => uint256) public userRPT;   // rewardPerToken already paid to user
    mapping(address => uint128) public rewards;   // accrued, unclaimed

    /// @dev slot 0x06 sweep ledger: notified-but-unclaimed ETH is an
    ///      obligation; balance above it is forced-ETH surplus (SR-5).
    uint128 public totalNotified;
    uint128 public totalClaimed;

    // ------------------------------------------------------------------
    // Events (§7 surface)
    // ------------------------------------------------------------------
    event Staked(address indexed account, uint256 amount);
    event Unstaked(address indexed account, uint256 amount);
    event Claimed(address indexed account, uint256 amount);
    event RewardNotified(uint256 amount, uint128 newRate);
    event SurplusSwept(uint256 amount);

    /// @param _seatToken   MNST token.
    /// @param _feeRouter   hardcoded FeeRouter sibling (only notify caller).
    /// @param _minStakeWad must equal MIN_STAKE (0.1e18, LOCKED).
    /// @param _bountyReserve vote-lock oracle sibling.
    constructor(
        address _seatToken,
        address _feeRouter,
        uint256 _minStakeWad,
        address _bountyReserve
    ) {
        require(_seatToken != address(0), "zero token");
        require(_feeRouter != address(0), "zero router");
        require(_bountyReserve != address(0), "zero reserve");
        seatToken = IStakingSeatToken(_seatToken);
        feeRouter = _feeRouter;
        bountyReserve = IStakingBountyReserve(_bountyReserve);
        require(_minStakeWad == MIN_STAKE, "minStake!=0.1");
        minStake = _minStakeWad;
    }

    // ------------------------------------------------------------------
    // Accumulator views
    // ------------------------------------------------------------------

    /// @dev Global accumulator. Returns the STORED value when nothing is
    ///      staked — never divides by zero (century rule 4). Math:
    ///      rpt += rate * dt * 1e18 / totalStaked. rate is unscaled wei/sec,
    ///      so rpt is scaled-1e18 wei per staked wei — full 256-bit headroom
    ///      is required because totalStaked can be tiny (century rule 1).
    function rewardPerToken() public view returns (uint256) {
        uint128 total = totalStaked;
        if (total == 0) return rewardPerTokenStored;
        uint64 end = block.timestamp < periodFinish
            ? uint64(block.timestamp)
            : periodFinish;
        if (end <= lastUpdateTime) return rewardPerTokenStored;
        uint256 dt = uint256(end - lastUpdateTime);
        return rewardPerTokenStored +
            (uint256(rewardRate) * dt * RPT_SCALE) / uint256(total);
    }

    /// @notice Accrued-unclaimed rewards for an account, view (§7).
    /// @dev Full 256-bit intermediate; never mask to 128 mid-computation
    ///      (century rule 2). The division by 1e18 happens ONCE, at the end.
    function earned(address account) public view returns (uint256) {
        uint256 rpt = rewardPerToken();
        uint256 paid = userRPT[account];
        uint256 bal = uint256(staked[account]);
        // bal * (rpt - paid) / 1e18 — rpt >= paid by monotonicity of the
        // accumulator (rate and dt are non-negative).
        return uint256(rewards[account]) +
            (bal * (rpt - paid)) / RPT_SCALE;
    }

    // ------------------------------------------------------------------
    // Internal settlement — writes accrued rewards into the per-user ledger
    // and snapshots the accumulator. Every state-changing entry point calls
    // this FIRST so no action ever skips earned rewards.
    // ------------------------------------------------------------------
    function _settle(address account) internal {
        uint256 rpt = rewardPerToken();
        rewardPerTokenStored = rpt;
        // SR-5 drip pause: while nobody is staked, emission does NOT
        // burn. Shift periodFinish forward by the empty elapsed time
        // so the remaining drip resumes when stakers return, instead
        // of accruing to nobody and stranding.
        if (totalStaked == 0 && lastUpdateTime != 0
                && lastUpdateTime < periodFinish) {
            uint64 capped = uint64(block.timestamp) < periodFinish
                ? uint64(block.timestamp)
                : periodFinish;
            if (capped > lastUpdateTime) {
                periodFinish += capped - lastUpdateTime;
            }
        }
        lastUpdateTime = uint64(block.timestamp) < periodFinish
            ? uint64(block.timestamp)
            : periodFinish;
        // NOTE: lastUpdateTime never advances past periodFinish — drip
        // emission stops at periodFinish exactly.
        if (account != address(0)) {
            uint256 rptUser = userRPT[account];
            if (rpt > rptUser) {
                uint256 newly = (uint256(staked[account]) * (rpt - rptUser)) / RPT_SCALE;
                // rewards accumulator is uint128 in the Huff layout; the sum
                // of all user rewards is bounded by total notified ETH
                // (supply-scale economics), far below 2^128. Documented.
                rewards[account] += uint128(newly);
            }
            userRPT[account] = rpt;
        }
    }

    // ------------------------------------------------------------------
    // User actions
    // ------------------------------------------------------------------

    /// @notice Stake MNST. Min-stake 0.1 MNST enforced per call (LOCKED).
    function stake(uint256 amount) external {
        require(msg.data.length == 36, "calldata length"); // A158 canonical
        require(amount >= minStake, "below min stake");
        require(amount <= type(uint128).max, "amount overflow");
        // Effects: settle rewards on the OLD balance before it changes.
        _settle(msg.sender);
        staked[msg.sender] += uint128(amount);
        totalStaked += uint128(amount);
        emit Staked(msg.sender, amount);
        // Interaction last; plain ERC-20, no hooks. Custody delta check
        // (A131/A147, BUG-4): credited stake must be backed by tokens
        // actually received. Catches no-move fake tokens and hook-token
        // reentry that unstakes victim custody mid-transferFrom (delta
        // comes up short -> whole tx reverts).
        uint256 balBefore = seatToken.balanceOf(address(this));
        require(
            seatToken.transferFrom(msg.sender, address(this), amount),
            "transfer failed"
        );
        require(
            seatToken.balanceOf(address(this)) - balBefore == amount,
            "stake custody"
        );
    }

    /// @notice Unstake anytime, except vote-locked weight (SR-1):
    ///         remaining stake must stay >= lockedWeight until the
    ///         successor finalize window ends.
    function unstake(uint256 amount) external {
        require(msg.data.length == 36, "calldata length"); // A158 canonical
        require(amount > 0, "zero amount");
        require(staked[msg.sender] >= amount, "insufficient stake");
        require(
            uint256(staked[msg.sender]) - amount
                >= bountyReserve.lockedWeight(msg.sender),
            "vote locked"
        );
        _settle(msg.sender);
        staked[msg.sender] -= uint128(amount);
        totalStaked -= uint128(amount);
        emit Unstaked(msg.sender, amount);
        uint256 balBefore = seatToken.balanceOf(address(this));
        require(seatToken.transfer(msg.sender, amount), "transfer failed");
        require(balBefore - seatToken.balanceOf(address(this)) == amount, "unstake custody");
    }

    /// @notice Claim accrued ETH rewards. CEI: ledger zeroed before send.
    function claim() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        _settle(msg.sender);
        uint128 amount = rewards[msg.sender];
        require(amount > 0, "nothing to claim");
        rewards[msg.sender] = 0;
        totalClaimed += amount;
        emit Claimed(msg.sender, amount);
        (bool ok, ) = msg.sender.call{value: amount}("");
        require(ok, "eth send failed");
    }

    // ------------------------------------------------------------------
    // FeeRouter-only drip notification
    // ------------------------------------------------------------------

    /// @notice Synthetix pattern (§9.4 defense). ONLY callable by the
    ///         hardcoded FeeRouter — a bytecode-constant restriction, not
    ///         an admin. Sets/refreshes the drip RATE over 30 days:
    ///           - if the previous period is over: rate = value / 30d
    ///           - else: leftover rate is rolled forward:
    ///             rate = (value + remaining * oldRate) / 30d
    ///         so no notified wei is ever lost or double-counted.
    ///
    /// SOLVENCY NOTE: the contract does not ledger-track notified-but-
    ///         undistributed ETH. Solvency is by construction (§8.10):
    ///         FeeRouter pushes exactly msg.value with this call, and the
    ///         rate math above guarantees the total payable over
    ///         [now, periodFinish] is at most the sum of all values ever
    ///         notified. rewardRate rounding dust (at most 30d wei per
    ///         notify, round-down) is unpayable residue — inert, sweepable
    ///         only as part of the FeeRouter surplus loop, documented.
    function notifyReward() external payable {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        require(msg.sender == feeRouter, "only feeRouter");

        // Update accumulator to now BEFORE mutating the rate — the old rate
        // must pay out for every second up to this exact timestamp.
        _settle(address(0));

        uint64 now_ = uint64(block.timestamp);
        uint128 newRate;
        if (now_ >= periodFinish) {
            // Previous drip fully expired.
            newRate = uint128(msg.value / DRIP_DURATION);
        } else {
            // Roll forward the undistributed remainder of the current drip.
            uint256 remaining = uint256(periodFinish) - now_;
            uint256 leftover = remaining * uint256(rewardRate);
            newRate = uint128((msg.value + leftover) / DRIP_DURATION);
        }
        // A zero rate would silently burn the notification to rounding dust;
        // reject instead. Realistic notifications are orders of magnitude
        // above 30 days in wei (2.592e6).
        require(newRate > 0, "rate dust");

        totalNotified += uint128(msg.value);
        rewardRate = newRate;
        lastUpdateTime = now_;
        periodFinish = now_ + DRIP_DURATION;

        emit RewardNotified(msg.value, newRate);
    }

    /// @notice §9.6 sweep (SR-5): forced ETH above notified-unclaimed
    ///         obligations goes to FeeRouter. Rounding dust inside the
    ///         obligation ledger is never swept (conservative).
    function sweepSurplus() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        uint256 obligations = uint256(totalNotified) - uint256(totalClaimed);
        uint256 bal = address(this).balance;
        require(bal > obligations, "no surplus");
        uint256 surplus = bal - obligations;
        (bool ok, ) = feeRouter.call{value: surplus}("");
        require(ok, "sweep failed");
        emit SurplusSwept(surplus);
    }

    // totalStaked() auto-generated getter (§7 surface).
}
