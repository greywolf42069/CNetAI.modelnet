# Independent-rebuild rehearsal — evidence

> Historical record: entries below are dated evidence for superseded
> contract sets. The current genesis set is the final 2026-12-19 section:
> 6 Huff contracts (no BountyReserve) plus Solidity LiquiditySeeder.
> BountyReserve is deleted; no reserve contract exists in genesis.

Requirement: a stranger with only the publication pack + the pinned
toolchain fetch reproduces every landed Huff contract byte-identical in
<15 minutes. Rehearsed 2026-12-13 by the lane that built the pack
(not yet by a truly independent party — see gaps).

## Setup (deliberately hostile to cached state)

- Fresh temp dir `/tmp/rehearsal`; only
  `modelnet-verification-pack.tar.gz` copied in
  (85,435 bytes, sha256
  `db85a0f150ada82f32a171c3590391ecf5cc308a8559362888c61cf925d5ca7d`
  for the rehearsed build; the tarball hash changes whenever pack
  contents change — including adding this file — so the freeze-time
  hash is published alongside the tarball, never inside it).
- `HOME` redirected to an empty temp home: no pre-installed `hnc`,
  `hnc` confirmed absent from PATH. `setup-toolchain.sh` therefore did
  a real download of the pinned release asset (18.6 MB) with sha256
  checks on asset and binary.
- No foundry/cast, no node, no pip: python3 stdlib + curl + tar only.

## Timed run

| Step | Command | Wall time |
|---|---|---|
| Unpack + contents check | `tar -xzf … && sha256sum -c PACK_CONTENTS.sha256` | 0.03 s |
| Pinned toolchain fetch+install | `huff/setup-toolchain.sh` | 13.35 s (download-bound) |
| Rebuild + diff gate | `python3 verification/build.py` | 0.66 s |
| **Total** | | **≈14 s** (budget 15 min) |

Result: `PASS: 6 contracts reproduce byte-identical under
hnc 1.7.1 (rev: 2fe1d0c9), -e cancun` — SeatToken, SeatAuction,
SponsorshipEscrow, FeeRouter, FounderVesting, BountyReserve.
SeatStaking + LiquiditySeeder printed as PENDING notes (not landed /
Solidity respectively), not silently skipped.
`render_canonical.py` also run inside the pack with anvil test
addresses: 6 init-code hashes rendered; CREATE addresses match
`cast compute-address` (checked in-repo).

Negative test (in-repo, same day): one hex digit flipped in a copy of
`FeeRouter.creation.bin` → gate RED, exit 1, 3 FAIL lines naming
sha256/keccak mismatch and first differing byte offset. Pack assembly
refuses to run when the gate is RED; two consecutive `make_pack.py`
runs produced identical tarball sha256 (deterministic tar).

## Friction points found

1. **Platform pin is linux-x86_64 only.** The pinned asset +
   `setup-toolchain.sh` assume it. A macOS/ARM verifier currently has
   no pinned asset/hash to fetch — needs per-platform pins in
   `huff/TOOLCHAIN.md` + installer branching before public launch,
   or the claim narrows to "reproducible on linux x86_64" (build.py
   already only warns on binary-hash mismatch and hard-gates on
   version/rev, so a same-rev other-platform hnc would pass).
2. **First run needs network** to GitHub releases (18.6 MB). Offline
   verification requires vendoring/mirroring the asset; the sha256
   pin makes any mirror safe to use.
3. **`~/.local/bin` may not be on PATH** — handled: build.py searches
   `$HNC`, PATH, then `~/.local/bin/hnc`. No PATH surgery needed.
4. **`hnc -r` refuses trailer contracts** (by design) — handled via
   runtime-template-is-creation-suffix check; documented in README
   and CANONICAL template so a verifier doesn't read it as failure.
5. **Gate caught real drift on first run:** `huff/README.md` keccak256
   values for BountyReserve + FounderVesting (creation+runtime) were
   stale/wrong while sha256s were correct; corrected same day,
   cast-verified. This is the argument for the manifest↔README
   cross-check existing at all.

## Gaps / not yet proven

- SeatStaking (Huff, other lane) and LiquiditySeeder (Solidity) not in
  the gate yet; landing procedure is in `verification/README.md`.
- No truly independent party has run this; rehearsal was by the pack
  author on the build VM (fresh HOME/dir, real download, but same
  network/machine class).
- On-chain comparison (`cast code` vs template+trailer) untested until
  Sepolia rehearsal deploys exist.
- Per-platform compiler pins (point 1) unresolved.

## Re-run 2026-12-13 (7/7; superseded)

Fresh-clone stranger rehearsal found the manifest stale after
SeatStaking landed + BountyReserve hardening (gate would FAIL on
public HEAD), and `--update-manifest` itself zeroed trailer_bytes
(dict overwrite — fixed in build.py, trailers preserved). Manifest
regenerated for 7 contracts; gate re-run locally:
`PASS: 7 contracts reproduce byte-identical under hnc 1.7.1
(rev: 2fe1d0c9), -e cancun` in ~1.2s. LiquiditySeeder remains the
only PENDING note (Solidity, by design).

## Re-run 2026-12-18 (NO VOTING ruling; superseded)

BountyReserve became an immutable endowment (`constructor(address
feeRouter)` only, no successor/quorum/bond/timelock/release path) and
SeatStaking dropped its reserve arg and vote-lock oracle. Manifest
regenerated for the new hashes; `verification/build.py` re-run:
`PASS: 7 contracts reproduce byte-identical under hnc 1.7.1
(rev: 2fe1d0c9), -e cancun`. LiquiditySeeder remains the only PENDING
note (Solidity, by design).

## Re-run 2026-12-19 (genesis splits ruling; supersedes entries above)

Wolf rulings 2026-12-18/19: no voting at all, BountyReserve deleted
from genesis (reserve share 0%), staking reward share 0% (seat =
forum gating + future host-pay multiplier), seat-sale proceeds 35%
founder vesting / 65% remainder LiquiditySeeder, FeeRouter founder
decay 40/25/15/10/5 with the (100 - X)% depth remainder pushed to
LiquiditySeeder, MDINU 10.71% of the founder slice. The genesis Huff
set is therefore 6 contracts (SeatToken, SeatAuction,
SponsorshipEscrow, FeeRouter, FounderVesting, SeatStaking);
LiquiditySeeder (Solidity) and BbsBoard (prototype, not deployed)
remain PENDING notes. Manifest regenerated for the new hashes and
`huff/README.md` updated to match; `verification/build.py` re-run
2026-12-19: `PASS: 6 contracts reproduce byte-identical under
hnc 1.7.1 (rev: 2fe1d0c9), -e cancun`. Earlier
entries above are history and describe superseded contract sets.
