#!/usr/bin/env python3
"""Precompute ModelNet contract addresses from a dedicated deployer.

Doctrine (lanes/SEPOLIA_REHEARSAL.md): CREATE2 pre-announcement is
circular here -- ctor args embed sibling addresses, so init-code hash
depends on addresses that depend on init-code hash. CREATE nonce
prediction has no such cycle: addresses are known before deploy and
ctor args may embed them. Publish deployer + nonce map + init-code
hashes in CANONICAL.md at freeze; anyone recomputes with this script.
Usage: addresses.py <deployer_address> <start_nonce>
"""
import subprocess, sys, os
ORDER = ["SeatToken","SeatAuction","SponsorshipVault","FeeRouter",
         "FounderVesting","LiquiditySeeder","SeatStaking","BountyReserve"]
cast = os.path.expanduser("~/workspace/tools/foundry/bin/cast")
deployer, start = sys.argv[1], int(sys.argv[2])
for i, name in enumerate(ORDER):
    out = subprocess.check_output([cast,"compute-address",deployer,
        "--nonce",str(start+i)], text=True)
    print(f"nonce {start+i:3d}  {name:18s}  {out.strip().split()[-1]}")
