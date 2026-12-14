# ModelNet leaderboard indexer

Zero-backend static JSON generator for the MOST WANTED board. One stdlib-only
Python script reads `SponsorshipEscrow` events with `eth_getLogs` over plain
JSON-RPC and writes one `leaderboard.json`. Host that file next to the static
frontend (same repo / IPFS / any mirror — rotatable like everything else);
regenerate on a cron or by hand. No server, no keys, no signing, read-only.

## Why events, not storage

The leaderboard is deliberately not stored on-chain
(`ref/reference/SponsorshipVault.sol`: "indexers rank from Sponsored
events"). Two events carry everything:

| event | topic0 | data |
|---|---|---|
| `Sponsored(bytes32 indexed artifactId, address indexed sponsor, uint128 net, uint128 fee, string manifestURI)` | `0xd47946d1…e49afe3` | net, fee, offset `0x60`, len, URI bytes |
| `Withdrawn(bytes32 indexed artifactId, address indexed sponsor, uint128 amount)` | `0x0e004cd7…a62a5e3` | amount |

Topic hashes verified 2026-12-13 against the constants in
`huff/SponsorshipEscrow.huff` and `cast keccak` of the reference signatures —
the Huff build and the Solidity reference emit identical logs.
`SurplusSwept` is not a leaderboard input and is not fetched.

## Output shape

`rows` match the frontend row shape exactly (`frontend/config.js`
`leaderboard`, rendered by `renderLeaderboard()` in `frontend/app.js`):

```json
{"model": "…", "sizeGb": 281, "escrowEth": 3.395, "sponsors": 2, "status": "ESCROWED"}
```

Each row also carries additive fields the current frontend ignores:
`artifactId`, `escrowWei`/`feesWei` (exact decimal strings — `escrowEth` is a
float for `toFixed(3)` display only), `feesEth`, `sponsorsEver`,
`manifestURI`, `deposits`, `withdrawals`, `firstBlock`, `lastBlock`.
Top level: `schema`, `generatedAtUtc`, `chainId`, `sponsorVaults`,
`fromBlock`, `toBlock`, `preLaunch`, `source`, `eventsIndexed`, `totals`.

Semantics, mirroring the contract:

- `escrowEth` = Σ `net` − Σ `withdrawn` per artifact (the 3% fee is never
  escrow; cumulative fees are reported separately as the demand signal).
- `sponsors` = distinct sponsors with a currently-open position (> 0) on
  that artifact; `sponsorsEver` counts everyone who ever deposited.
- Ranked by escrow desc, ties by first-seen block. Artifacts withdrawn back
  to zero drop off the board (`--include-empty` keeps them).
- `model`: curated label if configured (below), else the latest non-empty
  `manifestURI` from a `Sponsored` event, else a short artifactId.
  `artifactId` is a hash (frontend: `keccak256(name)` or a raw bytes32) —
  the name **cannot** be recovered from it, so a human-readable board needs
  either sponsors who put the name/URI in `manifestURI`, or labels.
- `sizeGb`/`status` come only from labels (default `0` → renders "—", and
  `"ESCROWED"`). Nothing on-chain knows a model's size or delisting status;
  the indexer never invents them.

### Labels

Optional JSON keyed by artifactId — this is how the pre-launch WANTED board
(`config.js` seed rows, `lanes/POSTERS.md`) maps onto live vaults once
sponsors escrow behind those artifacts:

```json
{"0x<artifactId>": {"model": "WizardLM-2 8x22B", "sizeGb": 281, "status": "DELISTED"}}
```

Pass via `--labels labels.json`, `MODELNET_LABELS=…`, or inline `"labels"`
in the config file. See `labels.example.json`.

## Honest pre-launch

With no vault configured (or only the zero address, as in `config.js`
today), the generator writes `{"preLaunch": true, "rows": [], …}` and makes
**no network call**. The committed `leaderboard.json` in this directory is
exactly that. Seed/WANTED rows stay a frontend pre-launch concern
(`seedExamples`); the indexer never fabricates rows.

## Run it

```sh
# pre-launch (today): honest empty board
python3 generate.py

# at launch: point at the deployed vault + its deploy block
MODELNET_SPONSOR_VAULT=0x… MODELNET_FROM_BLOCK=<deploy block> python3 generate.py

# or copy config.example.json -> config.json and fill sponsorVaults/fromBlock
python3 generate.py --config config.json --out ../frontend/leaderboard.json
```

Config precedence: **CLI flags > env > config file > defaults**.
Defaults mirror `frontend/config.js` (chainId 1; publicnode → llamarpc →
1rpc rotation). Rotatable knobs:

- RPC: `--rpc-url a,b,c` / `MODELNET_RPC_URL(S)` / `"rpcUrls"`. Endpoints
  are tried in order per call; transport failures rotate, a JSON-RPC error
  response is surfaced (and `eth_getLogs` range errors halve the chunk and
  retry, since provider range/result limits vary).
- Vaults: `--vault 0x…,0x…` / `MODELNET_SPONSOR_VAULT(S)` /
  `"sponsorVaults"` — a list, so successor vaults (500 ETH cap per vault)
  index together; aggregates merge per artifactId.
- Chain: `--chain-id` / `MODELNET_CHAIN_ID` — verified against
  `eth_chainId`; a mismatch aborts rather than indexing the wrong chain
  (use `11155111` for the Sepolia rehearsal).
- Range: `--from-block` (deploy block — earlier is wasteful, later fails
  closed: a withdrawal without its deposit would make escrow negative and
  the generator refuses to publish), `--to-block` (default latest −
  `--confirmations`, default 12, as a reorg buffer), `--chunk-blocks`
  (default 10000).

Writes are atomic (temp file + rename in the output directory), so a static
host never serves a half-written board. A failed run writes nothing and
exits 2 — the last good board stays up, with its `generatedAtUtc`/`toBlock`
visible for staleness checks.

Scheduling is deliberately out of scope: run it from cron/systemd/CI
wherever the static site is published, e.g. every 5–15 min post-launch.
Each run rescans from `fromBlock`; at Stage-0 volumes (5 seats/day,
sponsorships bounded by the 500 ETH/vault cap) that is a handful of
`eth_getLogs` calls. Add checkpointing only if event volume proves it
necessary.

## Frontend adapter (wired 2026-12-13, frontend hardening lane)

`frontend/app.js` `fetchLeaderboard()` consumes this file once live:
URL from `CFG.leaderboardUrl` (`leaderboard.json`, same-origin default;
mirrors serve their own copy), fetched with `cache: "no-cache"` + 5s
timeout at genesis flip, on boot when live, after a successful sponsor
tx, and every `CFG.indexer.refreshSeconds` (300). The board is accepted
only if `preLaunch` is false, `schema` matches `CFG.indexer.schema`,
`chainId` matches config, and rows shape-validate individually
(model/sizeGb/escrowEth/sponsors/status — malformed rows dropped, an
all-malformed board rejected). Accepted rows replace the board and the
staleness line shows `generatedAtUtc` + `toBlock`; any failure keeps
the last good board labeled STALE, or the honest empty board — seed
WANTED rows never render under the LIVE banner. The service worker
serves `leaderboard.json` network-first with an ok-only stamped cache
and an honest pre-launch empty board offline. Publish the generated
file next to the frontend (`--out ../frontend/leaderboard.json`).

## Offline test / fixture

```sh
python3 -m unittest test_generate -v        # 13 tests, no network
python3 generate.py --fixture fixtures/logs.fixture.json \
    --out sample/leaderboard.sample.json    # synthetic sample board
```

`fixtures/logs.fixture.json` is hand-built synthetic `eth_getLogs` output
(artifact A: 3.395 ETH / 2 sponsors; B deposited then fully withdrawn; C:
minimum-size deposit; one foreign-topic log that must be ignored).
`sample/leaderboard.sample.json` is its generated board — **sample data,
never publish it as the live board.** Tests cover decoding, ranking,
sponsor counting, labels, duplicate-log dedupe, negative-escrow
fail-closed, chunk halving against a mock RPC, and the pre-launch CLI.

## Files

- `generate.py` — the indexer (stdlib only)
- `config.example.json` — copy to `config.json` at deploy
- `labels.example.json` — artifactId → model/sizeGb/status mapping shape
- `leaderboard.json` — current generated board (pre-launch empty)
- `fixtures/logs.fixture.json`, `sample/leaderboard.sample.json` — synthetic
- `test_generate.py` — offline unittest suite
