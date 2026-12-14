# ModelNet — Canonical Deployment Record

<!-- GENERATED from verification/CANONICAL.template.md by
     verification/render_canonical.py. Do not hand-edit hashes.
     Publish this file (as CANONICAL.md, repo root) at freeze, BEFORE the
     deploy transactions, with the real deployer filled in. Anything
     trading under the ModelNet name before the addresses below hold code
     is fake. -->

**PRE-DEPLOY COMMITMENT — nothing is deployed yet.** Genesis (auction
opens): {{GENESIS}} (2026-12-25 18:00 UTC / 12:00 CST). Deploy is before
genesis; buys are gated by the auction startTime constant on-chain, not by
any frontend. This file is the single source of truth for what will be
deployed, where, and how to check it yourself.

## Verification doctrine — read this first

Etherscan and Sourcify do not verify Huff (neither runs a Huff compiler). We do not promise an explorer green
check for the Huff contracts. **Reproducibility is the verification**,
and it is stronger than a badge:

1. Source for every contract is published in `huff/`.
2. The compiler is pinned: {{COMPILER_PIN}}.
3. One command rebuilds everything and diffs it byte-for-byte against
   the hashes in this file:

   ```
   huff/setup-toolchain.sh          # pinned compiler, sha256-checked
   python3 verification/build.py    # PASS = byte-identical reproduction
   ```

4. After deployment, compare on-chain code yourself, e.g.
   `cast code <address>` — deployed code is the runtime template below
   plus the immutable trailer (the constructor arguments, appended by
   the constructor); SeatToken has no trailer and matches exactly.
   Creation code in each deploy transaction is the creation bytecode
   below plus the constructor arguments listed per contract.

LiquiditySeeder is Solidity and verifies normally on Etherscan/Sourcify.

## Deployer and nonce map

Addresses are CREATE predictions from a dedicated deployer (CREATE2
pre-announcement is circular here: constructor args embed sibling
addresses). Recompute with `deploy/addresses.py <deployer> <start_nonce>`
or `verification/render_canonical.py`.

- Deployer: `{{DEPLOYER}}`
- Start nonce: `{{START_NONCE}}`
- Founder multisig (FeeRouter founder + vesting beneficiary): `{{MULTISIG}}`
- MDINU treasury accumulator: `{{MDINU_TREASURY}}`
- Genesis / auction startTime: `{{GENESIS}}` (2026-12-25 18:00 UTC / 12:00 CST)
- Founder fee decay bounds (Dec-25 18:00 UTC anniversaries
  2028/2031/2036/2051, 40/25/15/10/5%): `1861380000, 1955988000,
  2113840800, 2587140000`
- Plan hash: `{{PLAN_HASH}}` (deploy/deploy.py --plan; binds deployer,
  nonce map, ext addresses, constants, init-code hashes)
- Frontend config SHA-256: `{{CONFIG_HASH}}` (filled at flip; verify the
  config you loaded hashes to this before sending any transaction)

{{NONCE_TABLE}}

If a deploy transaction fails mid-sequence a nonce is burned and every
later predicted address shifts: stop, new deployer, new map, re-announce
this file. Never improvise mid-sequence.

## Compiler pin

- {{COMPILER_PIN}}
- Compile: `hnc <Contract>.huff -b -e cancun` (creation). Runtime
  templates are the exact suffix of the creation code (verified by
  `verification/build.py`); `hnc -r` refuses trailer contracts by design.
- Release asset: {{ASSET_URL}}
  sha256 `{{ASSET_SHA256}}`
- Installed binary (linux x86_64) sha256 `{{BINARY_SHA256}}`
- Installer: `huff/setup-toolchain.sh` (idempotent, pinned URL + sha256)

## Hash conventions

- `sha256 (hex file)`: sha256 of the committed `.bin` file exactly as-is
  (lowercase hex text, no `0x`, no trailing newline).
- `keccak256 (bytes)`: keccak256 of the decoded bytecode bytes.
- Init-code hash (where shown): keccak256 of creation bytecode ++
  constructor arguments — the exact bytes of the deploy transaction's
  data field.

## Contracts

{{CONTRACT_SECTIONS}}

## Rebuild from scratch (<15 minutes)

```
git clone <public repo> && cd <repo>
huff/setup-toolchain.sh
python3 verification/build.py
```

Expected: `PASS: N contracts reproduce byte-identical`. Any FAIL line
means the published source does not produce the published bytecode —
treat the deployment as unverified and say so publicly. Rehearsal
evidence: `verification/REHEARSAL.md`.

## Approval doctrine

Buy/sponsor: no approval, ever. Staking: exactly one approval, exact
amount, to the staking contract listed above. We never ask for a message
signature, permit, or unlimited approval. We never DM first.
