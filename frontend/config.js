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
  // ---- identity ----
  name: "ModelNet",
  handle: "modelnetstate",
  socials: {
    x: "https://x.com/modelnetstate", // @modelnetstate — secured
    telegram: null, // coming later — no link exists yet; any current Telegram group is fake
    github: "https://github.com/greywolf42069/CNetAI.modelnet"
  },
  canonicalRepo: "https://github.com/greywolf42069/CNetAI.modelnet",

  // ---- chain ----
  chainId: 1,
  chainName: "Ethereum Mainnet",
  // RPC endpoints, tried in order for read-only eth_call fallback.
  rpcEndpoints: [
    "https://ethereum-rpc.publicnode.com",
    "https://eth.llamarpc.com",
    "https://1rpc.io/eth"
  ],

  // ---- launch ----
  launchTimestampUtc: "2026-12-25T00:00:00Z", // Christmas Day launch
  freezeTimestampUtc: "2026-12-23T00:00:00Z", // contract freeze
  launched: false, // flips true only after canonical deploy is announced

  // ---- contracts (TBD — pre-launch, all zero) ----
  contracts: {
    MNST:            "0x0000000000000000000000000000000000000000", // seat token, ticker MNST
    VRGDA_AUCTION:   "0x0000000000000000000000000000000000000000",
    SPONSOR_VAULT:   "0x0000000000000000000000000000000000000000",
    FEE_SPLITTER:    "0x0000000000000000000000000000000000000000",
    AMM:             "0x0000000000000000000000000000000000000000",
    BOUNTY_RESERVE:  "0x0000000000000000000000000000000000000000",
    SEAT_STAKING:    "0x0000000000000000000000000000000000000000",
    FOUNDER_VESTING: "0x0000000000000000000000000000000000000000",
    LIQUIDITY_SEEDER:"0x0000000000000000000000000000000000000000"
  },
  // key -> deployed contract: MNST=SeatToken, VRGDA_AUCTION=SeatAuction,
  // SPONSOR_VAULT=SponsorshipEscrow, FEE_SPLITTER=FeeRouter,
  // AMM=Uniswap V2 pair (post-seed), BOUNTY_RESERVE, SEAT_STAKING,
  // FOUNDER_VESTING, LIQUIDITY_SEEDER. The frontend reads addresses ONLY
  // from this object — no contract address is hardcoded anywhere else.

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
    founder: 0.40,       // disclosed, vested, decays on the schedule below
    bountyReserve: 0.40,
    seatHolders: 0.20,
    // Founder fee decay schedule (locked, launch anniversaries).
    // 40% until Dec 25 2028, 25% until Dec 25 2031, 15% until Dec 25 2036,
    // 10% until Dec 25 2051, 5% after. Exact timestamps are pinned at deploy
    // from the launch block (2026-12-25T00:00:00Z).
    founderDecaySchedule: [40, 25, 15, 10, 5], // percent, sequential epochs
    // MDINU treasury lock (Wolf, 2026-12-12): 10.71% OF THE FOUNDER SLICE
    // routes to an MDINU treasury accumulator. Compile-time constant.
    mdinuShareOfFounderSlice: 0.1071
  },
  proceeds: {
    founderVesting: 0.35,  // linear vest, no discretionary release
    vestingDurationSeconds: 78883200, // calendar-exact LOCKED 2026-12-12
    vestingFullyVestedUtc: "2029-06-25T00:00:00Z",
    bountyReserve: 0.35,
    ammLiquidityBurned: 0.30 // LP tokens burned, immutable
  },
  founderSeatAllocation: 0.10,  // 10% of seat supply, same 30-month vest
  sponsorship: {
    lockDays: 111,
    feeBps: 300, // 3%
    minEth: 0.005, // minimum sponsorship deposit, ETH
    escrowCapEthPerVault: 500 // LOCKED 2026-12-12; aggregate TVL unlimited
  },
  staking: {
    minStakeMnst: 0.1 // LOCKED 2026-12-12
  },
  // BountyReserve successor: capped staked-vote migration — mechanism
  // AND numbers LOCKED 2026-12-12 (Wolf: "do what's best").
  bountyReserveSuccessor: {
    mechanism: "capped-staked-vote",
    timelockDays: 90, // LOCKED
    quorumPct: 20, // of propose-time snapshot — LOCKED
    voteWindowDays: 14, // LOCKED
    finalizeWindowDays: 14, // LOCKED; tally = staked-at-finalize
    releaseCapPctPer30Days: 2 // of window-start balance — LOCKED
  },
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
    { name: "NIO.gif", deleted: "2026-12-12", from: "C:\\MODELNET\\DESKTOP", note: "it's over" },
    { name: "SPX6900.exe", deleted: "2026-11-24", from: "C:\\MARKET\\SPX6900", note: "Murad/SPX \"next Bitcoin\" shot — dunked." }
  ],
  mockSold: 0
};
