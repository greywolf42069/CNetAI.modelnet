#!/usr/bin/env python3
"""Precompute ModelNet contract addresses from a dedicated deployer.

Doctrine (lanes/SEPOLIA_REHEARSAL.md): CREATE2 pre-announcement is
circular here -- ctor args embed sibling addresses, so init-code hash
depends on addresses that depend on init-code hash. CREATE nonce
prediction has no such cycle: addresses are known before deploy and
ctor args may embed them. Publish deployer + nonce map + init-code
hashes in CANONICAL.md at freeze; anyone recomputes with this script.
Usage: addresses.py <deployer_address_eip55> <start_nonce>
Pure Python (deploy/deploy.py primitives); no foundry dependency.
"""
import importlib.util
import os
import sys

_spec = importlib.util.spec_from_file_location(
    "modelnet_deploy",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy.py"))
dep = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dep)

if len(sys.argv) != 3:
    print(__doc__)
    sys.exit(2)
try:
    deployer = dep.check_addr("deployer", sys.argv[1])
except dep.DeployError as e:
    print(f"ABORT: {e}", file=sys.stderr)
    sys.exit(2)
start = int(sys.argv[2])
addr = dep.predict_addresses(deployer, start)
for i, name in enumerate(dep.ORDER):
    print(f"nonce {start+i:3d}  {name:18s}  {dep.to_checksum(addr[name])}")
