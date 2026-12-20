// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

/// @title LiquiditySeeder — Uniswap V2 seeding with burned LP, reference implementation.
/// @notice THE ONE Solidity contract in a Huff system (spec §1): it must talk
/// to the Uniswap V2 factory/pair/router ABI surface, which is wide and
/// error-prone in raw Huff, and it is not a hot path. Ownerless, permissionless,
/// no admin. LP tokens are minted straight to the burn address in the same
/// transaction they are created (invariant §8.9) — the seeder NEVER holds LP.
///
/// Interfaces are declared inline (self-contained, no external imports — the
/// reference lane ships zero dependencies).
///
/// ---------------------------------------------------------------------------
/// Storage layout (spec §3.8 — amended by Wolf rulings 2026-12-18/19;
/// declaration order):
///   slot 0x00: pair          address (160 bits, LSB) | seeded bool (bit 160)
///   slot 0x01: pendingEth    uint128  (ledger of auction/depth proceeds; NOT balance)
///   slot 0x02: pendingSeat   uint128  (ledger of MNST carve held)
///   slot 0x03: referencePrice uint256 (last protocol price, wei per whole seat)
/// Immutables (bytecode, no slots): seatToken, seatAuction, uniswapFactory,
/// uniswapRouter, weth.
/// ---------------------------------------------------------------------------
///
/// ACCOUNTING DOCTRINE (spec §9.6): `receive()` adds msg.value to the
/// pendingEth ledger and that is the ONLY accounting entry point for ETH.
/// `address(this).balance` is never read for accounting — forced ETH
/// (selfdestruct/coinbase/pre-funded CREATE2) is inert surplus, never
/// deployed into the pool or spent by buybackBurn. MNST accounting is the
/// lazy-initialized pendingSeat ledger documented at `_syncSeatLedger` —
/// read the deviation note there before touching this file.
///
/// DEPTH MECHANICS (Wolf ruling 2026-12-19): the 65% seat-proceeds share
/// (LiquiditySeeder remainder from SeatAuction) and the (100-X)% FeeRouter
/// depth share both arrive in `receive()` -> pendingEth. While the 222-seat
/// carve lasts, ETH pairs with MNST into burned LP through seed() and
/// addLiquidity(). Once the carve is exhausted (`pendingSeat == 0`,
/// terminal), ETH can never pair into LP again. It stays in the pendingEth
/// ledger and is released ONLY through buybackBurn(): a capped, bounded
/// swap to the burn address. There is NO sweep-to-FeeRouter path: sweeping
/// residue back into FeeRouter would let the founder skim X% each cycle and
/// loop depth ETH forever (capture leak).
///
/// BUYBACK SAFETY (adversarial review 2026-12-19):
///   - only seeded && pendingSeat == 0 (never competes with LP pairing);
///   - only the pendingEth ledger is spent; forced ETH stays inert;
///   - huge forced-ETH/balance divergence cannot corrupt accounting;
///   - per-call cap = 1% of the WETH reserve (`rWeth / 100`), so a single
///     call can never dominate the pool;
///   - pool spot price must be within +/-5% of the stored protocol
///     referencePrice (last auction marginal while the oracle was live);
///     outside the band the call reverts cleanly and ETH accumulates. This
///     is the strict release rule: no trade at a manipulated or stale price;
///   - min-out is computed in-contract from pair reserves via the Uniswap
///     V2 constant-product formula with 0.3% fee, then relaxed by at most
///     MAX_DEVIATION_WAD (5%). Both the band and min-out must hold;
///   - ledger is debited before the router call (CEI / reentrancy-safe);
///   - missing pair or zero reserves revert cleanly with the ledger intact.
///   If the pool was already inside the band, a same-block sandwich is
///   bounded to <=~8.2% of the call's ETH input (<=~0.082% of pool WETH
///   reserve at the 1% cap). The band check does not prevent an attacker
///   from first moving an out-of-band pool into the band; per-call spend
///   is still capped at 1% of the current WETH reserve and min-out at 5%
///   below the in-contract reserve quote (see Attacks2Seeder buyback tests).
///
/// The symmetric residue is NOT swept and is bounded: if the ETH leg runs
/// dry with seats left (sales stall, or sellout at a pool price where the
/// ETH trickle pairs fewer seats than remain), leftover `pendingSeat` — at
/// most the 222-seat carve minus what deployed — stays inert in this
/// contract forever. It cannot be skimmed (no transfer path exists), LP-burn
/// invariant §8.9 is unaffected, and sweeping seats to FeeRouter would
/// strand them there instead (FeeRouter has no sell path), so inert-in-place
/// is the honest bound. Seat donations after ledger sync strand the same
/// way (A153).
/// @dev Canonical mainnet WETH9 surface, only the functions used here.
interface IWETH9 {
    function deposit() external payable;
    function approve(address spender, uint256 amount) external returns (bool);
}

interface IUniswapV2Factory {
    function createPair(address tokenA, address tokenB) external returns (address pair);
    function getPair(address tokenA, address tokenB) external view returns (address pair);
}

/// @dev Canonical UniswapV2Router02 surface, only addLiquidityETH and the
/// capped buyback swap are used. Everything liquidity/trade-shaped goes
/// through it so optimal-amounts and swap math stay in Uniswap's own
/// audited code where possible.
interface IUniswapV2Router02 {
    function addLiquidityETH(
        address token,
        uint256 amountTokenDesired,
        uint256 amountTokenMin,
        uint256 amountETHMin,
        address to,
        uint256 deadline
    ) external payable returns (uint256 amountToken, uint256 amountETH, uint256 liquidity);
    function swapExactETHForTokens(
        uint256 amountOutMin,
        address[] calldata path,
        address to,
        uint256 deadline
    ) external payable returns (uint256[] memory amounts);
}

interface IUniswapV2Pair {
    function getReserves() external view returns (uint112 reserve0, uint112 reserve1, uint32 blockTimestampLast);
    function token0() external view returns (address);
    function balanceOf(address) external view returns (uint256);
}

/// @dev Minimal reads against sibling Stage-0 contracts.
interface ISeatAuction {
    function sold() external view returns (uint256);
    function remaining() external view returns (uint256);
    function spotPrice() external view returns (uint256);
}

interface IERC20 {
    function balanceOf(address) external view returns (uint256);
    function approve(address, uint256) external returns (bool);
}

contract LiquiditySeeder {
    // -----------------------------------------------------------------------
    // Inline minimal interfaces — no imports (reference lane is self-contained)
    // -----------------------------------------------------------------------

    // -----------------------------------------------------------------------
    // Constants / immutables
    // -----------------------------------------------------------------------

    /// @dev LP burn destination. Invariant §8.9: LP minted in a tx is
    /// transferred here IN THE SAME TRANSACTION; seeder LP balance is zero
    /// after every call. 0x…dEaD is the ecosystem-canonical burn address.
    address public constant LP_BURN = 0x000000000000000000000000000000000000dEaD;

    /// @dev Seed trigger: 111 whole seats must be sold (spec §1/§11.1 step 3).
    uint256 public constant SEED_TRIGGER_WAD = 111e18;

    /// @dev Deviation bound for follow-on adds: revert if pool spot deviates
    /// from the auction marginal price by more than 5% (spec §9.9, bound
    /// applied on addLiquidity — see note there; on seed the pool does not
    /// yet exist, so the seed ratio is free by construction and is set from
    /// the marginal price directly).
    uint256 public constant MAX_DEVIATION_WAD = 0.05e18; // 5%

    /// @dev Stage-0 siblings (immutables — bytecode, no storage slots, §3.8).
    address public immutable seatToken;
    address public immutable seatAuction;
    IUniswapV2Factory public immutable uniswapFactory;

    /// @dev Router and WETH. NOTE — deviation from the shared wiring
    /// convention: the convention constructor is (seatToken, seatAuction,
    /// uniswapFactory) but Uniswap V2 is ERC20/ERC20, so seeding ETH requires
    /// WETH and the router for optimal-amount liquidity addition. These are
    /// therefore additional constructor arguments, pinned at deploy time.
    /// Canonical mainnet values (documented defaults, spec §1.2a/§11.1):
    ///   factory 0x5C69bEe701ef814a2B6a3EDD4B1652CB9cc5aA6f
    ///   router  0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D
    ///   WETH    0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2
    IUniswapV2Router02 public immutable uniswapRouter;
    IWETH9 public immutable weth;

    /// @dev Per-call buyback cap: 1% of the pair's WETH reserve. Chosen so
    /// a call moves pool price by <=~0.6% (before arbs) and an in-band
    /// same-block sandwich stays <=~8.2% of the call input. A constant
    /// (not a setter) so nobody can widen the release rule; an out-of-band
    /// pool moved into the band is still bounded by this 1% spend cap.
    uint256 public constant BUYBACK_CAP_BPS_OF_WETH = 100; // 1% = 100 bps

    // -----------------------------------------------------------------------
    // Storage — declaration order matches spec §3.8 exactly.
    // -----------------------------------------------------------------------

    // slot 0x00: pair (low 160 bits) | seeded (bit 160) — Solidity packs
    // address+bool into one slot naturally when declared adjacently.
    address public pair;
    bool public seeded;

    // slot 0x01: ETH ledger of auction proceeds pushed here. NEVER balance.
    uint128 public pendingEth;

    // slot 0x02: MNST carve ledger — see _syncSeatLedger deviation note.
    uint128 public pendingSeat;

    bool private _seatLedgerInit; // packs into slot 0x02's spare bits (128..135)

    // slot 0x03: last protocol reference price, wei per whole seat. Written
    // only by seed() and addLiquidity() while the auction oracle is live;
    // buybackBurn() requires the pool spot to stay within +/-5% of it.
    uint256 public referencePrice;

    // -----------------------------------------------------------------------
    // Events (spec §7 surface)
    // -----------------------------------------------------------------------

    event Seeded(uint256 eth, uint256 seat, uint256 lpBurned);
    event LiquidityAdded(uint256 eth, uint256 seat, uint256 lpBurned);
    event BuybackBurned(uint256 ethSpent, uint256 minOut, uint256 seatsBurned);

    /// @param _seatToken   SeatToken (MNST) address.
    /// @param _seatAuction SeatAuction address (price oracle of record, §9.9).
    /// @param _uniswapFactory Uniswap V2 factory — mainnet canonical
    ///        0x5C69bEe701ef814a2B6a3EDD4B1652CB9cc5aA6f.
    /// @param _uniswapRouter Uniswap V2 Router02 — mainnet canonical
    ///        0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D. (Extra ctor arg vs
    ///        the wiring convention — see immutable note above.)
    /// @param _weth        WETH9 — mainnet canonical
    ///        0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2.
    constructor(
        address _seatToken,
        address _seatAuction,
        address _uniswapFactory,
        address _uniswapRouter,
        address _weth
    ) {
        require(_seatToken != address(0), "token=0");
        require(_seatAuction != address(0), "auction=0");
        require(_uniswapFactory != address(0), "factory=0");
        require(_uniswapRouter != address(0), "router=0");
        require(_weth != address(0), "weth=0");
        seatToken = _seatToken;
        seatAuction = _seatAuction;
        uniswapFactory = IUniswapV2Factory(_uniswapFactory);
        uniswapRouter = IUniswapV2Router02(_uniswapRouter);
        weth = IWETH9(_weth);
    }

    // -----------------------------------------------------------------------
    // receive — the ONLY ETH accounting entry point (spec §3.8)
    // -----------------------------------------------------------------------

    /// @notice SeatAuction pushes its 65% remainder share and FeeRouter
    /// pushes its (100-X)% depth share here. Ledger accounting only —
    /// `address(this).balance` is never consulted (§9.6: forced ETH is
    /// inert surplus and must not corrupt accounting).
    receive() external payable {
        // Century-range proof (DEC12_CORE_PROOFS): worst-case cumulative
        // seeder share is bounded by total ETH supply (~2^88 wei), which fits
        // uint128 with ≥ 10^12x headroom. The += cannot overflow.
        pendingEth += uint128(msg.value);
    }

    // -----------------------------------------------------------------------
    // seed — one-shot pair creation at the VRGDA marginal price
    // -----------------------------------------------------------------------

    /// @notice Permissionless, callable exactly once, only after 111 seats
    /// are sold (spec §1/§11.1 step 3). Creates the MNST/WETH pair, wraps the
    /// entire pendingEth ledger to WETH, and seeds the pair at the auction's
    /// marginal (spot) price — the price oracle of record (§9.9). LP tokens
    /// are minted directly to the burn address by passing it as `to` —
    /// invariant §8.9 holds by construction, asserted anyway.
    ///
    /// RATIO: price is wei per whole seat; per wad-seat the ETH cost is
    /// price/1e18. We deploy min(pendingEth, ethFor(pendingSeat)) worth:
    /// whichever leg binds determines the other at exactly the marginal
    /// ratio; the unused remainder stays on the ledger for later
    /// `addLiquidity` calls. No skim anywhere.
    function seed() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        // ---- Checks --------------------------------------------------------
        require(!seeded, "already seeded");
        require(ISeatAuction(seatAuction).sold() >= SEED_TRIGGER_WAD, "trigger: <111 sold");

        _syncSeatLedger();
        uint256 ethLedger = pendingEth;
        uint256 seatLedger = pendingSeat;
        require(ethLedger != 0, "no ETH");
        require(seatLedger != 0, "no MNST");

        uint256 price = ISeatAuction(seatAuction).spotPrice(); // wei per whole seat
        require(price != 0, "price=0");

        // Compute balanced amounts at the marginal price.
        //   ethFor(seats) = seats · price / 1e18
        //   seatsFor(eth) = eth · 1e18 / price
        uint256 seatNeeded = (ethLedger * 1e18) / price; // seats the ETH leg can balance
        uint256 seatAmt;
        uint256 ethAmt;
        if (seatNeeded >= seatLedger) {
            // Seat-limited: deploy the whole carve, sized ETH down.
            seatAmt = seatLedger;
            ethAmt = (seatLedger * price) / 1e18;
            if (ethAmt == 0) ethAmt = 1; // degenerate rounding edge; ledger covers it
        } else {
            // ETH-limited: deploy the whole ETH ledger, seats sized down.
            ethAmt = ethLedger;
            seatAmt = seatNeeded;
        }
        require(seatAmt != 0, "amounts dust");

        // ---- Fake-pair defense (A153, BUG-7, adversary lane 2026-12-12) ---
        // createPair REVERTS if the pair already exists, and anyone can
        // create the MNST/WETH pair for gas cost before the trigger. The
        // previous unconditional createPair therefore bricked seeding
        // FOREVER (pending ETH/MNST trapped; addLiquidity requires seeded).
        // Fix: adopt an existing pair via getPair. Empty / one-sided-dust
        // pair: seed at marginal ratio with exact mins (router treats
        // either-zero reserves as empty; dust donates into the pool).
        // Pair with real liquidity: pool price must be within the 5%
        // deviation bound of marginal (same bound as addLiquidity), mins
        // relax to 99% and unused amounts are re-credited like
        // addLiquidity. Rigged beyond 5%: seed reverts cleanly with
        // ledgers intact and is retryable once arbs correct the ratio —
        // blocked, never bricked. Residual: attacker maintaining a rigged
        // tiny pool can grief-delay seeding; correcting a tiny pool is
        // cheap for arbs and the seed tx belongs in a private bundle.
        address existingPair = uniswapFactory.getPair(seatToken, address(weth));
        bool existingLiquidity = false;
        if (existingPair != address(0)) {
            pair = existingPair;
            (uint256 rSeat, uint256 rWeth) = _reservesSeatEth();
            if (rSeat != 0 && rWeth != 0) {
                existingLiquidity = true;
                uint256 poolPrice = (rWeth * 1e18) / rSeat;
                uint256 hi = price + (price * MAX_DEVIATION_WAD) / 1e18;
                uint256 lo = price - (price * MAX_DEVIATION_WAD) / 1e18;
                require(poolPrice <= hi && poolPrice >= lo, "deviation>5%");
            }
        }

        // ---- Effects (CEI: ledger debited before any external call) --------
        // Overflow note: debits are bounded by the ledgers themselves.
        pendingEth = uint128(ethLedger - ethAmt);
        pendingSeat = uint128(seatLedger - seatAmt);
        seeded = true;
        referencePrice = price; // last protocol price (wei per whole seat)
        if (existingPair == address(0)) {
            pair = uniswapFactory.createPair(seatToken, address(weth));
            require(pair != address(0), "pair=0");
        }

        // ---- Interactions ---------------------------------------------------
        // Router02 addLiquidityETH wraps msg.value into WETH itself.
        // Fresh/empty pool: mins = exact computed amounts (any deviation
        // means something is fundamentally wrong; revert atomically).
        // Existing-liquidity pool: 94% mins (amounts sized at marginal,
        // pool ratio may differ by up to the 5% deviation bound, so the
        // router fill fraction can be as low as 1/1.05 = 95.2%; 94% mins
        // pass with slack), unused re-credited below. LP minted straight to LP_BURN via `to`:
        // invariant §8.9 holds by construction, asserted anyway.
        uint256 seatBalBefore = IERC20(seatToken).balanceOf(address(this));
        require(IERC20(seatToken).approve(address(uniswapRouter), seatAmt), "approve seat");

        (uint256 usedSeat, uint256 usedEth, uint256 lp) = uniswapRouter.addLiquidityETH{value: ethAmt}(
            seatToken,
            seatAmt,
            existingLiquidity ? (seatAmt * 94) / 100 : seatAmt,
            existingLiquidity ? (ethAmt * 94) / 100 : ethAmt,
            LP_BURN,
            block.timestamp
        );
        if (!existingLiquidity) {
            require(usedSeat == seatAmt && usedEth == ethAmt, "ratio drift");
        } else {
            if (usedSeat < seatAmt) {
                pendingSeat += uint128(seatAmt - usedSeat);
                // Allowance hygiene (SR-10 review LOW): a partial fill
                // leaves (seatAmt - usedSeat) router allowance standing.
                // Canonical Router02 only pulls from msg.sender so nobody
                // else can spend it, but reset to zero anyway — free.
                require(IERC20(seatToken).approve(address(uniswapRouter), 0), "approve reset");
            }
            // ETH side needs NO adjustment (BUG-10, security review
            // 2026-12-13): the ledger was debited ethAmt above and the
            // router's excess-ETH refund lands in receive(), which
            // re-credits pendingEth by exactly (ethAmt - usedEth) — net
            // ledger decrease is usedEth, matching the balance. The old
            // code subtracted the refund a second time, stranding it
            // (ledger < balance, no sweep exists to recover it).
        }
        // Custody delta (A131): seats that left must equal usedSeat.
        require(
            seatBalBefore - IERC20(seatToken).balanceOf(address(this)) == usedSeat,
            "seat custody"
        );
        require(IUniswapV2Pair(pair).balanceOf(address(this)) == 0, "LP held");

        emit Seeded(usedEth, usedSeat, lp);
    }

    // -----------------------------------------------------------------------
    // addLiquidity — permissionless follow-on adds at the pool ratio
    // -----------------------------------------------------------------------

    /// @notice Adds accumulated pendingEth + pendingSeat at the CURRENT pool
    /// ratio (optimal amounts), LP burned in the same tx. Permissionless.
    ///
    /// DEVIATION BOUND (spec §9.9): reverts if pool spot deviates from the
    /// auction marginal price by more than 5% — while the auction still has
    /// inventory. Once the auction is sold out (`remaining() == 0`) the
    /// marginal price is undefined as an oracle and the check is skipped:
    /// post-sellout the pool price IS the market price. Documented plainly.
    /// (On seed() this check cannot apply — the pool does not exist yet, so
    /// the seed ratio is free by construction and set from the marginal price.)
    function addLiquidity() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        require(seeded, "not seeded");
        _syncSeatLedger();
        uint256 ethLedger = pendingEth;
        uint256 seatLedger = pendingSeat;
        require(ethLedger != 0 && seatLedger != 0, "nothing pending");

        // Deviation bound while the auction oracle is live. Track the last
        // oracle marginal as referencePrice for post-exhaustion buybacks.
        uint256 liveMarginal = 0;
        if (ISeatAuction(seatAuction).remaining() != 0) {
            uint256 marginal = ISeatAuction(seatAuction).spotPrice(); // wei per whole seat
            if (marginal != 0) {
                liveMarginal = marginal;
                (uint256 rSeat, uint256 rWeth) = _reservesSeatEth();
                // pool spot: wei per whole seat = rWeth · 1e18 / rSeat
                if (rSeat != 0 && rWeth != 0) {
                    uint256 poolPrice = (uint256(rWeth) * 1e18) / uint256(rSeat);
                    uint256 hi = marginal + (marginal * MAX_DEVIATION_WAD) / 1e18;
                    uint256 lo = marginal - (marginal * MAX_DEVIATION_WAD) / 1e18;
                    require(poolPrice <= hi && poolPrice >= lo, "deviation>5%");
                }
            }
        }

        // Optimal amounts at the current pool ratio. token = MNST, ETH side
        // is wrapped by the router. ratio: seats per wei-eth = rSeat/rWeth.
        (uint256 rSeat, uint256 rWeth) = _reservesSeatEth();
        require(rSeat != 0 && rWeth != 0, "empty pool");
        // seatFor(eth) = eth · rSeat / rWeth; ethFor(seat) = seat · rWeth / rSeat
        uint256 seatNeeded = (ethLedger * rSeat) / rWeth;
        uint256 seatAmt;
        uint256 ethAmt;
        if (seatNeeded >= seatLedger) {
            seatAmt = seatLedger;
            ethAmt = (seatLedger * rWeth) / rSeat;
            if (ethAmt == 0) ethAmt = 1;
        } else {
            ethAmt = ethLedger;
            seatAmt = seatNeeded;
        }
        require(seatAmt != 0 && ethAmt != 0, "amounts dust");

        // ---- Effects before interactions (CEI) ------------------------------
        pendingEth = uint128(ethLedger - ethAmt);
        pendingSeat = uint128(seatLedger - seatAmt);
        if (liveMarginal != 0) referencePrice = liveMarginal;

        // ---- Interactions ----------------------------------------------------
        // 1% slack on the mins: adds are small relative to the pool by design
        // (65% of seat proceeds plus fee depth are dripped in, §9.9) and the
        // amounts were computed from the same reserves the router reads — but
        // a same-block swap can shift reserves slightly. The 5%-deviation
        // pre-check bounds how far off-oracle the fill can be; the slack
        // merely avoids noise reverts. Exactness is still enforced by the
        // ledger debits above.
        uint256 seatBalBefore = IERC20(seatToken).balanceOf(address(this));
        require(IERC20(seatToken).approve(address(uniswapRouter), seatAmt), "approve seat");
        uint256 minSeat = (seatAmt * 99) / 100;
        uint256 minEth = (ethAmt * 99) / 100;
        (uint256 usedSeat, uint256 usedEth, uint256 lp) = uniswapRouter.addLiquidityETH{value: ethAmt}(
            seatToken, seatAmt, minSeat, minEth, LP_BURN, block.timestamp
        );

        // If the router consumed less than the debited amounts (ratio rounding
        // in the pool's favor region), the unconsumed difference is returned
        // to the ledger — no skim anywhere (§9.9). ETH refund lands in
        // receive() and re-credits pendingEth automatically; MNST dust is
        // re-credited explicitly here. NOTE: the router transfers exactly
        // amountToken and refunds excess ETH, so usedSeat == amount taken.
        if (usedSeat < seatAmt) {
            // Router pulls amountTokenDesired only up to what it needs; the
            // unpulled remainder never leaves this contract, so re-credit it.
            pendingSeat += uint128(seatAmt - usedSeat);
            // Allowance hygiene (SR-10 review LOW): reset the standing
            // (seatAmt - usedSeat) router allowance to zero.
            require(IERC20(seatToken).approve(address(uniswapRouter), 0), "approve reset");
        }
        // ETH side needs NO adjustment (BUG-10, security review 2026-12-13):
        // debit ethAmt (above) + receive() re-credit of the router refund
        // (ethAmt - usedEth) = net ledger decrease of exactly usedEth,
        // matching the balance decrease. Subtracting the refund again (the
        // old code) stranded it: ledger < balance with no sweep to recover.

        // Custody delta (A131): seats that left must equal usedSeat.
        require(
            seatBalBefore - IERC20(seatToken).balanceOf(address(this)) == usedSeat,
            "seat custody"
        );
        require(IUniswapV2Pair(pair).balanceOf(address(this)) == 0, "LP held");

        emit LiquidityAdded(usedEth, usedSeat, lp);
    }

    // -----------------------------------------------------------------------
    // buybackBurn — seat leg exhausted: capped swap, MNST burned forever
    // -----------------------------------------------------------------------

    /// @notice Permissionless buyback-and-burn. Callable only after seeding
    /// and only once the seat leg is exhausted (`pendingSeat == 0`,
    /// terminal; see the header note). Spends at most 1% of the pair's WETH
    /// reserve per call from the pendingEth ledger, swaps ETH -> MNST via
    /// the canonical router with recipient LP_BURN (0x...dEaD), and destroys
    /// the bought seats. Bought seats support price/effective depth forever
    /// with no admin and no path to a person.
    ///
    /// RELEASE RULES (strict; adversarial review 2026-12-19):
    ///   1. seeded && pendingSeat == 0. Pre-seed ETH remains seedable and is
    ///      never divertable; pendingSeat > 0 means LP pairing still applies.
    ///   2. Pair must exist with both reserves nonzero, and pool spot must be
    ///      within +/-5% of referencePrice (the last auction marginal set by
    ///      seed/addLiquidity while the oracle was live). Outside the band the
    ///      call reverts cleanly and ETH accumulates in pendingEth. This is
    ///      the fallback: depth ETH sits in the ledger under strict release
    ///      rules rather than trading at a manipulated/stale price.
    ///   3. spend = min(pendingEth, rWeth * 100 / 10000) = at most 1% of the
    ///      WETH reserve. A 1% buy moves spot <=~0.6% before arbitrage, and
    ///      for a pool already inside the +/-5% band a same-block sandwich
    ///      is bounded to <=~8.2% of the call input; an out-of-band pool
    ///      moved into the band can still lose most of that call's input,
    ///      so read this as a spend cap, not a general MEV bound.
    ///   4. minOut = Uniswap V2 getAmountOut(spend, rWeth, rSeat) * 95%,
    ///      i.e. no looser than the 5% MAX_DEVIATION doctrine, computed from
    ///      pair reserves in-contract and enforced by the router.
    ///   5. Only pendingEth ledger ETH is spent. Forced ETH (selfdestruct /
    ///      coinbase / pre-funding) is inert and never touched.
    ///   6. CEI: pendingEth is debited before the router interaction. A
    ///      revert rolls the debit back; a reentrant receive only credits new
    ///      ledger ETH.
    function buybackBurn() external {
        require(msg.data.length == 4, "calldata length"); // A158 canonical
        require(seeded, "not seeded");
        _syncSeatLedger();
        require(pendingSeat == 0, "seats remain");

        uint256 ethLedger = pendingEth;
        require(ethLedger != 0, "no ledger ETH");

        // Pool must exist with real reserves; otherwise revert cleanly with
        // the ledger untouched so nothing strands silently.
        address pair_ = pair;
        require(pair_ != address(0), "no pair");
        (uint256 rSeat, uint256 rWeth) = _reservesSeatEth();
        require(rSeat != 0 && rWeth != 0, "empty pool");

        // Strict release band around the last protocol reference price.
        uint256 ref = referencePrice;
        require(ref != 0, "no reference price");
        uint256 poolPrice = (rWeth * 1e18) / rSeat; // wei per whole seat
        uint256 hi = ref + (ref * MAX_DEVIATION_WAD) / 1e18;
        uint256 lo = ref - (ref * MAX_DEVIATION_WAD) / 1e18;
        require(poolPrice <= hi && poolPrice >= lo, "price outside band");

        // Hard per-call cap relative to pool reserves.
        uint256 cap = (rWeth * BUYBACK_CAP_BPS_OF_WETH) / 10_000;
        require(cap != 0, "cap=0");
        uint256 amt = ethLedger < cap ? ethLedger : cap;
        require(amt != 0, "amount=0");

        // In-contract min-out from pair reserves, Uniswap V2 0.3% fee math,
        // then at most 5% slippage tolerance (MAX_DEVIATION_WAD).
        uint256 expectedOut = _getAmountOut(amt, rWeth, rSeat);
        require(expectedOut != 0, "amounts dust");
        uint256 minOut = expectedOut - (expectedOut * MAX_DEVIATION_WAD) / 1e18;

        // ---- Effects before interactions (CEI) ----------------------------
        pendingEth = uint128(ethLedger - amt);

        // ---- Interactions --------------------------------------------------
        address[] memory path = new address[](2);
        path[0] = address(weth);
        path[1] = seatToken;
        uint256[] memory amounts = uniswapRouter.swapExactETHForTokens{value: amt}(
            minOut, path, LP_BURN, block.timestamp
        );
        require(amounts.length >= 2 && amounts[1] >= minOut, "min out");
        uint256 seatsOut = amounts[1];

        emit BuybackBurned(amt, minOut, seatsOut);
    }

    /// @dev Uniswap V2 constant-product output with the canonical 0.3% fee.
    function _getAmountOut(uint256 amountIn, uint256 reserveIn, uint256 reserveOut)
        internal
        pure
        returns (uint256)
    {
        require(amountIn != 0 && reserveIn != 0 && reserveOut != 0, "amounts");
        uint256 amountInWithFee = amountIn * 997;
        return (amountInWithFee * reserveOut) / (reserveIn * 1000 + amountInWithFee);
    }

    // -----------------------------------------------------------------------
    // Internals
    // -----------------------------------------------------------------------

    /// @dev MNST ledger initialization — DOCUMENTED DEVIATION.
    /// The carve arrives as a direct constructor mint from SeatToken (the
    /// seeder cannot receive it in ITS constructor — deployment ordering).
    /// Rather than a trusted constructor argument, the ledger is initialized
    /// lazily: on first use, pendingSeat = current MNST balance. This is
    /// sound because the carve is the ONLY MNST ever sent to this address
    /// before seeding (nothing else in the protocol transfers MNST here, and
    /// donation dust merely gets added to liquidity — never skimmable, since
    /// LP is always burned). After initialization the ledger is exact:
    /// debited on deployment, re-credited on unpulled router remainders.
    function _syncSeatLedger() internal {
        if (!_seatLedgerInit) {
            _seatLedgerInit = true;
            uint256 bal = IERC20(seatToken).balanceOf(address(this));
            require(bal <= type(uint128).max, "carve overflow");
            pendingSeat = uint128(bal);
        }
    }

    /// @dev Pool reserves expressed as (MNST, WETH) regardless of token
    /// ordering in the pair (createPair sorts token0/token1 by address).
    function _reservesSeatEth() internal view returns (uint256 rSeat, uint256 rWeth) {
        IUniswapV2Pair p = IUniswapV2Pair(pair);
        (uint112 r0, uint112 r1,) = p.getReserves();
        if (p.token0() == seatToken) {
            rSeat = uint256(r0);
            rWeth = uint256(r1);
        } else {
            rSeat = uint256(r1);
            rWeth = uint256(r0);
        }
    }
}
