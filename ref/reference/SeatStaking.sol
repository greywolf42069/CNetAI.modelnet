// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

interface IStakingSeatToken {
    function balanceOf(address) external view returns (uint256);
    function transfer(address to, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
}

/// @title SeatStaking — ModelNet Stage 0 reference implementation
/// @notice Spec §3.6/§1.3, amended by Wolf rulings 2026-12-18 and 2026-12-19.
///         Locking MNST alone earns nothing: the staking fee share is gone
///         (0%), there is no reward accumulator, no drip, no claim, and no
///         ETH path. This contract remains ONLY for forum gating and
///         future host-pay multiplier accounting (staked balances and
///         totalStaked snapshots). Host payroll is NOT in genesis; it ships
///         later after audit as its own stage.
///
///         No lockup of any kind: Wolf ruling 2026-12-18 removed Stage 0
///         successor voting, so the former vote-lock oracle is gone and
///         unstake never consults BountyReserve (deleted 2026-12-19).
///
/// STORAGE LAYOUT (§3.6, normative; Solidity and Huff match exactly):
///   slot 0x00: totalStaked uint128
///   mapping staked: keccak256(addr, 0x01) -> uint128
contract SeatStaking {
    // ------------------------------------------------------------------
    // Constants / immutables
    // ------------------------------------------------------------------

    /// @dev Minimum stake per stake() call: 0.1 MNST LOCKED (Wolf
    ///      2026-12-12). Dust-griefing bound (§9.13).
    uint256 public constant MIN_STAKE = 0.1e18;
    uint256 public immutable minStake;

    /// @dev MNST seat token. Plain ERC-20, no transfer hooks (§9.2).
    IStakingSeatToken public immutable seatToken;

    // ------------------------------------------------------------------
    // Storage
    // ------------------------------------------------------------------

    /// @dev slot 0x00: sum of all staked MNST, checked uint128.
    uint128 public totalStaked;

    /// @dev slot 0x01 mapping: per-account staked MNST, checked uint128.
    ///      Read by frontends/forum gating and by future host-pay
    ///      multiplier snapshots; no reward accounting exists.
    mapping(address => uint128) public staked;

    // ------------------------------------------------------------------
    // Events
    // ------------------------------------------------------------------
    event Staked(address indexed account, uint256 amount);
    event Unstaked(address indexed account, uint256 amount);

    /// @param _seatToken   MNST token.
    /// @param _minStakeWad must equal MIN_STAKE (0.1e18, LOCKED).
    constructor(address _seatToken, uint256 _minStakeWad) {
        require(_seatToken != address(0), "zero token");
        seatToken = IStakingSeatToken(_seatToken);
        require(_minStakeWad == MIN_STAKE, "minStake!=0.1");
        minStake = _minStakeWad;
    }

    // ------------------------------------------------------------------
    // User actions — plain custody stake/unstake, zero yield
    // ------------------------------------------------------------------

    /// @notice Stake MNST. Min-stake 0.1 MNST enforced per call (LOCKED).
    ///         No rewards are accrued; staking only records gating balances.
    function stake(uint256 amount) external {
        require(msg.data.length == 36, "calldata length"); // A158 canonical
        require(amount >= minStake, "below min stake");
        require(amount <= type(uint128).max, "amount overflow");
        staked[msg.sender] += uint128(amount);
        totalStaked += uint128(amount);
        emit Staked(msg.sender, amount);
        // Interaction last; plain ERC-20, no hooks. Custody delta check
        // (A131/A147, BUG-4): credited stake must be backed by tokens
        // actually received. Catches no-move fake tokens and hook-token
        // reentry that unstakes victim custody mid-transferFrom.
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

    /// @notice Unstake anytime. No lockup, no voting, no rewards, no fee.
    function unstake(uint256 amount) external {
        require(msg.data.length == 36, "calldata length"); // A158 canonical
        require(amount > 0, "zero amount");
        require(staked[msg.sender] >= amount, "insufficient stake");
        staked[msg.sender] -= uint128(amount);
        totalStaked -= uint128(amount);
        emit Unstaked(msg.sender, amount);
        uint256 balBefore = seatToken.balanceOf(address(this));
        require(seatToken.transfer(msg.sender, amount), "transfer failed");
        require(balBefore - seatToken.balanceOf(address(this)) == amount, "unstake custody");
    }
}
