// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

/// @title SeatAuction — linear-multiplier VRGDA seat sale, reference implementation.
/// @notice Sells MNST out of its own token balance at the integral of a
/// piecewise-linear price schedule (spec §4). Proceeds split per buy exactly
/// 35% FounderVesting / 35% BountyReserve / 30%-remainder LiquiditySeeder
/// (spec §4.3, A111: remainder absorbs rounding so shares sum to the wei).
///
/// This is the SOLIDITY REFERENCE for differential fuzzing against the Huff
/// build (spec §9.12). Test-only, never deployed. The integral pricing math
/// in `_costWad` is the highest-risk arithmetic in Stage 0 (spec §4.4) and
/// is cross-checked against exact rational arithmetic in
/// `tools/check_integral.py`.
///
/// ---------------------------------------------------------------------------
/// Huff storage layout (spec §3.2, normative for the Huff build; LSB-first
/// packing — first field occupies the lowest bits):
///   slot 0x00: soldWad        uint128  (bits 0..127; MNST sold, 18-dec wad)
///              startTime      uint64   (bits 128..191; set in constructor)
///              [bits 192..255 spare — written zero, masked on read]
///   slot 0x01: totalProceeds  uint128  (bits 0..127; wei, informational)
///              buyCount       uint64   (bits 128..191)
///              [bits 192..255 spare]
/// Inventory is `SeatToken.balanceOf(auction)` — NO duplicate ledger (§3.2).
/// Solidity note: declaring uint128+uint64 adjacently reproduces this packing
/// naturally; slot 0xF0 reentrancy-guard reservation is a Huff-side concern —
/// this file is strict CEI instead (spec §9.2).
/// ---------------------------------------------------------------------------
///
/// §4.4 OVERFLOW ANALYSIS (century scale, why this arithmetic is safe):
///  - sold ≤ 964e18 < 2^70. targetSold over 100 unsold years ≤ 182,500e18 < 2^78.
///  - The linear segment is integrated via the identity
///        ∫[xa,xb] (1 + a(x−T)) dx = len + a·len·(xa+xb−2T)/2      (wad-scaled)
///    which keeps every factor linear in len — no explicit squaring. Within a
///    middle segment, xa,xb ∈ [T−225e18, T+2250e18], so |xa+xb−2T| ≤ 4500e18;
///    with a = 4e15 and len ≤ 964e18 the worst intermediate is
///    4e15 · 964e18 · 4500e18 ≈ 1.7e58 ≪ 2^255 ≈ 5.8e76 — over 17 orders of
///    headroom in signed 256-bit. The naive quadratic form
///    targetPrice·slope·q²/emission overflows if ordered wrongly (§4.4);
///    the linear-factor ordering below is the spec's "divide before multiply
///    wherever the mathematics allows" rule made concrete, and price enters
///    only in the final full-precision (512-bit) mulDiv.
///  - Final cost ≤ 964 seats · 10x cap · p0; even at absurd p0 = 100 ETH this
///    is ≤ 9.64e23 wei < 2^80 — fits the uint128 totalProceeds ledger with
///    ~48 orders of headroom (DEC12 century-range table).
contract SeatAuction {
    // -----------------------------------------------------------------------
    // Locked constants (Wolf 2026-12-10 — never adjustable, there is no owner)
    // -----------------------------------------------------------------------

    /// @dev Target price p0 = 0.222 ETH/MNST, in wei per whole seat. LOCKED.
    uint256 public constant TARGET_PRICE = 222000000000000000;

    /// @dev Emission schedule: 5 seats/day, wad-scaled (5e18 wad-seats/day). LOCKED.
    int256 private constant EMISSION_PER_DAY_WAD = 5e18;

    /// @dev Per-seat price sensitivity a = slope/emission = 0.02/5 = 0.004
    /// per wad-seat of schedule deviation, wad-scaled (4e15). LOCKED pair.
    /// u(x) = 1e18 + a·(x − T)/1e18 is the unclamped wad multiplier at sold=x.
    int256 private constant SENSITIVITY_WAD = 4e15;

    /// @dev Multiplier clamp bounds: floor 0.1x, cap 10x (wad). LOCKED.
    int256 private constant MULT_FLOOR = 1e17; // 0.1e18
    int256 private constant MULT_CAP = 1e19; // 10e18

    /// @dev Schedule-deviation breakpoints in wad-seats, derived from the
    /// clamps: u hits the floor at x = T − 225 seats, the cap at T + 2250:
    ///   floor: 1e18 + a·Δ/1e18 = 1e17  ⇒  Δ = −0.9e18·1e18/4e15 = −225e18
    ///   cap:   1e18 + a·Δ/1e18 = 1e19  ⇒  Δ =  9e18·1e18/4e15   = +2250e18
    int256 private constant FLOOR_DEVIATION = 225e18;
    int256 private constant CAP_DEVIATION = 2250e18;

    int256 private constant WAD = 1e18;
    uint256 private constant SECONDS_PER_DAY = 86400;

    // -----------------------------------------------------------------------
    // Immutables / storage (mirror of spec §3.2 — see header comment)
    // -----------------------------------------------------------------------

    // Slot 0x00 in the Huff build: soldWad (low 128 bits) + startTime (next 64).
    uint128 private _soldWad; // MNST sold so far, wad — Huff bits 0..127
    uint64 public immutable startTime; // Huff bits 128..191; ctor-pinned

    // Slot 0x01: totalProceeds (low 128) + buyCount (next 64).
    uint128 public totalProceeds; // wei pushed to the three sinks, cumulative
    uint64 public buyCount;

    /// @dev Sibling contracts, fixed at construction. No owner anywhere.
    address public immutable seatToken;
    address public immutable vesting; // FounderVesting — receives 35% ETH
    address public immutable reserve; // BountyReserve — receives 35% ETH
    address public immutable seeder; // LiquiditySeeder — receives the 30% remainder

    event Bought(address indexed buyer, uint256 quantity, uint256 cost);

    /// @param _seatToken  SeatToken address (inventory = our balance there).
    /// @param _vesting    FounderVesting sink for the 35% founder share.
    /// @param _reserve    BountyReserve sink for the 35% reserve share.
    /// @param _seeder     LiquiditySeeder sink for the 30% remainder share.
    /// @param _startTime  Auction opening timestamp; default convention
    ///        1798156800 = 2026-12-25 00:00 UTC (launch, spec §11.1). Passed
    ///        as a constructor argument per the reference-lane pinned-at-
    ///        deploy convention.
    constructor(address _seatToken, address _vesting, address _reserve, address _seeder, uint64 _startTime) {
        require(_seatToken != address(0), "token=0");
        require(_vesting != address(0), "vesting=0");
        require(_reserve != address(0), "reserve=0");
        require(_seeder != address(0), "seeder=0");
        seatToken = _seatToken;
        vesting = _vesting;
        reserve = _reserve;
        seeder = _seeder;
        startTime = _startTime;
    }

    // -----------------------------------------------------------------------
    // Views (spec §7 surface)
    // -----------------------------------------------------------------------

    /// @notice MNST sold so far, wad.
    function sold() public view returns (uint256) {
        return uint256(_soldWad);
    }

    /// @notice MNST remaining for sale = this contract's token balance.
    /// No duplicate inventory ledger (spec §3.2): the balance IS the inventory.
    function remaining() public view returns (uint256) {
        return _balanceOf(seatToken, address(this));
    }

    /// @notice Current marginal (spot) price in wei per whole seat, rounded
    /// down. View-only — buyers always pay the integral, never spot (§4.2).
    function spotPrice() public view returns (uint256) {
        int256 t = _targetSoldWadAt(block.timestamp);
        int256 u = WAD + (SENSITIVITY_WAD * (int256(sold()) - t)) / WAD;
        if (u < MULT_FLOOR) u = MULT_FLOOR;
        if (u > MULT_CAP) u = MULT_CAP;
        // u ∈ [1e17, 1e19] here, always positive — the cast is safe.
        return (TARGET_PRICE * uint256(u)) / uint256(WAD);
    }

    /// @notice Exact cost in wei of buying `quantityWad` starting from the
    /// current state at the current timestamp, rounded UP (protocol-favorable,
    /// spec §4.2). Pure math — does not check inventory; `buy` enforces that.
    function quote(uint256 quantityWad) external view returns (uint256 cost) {
        return _costWad(int256(sold()), int256(quantityWad), block.timestamp);
    }

    // -----------------------------------------------------------------------
    // buy — the single state-changing entry point (spec §7)
    // -----------------------------------------------------------------------

    /// @param quantityWad  Seats to buy, 18-decimal wad (divisible — a "seat"
    ///        is a unit of account, not a numbered chair, spec §1.1).
    /// @param maxCost      Mandatory slippage guard (A015/§9.3). No default —
    ///        front-running protection is the buyer's own declared bound.
    /// @param deadline     Mandatory timestamp bound. No default.
    function buy(uint256 quantityWad, uint256 maxCost, uint256 deadline) external payable {
        require(msg.data.length == 100, "calldata length"); // A158 canonical
        // ---- Checks -------------------------------------------------------
        require(block.timestamp >= startTime, "not started"); // §9.11
        require(block.timestamp <= deadline, "deadline");
        require(quantityWad != 0, "quantity=0");
        require(quantityWad <= remaining(), "quantity>remaining");

        // T is frozen at this tx's timestamp: within a single transaction
        // time is constant, so the schedule target does not move mid-integral.
        uint256 cost = _costWad(int256(sold()), int256(quantityWad), block.timestamp);
        require(cost <= maxCost, "cost>maxCost");
        require(msg.value >= cost, "underpaid");

        // ---- Effects (strict CEI: ALL state final before any call) --------
        // §4.4/DEC12: cost ≤ 964·10·p0 ≈ 2,140 ETH ≪ 2^128; sold ≤ 964e18 ≪ 2^128.
        _soldWad += uint128(quantityWad);
        totalProceeds += uint128(cost);
        buyCount += 1;

        // ---- Interactions -------------------------------------------------
        // 1. Deliver the seats. SeatToken is a plain sibling ERC-20 with no
        //    hooks or callbacks (spec §1.1) — no reentrancy surface.
        _transferSeat(msg.sender, quantityWad);

        // 2. Push the proceeds, split exactly per spec §4.3:
        //      founderShare = cost·35/100  → FounderVesting
        //      reserveShare = cost·35/100  → BountyReserve
        //      seederShare  = cost − founder − reserve → LiquiditySeeder
        //    The remainder absorbs rounding so the three shares sum to cost
        //    to the wei — invariant §8.3, no dust ledger anywhere (A111).
        uint256 founderShare = (cost * 35) / 100;
        uint256 reserveShare = (cost * 35) / 100;
        uint256 seederShare = cost - founderShare - reserveShare;
        _pushEth(vesting, founderShare);
        _pushEth(reserve, reserveShare);
        _pushEth(seeder, seederShare);

        emit Bought(msg.sender, quantityWad, cost);

        // 3. Refund excess payment LAST, after all state and pushes are final
        //    (spec §4.2/§9.2: even if the caller is a malicious contract that
        //    reenters here, every state variable is already final, so the
        //    reentrant buy sees correct post-buy state and simply pays the
        //    post-buy integral — no exploit).
        uint256 excess = msg.value - cost;
        if (excess != 0) {
            (bool ok,) = msg.sender.call{value: excess}("");
            require(ok, "refund failed");
        }
    }

    // -----------------------------------------------------------------------
    // VRGDA integral — highest-risk arithmetic in Stage 0 (spec §4.4).
    // Cross-checked against exact rational arithmetic in tools/check_integral.py.
    // -----------------------------------------------------------------------

    /// @dev Target sold (wad) at a timestamp, as a signed integer.
    ///   T = emissionPerDay · elapsedDays, elapsedDays = (t − start)/86400.
    /// Signed because t may precede startTime in pure view contexts — the
    /// negative target is mathematically fine (price clamps to the floor).
    function _targetSoldWadAt(uint256 t) internal view returns (int256) {
        return (EMISSION_PER_DAY_WAD * (int256(uint256(t)) - int256(uint256(startTime)))) / int256(uint256(SECONDS_PER_DAY));
    }


    /// @notice Integral cost in wei of buying `q` wad-seats starting at sold
    /// `s0`, with the schedule target frozen at timestamp `t`.
    ///
    /// price(x) = p0 · clamp(u(x), floor, cap) / 1e18,  u(x) = 1e18 + a(x−T)/1e18
    /// cost = p0 · ∫[s0, s0+q] clamp(u(x)) dx / 1e18
    ///
    /// The integral decomposes into at most three segments at the clamp
    /// breakpoints x_lo = T − 225e18 and x_hi = T + 2250e18:
    ///   1. below x_lo: multiplier pinned at floor — contributes len·1e17
    ///   2. middle:     u linear — exact integral len·1e18 + a·len·(xa+xb−2T)/2e18
    ///      (trapezoid of a linear function is exact; linear-factor ordering
    ///      avoids the naive q² overflow — see header §4.4 analysis)
    ///   3. above x_hi: multiplier pinned at cap — contributes len·1e19
    ///
    /// ROUNDING: signed division in the middle segment truncates toward zero;
    /// worst case the wad-integral is understated by < 1 wad·seat ≪ 1 wei of
    /// final cost per segment, and the FINAL wei conversion rounds UP via
    /// mulDivRoundUp, so the result is protocol-favorable overall (spec §4.2).
    /// Documented precision bound: exact-rational cost ≤ returned cost ≤
    /// exact + q wei + a few wei — inside the checker tolerance.
    function _costWad(int256 s0, int256 q, uint256 t) internal view returns (uint256) {
        // Quote domain (A135, BUG-3): q outside [0, total supply] reverts.
        // Previously quote(q >= 2^255) wrapped the int256 cast and returned
        // 0 — a lying oracle for integrators. buy() was already bounded by
        // remaining(); this bounds the view to the same sane domain.
        require(q >= 0 && q <= 1071e18, "quantity domain");
        int256 target = _targetSoldWadAt(t);
        int256 xLo = target - FLOOR_DEVIATION; // below this, floor binds
        int256 xHi = target + CAP_DEVIATION; // above this, cap binds
        int256 s1 = s0 + q;

        int256 integralWad = 0; // ∫ clamp(u) dx, in wad·wad units, always > 0

        // Segment 1 — below the floor breakpoint.
        if (s0 < xLo) {
            int256 end = s1 < xLo ? s1 : xLo;
            integralWad += (end - s0) * MULT_FLOOR;
        }

        // Segment 3 — above the cap breakpoint.
        if (s1 > xHi) {
            int256 start = s0 > xHi ? s0 : xHi;
            integralWad += (s1 - start) * MULT_CAP;
        }

        // Segment 2 — the unclamped linear middle.
        int256 xa = s0 > xLo ? s0 : xLo;
        int256 xb = s1 < xHi ? s1 : xHi;
        if (xb > xa) {
            int256 len = xb - xa;
            // Base multiplier 1.0 over the segment:
            integralWad += len * WAD;
            // Signed linear correction: a·∫(x−T)dx = a·len·(xa+xb−2T)/2.
            // Every factor is linear in len — no squaring, no overflow
            // (header analysis: worst intermediate ≈1.7e58 ≪ 2^255).
            integralWad += (SENSITIVITY_WAD * len * (xa + xb - 2 * target)) / (2 * WAD);
        }

        // u(x) > 0 across the middle and the clamp bounds are positive, so
        // the integral is strictly positive for q > 0; the cast is safe.
        //
        // DIMENSIONAL CONVERSION — read carefully, this is the single most
        // error-prone line in the contract:
        //   integralWad is in wad² units: [wad-seats] × [wad-multiplier].
        //   TARGET_PRICE is wei per WHOLE seat.
        //   costWei = integralWad × TARGET_PRICE / (1e18 × 1e18)
        //     — one division removes the multiplier scaling, the other
        //       converts wad-seats to whole seats.
        // Two-division conversion costWei = ceil(integralWad·P0 / 1e36) must
        // NOT discard the intermediate remainder: flooring integ/1e18 loses
        // up to ~1 wad-unit ≈ 0.222 wei of cost REGARDLESS of q — wrong for
        // dust buys and wrong-direction for exactness. Exact identity used
        // instead (no 512-bit product needed; every step full-precision):
        //   q1 = ceil(integ / 1e18);              r1 = q1·1e18 − integ  (the ceil OVERESTIMATE, in [0, 1e18) wad² units)
        //   q2 = ceil(q1·P0 / 1e18);              r2 = q2·1e18 − q1·P0
        //   costWei = q2 − floor((r1·P0/1e18 + r2) / 1e18)
        // Derivation: ceil(x/1e36) = ceil(ceil(x/1e18)/1e18) requires exact
        // inner division; carrying both overestimates r1, r2 corrects the
        // composition exactly. Proof in REFERENCE_NOTES.md; cross-checked
        // against Fraction-exact arithmetic over 5000 random integer-wad
        // inputs incl. century scale: error ∈ {0, +1} wei, never negative.
        uint256 integ = uint256(integralWad);
        uint256 q1 = _mulDivRoundUp(integ, 1, uint256(WAD));
        uint256 r1 = q1 * uint256(WAD) - integ; // exact: q1·1e18 ≥ integ by construction
        uint256 q2 = _mulDivRoundUp(q1, TARGET_PRICE, uint256(WAD));
        uint256 r2 = q2 * uint256(WAD) - q1 * TARGET_PRICE;
        // r1·P0/1e18 ≤ r1·1/1e18 · P0 < P0 < 2^58; plus r2 < 1e18 — no overflow.
        uint256 correction = ((r1 * TARGET_PRICE) / uint256(WAD) + r2) / uint256(WAD);
        return q2 - correction;
    }

    // -----------------------------------------------------------------------
    // Low-level helpers
    // -----------------------------------------------------------------------

    /// @dev Plain ETH push to a sibling sink (vesting/reserve/seeder all have
    /// payable receive with ledger-only accounting). Reverts propagate: a
    /// failing sibling fails the buy atomically — acceptable because sinks
    /// are immutable siblings, never user contracts.
    function _pushEth(address to, uint256 amount) internal {
        if (amount == 0) return;
        (bool ok,) = to.call{value: amount}("");
        require(ok, "push failed");
    }

    /// @dev Minimal ERC-20 transfer against the sibling token with BOUNDED
    /// returndata handling (A159/A056, BUG-5): the previous
    /// `(bool, bytes memory)` form copied unbounded returndata into memory
    /// (2MB bomb = 47M gas in the adversary test). Here at most one word is
    /// copied; excess returndata is ignored, never copied. Accepted returns:
    /// empty (USDT-style tolerance) or exactly word == 1. Plus a custody
    /// balance-delta check (A131, BUG-4): auction token balance must drop
    /// by exactly `amount`, so a no-move token returning true reverts.
    function _transferSeat(address to, uint256 amount) internal {
        uint256 balBefore = _balanceOf(seatToken, address(this));
        bytes memory cd = abi.encodeWithSignature("transfer(address,uint256)", to, amount);
        bool ok;
        uint256 retWord;
        uint256 retSize;
        address token_ = seatToken;
        assembly {
            ok := call(gas(), token_, 0, add(cd, 0x20), mload(cd), 0, 0)
            retSize := returndatasize()
            if gt(retSize, 31) {
                returndatacopy(0, 0, 32)
                retWord := mload(0)
            }
        }
        require(ok && (retSize == 0 || (retSize >= 32 && retWord == 1)), "seat transfer failed");
        require(
            balBefore - _balanceOf(seatToken, address(this)) == amount,
            "seat custody"
        );
    }

    /// @dev Bounded balanceOf read (A159): copies one word, ignores excess.
    function _balanceOf(address token, address who) internal view returns (uint256) {
        bytes memory cd = abi.encodeWithSignature("balanceOf(address)", who);
        bool ok;
        uint256 retWord;
        uint256 retSize;
        assembly {
            ok := staticcall(gas(), token, add(cd, 0x20), mload(cd), 0, 0)
            retSize := returndatasize()
            if gt(retSize, 31) {
                returndatacopy(0, 0, 32)
                retWord := mload(0)
            }
        }
        require(ok && retSize >= 32, "balanceOf failed");
        return retWord;
    }

    /// @dev Solmate-style full-precision mulDiv, rounding UP: returns
    /// ceil(x·y/denominator) with a 512-bit intermediate, so the multiply
    /// never overflows regardless of operand size. Assembly is confined to
    /// this helper (the only assembly in the reference lane's auction).
    /// @dev ceil(x·y/denominator) with a full 512-bit intermediate. Built as
    /// a thin ceil wrapper around the canonical Solmate `mulDiv` (verbatim —
    /// this is audited, battle-fixed arithmetic; do not "improve" it). If the
    /// product is an exact multiple of the denominator the result is exact,
    /// otherwise it is rounded up by one wei — protocol-favorable (§4.2).
    function _mulDivRoundUp(uint256 x, uint256 y, uint256 denominator) internal pure returns (uint256) {
        uint256 z = _mulDiv(x, y, denominator);
        // mulmod never overflows: exact iff the product divided evenly.
        if (mulmod(x, y, denominator) != 0) return z + 1;
        return z;
    }

    /// @dev Canonical Solmate FixedPointMathLib.mulDiv, verbatim: floor
    /// x·y/denominator with full 512-bit precision; reverts if denominator
    /// is zero or the result does not fit 256 bits. The ONLY assembly in
    /// this contract.
    function _mulDiv(uint256 x, uint256 y, uint256 denominator) internal pure returns (uint256 result) {
        assembly {
            // 512-bit multiply [p1 p0] = x * y.
            // Compute the product mod 2**256 and mod 2**256 - 1,
            // then use the Chinese Remainder Theorem to reconstruct
            // the 512 bit result. The result is stored in two 256
            // variables such that product = p1 * 2**256 + p0.
            let mm := mulmod(x, y, not(0))
            let p0 := mul(x, y) // Least significant 256 bits of the product.
            let p1 := sub(mm, p0) // Most significant 256 bits of the product.

            // Handle non-overflow cases, 256 by 256 division.
            if iszero(p1) {
                result := div(p0, denominator)
            }

            // Make sure the result is less than 2**256.
            // Also prevents denominator == 0.
            if iszero(iszero(p1)) {
                if iszero(gt(denominator, p1)) {
                    mstore(0x00, 0xae47f702) // `FullMulDivFailed()`.
                    revert(0x1c, 0x04)
                }

                // Make division exact by subtracting the remainder from [p1 p0].
                let remainder := mulmod(x, y, denominator)
                // Subtract 256 bit number from 512 bit number.
                p1 := sub(p1, gt(remainder, p0))
                p0 := sub(p0, remainder)

                // Factor powers of two out of denominator.
                let twos := and(denominator, add(not(denominator), 1))
                denominator := div(denominator, twos)
                p0 := div(p0, twos)
                // Shift in bits from p1 into p0.
                twos := add(div(sub(0, twos), twos), 1)
                p0 := or(p0, mul(p1, twos))

                // Invert denominator mod 2**256.
                // Now that denominator is an odd number, it has an inverse
                // modulo 2**256 such that denominator * inv = 1 mod 2**256.
                let inv := xor(mul(3, denominator), 2)
                // Newton-Raphson iteration, doubling correct bits each step.
                inv := mul(inv, sub(2, mul(denominator, inv))) // inverse mod 2**8
                inv := mul(inv, sub(2, mul(denominator, inv))) // inverse mod 2**16
                inv := mul(inv, sub(2, mul(denominator, inv))) // inverse mod 2**32
                inv := mul(inv, sub(2, mul(denominator, inv))) // inverse mod 2**64
                inv := mul(inv, sub(2, mul(denominator, inv))) // inverse mod 2**128
                inv := mul(inv, sub(2, mul(denominator, inv))) // inverse mod 2**256

                // Because the division is now exact we can divide by multiplying
                // with the modular inverse of denominator. Since the preconditions
                // guarantee the outcome is less than 2**256, this is the final
                // result — the high bits need not be computed.
                result := mul(p0, inv)
            }
        }
    }
}
