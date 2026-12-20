// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

/// @title SeatToken — MNST ("ModelNet Seat"), reference implementation.
/// @notice Plain, boring ERC-20. Fixed supply of 1,071 MNST minted exactly
/// once in the constructor to the three allocation addresses. No mint, no
/// burn-by-admin, no transfer tax, no hooks, no blacklist, no pause, no
/// permit, no owner. Boring on purpose: every exotic token feature is a
/// century-scale liability and a composability break (spec §1.1).
///
/// This is the SOLIDITY REFERENCE for differential fuzzing against the
/// Huff build (spec §9.12). It is test-only and never deployed.
///
/// ---------------------------------------------------------------------------
/// Huff storage layout (spec §3.1, normative for the Huff build; mirrored
/// here in comments only — Solidity's own layout approximates it):
///   slot 0x00: totalSupply (uint256, written once in constructor)
///   mapping balances:   keccak256(addr, 0x01)
///   mapping allowances: keccak256(owner, keccak256(spender, 0x02))
///   name/symbol/decimals: constants in bytecode, returned from code, no slots
///   No owner slot. No paused slot. If a slot isn't listed, it doesn't exist.
/// (LSB-first packing convention of spec §3 does not apply here: single
/// uint256 scalar only.)
/// ---------------------------------------------------------------------------
contract SeatToken {
    // -----------------------------------------------------------------------
    // Constants (bytecode only, no storage slots — spec §3.1)
    // -----------------------------------------------------------------------

    /// @dev Total supply: 1,071 MNST at 18 decimals, fixed forever.
    /// 964 public (INCLUDES the seeder carve — auction inventory is
    /// 964 − carve) + 107 founder vesting (10%). LOCKED Wolf 2026-12-10.
    uint256 private constant TOTAL_SUPPLY = 1071e18;

    /// @dev Founder vesting allocation: 107 MNST (10%). LOCKED.
    uint256 private constant FOUNDER_ALLOCATION = 107e18;

    /// @dev Public allocation the public side is built from: 964 MNST,
    /// of which `seederCarveWad` goes to the LiquiditySeeder and the rest
    /// is the auction inventory. LOCKED split and size (Wolf 2026-12-12).
    uint256 private constant PUBLIC_ALLOCATION = 964e18;

    /// @dev Seeder carve: 222 MNST out of the public 964 (LOCKED Wolf
    /// 2026-12-12). Auction inventory = 964 - 222 = 742 MNST.
    uint256 public constant SEEDER_CARVE = 222e18;
    uint256 public constant AUCTION_ALLOCATION = 742e18;

    // -----------------------------------------------------------------------
    // Storage (mirrors spec §3.1: one scalar + two mappings, nothing else)
    // -----------------------------------------------------------------------

    /// @dev spec slot 0x00. Written once in constructor, never again.
    /// Declared immutable-ish by convention: plain private var set once.
    uint256 private _totalSupply;

    /// @dev spec mapping base 0x01.
    mapping(address => uint256) private _balances;

    /// @dev spec mapping base 0x02 (nested).
    mapping(address => mapping(address => uint256)) private _allowances;

    // -----------------------------------------------------------------------
    // Events (spec §7 — the complete event surface)
    // -----------------------------------------------------------------------

    event Transfer(address indexed from, address indexed to, uint256 value);
    event Approval(address indexed owner, address indexed spender, uint256 value);

    // -----------------------------------------------------------------------
    // Constructor — the only mint that ever happens
    // -----------------------------------------------------------------------

    /// @param auction  SeatAuction address; receives PUBLIC_ALLOCATION − carve.
    /// @param vesting  FounderVesting address; receives FOUNDER_ALLOCATION.
    /// @param seeder   LiquiditySeeder address; receives the carve.
    /// @param seederCarveWad  Carve size in wad. LOCKED 222e18 (Wolf
    ///        2026-12-12); constructor enforces equality so a wrong deploy
    ///        argument cannot silently change the allocation. The Huff
    ///        build bakes 222e18 as a bytecode constant.
    constructor(
        address auction,
        address vesting,
        address seeder,
        uint256 seederCarveWad // LOCKED == SEEDER_CARVE (222e18)
    ) {
        require(auction != address(0), "auction=0");
        require(vesting != address(0), "vesting=0");
        require(seeder != address(0), "seeder=0");
        require(seederCarveWad == SEEDER_CARVE, "carve!=222");

        uint256 auctionInventory = PUBLIC_ALLOCATION - seederCarveWad;

        // Effects before the (nonexistent) interactions: there are no external
        // calls here at all — minting is pure internal bookkeeping.
        _balances[auction] = auctionInventory;
        _balances[vesting] = FOUNDER_ALLOCATION;
        _balances[seeder] = seederCarveWad;
        _totalSupply = TOTAL_SUPPLY;

        emit Transfer(address(0), auction, auctionInventory);
        emit Transfer(address(0), vesting, FOUNDER_ALLOCATION);
        emit Transfer(address(0), seeder, seederCarveWad);
    }

    // -----------------------------------------------------------------------
    // Metadata — constants returned from code, no storage (spec §3.1/§7)
    // -----------------------------------------------------------------------

    function name() external pure returns (string memory) {
        return "ModelNet Seat";
    }

    function symbol() external pure returns (string memory) {
        return "MNST";
    }

    function decimals() external pure returns (uint8) {
        return 18;
    }

    // -----------------------------------------------------------------------
    // ERC-20 reads
    // -----------------------------------------------------------------------

    function totalSupply() external view returns (uint256) {
        return _totalSupply;
    }

    function balanceOf(address account) external view returns (uint256) {
        return _balances[account];
    }

    function allowance(address owner, address spender) external view returns (uint256) {
        return _allowances[owner][spender];
    }

    // -----------------------------------------------------------------------
    // ERC-20 writes — correct, boring semantics (spec §7)
    // -----------------------------------------------------------------------

    function transfer(address to, uint256 amount) external returns (bool) {
        require(msg.data.length == 68, "calldata length"); // A158 canonical
        _transfer(msg.sender, to, amount);
        return true;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        require(msg.data.length == 68, "calldata length"); // A158 canonical
        require(spender != address(0), "spender=0");
        _allowances[msg.sender][spender] = amount;
        emit Approval(msg.sender, spender, amount);
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        require(msg.data.length == 100, "calldata length"); // A158 canonical
        uint256 allowed = _allowances[from][msg.sender];
        // Canonical ERC-20 semantics: an allowance of type(uint256).max is
        // infinite approval and is NOT decremented (saves a slot write and
        // matches OpenZeppelin/Solmate behavior — the de-facto standard
        // integrators expect for a century).
        if (allowed != type(uint256).max) {
            require(allowed >= amount, "allowance");
            unchecked {
                // allowed >= amount proven above; no underflow possible.
                _allowances[from][msg.sender] = allowed - amount;
            }
            emit Approval(from, msg.sender, allowed - amount);
        }
        _transfer(from, to, amount);
        return true;
    }

    // -----------------------------------------------------------------------
    // Internal
    // -----------------------------------------------------------------------

    /// @dev No hooks, no tax, no callbacks. Balance arithmetic only.
    /// Invariant §8.1: sum(balances) == totalSupply forever — preserved here
    /// because the only supply-creating event is the constructor and every
    /// transfer is strictly conservative.
    function _transfer(address from, address to, uint256 amount) internal {
        require(to != address(0), "to=0");
        uint256 fromBal = _balances[from];
        require(fromBal >= amount, "balance");
        unchecked {
            // fromBal >= amount proven; and totalSupply fits comfortably, so
            // the recipient addition cannot overflow uint256.
            _balances[from] = fromBal - amount;
            _balances[to] += amount;
        }
        emit Transfer(from, to, amount);
    }
}
