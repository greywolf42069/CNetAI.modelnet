# Toolchain pin — Huff Neo

- Compiler: Huff Neo `hnc` (cakevm/huff-neo)
- Version: 1.7.1
- Rev: 2fe1d0c9
- `hnc --version` output: `hnc 1.7.1 (rev: 2fe1d0c9)`
- Asset URL: https://github.com/cakevm/huff-neo/releases/download/v1.7.1/hnc-v1.7.1-x86_64-unknown-linux-gnu.tar.gz
- sha256 of downloaded release asset (hnc-v1.7.1-x86_64-unknown-linux-gnu.tar.gz):
  `da57ff18630d75a27499adea7fe8e31a1cdb7984842b5ec533a32b3bdae1f1e2`
- sha256 of installed binary ($HOME/.local/bin/hnc):
  `62f3c6ad2edb1ef7f8f0b25c45150a108837b011c943444d13e288114d0fc569`
- Installed path: `$HOME/.local/bin/hnc` (installed by `setup-toolchain.sh`, idempotent)

## EVM target decision

Compile with `-e cancun` explicitly. hnc's default target (osaka) is newer
than Ethereum mainnet; cancun is the safe pinned target for this project.

## Idempotency evidence

- First run of `setup-toolchain.sh`: downloaded the asset and installed hnc;
  `hnc --version` reported `hnc 1.7.1 (rev: 2fe1d0c9)`.
- Second run of `setup-toolchain.sh`: printed `already installed` and exited 0
  without downloading.
