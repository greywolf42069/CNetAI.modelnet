# BBS boards as Huff contracts — design (prototype, NOT deployed)

Wolf idea (2026-12-17): a Huff smart contract per BBS board, posts as
event logs. Verdict: **sound, scoped.** Built + differential-tested;
no mainnet deploy (Wolf gate), nothing pre-genesis eats ceremony.

## Board rules (Wolf, 2026-12-17)
| Board | Gate (immutable constructor arg) |
|---|---|
| /ann/ | mode 1 — sysop only (founder/multisig address) |
| /gov/ | mode 2 — seat-gated: `MNST.balanceOf >= minSeat` |
| /cit/ citizens | mode 2 — seat-gated |
| /cellar/ citizens' cellar | mode 2 — seat-gated |
| /wanted/ | mode 0/2 TBD — hashes/evidence only in UI |
| /random/ | mode 0 — open (see liability note) |

`minSeat` is a Wolf parameter lock (recommend 0.1 MNST = min stake;
`>0` is dust, not citizenship). Balance is flash-borrowable/rotatable —
cooldown per address + display-layer seat badge mitigate; staked-balance
read is a v2 option. Speech welded to seat wallet = privacy cost, stated.

## Contract (`huff/BbsBoard.huff`, ref `ref/reference/BbsBoard.sol`)
- `post(bytes32 thread, bytes payload)`, payload =
  `abi.encode(name, subject, body)`, 1–2048 bytes enforced in bytecode.
- Emits `Post(address indexed author, bytes32 indexed thread, bytes payload)`.
  No post storage; optional per-address cooldown is the only SSTORE.
- Immutables in trailer: boardId, gateMode, sysop, seatToken, minSeat,
  cooldown. No admin, no upgrade, no delete. ETH rejected.
- Per-board contract (not one contract + topics): address = filter,
  separate gate/sysop/cooldown per board, CREATE2-predictable, deploy
  ~35k-gas-class runtime is tiny. Factory unnecessary; same bytecode,
  different trailer.
- Differential tests: `huff/test/BbsBoardDiff.t.sol` 8/8 incl. fuzz
  gate parity (256 runs), sysop/seat/cooldown/size/value/constructor.

## Gas (measured, anvil, real tx)
- ~280-char post: **35,160 gas** total. At 1 gwei ≈ 0.000035 ETH
  (~$0.11 @ $3k illustrative); 10 gwei ≈ $1.10; hot L1 ≈ $5+.
- Max 2048B payload ≈ 66k gas. Images on-chain: economically impossible
  (100KB ≈ 2.4M+ gas) — images are CID/hash pointers, always hybrid.
- Cooldown on: +20k first post (SSTORE), +5k after. Default off for
  /ann/+/gov/ (rare, permanence is the point), consider on for cellar.

## vs GitHub scratchpad (honest)
- GitHub repo/issues/gist via relay: free, images, moderation, works
  today. But account = identity gate, GitHub/repo-owner = central
  censor + eviction point, relay bot makes us publisher of every word.
  Fine as a labeled non-canonical scratchpad; never canon, no bot-relay
  of user posts under our account.
- L1 event logs: undeletable, native seat gate, indexer is trivial
  (`stage1/bbs_indexer.py`, stdlib eth_getLogs → JSON). Perfect for
  /ann/ + /gov/ proposals. Gas+wallet popup kills casual banter.
- L2: rejected for constitutional boards — MNST is L1, L2 seat check
  needs bridge/oracle; sequencer censorship; no century story.
- Hash-anchor + offchain bodies: bridge for discussion boards until
  Gossipsub; proof ≠ content, dead hosts leave tombstones.

## Moderation / liability
Undeletable is a feature on /ann/+/gov/, a liability on open boards:
permanent pollution/dox under our contract address at ~$0.11/unit.
Display-layer hide lists are the only sane posture — claim
"undeletable record", never "unmoderated speech". vWolf condition:
/random/ on immutable L1 = never; random waits for gossip/offchain.
Frontend shows /random/ as local preview only until then.
 /ann/ sysop has no rotation path in v1 — multisig sysop + successor
board announcement is the rotation story; lock before deploy.

## Sequence
Prototype done → Sepolia rehearsal (optional, cheap) → genesis first →
/ann/+/gov/ deploy decision post-genesis with first real proposal →
discussion boards stay local/Gossipsub. No deploy yet (Wolf).
