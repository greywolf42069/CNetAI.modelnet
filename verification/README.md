# ModelNet verification publication pack

Etherscan/Sourcify do not verify Huff. **Reproducibility is the
verification**: published source + pinned compiler + recorded bytecode
hashes + a one-command rebuild that diffs byte-for-byte. Design and
research: `lanes/HUFF_VERIFICATION.md` in the full repo. This directory is the working
prototype, rehearsed end-to-end (see `REHEARSAL.md`).

## Verify it yourself (<15 min, usually <2)

From the repo root, or from an unpacked pack tarball:

```
huff/setup-toolchain.sh        # pinned hnc 1.7.1 rev 2fe1d0c9, sha256-checked
python3 verification/build.py  # recompiles all landed Huff, diffs vs manifest
```

Expected last line: `PASS: N contracts reproduce byte-identical …`.
Any `FAIL` line names the contract, field, expected vs actual — treat
the deployment as unverified until it is explained. Requirements:
python3 (stdlib only), curl + tar for the compiler fetch. No foundry,
no node, no pip installs. Build itself takes ~1s for 6 contracts; the
compiler download dominates.

## What's here

| File | Role |
|---|---|
| `build.py` | One-command deterministic rebuild + diff gate (fail loud, all failures collected). `--update-manifest` regenerates hashes when a contract lands (reviewed act). |
| `manifest.json` | Machine-readable recorded truth: compiler pin, nonce order, per-contract source/creation/runtime hashes, trailer sizes, ctor args, pending contracts. |
| `_keccak.py` | Vendored pure-Python keccak256 (hashlib.sha3_256 is NOT keccak). Self-test: `python3 verification/_keccak.py`. |
| `CANONICAL.template.md` | Public deployment record template (deployer/nonce map/hashes/rebuild instructions). |
| `render_canonical.py` | Renders CANONICAL.md from template + manifest. Pure-Python CREATE addresses; init-code hashes reuse `deploy/deploy.py` ctor encoding. No args = placeholder form. |
| `make_pack.py` | Assembles `dist/modelnet-verification-pack/` + deterministic `.tar.gz`. Refuses to pack when the gate is RED. |
| `CI_GATE.md` | CI diff-gate design: what runs per commit, what blocks. |
| `REHEARSAL.md` | Independent-rebuild rehearsal evidence: fresh dir, pack only, timed. |

## How the gate works (and its one subtlety)

Per landed contract: source sha256, recorded `.bin` hashes (sha256 of
hex-text file; keccak256 of decoded bytes), cross-check that every
manifest hash also appears in `huff/README.md`, fresh
`hnc <src> -b -e cancun` byte-identical to recorded creation code, and
recorded runtime template is the exact suffix of the creation code.

The suffix check exists because 5 of 6 contracts return
`MAIN ++ immutable-trailer` from their constructor, so `hnc -r` refuses
them by design (runtime is deployment-determined). Deployed code =
runtime template ++ trailer, where the trailer is exactly the
constructor arguments. SeatToken (no trailer) is additionally checked
via `hnc -r`. On-chain check after deploy: `cast code <address>`
against template ++ your ctor-arg trailer.

A `.huff` file in `huff/` with no manifest entry (or vice versa) is a
hard FAIL — a newly landed contract cannot slip in unrecorded. Pending
entries (LiquiditySeeder, Solidity by design; BbsBoard, Huff prototype,
not deployed) are listed in the manifest and printed as notes, never
silently skipped, never given invented hashes.

## When a contract changes

1. Land `huff/<Name>.huff` + `.creation.bin` + `.runtime.bin` + hashes
   in `huff/README.md` (existing lane convention).
2. Add a stub entry to `manifest.json` (deploy_name, nonce_index,
   trailer_bytes, ctor_args) and remove it from `pending`.
3. `python3 verification/build.py --update-manifest`, review the diff
   against `huff/README.md`, commit manifest with the contract.
4. `python3 verification/build.py` must PASS before merge.

## At freeze (Wolf-gated, not done by this pack)

1. `render_canonical.py --deployer … --start-nonce … --multisig …`
   → publish as repo-root `CANONICAL.md` BEFORE deploy transactions.
2. `make_pack.py` → publish tarball + its sha256 alongside.
3. LiquiditySeeder (Solidity) hashes join CANONICAL.md from the forge
   artifact; it also gets normal Etherscan/Sourcify verification.
