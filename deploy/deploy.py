#!/usr/bin/env python3
"""ModelNet Stage 0 deploy — full 8-contract wiring, CREATE nonce-map doctrine.

Doctrine (lanes/SEPOLIA_REHEARSAL.md): CREATE2 pre-announcement is circular
(ctor args embed sibling addresses), so addresses are predicted from a fresh
dedicated deployer + start nonce (deploy/addresses.py) and ctor args embed
the predictions. Publish deployer + nonce map + init/runtime hashes in
CANONICAL.md at freeze; anyone recomputes.

Fail-closed rules, all checked BEFORE the first transaction:
  * every Huff creation bin present + parseable (read at runtime from
    huff/*.creation.bin; FounderVesting/SeatStaking land from their lane)
  * LiquiditySeeder Solidity artifact built (forge build in ref/)
  * locked constants exact (guards below — a drifted constant aborts)
  * external addresses nonzero, distinct, not colliding with predicted
    siblings or the deployer
  * chain is anvil (31337) or Sepolia (11155111) ONLY. Mainnet (1) and
    everything else is refused: mainnet deploy is Wolf-gated and is not
    this script's job. No spending happens without an explicit deploy run
    on an allowed chain.
  * deployer nonce == start nonce, predicted addresses have no code yet

If a deploy tx fails mid-sequence a nonce is burned and every later
predicted address shifts: STOP, new deployer, new map, re-announce.
Never improvise mid-sequence (SEPOLIA_REHEARSAL.md rule 4).

Modes:
  --plan      print nonce map, ctor args, init-code hashes; no network.
              Missing bins are reported and exit is nonzero (fail closed),
              but the plan for present contracts still prints.
  --estimate  eth_estimateGas per contract against --rpc-url; sends
              nothing. Partial (missing bins) => estimates what exists,
              lists the missing, exits nonzero.
  (default)   deploy sequentially in nonce order, assert each landed
              address == prediction, verify allocations on-chain, print
              gas per contract + total and init/runtime hashes.

Key handling: DEPLOYER_PRIVATE_KEY env var only (never a CLI arg, never
logged). --anvil-default-key uses anvil account 0's well-known key and is
refused on any chain but 31337.

Usage (anvil dry-run):
  anvil &
  deploy/deploy.py --estimate --rpc-url http://127.0.0.1:8545 \
      --deployer 0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266 \
      --multisig 0x70997970C51812dc3A010C7d01b50e0d17dc79C8
  deploy/deploy.py --rpc-url http://127.0.0.1:8545 --anvil-default-key \
      --multisig 0x70997970C51812dc3A010C7d01b50e0d17dc79C8
"""
import argparse
import json
import os
import subprocess
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOUNDRY = os.path.expanduser("~/workspace/tools/foundry/bin")
CAST = os.path.join(FOUNDRY, "cast")
FORGE = os.path.join(FOUNDRY, "forge")

# ---------------------------------------------------------------------------
# Locked constants (DECISIONS.md / PARAM_LOCK_DEC13.md). Guards re-assert
# these exact values; changing one here without a new Wolf lock is drift.
# ---------------------------------------------------------------------------
LAUNCH_TS = 1798156800                 # 2026-12-25 00:00 UTC
SEEDER_CARVE = 222 * 10**18            # LOCKED 2026-12-12 (inventory 742)
ESCROW_CAP = 500 * 10**18              # LOCKED 500 ETH per vault
MIN_STAKE = 10**17                     # LOCKED 0.1 MNST
VESTING_SECONDS = 78_883_200           # LOCKED calendar-exact, vested 2029-06-25
DECAY_BOUNDS = [1861315200, 1955923200, 2113776000, 2587075200]  # 2028/31/36/51
# Successor numbers (quorum 20% snapshot, 14d+14d, staked-at-finalize,
# 90d timelock, 2%/30d) are bytecode constants inside BountyReserve —
# no ctor arg carries them; differential tests pin them.
# MDINU 10.71% of founder slice is a FeeRouter bytecode constant likewise.

UNISWAP_FACTORY = "0x5C69bEe701ef814a2B6a3EDD4B1652CB9cc5aA6f"   # mainnet V2
UNISWAP_ROUTER = "0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D"    # mainnet V2
WETH = "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"              # mainnet WETH9
# Sepolia Uniswap V2 profile — pinned + onchain-verified 2026-12-13
# (lanes/SEPOLIA_REHEARSAL.md). Rehearsal only; canonical deploy is
# mainnet-profile. --profile sepolia selects these unless overridden.
SEPOLIA_FACTORY = "0xF62c03E08ada871A0bEb309762E260a7a6a880E6"
SEPOLIA_ROUTER = "0xeE567Fe1712Faf6149d80dA1E6934E354124CfE3"
SEPOLIA_WETH = "0xfFf9976782d46CC05630D1f6eBAb18b2324d6B14"

ALLOWED_CHAINS = {31337: "anvil", 11155111: "sepolia"}
ANVIL_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"

# Nonce order is canonical (deploy/addresses.py ORDER). Bin name differs for
# the vault: Huff deliverable is SponsorshipEscrow, reference SponsorshipVault.
ORDER = ["SeatToken", "SeatAuction", "SponsorshipVault", "FeeRouter",
         "FounderVesting", "LiquiditySeeder", "SeatStaking", "BountyReserve"]
HUFF_BIN = {
    "SeatToken": "SeatToken.creation.bin",
    "SeatAuction": "SeatAuction.creation.bin",
    "SponsorshipVault": "SponsorshipEscrow.creation.bin",
    "FeeRouter": "FeeRouter.creation.bin",
    "FounderVesting": "FounderVesting.creation.bin",
    "SeatStaking": "SeatStaking.creation.bin",
    "BountyReserve": "BountyReserve.creation.bin",
}


def die(msg):
    print(f"ABORT (fail closed, nothing sent): {msg}", file=sys.stderr)
    sys.exit(2)


def cast(*args):
    out = subprocess.run([CAST, *args], capture_output=True, text=True)
    if out.returncode != 0:
        die(f"cast {' '.join(args[:2])}... failed: {out.stderr.strip()[:300]}")
    return out.stdout.strip()


def rpc(url, method, params):
    req = urllib.request.Request(
        url, data=json.dumps({"jsonrpc": "2.0", "id": 1,
                              "method": method, "params": params}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        resp = json.load(r)
    if "error" in resp:
        raise RuntimeError(f"{method}: {resp['error']}")
    return resp["result"]


def check_addr(name, a):
    if not (isinstance(a, str) and len(a) == 42 and a.startswith("0x")):
        die(f"{name} is not an address: {a!r}")
    int(a, 16)  # hex-valid or ValueError propagates as crash-before-send
    if int(a, 16) == 0:
        die(f"{name} is the zero address")
    return "0x" + a[2:].lower()


def word_addr(a):
    return int(a, 16).to_bytes(32, "big")


def word_uint(n):
    assert 0 <= n < 2**256
    return n.to_bytes(32, "big")


def ctor_args(name, addr, ext, launch_ts=LAUNCH_TS):
    """ABI-encoded ctor args (all static types: address/uint64/uint256/
    uint64[4] — plain 32-byte words, matching abi.encode in the
    differential tests and the Solidity reference constructors)."""
    if name == "SeatToken":      # (auction, vesting, seeder, carve)
        return b"".join([word_addr(addr["SeatAuction"]),
                         word_addr(addr["FounderVesting"]),
                         word_addr(addr["LiquiditySeeder"]),
                         word_uint(SEEDER_CARVE)])
    if name == "SeatAuction":    # (token, vesting, reserve, seeder, start)
        return b"".join([word_addr(addr["SeatToken"]),
                         word_addr(addr["FounderVesting"]),
                         word_addr(addr["BountyReserve"]),
                         word_addr(addr["LiquiditySeeder"]),
                         word_uint(launch_ts)])
    if name == "SponsorshipVault":  # (feeRouter, escrowCapWei)
        return b"".join([word_addr(addr["FeeRouter"]), word_uint(ESCROW_CAP)])
    if name == "FeeRouter":      # (founder, reserve, staking, mdinu, bounds[4])
        return b"".join([word_addr(ext["multisig"]),
                         word_addr(addr["BountyReserve"]),
                         word_addr(addr["SeatStaking"]),
                         word_addr(ext["mdinu_treasury"])]
                        + [word_uint(b) for b in DECAY_BOUNDS])
    if name == "FounderVesting":  # (beneficiary, token, start, duration)
        return b"".join([word_addr(ext["multisig"]),
                         word_addr(addr["SeatToken"]),
                         word_uint(launch_ts), word_uint(VESTING_SECONDS)])
    if name == "LiquiditySeeder":  # (token, auction, factory, router, weth, feeRouter)
        # feeRouter arg added SR-10 (2026-12-13): sweepExhaustedEth sink.
        # Predicted sibling address, nonce map unchanged.
        return b"".join([word_addr(addr["SeatToken"]),
                         word_addr(addr["SeatAuction"]),
                         word_addr(ext["factory"]), word_addr(ext["router"]),
                         word_addr(ext["weth"]), word_addr(addr["FeeRouter"])])
    if name == "SeatStaking":    # (token, feeRouter, minStakeWad, reserve)
        return b"".join([word_addr(addr["SeatToken"]),
                         word_addr(addr["FeeRouter"]), word_uint(MIN_STAKE),
                         word_addr(addr["BountyReserve"])])
    if name == "BountyReserve":  # (seatStaking, feeRouter)
        return b"".join([word_addr(addr["SeatStaking"]),
                         word_addr(addr["FeeRouter"])])
    die(f"unknown contract {name}")


def guard_constants():
    assert SEEDER_CARVE == 222 * 10**18
    assert 964 * 10**18 - SEEDER_CARVE == 742 * 10**18  # auction inventory
    assert ESCROW_CAP == 500 * 10**18
    assert MIN_STAKE == 10**17
    assert VESTING_SECONDS == 78_883_200
    assert LAUNCH_TS == 1798156800
    assert DECAY_BOUNDS == sorted(DECAY_BOUNDS) and len(set(DECAY_BOUNDS)) == 4
    assert DECAY_BOUNDS[0] > LAUNCH_TS


def load_creation_code(name, build_seeder=True):
    """Return creation bytecode bytes, or None if the artifact is missing."""
    if name == "LiquiditySeeder":
        artifact = os.path.join(
            ROOT, "ref/out/LiquiditySeeder.sol/LiquiditySeeder.json")
        if build_seeder:
            if not os.path.exists(FORGE):
                die(f"forge not found at {FORGE} (needed to build seeder)")
            r = subprocess.run([FORGE, "build"], cwd=os.path.join(ROOT, "ref"),
                               capture_output=True, text=True)
            if r.returncode != 0:
                die(f"forge build (ref/) failed: {r.stderr.strip()[-300:]}")
        if not os.path.exists(artifact):
            return None
        obj = json.load(open(artifact))["bytecode"]["object"]
        code = bytes.fromhex(obj[2:] if obj.startswith("0x") else obj)
        return code or None
    path = os.path.join(ROOT, "huff", HUFF_BIN[name])
    if not os.path.exists(path):
        return None
    text = open(path).read().strip()
    if text.startswith(("0x", "0X")):
        text = text[2:]
    if not text or len(text) % 2:
        die(f"{path} is empty or odd-length hex")
    return bytes.fromhex(text)


def predict_addresses(deployer, start_nonce):
    addr = {}
    for i, name in enumerate(ORDER):
        out = cast("compute-address", deployer, "--nonce", str(start_nonce + i))
        addr[name] = "0x" + out.split()[-1][2:].lower()
    return addr


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--plan", action="store_true", help="print map/args/hashes, no network")
    ap.add_argument("--estimate", action="store_true", help="eth_estimateGas only, sends nothing")
    ap.add_argument("--rpc-url", default="http://127.0.0.1:8545")
    ap.add_argument("--deployer", help="deployer address (plan/estimate; deploy derives it from the key)")
    ap.add_argument("--start-nonce", type=int, default=None,
                    help="published start nonce; deploy aborts if chain nonce differs")
    ap.add_argument("--multisig", required=True,
                    help="founder multisig: FeeRouter founder + vesting beneficiary")
    ap.add_argument("--mdinu-treasury", default=None,
                    help="MDINU treasury accumulator (default: the multisig)")
    ap.add_argument("--profile", choices=["mainnet", "sepolia"],
                    default="mainnet",
                    help="external-address profile (factory/router/WETH)")
    ap.add_argument("--factory", default=None)
    ap.add_argument("--router", default=None)
    ap.add_argument("--weth", default=None)
    ap.add_argument("--launch-ts", type=int, default=None,
                    help="REHEARSAL ONLY: override launch timestamp (auction/"
                         "vesting start). Refused unless chain is anvil/"
                         "sepolia (mainnet already refused); a past ts puts "
                         "VRGDA at floor price for cheap seeder-trigger "
                         "rehearsal. Never for a real deploy.")
    ap.add_argument("--anvil-default-key", action="store_true",
                    help="use anvil account 0 key (chain 31337 only)")
    args = ap.parse_args()

    if not os.path.exists(CAST):
        die(f"cast not found at {CAST}")
    guard_constants()
    launch_ts = LAUNCH_TS
    if args.launch_ts is not None:
        if not (0 < args.launch_ts < DECAY_BOUNDS[0]):
            die("--launch-ts out of sane range (0, first decay bound)")
        launch_ts = args.launch_ts
        print(f"!! REHEARSAL launch-ts override: {launch_ts} "
              f"(canonical {LAUNCH_TS}) — NOT a canonical deploy !!",
              file=sys.stderr)

    ext = {
        "multisig": check_addr("multisig", args.multisig),
        "mdinu_treasury": check_addr("mdinu-treasury",
                                     args.mdinu_treasury or args.multisig),
        "factory": check_addr("factory", args.factory or (
            SEPOLIA_FACTORY if args.profile == "sepolia" else UNISWAP_FACTORY)),
        "router": check_addr("router", args.router or (
            SEPOLIA_ROUTER if args.profile == "sepolia" else UNISWAP_ROUTER)),
        "weth": check_addr("weth", args.weth or (
            SEPOLIA_WETH if args.profile == "sepolia" else WETH)),
    }
    if len({ext["factory"], ext["router"], ext["weth"]}) != 3:
        die("factory/router/weth must be three distinct addresses")

    # ---- resolve deployer + chain (deploy/estimate talk to the RPC) ----
    key = None
    chain_id = None
    if not args.plan:
        try:
            chain_id = int(rpc(args.rpc_url, "eth_chainId", []), 16)
        except Exception as e:
            die(f"cannot reach RPC {args.rpc_url}: {e}")
        if chain_id not in ALLOWED_CHAINS:
            die(f"chain {chain_id} refused — only anvil 31337 / sepolia "
                f"11155111; mainnet deploy is Wolf-gated, not this script")
    if args.anvil_default_key:
        if chain_id != 31337:
            die("--anvil-default-key refused off anvil (chain 31337)")
        key = ANVIL_KEY
    elif not args.plan and not args.estimate:
        key = os.environ.get("DEPLOYER_PRIVATE_KEY")
        if not key:
            die("DEPLOYER_PRIVATE_KEY env var not set (or --anvil-default-key on anvil)")
    if key:
        deployer = "0x" + cast("wallet", "address", key)[2:].lower()
        if args.deployer and check_addr("deployer", args.deployer) != deployer:
            die("--deployer does not match the signing key")
    elif args.deployer:
        deployer = check_addr("deployer", args.deployer)
    else:
        die("--deployer required for --plan/--estimate without a key")

    start_nonce = args.start_nonce
    if start_nonce is None:
        if args.plan:
            start_nonce = 0
        else:
            start_nonce = int(rpc(args.rpc_url, "eth_getTransactionCount",
                                  [deployer, "latest"]), 16)

    addr = predict_addresses(deployer, start_nonce)
    predicted = set(addr.values())
    if len(predicted) != len(ORDER):
        die("predicted addresses collide — nonce map broken")
    for k, v in ext.items():
        if v in predicted:
            die(f"{k} {v} collides with a predicted contract address")
        if v == deployer:
            die(f"{k} must not be the deployer")
    if deployer in predicted:
        die("deployer collides with a predicted contract address")

    # ---- load every creation code BEFORE any tx (fail closed) ----
    init, missing = {}, []
    for name in ORDER:
        code = load_creation_code(name)
        if code is None:
            missing.append(name)
            continue
        init[name] = code + ctor_args(name, addr, ext, launch_ts)

    print(f"deployer {deployer}  start nonce {start_nonce}"
          + (f"  chain {chain_id} ({ALLOWED_CHAINS[chain_id]})" if chain_id else "  (plan)"))
    print(f"multisig {ext['multisig']}  mdinuTreasury {ext['mdinu_treasury']}")
    print(f"uniswap factory {ext['factory']} router {ext['router']} weth {ext['weth']}")
    for i, name in enumerate(ORDER):
        if name in init:
            h = cast("keccak", "0x" + init[name].hex())
            print(f"nonce {start_nonce+i:3d}  {name:18s}  {addr[name]}  "
                  f"init {len(init[name])}B  initHash {h}")
        else:
            print(f"nonce {start_nonce+i:3d}  {name:18s}  {addr[name]}  "
                  f"MISSING creation code ({HUFF_BIN.get(name, 'seeder artifact')})")
    if missing:
        print(f"MISSING: {', '.join(missing)} — "
              + ("estimating present contracts only; " if args.estimate else "")
              + "deploy refused until every bin exists (fail closed).",
              file=sys.stderr)

    if args.plan:
        sys.exit(2 if missing else 0)

    if args.estimate:
        total = 0
        for name in ORDER:
            if name not in init:
                print(f"{name:18s}  no estimate (missing bin)")
                continue
            try:
                gas = int(rpc(args.rpc_url, "eth_estimateGas",
                              [{"from": deployer,
                                "data": "0x" + init[name].hex()}]), 16)
            except RuntimeError as e:
                print(f"{name:18s}  ESTIMATE REVERTED: {e}")
                continue
            total += gas
            print(f"{name:18s}  est gas {gas:,}")
        print(f"{'TOTAL (present)':18s}  est gas {total:,}"
              + ("  [PARTIAL — missing bins excluded]" if missing else ""))
        sys.exit(2 if missing else 0)

    # ---- deploy: remaining preflight, then sequential sends ----
    if missing:
        die(f"missing creation code for {', '.join(missing)}")
    nonce_now = int(rpc(args.rpc_url, "eth_getTransactionCount",
                        [deployer, "latest"]), 16)
    if nonce_now != start_nonce:
        die(f"deployer nonce is {nonce_now}, start nonce is {start_nonce} — "
            f"map would shift; stop, new deployer, new map")
    if int(rpc(args.rpc_url, "eth_getBalance", [deployer, "latest"]), 16) == 0:
        die("deployer balance is zero")
    for name in ORDER:
        if rpc(args.rpc_url, "eth_getCode", [addr[name], "latest"]) not in ("0x", "0x0"):
            die(f"{name} predicted address {addr[name]} already has code")

    total_gas = 0
    for i, name in enumerate(ORDER):
        out = subprocess.run(
            # options before --create: cast treats anything after the
            # creation code as SIG/ARGS
            [CAST, "send", "--rpc-url", args.rpc_url,
             "--private-key", key, "--json",
             "--create", "0x" + init[name].hex()],
            capture_output=True, text=True)
        if out.returncode != 0:
            print(f"DEPLOY FAILED at {name} (nonce {start_nonce+i}): "
                  f"{out.stderr.strip()[:400]}\nA nonce may be burned — STOP. "
                  f"New deployer, new map, re-announce. Do not continue.",
                  file=sys.stderr)
            sys.exit(3)
        receipt = json.loads(out.stdout)
        landed = receipt["contractAddress"].lower()
        gas = int(receipt["gasUsed"], 16)
        total_gas += gas
        status = receipt.get("status")
        if status not in ("0x1", 1, None) or landed != addr[name]:
            print(f"MISMATCH at {name}: status={status} landed={landed} "
                  f"predicted={addr[name]} — STOP, new deployer, new map.",
                  file=sys.stderr)
            sys.exit(3)
        print(f"deployed {name:18s}  {landed}  gas {gas:,}  tx {receipt['transactionHash']}")
    print(f"TOTAL deploy gas {total_gas:,}")

    # ---- post-deploy verification (read-only) ----
    def call(to, sig, *a):
        return cast("call", to, sig, *a, "--rpc-url", args.rpc_url)

    for name in ORDER:
        code = rpc(args.rpc_url, "eth_getCode", [addr[name], "latest"])
        if code in ("0x", "0x0"):
            die(f"post-check: {name} has no runtime code")
        print(f"runtime {name:18s}  {(len(code)-2)//2}B  hash {cast('keccak', code)}")
    checks = [
        ("totalSupply", call(addr["SeatToken"], "totalSupply()(uint256)"),
         1071 * 10**18),
        ("balanceOf(auction)=742", call(addr["SeatToken"],
         "balanceOf(address)(uint256)", addr["SeatAuction"]), 742 * 10**18),
        ("balanceOf(vesting)=107", call(addr["SeatToken"],
         "balanceOf(address)(uint256)", addr["FounderVesting"]), 107 * 10**18),
        ("balanceOf(seeder)=222", call(addr["SeatToken"],
         "balanceOf(address)(uint256)", addr["LiquiditySeeder"]), SEEDER_CARVE),
    ]
    for label, got, want in checks:
        got_n = int(got.split()[0])
        print(f"check {label}: {got_n} {'OK' if got_n == want else 'FAIL want ' + str(want)}")
        if got_n != want:
            sys.exit(4)
    print("DEPLOY OK — publish deployer + nonce map + hashes in CANONICAL.md")


if __name__ == "__main__":
    main()
