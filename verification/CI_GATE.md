# CI diff-gate design — reproducibility

Goal: no commit can change what will be deployed without the change
being visible as a hash diff, and no published artifact can drift from
the source that supposedly produces it. The gate is `verification/build.py`;
CI is just automation around it plus the existing test suite. Nothing
here deploys, spends, or pushes — CI is read-only verification.

## Per-commit gate (every push / PR, blocks merge)

Runner: stock linux x86_64 (matches the pinned hnc asset; other
platforms need their own pinned asset + hash in TOOLCHAIN.md first).

1. **Pinned toolchain fetch** — `huff/setup-toolchain.sh`. It downloads
   the pinned release asset and sha256-checks asset + binary; a
   compromised or re-tagged upstream release fails here, loudly.
   Cache `~/.local/bin/hnc` keyed by the asset sha256 (cache hit still
   re-runs the version check in build.py).
2. **Reproducibility gate** — `python3 verification/build.py`.
   Blocks on: compiler pin mismatch; any source/bin hash != manifest;
   any manifest hash absent from `huff/README.md`; recompiled creation
   code not byte-identical; runtime template not exact creation
   suffix; unmanifested `.huff` or missing files. (~1s for 6 contracts
   once hnc is present; measured in REHEARSAL.md.)
3. **Keccak self-test** — `python3 verification/_keccak.py`
   (vectors incl. the len≡135 mod 136 padding edge).
4. **CANONICAL render determinism** — render placeholder form and diff
   against the pack's committed expectation:
   `python3 verification/render_canonical.py > /tmp/C.md` twice, byte
   identical; plus `--deployer 0xf39F…2266 --start-nonce 0 --multisig
   0x7099…79C8` smoke render must contain the known anvil nonce-0
   address `0x5fbdb2315678afecb367f032d93f642f64180aa3` (guards the
   pure-Python CREATE/RLP path).
5. **Differential tests** — existing forge suite in `huff/`
   (`forge test`, solc 0.8.26 pinned in foundry.toml). Slower; may run
   as a parallel job, but merge requires it green. Reproducibility
   without behavior tests proves only that we ship what we wrote.
6. **Pack assembly** — `python3 verification/make_pack.py` must
   succeed (it re-runs the gate itself and refuses when RED) and the
   tarball sha256 is logged as a build artifact. Two runs in the same
   job must produce identical tarball hashes (determinism check).

## What blocks, what only warns

Blocks merge: any step above failing; a diff that touches
`huff/*.huff` or `huff/*.bin` without a matching `manifest.json` +
`huff/README.md` hash update in the same commit (build.py enforces
this mechanically — no path-filter heuristics needed); a diff that
touches `verification/manifest.json` hashes without touching the
corresponding source/bin (same enforcement, reverse direction).

Warns only: hnc binary sha256 differing from the linux-x86_64 pin
(expected on other platforms; version/rev string is the hard gate);
pending-contract notes (LiquiditySeeder Solidity + BbsBoard prototype).

## Freeze / release gate (manual, Wolf-gated)

Not CI: publishing CANONICAL.md with the real deployer, publishing the
pack tarball + sha256, Sepolia rehearsal, mainnet deploy. CI's job at
freeze is only to prove the frozen commit is green under the
per-commit gate and that the published tarball hash equals the hash CI
produced from that commit. If they differ, the published pack did not
come from the frozen source — stop.

## Anti-goals

- No auto-update of manifest hashes in CI (`--update-manifest` is a
  human, reviewed act; CI running it would bless whatever landed).
- No `continue-on-error`, no soft-fail on the reproducibility job.
- No network dependence beyond the pinned hnc asset (and forge/solc
  for the differential job); the gate itself is offline once hnc is
  cached.
