# stage1/epoch — epoch accounting & Merkle settlement (SKELETON, no code)

**Status:** stub only. No implementation exists, no contract is
deployed, and genesis has no reserve contract (reserve share 0%,
BountyReserve deleted, Wolf ruling 2026-12-19), so Stage 1 cannot
draw reserve funds.
Design target: `../SPEC.md` §4 (demand), §6 (settlement), §6.7 (open
fee-proof gate).

## Intended responsibility

Deterministic off-chain accounting + the on-chain settlement interface:

- Compute per-epoch demand `D(A,e)` from chain events only — net
  non-recoverable spend, refunded principal counts zero (LOCKED,
  CONTRACT_SPEC §5.4). Gossip/downloads/receipts are never demand.
- Score providers from public evidence: possession-challenge
  transcripts, retrieval audits, scarcity vs demand-responsive replica
  targets, bounded seat multiplier from a `SeatStaking` snapshot
  (SPEC §5.3–§5.5, §6.3). Same public inputs → byte-identical payout
  set from any honest implementation.
- Apply hard caps, most restrictive wins: alpha ≤ 0.15 × net fees
  (LOCKED), no reserve funding (no reserve contract in genesis,
  reserve share 0% — ruling 2026-12-19), per-artifact escrow balances,
  settlement balance. No protocol bounty matching, ever (LOCKED).
- Build the epoch data bundle (content-addressed, gossiped, hash
  committed on-chain) and payout Merkle tree
  (`keccak256(abi.encode(epochId, payoutAddress, amountWei))` leaves —
  separate domain from manifest SHA-256 trees, SPEC §6.4, §6.6).
- Settlement contract (future, separate immutable deployment,
  Huff-first hot paths, ownerless, no proxy/pause/setters):
  `proposeEpoch` (bonded, permissionless) → challenge window with
  objective fraud proofs → `finalizeEpoch` → pull-`claim` with proof +
  claimed-bitmap. Plus procurement escrow and provider bonds (SPEC
  §6.5, §6.8); there is no reserve release crank.

## Explicit non-goals / rejected designs

No trusted/multisig epoch accountant (rejected outright, SPEC §6.5),
no admin parameter setters, no MNST issuance, no spending Stage 0
escrow, no claim that alpha is enforced on-chain until the SPEC §6.7
gate (proving `netFees(e)` / stake snapshots to a contract that cannot
read historical logs) is closed by a chosen, proven mechanism.

## Planned module boundaries (when built)

```
epoch/
  demand/     event ingestion (Stage 0/1 logs), D(A,e), netFees(e)
  scoring/    challenge/audit evidence, scarcity, seat multiplier
  bundle/     epoch bundle build/verify, payout tree, proof serving
  challenger/ independent recomputation + fraud-proof construction
  contracts/  settlement reference impl + Huff + differential tests
              (only after SPEC §9 gates 1–4; no successor election
              exists and genesis has no reserve contract, so new
              settlement contracts are separate deployments funded
              only by their own escrow)
```

## Acceptance tests owed before any "works" claim

- Sim first (SPEC §9.1): wash ROI at alpha 0.15 with multiplier +
  scarcity, clock/bond/challenge parameters, multi-decade regimes.
- Determinism: two implementations, same inputs, identical roots.
- Fraud-proof suite: cap violation, duplicate leaf, bundle/root
  mismatch, data unavailability — each kills a bad root in-window;
  honest root finalizes and claims pay exactly, no double-claim.
- Contract invariants (SPEC §6.8) under differential fuzz incl.
  malformed calldata; Sepolia rehearsal before any mainnet thought.

Nothing here is implemented, deployed, or committed.
