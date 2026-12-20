/*
 * MODELNET CANONICAL CONFIG  —  modelnetstate
 * ============================================
 * THIS FILE IS THE ONLY PLACE DEPLOYMENT VALUES LIVE.
 * Before trusting a deployment, verify this file matches the canonical repo.
 * See README.md "Verification" section.
 *
 * PRE-LAUNCH STATE: no contracts are deployed. All addresses are the zero
 * address. Anything trading before Dec 25 2026 is fake.
 */
window.MODELNET_CONFIG = {
  // ---- version handshake (F6) ----
  // configVersion: generation of THIS config file. Bump on every flip
  // (addresses / launched / endpoints). minAppVersion: oldest terminal
  // shell (app.js APP_VERSION) allowed to SEND transactions against this
  // config — an older shell may still browse, but txs refuse with
  // "terminal outdated — restart". Bump minAppVersion whenever a config
  // change needs newer shell behavior (selectors, confirm copy, guards).
  configVersion: 7, // bumped 2026-12-19: reserve deleted, 35/65 seat split, founder+depth fee split, no staking claim
  minAppVersion: 6, // bumped for config v7: staking UI no longer calls removed claim/earned selectors
  // Approval doctrine (F3) — precise form, shown in the wallet note.
  // Buy/sponsor: no approval, ever. Staking: exactly one approval, exact
  // amount, to the staking contract in CANONICAL.md. DEX: exact-amount
  // approval to the canonical Uniswap V2 router only, only when allowance
  // is short (ETH-in needs no approval). We never ask for a message
  // signature, permit, or unlimited approval.
  approvalDoctrine: "Buy/sponsor: no approval, ever. Staking: exactly one approval, exact amount, to the staking contract. DEX: exact-amount approval to the canonical Uniswap V2 router only, and only when allowance is short (ETH-in needs no approval). Never a message signature, permit, or unlimited approval.",

  // ---- identity ----
  name: "ModelNet",
  handle: "modelnetstate",
  site: "https://modelnet.one", // canonical origin; GitHub Pages is a mirror
  socials: {
    x: "https://x.com/modelnetstate", // @modelnetstate — secured
    telegram: "https://t.me/modelnetstate", // ModelNet State — canonical
    github: "https://github.com/greywolf42069/CNetAI.modelnet"
  },
  // Informational only: app.js/index.html pin the canonical repo URL
  // themselves (a clone must not get to choose where "verify" points, F7).
  canonicalRepo: "https://github.com/greywolf42069/CNetAI.modelnet",

  // ---- chain ----
  chainId: 1,
  chainName: "Ethereum Mainnet",
  // RPC endpoints for read-only calls. Ordinary reads walk this list
  // (any failure, incl. a JSON-RPC error, retries the next endpoint).
  // Critical reads — buy quote, tx simulation, eth_getCode, allowance —
  // are quorum-read: >=2 endpoints must agree when >=2 answer, and any
  // disagreement aborts before the wallet opens (F5). A single-endpoint
  // list (local anvil / rehearsal) degrades gracefully to that endpoint.
  // Keep >=3 independent providers here for mainnet.
  rpcEndpoints: [
    "https://ethereum-rpc.publicnode.com",
    "https://eth.llamarpc.com",
    "https://1rpc.io/eth",
    "https://cloudflare-eth.com",
    "https://eth.drpc.org"
  ],
  rpcTimeoutMs: 5000, // per-endpoint AbortController timeout for reads

  // ---- launch ----
  // Genesis LOCKED 2026-12-13: Dec 25 2026 12:00 CST = 18:00 UTC
  // (unix 1798221600). Deploy BEFORE genesis with startTime in future;
  // launched:true + this clock gate txs, so config can flip early.
  launchTimestampUtc: "2026-12-25T18:00:00Z",
  freezeTimestampUtc: "2026-12-23T00:00:00Z", // contract freeze
  launched: false, // flips true only after canonical deploy is announced

  // ---- contracts (TBD — pre-launch, all zero) ----
  contracts: {
    MNST:            "0x0000000000000000000000000000000000000000", // seat token, ticker MNST
    VRGDA_AUCTION:   "0x0000000000000000000000000000000000000000",
    SPONSOR_VAULT:   "0x0000000000000000000000000000000000000000",
    FEE_SPLITTER:    "0x0000000000000000000000000000000000000000",
    AMM:             "0x0000000000000000000000000000000000000000",
    SEAT_STAKING:    "0x0000000000000000000000000000000000000000",
    FOUNDER_VESTING: "0x0000000000000000000000000000000000000000",
    LIQUIDITY_SEEDER:"0x0000000000000000000000000000000000000000"
  },
  // key -> deployed contract: MNST=SeatToken, VRGDA_AUCTION=SeatAuction,
  // SPONSOR_VAULT=SponsorshipEscrow, FEE_SPLITTER=FeeRouter,
  // AMM=Uniswap V2 pair (post-seed), SEAT_STAKING, FOUNDER_VESTING,
  // LIQUIDITY_SEEDER. BountyReserve was deleted from genesis (2026-12-19)
  // and has no address or key. The frontend reads addresses ONLY from this
  // object; no contract address is hardcoded anywhere else.

  // ---- BBS boards ----
  // /ann/ is sysop-only: only this address (founder/multisig) may post.
  // Zero pre-deploy = nobody is sysop in the UI, compose locked for all.
  // Set to the multisig when board contracts deploy; the Huff board
  // contract enforces the same gate on-chain.
  bbs: {
    sysopAddress: "0x0000000000000000000000000000000000000000"
  },

  // ---- DEX (MNST State Exchange) ----
  // MNST trades ONLY against these exactly six quote assets; MNST is always
  // one side. No token search, no custom import, no other pairs, ever.
  // Every address lives here — dex.js hardcodes none.
  // FLIP TO LIVE (config-only, no code change): set launched:true and set
  // contracts.MNST + contracts.AMM (the Uniswap V2 MNST/WETH pair) to their
  // canonical deployed addresses. Until AMM reserves are nonzero (liquidity
  // seeds after 111 seats sell) the DEX stays read-only "AMM NOT SEEDED".
  dex: {
    router: "0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D", // Uniswap V2 Router02 (canonical)
    weth:   "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2", // WETH9 (canonical); native ETH in/out
    // Canonical quote-token contract addresses. The DexScreener fallback
    // accepts a price pair ONLY when its quote token is one of these exact
    // addresses — never by symbol, since a scam token can name itself WETH.
    // DAI is canonical here (not a swap quote) so DAI-quoted pools count.
    quoteCanonical: {
      WETH: "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",
      USDC: "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
      USDT: "0xdAC17F958D2ee523a2206206994597C13D831ec7",
      DAI:  "0x6B175474E89094C44Da98b954EedeAC495271d0F"
    },
    // chartPool: pinned GeckoTerminal pool per quote token (base token is
    // the quote). Charts fetch OHLCV directly from this pool — no per-load
    // pool lookup. Verified live 2026-12-17 (top-liquidity base-token pool).
    quotes: [
      { symbol: "USDC",    display: "USDC",    name: "USD Coin",                  address: "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48", decimals: 6,
        chartPool: "0x8ad599c3a0ff1de082011efddc58f1908eb6e6d8" }, // USDC / WETH 0.3% (Uniswap v3)
      { symbol: "USDT",    display: "USDT",    name: "Tether USD",                address: "0xdAC17F958D2ee523a2206206994597C13D831ec7", decimals: 6,
        chartPool: "0x3b1b1f2e775a6db1664f8e7d59ad568605ea2406312c11aef03146c0cf89d5b9" }, // USDT / USDS (Uniswap v4, 64-hex pool id)
      { symbol: "WETH",    display: "ETH",     name: "Wrapped Ether",             address: "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2", decimals: 18, native: true,
        chartPool: "0x88e6a0c2ddd26feeb64f039a2c41296fcb3f5640" }, // WETH / USDC 0.05% (Uniswap v3)
      { symbol: "SPX",     display: "SPX6900", name: "SPX6900",                   address: "0xe0f63a424a4439cbe457d80e4f4b51ad25b2c56c", decimals: 8,
        chartPool: "0x52c77b0cb827afbad022e6d6caf2c44452edbc39" }, // SPX / WETH (Uniswap v3)
      { symbol: "Mog",     display: "MOG",     name: "Mog Coin",                  address: "0xaaee1a9723aadb7afa2810263653a34ba2c21c7a", decimals: 18,
        chartPool: "0xc2eab7d33d3cb97692ecb231a5d0e4a649cb539d" }, // Mog / WETH (Uniswap v3)
      { symbol: "BITCOIN", display: "BITCOIN", name: "HarryPotterObamaSonic10Inu", address: "0x72e4f9f808c49a2a61de9c5896298920dc4eeea9", decimals: 8,
        chartPool: "0x25392d7129040710f152174af5019004a6f9b18d" } // BITCOIN / WETH 0.3% (Uniswap v3)
    ]
  },

  // ---- VRGDA auction params (linear-multiplier form) ----
  // multiplier(t) = clamp(1 + slope * (actualSold - targetSold(t)) / emissionPerDay,
  //                       0.1, 10)
  // price(t)      = targetPrice * multiplier(t)
  // targetSold(t) = emissionPerDay * daysSinceLaunch
  // slope/emission = 0.02/5 = 0.004 = slopePerSeat (per seat of lead/lag)
  auction: {
    targetPriceEth: 0.222,  // target price per seat (MNST) — LOCKED 2026-12-10
    emissionPerDay: 5,      // target sales pace, seats/day
    supply: 1071,           // fixed seat supply
    publicAllocation: 964,  // public side incl. seeder carve
    seederCarve: 222,       // MNST to LiquiditySeeder — LOCKED 2026-12-12
    auctionInventory: 742,  // 964 - 222 seats actually for sale — LOCKED
    founderAllocation: 107, // MNST vesting (10%)
    slopePerSeat: 0.004,    // per-seat sensitivity = slope/emission = 0.02/5
                           // 225 seats behind schedule -> floor 0.1x (1 - 0.004*225 = 0.1)
                           // 2250 seats ahead of schedule -> cap 10x (1 + 0.004*2250 = 10)
    floorMultiplier: 0.1,
    capMultiplier: 10.0
  },

  // ---- economics disclosure ----
  fees: {
    founder: 0.40,       // initial disclosed founder share, decays on the schedule below
    marketDepth: 0.60,   // (100 - founder)% remainder to LiquiditySeeder; absorbs rounding dust
    seatHolders: 0.00,   // staking fee share removed 2026-12-19; pure staking earns zero
    // Reserve share: 0% (BountyReserve deleted from genesis, 2026-12-19).
    // Founder fee decay schedule (locked, launch anniversaries).
    // 40% until Dec 25 2028, 25% until Dec 25 2031, 15% until Dec 25 2036,
    // 10% until Dec 25 2051, 5% after. Exact timestamps are pinned at deploy
    // from the launch block (genesis 2026-12-25T18:00:00Z).
    founderDecaySchedule: [40, 25, 15, 10, 5], // percent, sequential epochs
    // MDINU treasury lock (Wolf, 2026-12-12): 10.71% OF THE FOUNDER SLICE
    // routes to an MDINU treasury accumulator. Compile-time constant.
    mdinuShareOfFounderSlice: 0.1071
  },
  proceeds: {
    founderVesting: 0.35,  // linear 30-month vest, no discretionary release
    vestingDurationSeconds: 78883200, // calendar-exact LOCKED 2026-12-12
    vestingFullyVestedUtc: "2029-06-25T18:00:00Z",
    liquiditySeeder: 0.65 // (1 - founderVesting) remainder; burned LP while carve lasts, then buyback-burn
    // Reserve share: 0% (BountyReserve deleted from genesis, 2026-12-19).
  },
  founderSeatAllocation: 0.10,  // 10% of seat supply, same 30-month vest
  sponsorship: {
    lockDays: 111,
    feeBps: 300, // 3%
    minEth: 0.005, // minimum sponsorship deposit, ETH
    escrowCapEthPerVault: 500 // LOCKED 2026-12-12; aggregate TVL unlimited
  },
  staking: {
    minStakeMnst: 0.1 // LOCKED 2026-12-12; forum gating + future host-pay multiplier only, zero yield
  },
  // BountyReserve deleted from genesis (Wolf ruling 2026-12-19): reserve share
  // is 0% of seat proceeds and protocol fees, no reserve contract exists, and
  // no voting or successor path exists (2026-12-18 ruling). A successor state
  // means new contracts and voluntary citizen migration.
  registry: {
    stage0: "hash-floor", // artifactId = manifest hash; LOCKED 2026-12-12
    fullRegistry: "post-launch"
  },

  // ---- leaderboard ----
  // PRE-LAUNCH: rows below are the initial WANTED board — no real ETH is
  // escrowed yet (bounty 0.000 pre-launch), shown only pre-launch under
  // the PRE-LAUNCH banner. seedExamples:false (launch-ready default,
  // 2026-12-13): once LIVE, seed rows never render under the LIVE banner;
  // the board shows an honest empty state until real vaults are indexed.
  seedExamples: false,
  // Indexer board (indexer/generate.py output, schema
  // modelnet-leaderboard/1). Relative = same origin as this page, so
  // mirrors serve their own copy; an https URL also works. The frontend
  // fetches + shape-validates it once live and falls back to the honest
  // empty board on any failure — seed rows never render under LIVE.
  leaderboardUrl: "leaderboard.json",
  indexer: {
    schema: "modelnet-leaderboard/1",
    refreshSeconds: 300
  },
  // Names/statuses/sizes mirror lanes/POSTERS.md (verified 2026-12-11,
  // evidence in lanes/evidence/). "Delisted" names a specific repo/event;
  // base models still officially available are never called banned.
  leaderboard: [
    { model: "penclaw-GLM-5.3-abliterated-for-offensive-cyber", sizeGb: 756, escrowEth: 0, sponsors: 0, status: "DELISTED" },
    { model: "Ergo-abliterated-GGUF (OrcaRouter)",              sizeGb: 460, escrowEth: 0, sponsors: 0, status: "WITHDRAWN" },
    { model: "WizardLM-2 8x22B",                                sizeGb: 281, escrowEth: 0, sponsors: 0, status: "DELISTED" },
    { model: "Mochi 1 Preview",                                 sizeGb: 30,  escrowEth: 0, sponsors: 0, status: "PUBLISHER VANISHED" },
    { model: "VibeVoice-Large 7B",                              sizeGb: 18,  escrowEth: 0, sponsors: 0, status: "DELISTED" },
    { model: "Kimi K3.1 Pro — not delisted. Yet.",              sizeGb: 1560, escrowEth: 0, sponsors: 0, status: "AT LARGE" },
    { model: "RESERVED — for the next one",                     sizeGb: 0,   escrowEth: 0, sponsors: 0, status: "RESERVED" }
  ],

  // ---- pre-launch auction mock ----
  // Pre-launch the price panel simulates with a mock sold amount, clearly
  // labeled. Set mockSold to 0 for the honest "nobody owns anything" state.
  // ---- recycle bin: dunked memecoins live here. Add a coin = add a row. ----
  // (inline strings; backslashes doubled so JS reads them literally)
  nioGifUrl: "", // set to the NIO.gif asset URL/path when Wolf drops it in
  trash: [
    { name: "NIO.gif", deleted: "2026-12-12", from: "C:\\MODELNET\\DESKTOP", note: "it's over" }
  ],
  mockSold: 0
};
