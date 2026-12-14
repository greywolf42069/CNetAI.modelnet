#!/usr/bin/env python3
"""ModelNet Stage 0 deploy ceremony — 8 contracts, CREATE nonce-map doctrine.

Doctrine (lanes/SEPOLIA_REHEARSAL.md): CREATE2 pre-announcement is circular
(ctor args embed sibling addresses), so addresses are predicted from a fresh
dedicated deployer + start nonce and ctor args embed the predictions.
Publish deployer + nonce map + init/runtime hashes in CANONICAL.md BEFORE
the deploy transactions (freeze, Dec 23); anyone recomputes. Deploy happens
BEFORE genesis; the auction opens at genesis by its startTime constant,
never by frontend clock.

GENESIS (LOCKED 2026-12-13, DECISIONS.md): 2026-12-25 12:00 CST =
18:00 UTC, LAUNCH_TS = 1798221600. Deploy before genesis. Dec 24 is a
blackout (no deploys, no decisions) — the noon-CST genesis is what makes
that possible; the old 00:00 UTC genesis fell on Dec 24 18:00 CST.
Decay bounds are FeeRouter ctor args ONLY (immutable trailer; no bytecode
constant, differential tests pass their own bounds), so they shift +64800s
with genesis to stay exact Dec-25 18:00 UTC anniversaries
2028/2031/2036/2051. Vesting duration is unchanged: start + 78,883,200s
lands 2029-06-25 18:00 UTC, still calendar-exact 30 months.

Modes (exactly one; default = deploy):
  --plan             offline: nonce map, ctor args, init hashes, PLAN_HASH.
                     No network, no key. --canonical-out writes the
                     PRE-DEPLOY CANONICAL.md commitment.
  --estimate         eth_estimateGas for all 8 against --rpc-url; sends
                     nothing. Ext-address code/cross-checks run.
  --fork-simulation  estimate + eth_call creation simulation for all 8
                     (returns would-be runtime code; compared byte-exact
                     for Huff, captured for the Solidity seeder). Sends
                     nothing. Point --rpc-url at a mainnet fork for the
                     full-fidelity version; plain anvil also works (ctors
                     make no sibling calls, so independent simulation is
                     meaningful; sequential interaction is proven by the
                     anvil rehearsal, deploy/anvil_rehearsal.sh).
  (default)          deploy sequentially in nonce order with explicit
                     nonce + EIP-1559 fee caps, journal + lockfile,
                     receipt-status enforcement, full constant readback.

Mainnet is multi-gated; EVERY gate must hold or nothing is sent:
  * chain id == 1 AND explicit --mainnet flag (either alone refuses)
  * env MODELNET_MAINNET=I-UNDERSTAND-IMMUTABLE
  * interactive typed confirmation naming multisig + mdinu + genesis
    (stdin must be a TTY; --yes is refused on mainnet)
  * --expect-plan-hash matching the --plan output for these exact inputs
  * explicit --start-nonce (the published map), explicit --max-fee-gwei,
    second RPC (--rpc-url-2) cross-checking preflight + post-deploy
  * clean git tree; no --launch-ts override; no rehearsal overrides
  * multisig EIP-55 checksummed, nonzero, has code (Safe) unless
    --multisig-codeless-ok is passed deliberately
Sepolia (11155111) and anvil (31337) are the rehearsal chains. Any other
chain is refused. Profile (factory/router/WETH) is DERIVED from chain id
(1->mainnet, 11155111->sepolia, 31337->explicit --profile, default
mainnet-profile for fork fidelity); a mismatched --profile refuses.
Mainnet ext addresses are pinned constants: overrides refuse on mainnet.

Key handling: the deployer key comes from env ETH_PRIVATE_KEY (or legacy
DEPLOYER_PRIVATE_KEY; both set and different = refuse), NEVER argv, never
logged, never journaled. cast 1.10.1 does not accept the key via env
(verified 2026-12-13: ETH_PRIVATE_KEY is ignored by `cast wallet address`
and `cast send --private-key env://...` fails to decode), so this script
signs EIP-1559 creation txs in-process (pure-Python secp256k1 + RFC6979,
self-verified by sender recovery before broadcast) and sends raw txs via
RPC. The key never leaves this process. --anvil-default-key uses anvil
account 0's well-known key and is refused on any chain but 31337.

Fail-closed preflight (before first tx): all creation code present,
locked constants exact, checksummed distinct ext addresses not colliding
with predicted siblings/deployer, ext code + router.factory()/WETH()
cross-checks, deployer nonce == start nonce, predicted addresses codeless
(nonzero predicted balances warned — pre-funding grief), balance >=
sum(gas_limit * max_fee) with gas_limit = estimate * (1+buffer).
If a deploy tx fails mid-sequence a nonce may be burned and every later
predicted address shifts: STOP, new deployer, new map, re-announce.
Never improvise mid-sequence (SEPOLIA_REHEARSAL.md rule 4); the journal
records exactly what landed for the partial-deploy comms (runbook §9).

Usage (anvil rehearsal; full script: deploy/anvil_rehearsal.sh):
  anvil &
  deploy/deploy.py --plan --deployer 0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266 \
      --multisig 0x70997970C51812dc3A010C7d01b50e0d17dc79C8 --mdinu-same-as-multisig
  deploy/deploy.py --rpc-url http://127.0.0.1:8545 --anvil-default-key \
      --multisig 0x70997970C51812dc3A010C7d01b50e0d17dc79C8 \
      --mdinu-same-as-multisig --allow-dirty-tree --allow-codeless-ext-on-anvil --yes
"""
import argparse
import hashlib
import hmac as hmac_mod
import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOUNDRY = os.path.expanduser("~/workspace/tools/foundry/bin")
FORGE = os.path.join(FOUNDRY, "forge")

# ---------------------------------------------------------------------------
# Locked constants (DECISIONS.md / PARAM_LOCK_DEC13.md). Guards re-assert
# these exact values; changing one here without a new Wolf lock is drift.
# ---------------------------------------------------------------------------
LAUNCH_TS = 1798221600                 # 2026-12-25 18:00 UTC = 12:00 CST
SEEDER_CARVE = 222 * 10**18            # LOCKED 2026-12-12 (inventory 742)
ESCROW_CAP = 500 * 10**18              # LOCKED 500 ETH per vault
MIN_STAKE = 10**17                     # LOCKED 0.1 MNST
VESTING_SECONDS = 78_883_200           # LOCKED calendar-exact, vested 2029-06-25 18:00 UTC
# Dec-25 18:00 UTC anniversaries 2028/2031/2036/2051 = old bounds +64800.
# Ctor args only (FeeRouter immutable trailer) — differentials unaffected.
DECAY_BOUNDS = [1861380000, 1955988000, 2113840800, 2587140000]
# Successor numbers (quorum floor 53.55, bond 0.222 doubling cap 16x,
# 14d+14d, 90d timelock, 2%/30d) and MDINU 10.71% of founder slice are
# bytecode constants; differential tests pin them, readback verifies them.

UNISWAP_FACTORY = "0x5C69bEe701ef814a2B6a3EDD4B1652CB9cc5aA6f"   # mainnet V2
UNISWAP_ROUTER = "0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D"    # mainnet V2
WETH = "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"              # mainnet WETH9
# Sepolia Uniswap V2 profile — pinned + onchain-verified 2026-12-13
# (lanes/SEPOLIA_REHEARSAL.md). Rehearsal only.
SEPOLIA_FACTORY = "0xF62c03E08ada871A0bEb309762E260a7a6a880E6"
SEPOLIA_ROUTER = "0xeE567Fe1712Faf6149d80dA1E6934E354124CfE3"
SEPOLIA_WETH = "0xfFf9976782d46CC05630D1f6eBAb18b2324d6B14"
PROFILES = {
    "mainnet": {"factory": UNISWAP_FACTORY, "router": UNISWAP_ROUTER, "weth": WETH},
    "sepolia": {"factory": SEPOLIA_FACTORY, "router": SEPOLIA_ROUTER, "weth": SEPOLIA_WETH},
}
CHAIN_NAMES = {1: "mainnet", 11155111: "sepolia", 31337: "anvil"}
MAINNET_ENV_VALUE = "I-UNDERSTAND-IMMUTABLE"
ANVIL_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"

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
# Deployed Huff runtime = runtime template ++ ctor-args trailer, except
# SeatToken (no trailer). Matches verification/manifest.json trailer_bytes.
TRAILER_IS_CTOR_ARGS = {n: n != "SeatToken" for n in ORDER if n in HUFF_BIN}


class DeployError(Exception):
    """Fail-closed refusal: nothing was (or will be) sent by this run."""


def die(msg):
    raise DeployError(msg)


# ---------------------------------------------------------------------------
# Keccak-256 (vendored pure Python; same algorithm as
# verification/_keccak.py, vectors pinned in deploy/test_deploy.py).
# hashlib.sha3_256 is NIST SHA-3, NOT Ethereum Keccak.
# ---------------------------------------------------------------------------
_RC = [0x0000000000000001, 0x0000000000008082, 0x800000000000808A,
       0x8000000080008000, 0x000000000000808B, 0x0000000080000001,
       0x8000000080008081, 0x8000000000008009, 0x000000000000008A,
       0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
       0x000000008000808B, 0x800000000000008B, 0x8000000000008089,
       0x8000000000008003, 0x8000000000008002, 0x8000000000000080,
       0x000000000000800A, 0x800000008000000A, 0x8000000080008081,
       0x8000000000008080, 0x0000000080000001, 0x8000000080008008]
_RHO = [0, 1, 62, 28, 27, 36, 44, 6, 55, 20, 3, 10, 43, 25, 39, 41, 45,
        15, 21, 8, 18, 2, 61, 56, 14]
_MASK64 = (1 << 64) - 1


def _rol(x, n):
    return ((x << n) | (x >> (64 - n))) & _MASK64 if n else x


def _f1600(a):
    for rc in _RC:
        c = [a[x] ^ a[x + 5] ^ a[x + 10] ^ a[x + 15] ^ a[x + 20]
             for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rol(c[(x + 1) % 5], 1) for x in range(5)]
        a = [a[i] ^ d[i % 5] for i in range(25)]
        b = [0] * 25
        for x in range(5):
            for y in range(5):
                b[y + 5 * ((2 * x + 3 * y) % 5)] = _rol(a[x + 5 * y],
                                                        _RHO[x + 5 * y])
        a = [b[i] ^ ((~b[(i + 1) % 5 + 5 * (i // 5)]) &
                     b[(i + 2) % 5 + 5 * (i // 5)]) for i in range(25)]
        a = [v & _MASK64 for v in a]
        a[0] ^= rc
    return a


def keccak256(data: bytes) -> bytes:
    rate = 136
    padded = bytearray(data)
    if len(padded) % rate == rate - 1:
        padded.append(0x81)
    else:
        padded.append(0x01)
        while len(padded) % rate != rate - 1:
            padded.append(0x00)
        padded.append(0x80)
    a = [0] * 25
    for off in range(0, len(padded), rate):
        block = padded[off:off + rate]
        for i in range(rate // 8):
            a[i] ^= int.from_bytes(block[8 * i:8 * i + 8], "little")
        a = _f1600(a)
    return b"".join(a[i].to_bytes(8, "little") for i in range(4))


def keccak_hex(data: bytes) -> str:
    return "0x" + keccak256(data).hex()


# ---------------------------------------------------------------------------
# Addresses: EIP-55 checksum required on every operator-supplied address.
# One typo'd hex digit in --multisig immutably redirects founder fees +
# vesting; all-lower/all-upper input carries no typo protection, refuse it.
# ---------------------------------------------------------------------------
def to_checksum(addr_lower: str) -> str:
    body = addr_lower[2:].lower()
    h = keccak256(body.encode()).hex()
    return "0x" + "".join(
        ch.upper() if ch in "abcdef" and int(h[i], 16) >= 8 else ch
        for i, ch in enumerate(body))


def check_addr(name, a):
    """Validate an operator-supplied address; return lowercase form.
    Must be exact EIP-55 checksummed form."""
    if not (isinstance(a, str) and len(a) == 42 and a.startswith("0x")):
        die(f"{name} is not an address: {a!r}")
    try:
        int(a, 16)
    except ValueError:
        die(f"{name} is not hex: {a!r}")
    if int(a, 16) == 0:
        die(f"{name} is the zero address")
    lower = "0x" + a[2:].lower()
    want = to_checksum(lower)
    if a != want:
        die(f"{name} {a} is not EIP-55 checksummed (expected {want}). "
            f"Re-copy it from the source of truth; do not hand-fix case.")
    return lower


def word_addr(a):
    return int(a, 16).to_bytes(32, "big")


def word_uint(n):
    assert 0 <= n < 2**256
    return n.to_bytes(32, "big")


def ctor_args(name, addr, ext, launch_ts=LAUNCH_TS):
    """ABI-encoded ctor args (all static types — plain 32-byte words,
    matching abi.encode in the differential tests / reference ctors)."""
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
    assert LAUNCH_TS == 1798221600
    assert DECAY_BOUNDS == [1861380000, 1955988000, 2113840800, 2587140000]
    assert DECAY_BOUNDS == sorted(DECAY_BOUNDS) and len(set(DECAY_BOUNDS)) == 4
    assert DECAY_BOUNDS[0] > LAUNCH_TS
    # Exact anniversaries: each bound is genesis + whole calendar years
    # (2028/2031/2036/2051-12-25 18:00 UTC); vesting ends 2029-06-25 18:00.
    assert LAUNCH_TS + VESTING_SECONDS == 1877104800


# ---------------------------------------------------------------------------
# CREATE prediction + RLP (pure Python; no cast dependency)
# ---------------------------------------------------------------------------
def rlp_encode(x) -> bytes:
    if isinstance(x, int):
        if x == 0:
            return rlp_encode(b"")
        return rlp_encode(x.to_bytes((x.bit_length() + 7) // 8, "big"))
    if isinstance(x, (bytes, bytearray)):
        x = bytes(x)
        if len(x) == 1 and x[0] < 0x80:
            return x
        if len(x) < 56:
            return bytes([0x80 + len(x)]) + x
        lb = len(x).to_bytes((len(x).bit_length() + 7) // 8, "big")
        return bytes([0xB7 + len(lb)]) + lb + x
    if isinstance(x, list):
        payload = b"".join(rlp_encode(i) for i in x)
        if len(payload) < 56:
            return bytes([0xC0 + len(payload)]) + payload
        lb = len(payload).to_bytes((len(payload).bit_length() + 7) // 8, "big")
        return bytes([0xF7 + len(lb)]) + lb + payload
    raise TypeError(type(x))


def create_address(deployer_lower: str, nonce: int) -> str:
    raw = bytes.fromhex(deployer_lower[2:])
    return "0x" + keccak256(rlp_encode([raw, nonce])).hex()[-40:]


def predict_addresses(deployer, start_nonce):
    return {name: create_address(deployer, start_nonce + i)
            for i, name in enumerate(ORDER)}


# ---------------------------------------------------------------------------
# secp256k1 signing (pure Python, RFC6979 deterministic k). The key comes
# from env and never leaves this process: no argv, no disk, no journal.
# Every signed tx is self-verified by sender recovery before broadcast.
# ---------------------------------------------------------------------------
_P = 2**256 - 2**32 - 977
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
      0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def _pt_add(a, b):
    if a is None:
        return b
    if b is None:
        return a
    x1, y1 = a
    x2, y2 = b
    if x1 == x2 and (y1 + y2) % _P == 0:
        return None
    if a == b:
        m = (3 * x1 * x1) * pow(2 * y1, -1, _P) % _P
    else:
        m = (y2 - y1) * pow(x2 - x1, -1, _P) % _P
    x3 = (m * m - x1 - x2) % _P
    return (x3, (m * (x1 - x3) - y1) % _P)


def _pt_mul(k, pt=_G):
    r = None
    while k:
        if k & 1:
            r = _pt_add(r, pt)
        pt = _pt_add(pt, pt)
        k >>= 1
    return r


def parse_private_key(raw):
    if not isinstance(raw, str):
        die("private key missing")
    s = raw.strip()
    if s.startswith(("0x", "0X")):
        s = s[2:]
    if len(s) != 64:
        die("private key must be 32 bytes hex (env ETH_PRIVATE_KEY)")
    try:
        k = int(s, 16)
    except ValueError:
        die("private key is not hex")
    if not (1 <= k < _N):
        die("private key out of range")
    return k


def privkey_to_address(k: int) -> str:
    x, y = _pt_mul(k)
    pub = x.to_bytes(32, "big") + y.to_bytes(32, "big")
    return "0x" + keccak256(pub).hex()[-40:]


def _rfc6979_k(priv: int, digest: bytes) -> int:
    # RFC6979 with HMAC-SHA256, bits2octets reduction (secp256k1 qlen=256).
    bx = priv.to_bytes(32, "big") + (int.from_bytes(digest, "big") % _N).to_bytes(32, "big")
    v = b"\x01" * 32
    k = b"\x00" * 32
    k = hmac_mod.new(k, v + b"\x00" + bx, hashlib.sha256).digest()
    v = hmac_mod.new(k, v, hashlib.sha256).digest()
    k = hmac_mod.new(k, v + b"\x01" + bx, hashlib.sha256).digest()
    v = hmac_mod.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac_mod.new(k, v, hashlib.sha256).digest()
        cand = int.from_bytes(v, "big")
        if 1 <= cand < _N:
            return cand
        k = hmac_mod.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac_mod.new(k, v, hashlib.sha256).digest()


def sign_digest(priv: int, digest: bytes):
    """Return (y_parity, r, s) with low-s normalization."""
    z = int.from_bytes(digest, "big")
    k = _rfc6979_k(priv, digest)
    x, y = _pt_mul(k)
    r = x % _N
    if r == 0:
        die("signing produced r=0 (astronomically unlikely); aborting")
    s = (pow(k, -1, _N) * (z + r * priv)) % _N
    if s == 0:
        die("signing produced s=0 (astronomically unlikely); aborting")
    parity = y & 1
    if s > _N // 2:
        s = _N - s
        parity ^= 1
    return parity, r, s


def recover_address(digest: bytes, parity: int, r: int, s: int) -> str:
    x = r  # r < n < p for all practical signatures here; x=r+ n case unused
    alpha = (pow(x, 3, _P) + 7) % _P
    beta = pow(alpha, (_P + 1) // 4, _P)
    y = beta if (beta & 1) == parity else _P - beta
    z = int.from_bytes(digest, "big") % _N
    # Q = r^-1 (sR - zG)
    q = _pt_mul(pow(r, -1, _N),
                _pt_add(_pt_mul(s, (x, y)), _pt_mul((-z) % _N)))
    pub = q[0].to_bytes(32, "big") + q[1].to_bytes(32, "big")
    return "0x" + keccak256(pub).hex()[-40:]


def sign_create_tx(priv, chain_id, nonce, max_priority_fee, max_fee,
                   gas_limit, init_code: bytes):
    """EIP-1559 creation tx. Returns (raw_tx_bytes, tx_hash_hex).
    Self-verifies sender recovery == key address before returning."""
    tx = [chain_id, nonce, max_priority_fee, max_fee, gas_limit,
          b"", 0, init_code, []]
    digest = keccak256(b"\x02" + rlp_encode(tx))
    parity, r, s = sign_digest(priv, digest)
    if recover_address(digest, parity, r, s) != privkey_to_address(priv):
        die("signature self-verification failed; aborting before broadcast")
    raw = b"\x02" + rlp_encode(tx + [parity, r, s])
    return raw, keccak_hex(raw)


# ---------------------------------------------------------------------------
# RPC (stdlib only). One client per endpoint; second RPC cross-checks.
# ---------------------------------------------------------------------------
class Rpc:
    def __init__(self, url):
        self.url = url
        self._id = 0

    def call(self, method, params):
        self._id += 1
        req = urllib.request.Request(
            self.url,
            data=json.dumps({"jsonrpc": "2.0", "id": self._id,
                             "method": method, "params": params}).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = json.load(resp)
        except Exception as e:
            die(f"RPC {self.url} {method} unreachable: {e}")
        if "error" in body:
            raise DeployError(f"RPC {method} error: {body['error']}")
        return body["result"]

    def chain_id(self):
        return int(self.call("eth_chainId", []), 16)

    def nonce(self, addr):
        return int(self.call("eth_getTransactionCount", [addr, "latest"]), 16)

    def balance(self, addr):
        return int(self.call("eth_getBalance", [addr, "latest"]), 16)

    def code(self, addr):
        return bytes.fromhex(self.call("eth_getCode", [addr, "latest"])[2:])

    def block_number(self):
        return int(self.call("eth_blockNumber", []), 16)

    def eth_call(self, to, data: bytes) -> bytes:
        out = self.call("eth_call",
                        [{"to": to, "data": "0x" + data.hex()}, "latest"])
        return bytes.fromhex(out[2:])

    def call_word(self, to, sig, *args_words):
        data = keccak256(sig.encode())[:4] + b"".join(args_words)
        out = self.eth_call(to, data)
        if len(out) < 32:
            die(f"readback {sig} on {to} returned {len(out)} bytes")
        return int.from_bytes(out[:32], "big")

    def call_addr(self, to, sig, *args_words):
        return "0x%040x" % (self.call_word(to, sig, *args_words) &
                            ((1 << 160) - 1))


# ---------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------
def _read_bin(path):
    text = open(path).read().strip()
    if text.startswith(("0x", "0X")):
        text = text[2:]
    if not text or len(text) % 2:
        die(f"{path} is empty or odd-length hex")
    return bytes.fromhex(text)


def seeder_artifact(build=True):
    artifact = os.path.join(
        ROOT, "ref/out/LiquiditySeeder.sol/LiquiditySeeder.json")
    if build:
        if not os.path.exists(FORGE):
            die(f"forge not found at {FORGE} (needed to build seeder)")
        r = subprocess.run([FORGE, "build"], cwd=os.path.join(ROOT, "ref"),
                           capture_output=True, text=True)
        if r.returncode != 0:
            die(f"forge build (ref/) failed: {r.stderr.strip()[-300:]}")
    if not os.path.exists(artifact):
        return None
    return json.load(open(artifact))


def load_creation_code(name, build_seeder=True):
    """Creation bytecode bytes, or None if the artifact is missing."""
    if name == "LiquiditySeeder":
        art = seeder_artifact(build=build_seeder)
        if art is None:
            return None
        obj = art["bytecode"]["object"]
        code = bytes.fromhex(obj[2:] if obj.startswith("0x") else obj)
        return code or None
    path = os.path.join(ROOT, "huff", HUFF_BIN[name])
    if not os.path.exists(path):
        return None
    return _read_bin(path)


def load_runtime_template(name):
    """Huff runtime template bytes (deployed = template ++ trailer), or
    None for the Solidity seeder / missing bin."""
    if name == "LiquiditySeeder":
        return None
    path = os.path.join(ROOT, "huff",
                        HUFF_BIN[name].replace(".creation.", ".runtime."))
    if not os.path.exists(path):
        return None
    return _read_bin(path)


def expected_runtime(name, ctor: bytes):
    """Exact expected deployed code for Huff contracts; None for seeder
    (Solidity immutables: verified by masked-template compare + getters,
    and by fork-simulation capture)."""
    tpl = load_runtime_template(name)
    if tpl is None:
        return None
    return tpl + (ctor if TRAILER_IS_CTOR_ARGS[name] else b"")


def seeder_masked_template():
    """(template_bytes, [(start,len)...]) for masked runtime compare."""
    art = seeder_artifact(build=False)
    if art is None:
        return None, []
    obj = art["deployedBytecode"]["object"]
    tpl = bytes.fromhex(obj[2:] if obj.startswith("0x") else obj)
    ranges = []
    for refs in (art["deployedBytecode"].get("immutableReferences")
                 or {}).values():
        for ref in refs:
            ranges.append((ref["start"], ref["length"]))
    return tpl, ranges


def masked_equal(actual: bytes, template: bytes, ranges) -> bool:
    if len(actual) != len(template):
        return False
    masked = bytearray(template)
    got = bytearray(actual)
    for start, length in ranges:
        for i in range(start, start + length):
            masked[i] = 0
            got[i] = 0
    return bytes(masked) == bytes(got)


# ---------------------------------------------------------------------------
# Profile / ext resolution + gates (pure functions, unit-tested)
# ---------------------------------------------------------------------------
def resolve_profile(chain_id, requested_profile):
    """Profile derived from chain; mismatch refuses. Anvil may run either
    profile (plain = codeless-ext rehearsal, fork = mainnet profile)."""
    if chain_id == 1:
        derived = "mainnet"
    elif chain_id == 11155111:
        derived = "sepolia"
    elif chain_id == 31337:
        return requested_profile or "mainnet"
    else:
        die(f"chain {chain_id} refused — only mainnet 1 (multi-gated), "
            f"sepolia 11155111, anvil 31337")
    if requested_profile and requested_profile != derived:
        die(f"--profile {requested_profile} mismatches chain {chain_id} "
            f"(derived profile: {derived}); refusing")
    return derived


def resolve_mdinu(multisig_lower, mdinu_arg, same_as_multisig_flag):
    """MDINU treasury must be explicit, or explicit same-as-multisig
    opt-in. Silent default is how a forgotten flag becomes immutable."""
    if mdinu_arg and same_as_multisig_flag:
        die("--mdinu-treasury and --mdinu-same-as-multisig are mutually "
            "exclusive; pick one deliberately")
    if same_as_multisig_flag:
        return multisig_lower
    if not mdinu_arg:
        die("--mdinu-treasury is required, or pass "
            "--mdinu-same-as-multisig as an explicit opt-in")
    mdinu = check_addr("mdinu-treasury", mdinu_arg)
    if mdinu == multisig_lower:
        die("--mdinu-treasury equals the multisig; if that is intended, "
            "say so with --mdinu-same-as-multisig instead")
    return mdinu


def check_ext_distinct(ext, deployer, predicted):
    seen = {}
    for k, v in ext.items():
        if k == "mdinu_treasury" and v == ext["multisig"]:
            continue  # only reachable via explicit opt-in (resolve_mdinu)
        if v in seen:
            die(f"{k} {v} duplicates {seen[v]}; ext addresses must be distinct")
        seen[v] = k
        if v in predicted:
            die(f"{k} {v} collides with a predicted contract address")
        if v == deployer:
            die(f"{k} must not be the deployer")
    if deployer in predicted:
        die("deployer collides with a predicted contract address")


def mainnet_gate_failures(*, chain_id, mainnet_flag, env_value,
                          launch_ts_override, allow_dirty, allow_codeless_ext,
                          expect_plan_hash, max_fee_given, rpc2_given,
                          start_nonce_given, yes_flag, ext_overridden):
    """Every mainnet gate, as a list of failures (empty = gates hold).
    Confirmation typing is checked separately at deploy time."""
    f = []
    if chain_id == 1 and not mainnet_flag:
        f.append("chain is mainnet (1) but --mainnet flag missing")
    if mainnet_flag and chain_id != 1:
        f.append(f"--mainnet given but chain is {chain_id}, not 1")
    if chain_id != 1:
        return f
    if env_value != MAINNET_ENV_VALUE:
        f.append(f"env MODELNET_MAINNET must equal {MAINNET_ENV_VALUE!r}")
    if launch_ts_override:
        f.append("--launch-ts override refused on mainnet")
    if allow_dirty:
        f.append("--allow-dirty-tree refused on mainnet")
    if allow_codeless_ext:
        f.append("--allow-codeless-ext-on-anvil refused on mainnet")
    if yes_flag:
        f.append("--yes refused on mainnet (typed confirmation required)")
    if not expect_plan_hash:
        f.append("--expect-plan-hash required on mainnet (run --plan first)")
    if not max_fee_given:
        f.append("--max-fee-gwei required on mainnet (operator fee cap)")
    if not rpc2_given:
        f.append("--rpc-url-2 required on mainnet (second-RPC cross-check)")
    if not start_nonce_given:
        f.append("--start-nonce required on mainnet (published nonce map)")
    if ext_overridden:
        f.append("factory/router/weth overrides refused on mainnet "
                 "(pinned canonical Uniswap V2)")
    return f


def confirmation_string(multisig_lower, mdinu_lower):
    return (f"DEPLOY MAINNET {to_checksum(multisig_lower)} "
            f"{to_checksum(mdinu_lower)} {LAUNCH_TS}")


def required_balance(estimates, gas_buffer_pct, max_fee):
    """Worst-case upfront cost: sum(gas_limit * max_fee). Balance must
    cover this or a later tx fails mid-sequence with nonces burned."""
    limits = [gas_limit_for(e, gas_buffer_pct) for e in estimates]
    return limits, sum(g * max_fee for g in limits)


def gas_limit_for(estimate, gas_buffer_pct):
    return (estimate * (100 + gas_buffer_pct) + 99) // 100


def validate_receipt(receipt, predicted_addr, tx_hash):
    """Receipt must exist, status exactly 0x1 (None/missing refused —
    pre-Byzantium-style ambiguity is not success), landed == predicted."""
    if receipt is None:
        die(f"no receipt for {tx_hash} (timeout); STOP — check the journal "
            f"and chain before any further tx")
    status = receipt.get("status")
    if status not in ("0x1", 1):
        die(f"receipt status {status!r} for {tx_hash} is not success; STOP, "
            f"new deployer, new map, re-announce")
    landed = (receipt.get("contractAddress") or "").lower()
    if landed != predicted_addr:
        die(f"landed address {landed} != predicted {predicted_addr}; STOP, "
            f"new deployer, new map, re-announce")
    return landed


# ---------------------------------------------------------------------------
# Plan: the exact deployment identity, hashed. --plan prints PLAN_HASH;
# deploy (mainnet: required) refuses unless --expect-plan-hash matches.
# Binds chain/profile/deployer/nonce/addresses/ext/constants/init hashes.
# Fee policy is operator choice at send time and is NOT in the plan hash.
# ---------------------------------------------------------------------------
def build_plan(chain_id, profile, deployer, start_nonce, ext, launch_ts,
               addr, init):
    contracts = []
    for i, name in enumerate(ORDER):
        contracts.append({
            "nonce": start_nonce + i,
            "name": name,
            "address": addr[name],
            "init_bytes": len(init[name]) if name in init else None,
            "init_hash": keccak_hex(init[name]) if name in init else None,
        })
    plan = {
        "version": 1,
        "chain_id": chain_id,
        "profile": profile,
        "deployer": deployer,
        "start_nonce": start_nonce,
        "multisig": ext["multisig"],
        "mdinu_treasury": ext["mdinu_treasury"],
        "factory": ext["factory"],
        "router": ext["router"],
        "weth": ext["weth"],
        "launch_ts": launch_ts,
        "decay_bounds": DECAY_BOUNDS,
        "seeder_carve": str(SEEDER_CARVE),
        "escrow_cap": str(ESCROW_CAP),
        "min_stake": str(MIN_STAKE),
        "vesting_seconds": VESTING_SECONDS,
        "contracts": contracts,
    }
    canonical = json.dumps(plan, sort_keys=True, separators=(",", ":"))
    plan["plan_hash"] = keccak_hex(canonical.encode())
    return plan


def print_plan(plan, missing):
    print(f"deployer {to_checksum(plan['deployer'])}  start nonce "
          f"{plan['start_nonce']}  chain {plan['chain_id']} "
          f"({CHAIN_NAMES.get(plan['chain_id'], '?')})  profile {plan['profile']}")
    print(f"genesis {plan['launch_ts']} (2026-12-25 18:00 UTC / 12:00 CST)"
          + ("" if plan['launch_ts'] == LAUNCH_TS
             else f"  !! REHEARSAL OVERRIDE, canonical {LAUNCH_TS} !!"))
    print(f"multisig {to_checksum(plan['multisig'])}  "
          f"mdinuTreasury {to_checksum(plan['mdinu_treasury'])}")
    print(f"uniswap factory {to_checksum(plan['factory'])} "
          f"router {to_checksum(plan['router'])} weth {to_checksum(plan['weth'])}")
    for c in plan["contracts"]:
        if c["init_hash"]:
            print(f"nonce {c['nonce']:3d}  {c['name']:18s}  "
                  f"{to_checksum(c['address'])}  init {c['init_bytes']}B  "
                  f"initHash {c['init_hash']}")
        else:
            print(f"nonce {c['nonce']:3d}  {c['name']:18s}  "
                  f"{to_checksum(c['address'])}  MISSING creation code")
    if missing:
        print(f"MISSING: {', '.join(missing)} — deploy refused until every "
              f"bin exists (fail closed).", file=sys.stderr)
    print(f"PLAN_HASH {plan['plan_hash']}")


# ---------------------------------------------------------------------------
# CANONICAL.md rendering. Pre-deploy form is a commitment, clearly labeled
# PRE-DEPLOY; deployed form carries tx hashes + actual runtime hashes.
# Never render placeholder addresses as if real: every address here is
# computed from the actual deployer/nonce inputs of this run.
# ---------------------------------------------------------------------------
APPROVAL_DOCTRINE = (
    "Buy/sponsor: no approval, ever. Staking: exactly one approval, exact "
    "amount, to the staking contract listed above. We never ask for a "
    "message signature, permit, or unlimited approval. We never DM first.")


def render_canonical(plan, status, runtime_hashes, tx_hashes=None,
                     config_hash=None, git_head=None):
    """status: 'PRE-DEPLOY' or 'DEPLOYED'. runtime_hashes: name -> hash or
    None (rendered TBD with reason, never invented)."""
    deployed = status == "DEPLOYED"
    lines = []
    lines.append("# ModelNet — Canonical Deployment Record")
    lines.append("")
    if deployed:
        lines.append("**DEPLOYED.** The contracts below hold code on chain "
                     f"{plan['chain_id']}. This file is the single source "
                     "of truth for what was deployed, where, and how to "
                     "check it yourself. Anything trading under the "
                     "ModelNet name at other addresses is fake.")
    else:
        lines.append("**PRE-DEPLOY COMMITMENT — nothing is deployed yet.** "
                     "This file commits, before any deploy transaction, "
                     "to the exact deployer, nonce map, and init-code "
                     "hashes below. Anything trading under the ModelNet "
                     "name before these addresses hold code is fake.")
    lines.append("")
    lines.append(f"- Genesis (auction opens): {plan['launch_ts']} "
                 "(2026-12-25 18:00 UTC / 12:00 CST). Deploy is before "
                 "genesis; buys are gated by the auction startTime "
                 "constant on-chain, not by any frontend.")
    lines.append(f"- Chain ID: {plan['chain_id']} "
                 f"({CHAIN_NAMES.get(plan['chain_id'], '?')}), "
                 f"external profile: {plan['profile']}")
    lines.append(f"- Deployer: `{to_checksum(plan['deployer'])}` "
                 "(fresh dedicated EOA, used for nothing else)")
    lines.append(f"- Start nonce: {plan['start_nonce']}")
    lines.append(f"- Founder multisig (FeeRouter founder + vesting "
                 f"beneficiary): `{to_checksum(plan['multisig'])}`")
    lines.append(f"- MDINU treasury accumulator: "
                 f"`{to_checksum(plan['mdinu_treasury'])}`")
    lines.append(f"- Uniswap V2 factory: `{to_checksum(plan['factory'])}`")
    lines.append(f"- Uniswap V2 router: `{to_checksum(plan['router'])}`")
    lines.append(f"- WETH: `{to_checksum(plan['weth'])}`")
    lines.append(f"- Plan hash: `{plan['plan_hash']}` "
                 "(deploy/deploy.py --plan; binds every value above plus "
                 "init-code hashes below)")
    lines.append(f"- Frontend config SHA-256: "
                 + (f"`{config_hash}`" if config_hash
                    else "`TBD-AT-FLIP` (filled when the live config is "
                         "published; verify the config you loaded hashes "
                         "to this before sending any transaction)"))
    if git_head:
        lines.append(f"- Repo commit at deploy: `{git_head}`")
    lines.append("")
    lines.append("## Nonce map")
    lines.append("")
    lines.append("Addresses are CREATE predictions from the deployer "
                 "(CREATE2 pre-announcement is circular here: constructor "
                 "args embed sibling addresses). Recompute with "
                 "`deploy/addresses.py <deployer> <start_nonce>`.")
    lines.append("")
    lines.append("| Nonce | Contract | Address | Init-code keccak256 | "
                 "Runtime keccak256 | Deploy tx |")
    lines.append("|---|---|---|---|---|---|")
    for c in plan["contracts"]:
        rh = runtime_hashes.get(c["name"])
        tx = (tx_hashes or {}).get(c["name"])
        lines.append(
            f"| {c['nonce']} | {c['name']} | `{to_checksum(c['address'])}` "
            f"| `{c['init_hash'] or 'TBD'}` "
            f"| `{rh or 'TBD (seeder: captured at simulation/deploy)'}` "
            f"| `{tx or 'not yet deployed'}` |")
    lines.append("")
    lines.append("If a deploy transaction fails mid-sequence a nonce is "
                 "burned and every later predicted address shifts: stop, "
                 "new deployer, new map, re-announce this file. Never "
                 "improvise mid-sequence.")
    lines.append("")
    lines.append("## Locked constants")
    lines.append("")
    lines.append(f"- Supply 1,071 MNST = 742 auction + 107 founder vesting "
                 f"+ 222 seeder carve")
    lines.append(f"- Auction startTime: {plan['launch_ts']}; target price "
                 "0.222 ETH; emission 5 seats/day")
    lines.append(f"- Founder fee decay bounds (Dec-25 18:00 UTC "
                 f"anniversaries 2028/2031/2036/2051): "
                 + ", ".join(str(b) for b in plan["decay_bounds"])
                 + " — 40/25/15/10/5%")
    lines.append(f"- MDINU treasury: 10.71% of the founder fee slice")
    lines.append(f"- Sponsorship escrow cap: 500 ETH per vault; "
                 "111-day lock; 3% fee; 0.005 ETH minimum")
    lines.append(f"- Min stake: 0.1 MNST")
    lines.append(f"- Founder vesting: {plan['vesting_seconds']}s from "
                 "genesis (fully vested 2029-06-25 18:00 UTC)")
    lines.append("")
    lines.append("## Verification doctrine")
    lines.append("")
    lines.append("Etherscan and Sourcify do not verify Huff (neither runs "
                 "a Huff compiler). We do not promise an explorer green "
                 "check for the Huff contracts. **Reproducibility is the "
                 "verification**: source in `huff/`, pinned compiler "
                 "(see `verification/CANONICAL.template.md` / "
                 "`verification/manifest.json`), one-command rebuild "
                 "`python3 verification/build.py`, and the init/runtime "
                 "hashes above. After deployment, compare on-chain code "
                 "yourself: `cast code <address> | cast keccak` must "
                 "equal the runtime hash above. LiquiditySeeder is "
                 "Solidity and verifies normally on Etherscan/Sourcify.")
    lines.append("")
    lines.append("## Approval doctrine")
    lines.append("")
    lines.append(APPROVAL_DOCTRINE)
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Full constant readback. Every wiring address + locked constant that has
# a getter (ref ABIs / Huff differential interfaces) is read on-chain and
# compared. A reverting getter is a failure, not a skip.
# ---------------------------------------------------------------------------
def readback_checks(addr, ext, launch_ts):
    """(label, contract, sig, arg_words, expected_int_or_addr) tuples."""
    A = lambda a: ("addr", a)
    U = lambda n: ("uint", n)
    checks = [
        ("SeatToken.totalSupply", "SeatToken", "totalSupply()(uint256)", [], U(1071 * 10**18)),
        ("SeatToken.balanceOf(auction)=742", "SeatToken", "balanceOf(address)(uint256)", [word_addr(addr["SeatAuction"])], U(742 * 10**18)),
        ("SeatToken.balanceOf(vesting)=107", "SeatToken", "balanceOf(address)(uint256)", [word_addr(addr["FounderVesting"])], U(107 * 10**18)),
        ("SeatToken.balanceOf(seeder)=222", "SeatToken", "balanceOf(address)(uint256)", [word_addr(addr["LiquiditySeeder"])], U(SEEDER_CARVE)),
        ("SeatAuction.startTime=genesis", "SeatAuction", "startTime()(uint64)", [], U(launch_ts)),
        ("SeatAuction.seatToken", "SeatAuction", "seatToken()(address)", [], A(addr["SeatToken"])),
        ("SeatAuction.vesting", "SeatAuction", "vesting()(address)", [], A(addr["FounderVesting"])),
        ("SeatAuction.reserve", "SeatAuction", "reserve()(address)", [], A(addr["BountyReserve"])),
        ("SeatAuction.seeder", "SeatAuction", "seeder()(address)", [], A(addr["LiquiditySeeder"])),
        ("SeatAuction.TARGET_PRICE=0.222", "SeatAuction", "TARGET_PRICE()(uint256)", [], U(222000000000000000)),
        ("SeatAuction.sold=0", "SeatAuction", "sold()(uint256)", [], U(0)),
        ("SeatAuction.remaining=742", "SeatAuction", "remaining()(uint256)", [], U(742 * 10**18)),
        ("SponsorshipVault.feeRouter", "SponsorshipVault", "feeRouter()(address)", [], A(addr["FeeRouter"])),
        ("SponsorshipVault.escrowCap=500ETH", "SponsorshipVault", "escrowCap()(uint256)", [], U(ESCROW_CAP)),
        ("SponsorshipVault.ESCROW_CAP", "SponsorshipVault", "ESCROW_CAP()(uint256)", [], U(ESCROW_CAP)),
        ("SponsorshipVault.MIN_DEPOSIT", "SponsorshipVault", "MIN_DEPOSIT()(uint256)", [], U(5 * 10**15)),
        ("SponsorshipVault.FEE_NUMERATOR=3", "SponsorshipVault", "FEE_NUMERATOR()(uint256)", [], U(3)),
        ("SponsorshipVault.LOCK_DURATION=111d", "SponsorshipVault", "LOCK_DURATION()(uint64)", [], U(111 * 86400)),
        ("FeeRouter.founder=multisig", "FeeRouter", "founder()(address)", [], A(ext["multisig"])),
        ("FeeRouter.reserve", "FeeRouter", "reserve()(address)", [], A(addr["BountyReserve"])),
        ("FeeRouter.staking", "FeeRouter", "staking()(address)", [], A(addr["SeatStaking"])),
        ("FeeRouter.mdinuTreasury", "FeeRouter", "mdinuTreasury()(address)", [], A(ext["mdinu_treasury"])),
        ("FeeRouter.MDINU_BPS_OF_FOUNDER=1071", "FeeRouter", "MDINU_BPS_OF_FOUNDER()(uint256)", [], U(1071)),
        ("FounderVesting.beneficiary=multisig", "FounderVesting", "beneficiary()(address)", [], A(ext["multisig"])),
        ("FounderVesting.seatToken", "FounderVesting", "seatToken()(address)", [], A(addr["SeatToken"])),
        ("FounderVesting.startTime=genesis", "FounderVesting", "startTime()(uint64)", [], U(launch_ts)),
        ("FounderVesting.vestingDuration", "FounderVesting", "vestingDuration()(uint64)", [], U(VESTING_SECONDS)),
        ("LiquiditySeeder.seatToken", "LiquiditySeeder", "seatToken()(address)", [], A(addr["SeatToken"])),
        ("LiquiditySeeder.seatAuction", "LiquiditySeeder", "seatAuction()(address)", [], A(addr["SeatAuction"])),
        ("LiquiditySeeder.uniswapFactory", "LiquiditySeeder", "uniswapFactory()(address)", [], A(ext["factory"])),
        ("LiquiditySeeder.uniswapRouter", "LiquiditySeeder", "uniswapRouter()(address)", [], A(ext["router"])),
        ("LiquiditySeeder.weth", "LiquiditySeeder", "weth()(address)", [], A(ext["weth"])),
        ("LiquiditySeeder.feeRouter", "LiquiditySeeder", "feeRouter()(address)", [], A(addr["FeeRouter"])),
        ("LiquiditySeeder.SEED_TRIGGER_WAD=111", "LiquiditySeeder", "SEED_TRIGGER_WAD()(uint256)", [], U(111 * 10**18)),
        ("LiquiditySeeder.LP_BURN", "LiquiditySeeder", "LP_BURN()(address)", [], A("0x000000000000000000000000000000000000dead")),
        ("SeatStaking.seatToken", "SeatStaking", "seatToken()(address)", [], A(addr["SeatToken"])),
        ("SeatStaking.feeRouter", "SeatStaking", "feeRouter()(address)", [], A(addr["FeeRouter"])),
        ("SeatStaking.bountyReserve", "SeatStaking", "bountyReserve()(address)", [], A(addr["BountyReserve"])),
        ("SeatStaking.minStake=0.1", "SeatStaking", "minStake()(uint256)", [], U(MIN_STAKE)),
        ("SeatStaking.MIN_STAKE", "SeatStaking", "MIN_STAKE()(uint256)", [], U(MIN_STAKE)),
        ("SeatStaking.totalStaked=0", "SeatStaking", "totalStaked()(uint128)", [], U(0)),
        ("BountyReserve.seatStaking", "BountyReserve", "seatStaking()(address)", [], A(addr["SeatStaking"])),
        ("BountyReserve.feeRouter", "BountyReserve", "feeRouter()(address)", [], A(addr["FeeRouter"])),
        ("BountyReserve.QUORUM_FLOOR=53.55", "BountyReserve", "QUORUM_FLOOR()(uint256)", [], U(5355 * 10**16)),
        ("BountyReserve.BOND_BASE=0.222", "BountyReserve", "BOND_BASE()(uint256)", [], U(222000000000000000)),
        ("BountyReserve.QUORUM_PCT=20", "BountyReserve", "QUORUM_PCT()(uint256)", [], U(20)),
        ("BountyReserve.SUCCESSOR_TIMELOCK=90d", "BountyReserve", "SUCCESSOR_TIMELOCK()(uint64)", [], U(90 * 86400)),
        ("BountyReserve.VOTE_WINDOW=14d", "BountyReserve", "VOTE_WINDOW()(uint64)", [], U(14 * 86400)),
        ("BountyReserve.FINALIZE_WINDOW=14d", "BountyReserve", "FINALIZE_WINDOW()(uint64)", [], U(14 * 86400)),
    ]
    for i, bound in enumerate(DECAY_BOUNDS):
        checks.append((f"FeeRouter.decayBound{i}", "FeeRouter",
                       f"decayBound{i}()(uint64)", [], U(bound)))
    for t, pct in [(launch_ts, 40), (DECAY_BOUNDS[0] - 1, 40),
                   (DECAY_BOUNDS[0], 25), (DECAY_BOUNDS[1], 15),
                   (DECAY_BOUNDS[2], 10), (DECAY_BOUNDS[3], 5)]:
        checks.append((f"FeeRouter.founderSharePct({t})={pct}", "FeeRouter",
                       "founderSharePct(uint64)(uint256)",
                       [word_uint(t)], U(pct)))
    return checks


def run_readbacks(rpc, addr, ext, launch_ts, deployer):
    """Returns list of (label, ok, detail). Includes deployer-zero-MNST."""
    results = []
    checks = readback_checks(addr, ext, launch_ts)
    checks.append(("SeatToken.balanceOf(deployer)=0", "SeatToken",
                   "balanceOf(address)(uint256)", [word_addr(deployer)],
                   ("uint", 0)))
    for label, contract, sig, arg_words, (kind, want) in checks:
        # Strip the cast-style return annotation for the raw selector.
        bare_sig = sig.split(")(")[0] + ")"
        try:
            got_word = rpc.call_word(addr[contract], bare_sig, *arg_words)
        except DeployError as e:
            results.append((label, False, f"call failed: {e}"))
            continue
        if kind == "addr":
            got = "0x%040x" % (got_word & ((1 << 160) - 1))
            ok = got == want
            results.append((label, ok, got if ok else f"got {got} want {want}"))
        else:
            ok = got_word == want
            results.append((label, ok,
                            str(got_word) if ok
                            else f"got {got_word} want {want}"))
    return results


# ---------------------------------------------------------------------------
# Preflight helpers
# ---------------------------------------------------------------------------
def check_ext_onchain(rpc, ext, chain_id, allow_codeless_ext):
    """Factory/router/WETH must hold code and router.factory()/WETH()
    must cross-match the args. Codeless ext is only tolerated on anvil
    with the explicit rehearsal flag (plain anvil has no Uniswap; an
    anvil FORK has the real code and must pass the full check)."""
    codeless = []
    for k in ("factory", "router", "weth"):
        if not rpc.code(ext[k]):
            codeless.append(k)
    if codeless:
        if chain_id == 31337 and allow_codeless_ext:
            print(f"!! WARNING: ext {', '.join(codeless)} codeless on anvil "
                  f"(--allow-codeless-ext-on-anvil): seeder wiring is "
                  f"address-only in this rehearsal, seed() path NOT "
                  f"exercised. Use a fork for full fidelity.",
                  file=sys.stderr)
            return
        die(f"ext addresses have no code on chain {chain_id}: "
            f"{', '.join(codeless)} — wrong profile/chain or wrong "
            f"addresses; refusing")
    got_factory = rpc.call_addr(ext["router"], "factory()")
    if got_factory != ext["factory"]:
        die(f"router.factory()={got_factory} != factory arg {ext['factory']}")
    got_weth = rpc.call_addr(ext["router"], "WETH()")
    if got_weth != ext["weth"]:
        die(f"router.WETH()={got_weth} != weth arg {ext['weth']}")
    print("ext check OK: factory/router/WETH hold code, "
          "router.factory()/WETH() cross-match")


def estimate_all(rpc, deployer, init):
    estimates = {}
    for name in ORDER:
        try:
            gas = rpc.call("eth_estimateGas",
                           [{"from": deployer,
                             "data": "0x" + init[name].hex()}])
        except DeployError as e:
            die(f"estimate for {name} reverted/failed: {e}")
        estimates[name] = int(gas, 16)
    return estimates


def derive_fees(rpc, max_fee_gwei, priority_fee_gwei):
    """(max_fee_wei, priority_fee_wei). Explicit caps win; otherwise
    2*baseFee + priority from the latest block (legacy: eth_gasPrice)."""
    gwei = 10**9
    if max_fee_gwei is not None:
        max_fee = int(max_fee_gwei * gwei)
        priority = (int(priority_fee_gwei * gwei)
                    if priority_fee_gwei is not None
                    else min(2 * gwei, max_fee))
    else:
        block = rpc.call("eth_getBlockByNumber", ["latest", False])
        priority = (int(priority_fee_gwei * gwei)
                    if priority_fee_gwei is not None else 1 * gwei)
        if block and block.get("baseFeePerGas"):
            max_fee = 2 * int(block["baseFeePerGas"], 16) + priority
        else:
            max_fee = int(rpc.call("eth_gasPrice", []), 16)
            priority = min(priority, max_fee)
    if max_fee <= 0 or priority < 0 or priority > max_fee:
        die(f"invalid fee caps: max_fee={max_fee} priority={priority}")
    return max_fee, priority


def git_state():
    """(head, dirty_paths). Dirty = porcelain status non-empty."""
    try:
        head = subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"],
                              capture_output=True, text=True,
                              timeout=10).stdout.strip()
        status = subprocess.run(["git", "-C", ROOT, "status", "--porcelain"],
                                capture_output=True, text=True,
                                timeout=10).stdout
    except Exception as e:
        die(f"git state check failed: {e}")
    return head or None, [ln for ln in status.splitlines() if ln.strip()]


class Journal:
    """Append-only JSONL ceremony record, fsynced per entry. The signed
    tx hash is journaled BEFORE broadcast, so a crash mid-sequence still
    leaves an exact record for partial-deploy comms. Never contains keys."""
    def __init__(self, path):
        self.path = path
        self.fh = open(path, "a")

    def log(self, event, **fields):
        entry = {"ts": int(time.time()), "event": event, **fields}
        self.fh.write(json.dumps(entry, sort_keys=True) + "\n")
        self.fh.flush()
        os.fsync(self.fh.fileno())

    def close(self):
        self.fh.close()


def acquire_lock(path, plan_hash):
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        die(f"lockfile {path} exists — another deploy may be running, or a "
            f"previous run crashed. Check the journal and chain state, "
            f"then remove it manually. Refusing to race the nonce map.")
    os.write(fd, json.dumps({"pid": os.getpid(),
                             "plan_hash": plan_hash,
                             "ts": int(time.time())}).encode())
    os.close(fd)


def wait_receipt(rpc, tx_hash, timeout_s):
    deadline = time.time() + timeout_s
    while True:
        receipt = rpc.call("eth_getTransactionReceipt", [tx_hash])
        if receipt is not None:
            return receipt
        if time.time() > deadline:
            return None
        time.sleep(2)


def wait_confirmations(rpc, receipt_block, confirmations, timeout_s):
    if confirmations <= 0:
        return
    deadline = time.time() + timeout_s
    while rpc.block_number() < receipt_block + confirmations:
        if time.time() > deadline:
            die(f"timed out waiting {confirmations} confirmations after "
                f"block {receipt_block}; STOP and check chain state")
        time.sleep(3)


def expected_runtime_hashes(addr, ext, launch_ts):
    out = {}
    for name in ORDER:
        exp = expected_runtime(name, ctor_args(name, addr, ext, launch_ts))
        out[name] = keccak_hex(exp) if exp is not None else None
    return out


def write_canonical(path, plan, status, runtime_hashes, tx_hashes=None,
                    config_hash=None, git_head=None):
    text = render_canonical(plan, status, runtime_hashes, tx_hashes,
                            config_hash, git_head)
    with open(path, "w") as fh:
        fh.write(text)
    print(f"wrote {path} ({status}, {len(text)} bytes)")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true",
                      help="offline plan + PLAN_HASH, no network")
    mode.add_argument("--estimate", action="store_true",
                      help="eth_estimateGas all 8, sends nothing")
    mode.add_argument("--fork-simulation", action="store_true",
                      help="estimate + eth_call creation sim all 8, "
                           "sends nothing")
    ap.add_argument("--mainnet", action="store_true",
                    help="mainnet deploy gate flag (chain 1 + env + typed "
                         "confirmation + plan hash + second RPC required)")
    ap.add_argument("--rpc-url", default="http://127.0.0.1:8545")
    ap.add_argument("--rpc-url-2", default=None,
                    help="second RPC for preflight/post cross-check "
                         "(required on mainnet)")
    ap.add_argument("--chain-id", type=int, default=None,
                    help="plan mode only: chain the plan is for (default 1)")
    ap.add_argument("--deployer", help="deployer address, EIP-55 "
                    "(plan/estimate/sim; deploy derives it from the key)")
    ap.add_argument("--start-nonce", type=int, default=None,
                    help="published start nonce (required on mainnet)")
    ap.add_argument("--multisig", required=True,
                    help="founder multisig, EIP-55 checksummed")
    ap.add_argument("--mdinu-treasury", default=None,
                    help="MDINU treasury accumulator, EIP-55 checksummed")
    ap.add_argument("--mdinu-same-as-multisig", action="store_true",
                    help="explicit opt-in: mdinu treasury IS the multisig")
    ap.add_argument("--profile", choices=["mainnet", "sepolia"], default=None,
                    help="ext profile; derived from chain, mismatch "
                         "refuses (anvil: choose explicitly)")
    ap.add_argument("--factory", default=None)
    ap.add_argument("--router", default=None)
    ap.add_argument("--weth", default=None)
    ap.add_argument("--launch-ts", type=int, default=None,
                    help="REHEARSAL ONLY launch override; refused on mainnet")
    ap.add_argument("--anvil-default-key", action="store_true",
                    help="use anvil account 0 key (chain 31337 only)")
    ap.add_argument("--expect-plan-hash", default=None,
                    help="refuse unless plan hash equals this (required "
                         "on mainnet)")
    ap.add_argument("--max-fee-gwei", type=float, default=None,
                    help="EIP-1559 max fee cap (required on mainnet)")
    ap.add_argument("--priority-fee-gwei", type=float, default=None)
    ap.add_argument("--gas-buffer-pct", type=int, default=25,
                    help="gas limit = estimate * (1+buffer%%), default 25")
    ap.add_argument("--confirmations", type=int, default=None,
                    help="blocks to wait beyond each receipt "
                         "(default: mainnet 2, sepolia 1, anvil 0)")
    ap.add_argument("--receipt-timeout", type=int, default=600)
    ap.add_argument("--allow-dirty-tree", action="store_true",
                    help="REHEARSAL ONLY: skip clean-git-tree check")
    ap.add_argument("--allow-codeless-ext-on-anvil", action="store_true",
                    help="REHEARSAL ONLY: plain-anvil deploy with codeless "
                         "Uniswap ext addresses")
    ap.add_argument("--multisig-codeless-ok", action="store_true",
                    help="allow multisig with no code on mainnet "
                         "(e.g. counterfactual Safe; deliberate only)")
    ap.add_argument("--yes", action="store_true",
                    help="skip typed confirmation (refused on mainnet)")
    ap.add_argument("--canonical-out", default=None,
                    help="write CANONICAL.md (PRE-DEPLOY in plan/sim, "
                         "DEPLOYED after a successful deploy)")
    ap.add_argument("--config-hash", default=None,
                    help="frontend config SHA-256 hex for CANONICAL.md "
                         "slot (default TBD-AT-FLIP)")
    ap.add_argument("--journal", default=None,
                    help="journal JSONL path (default deploy/journal-"
                         "<chain>-<planhash8>.jsonl)")
    ap.add_argument("--lockfile", default=None,
                    help="lockfile path (default deploy/.deploy.lock)")
    args = ap.parse_args(argv)
    guard_constants()

    if args.config_hash and not (
            len(args.config_hash) == 64
            and all(c in "0123456789abcdef" for c in args.config_hash)):
        die("--config-hash must be 64 lowercase hex chars (sha256)")
    if args.gas_buffer_pct < 0 or args.gas_buffer_pct > 200:
        die("--gas-buffer-pct out of sane range 0..200")

    launch_ts = LAUNCH_TS
    if args.launch_ts is not None:
        if not (0 < args.launch_ts < DECAY_BOUNDS[0]):
            die("--launch-ts out of sane range (0, first decay bound)")
        launch_ts = args.launch_ts
        print(f"!! REHEARSAL launch-ts override: {launch_ts} "
              f"(canonical {LAUNCH_TS}) — NOT a canonical deploy !!",
              file=sys.stderr)

    multisig = check_addr("multisig", args.multisig)
    mdinu = resolve_mdinu(multisig, args.mdinu_treasury,
                          args.mdinu_same_as_multisig)

    # ---- chain + profile ----
    rpc = rpc2 = None
    if args.plan:
        chain_id = args.chain_id if args.chain_id is not None else 1
        if args.mainnet and chain_id != 1:
            die("--mainnet plan but --chain-id is not 1")
    else:
        if args.chain_id is not None:
            die("--chain-id is plan-mode only; chain comes from the RPC")
        rpc = Rpc(args.rpc_url)
        chain_id = rpc.chain_id()
        if args.rpc_url_2:
            rpc2 = Rpc(args.rpc_url_2)
            chain2 = rpc2.chain_id()
            if chain2 != chain_id:
                die(f"second RPC chain {chain2} != primary chain {chain_id}")
    profile = resolve_profile(chain_id, args.profile)
    ext_overridden = bool(args.factory or args.router or args.weth)
    prof = PROFILES[profile]
    ext = {
        "multisig": multisig,
        "mdinu_treasury": mdinu,
        "factory": check_addr("factory", args.factory or prof["factory"]),
        "router": check_addr("router", args.router or prof["router"]),
        "weth": check_addr("weth", args.weth or prof["weth"]),
    }

    deploy_mode = not (args.plan or args.estimate or args.fork_simulation)

    # ---- mainnet gates (deploy mode; plan mode just reports them) ----
    failures = mainnet_gate_failures(
        chain_id=chain_id, mainnet_flag=args.mainnet,
        env_value=os.environ.get("MODELNET_MAINNET"),
        launch_ts_override=args.launch_ts is not None,
        allow_dirty=args.allow_dirty_tree,
        allow_codeless_ext=args.allow_codeless_ext_on_anvil,
        expect_plan_hash=args.expect_plan_hash,
        max_fee_given=args.max_fee_gwei is not None,
        rpc2_given=bool(args.rpc_url_2),
        start_nonce_given=args.start_nonce is not None,
        yes_flag=args.yes, ext_overridden=ext_overridden)
    if deploy_mode and failures:
        die("mainnet gates not satisfied:\n  - " + "\n  - ".join(failures))
    if chain_id == 1 and deploy_mode and not args.mainnet:
        die("chain 1 refused without --mainnet")  # belt; gates cover it

    # ---- key / deployer ----
    priv = None
    env_key = os.environ.get("ETH_PRIVATE_KEY")
    legacy_key = os.environ.get("DEPLOYER_PRIVATE_KEY")
    if env_key and legacy_key and env_key.strip().lower() != legacy_key.strip().lower():
        die("ETH_PRIVATE_KEY and DEPLOYER_PRIVATE_KEY both set and differ")
    raw_key = env_key or legacy_key
    if args.anvil_default_key:
        if chain_id != 31337:
            die("--anvil-default-key refused off anvil (chain 31337)")
        priv = parse_private_key(ANVIL_KEY)
    elif deploy_mode:
        if not raw_key:
            die("ETH_PRIVATE_KEY env var not set (or --anvil-default-key "
                "on anvil). Key is never taken from argv.")
        priv = parse_private_key(raw_key)
    elif raw_key:
        priv = parse_private_key(raw_key)  # derive deployer for estimate/sim
    if priv is not None:
        deployer = privkey_to_address(priv)
        if args.deployer and check_addr("deployer", args.deployer) != deployer:
            die("--deployer does not match the signing key")
    elif args.deployer:
        deployer = check_addr("deployer", args.deployer)
    else:
        die("--deployer required for --plan/--estimate/--fork-simulation "
            "without a key in env")

    start_nonce = args.start_nonce
    if start_nonce is None:
        start_nonce = 0 if args.plan else rpc.nonce(deployer)
    if start_nonce < 0:
        die("--start-nonce negative")

    addr = predict_addresses(deployer, start_nonce)
    check_ext_distinct(ext, deployer, set(addr.values()))

    # ---- load every creation code BEFORE any tx (fail closed) ----
    init, missing = {}, []
    for name in ORDER:
        code = load_creation_code(name)
        if code is None:
            missing.append(name)
            continue
        init[name] = code + ctor_args(name, addr, ext, launch_ts)

    plan = build_plan(chain_id, profile, deployer, start_nonce, ext,
                      launch_ts, addr, init)
    print_plan(plan, missing)
    if args.expect_plan_hash and args.expect_plan_hash.lower() != plan["plan_hash"]:
        die(f"plan hash mismatch: expected {args.expect_plan_hash}, "
            f"computed {plan['plan_hash']} — inputs drifted from the "
            f"approved plan; STOP")
    if missing and not args.estimate:
        die(f"missing creation code for {', '.join(missing)}")

    if args.plan:
        if chain_id == 1:
            print("mainnet deploy gates still required at send time: "
                  "--mainnet, MODELNET_MAINNET env, typed confirmation, "
                  "--expect-plan-hash, --max-fee-gwei, --rpc-url-2, "
                  "--start-nonce, clean tree")
        if args.canonical_out:
            write_canonical(args.canonical_out, plan, "PRE-DEPLOY",
                            expected_runtime_hashes(addr, ext, launch_ts),
                            config_hash=args.config_hash)
        return 2 if missing else 0

    # ---- network preflight shared by estimate / sim / deploy ----
    check_ext_onchain(rpc, ext, chain_id, args.allow_codeless_ext_on_anvil)
    if rpc2:
        check_ext_onchain(rpc2, ext, chain_id,
                          args.allow_codeless_ext_on_anvil)
    nonce_now = rpc.nonce(deployer)
    if rpc2 and rpc2.nonce(deployer) != nonce_now:
        die("second RPC disagrees on deployer nonce")
    if deploy_mode and nonce_now != start_nonce:
        die(f"deployer nonce is {nonce_now}, start nonce is {start_nonce} "
            f"— map would shift; stop, new deployer, new map")
    if nonce_now != start_nonce:
        print(f"!! WARNING: deployer nonce {nonce_now} != start nonce "
              f"{start_nonce} (estimate/sim only; deploy would refuse)",
              file=sys.stderr)
    for name in ORDER:
        if rpc.code(addr[name]):
            die(f"{name} predicted address {addr[name]} already has code")
        if rpc2 and rpc2.code(addr[name]):
            die(f"second RPC: {name} predicted address already has code")
        bal = rpc.balance(addr[name])
        if bal:
            print(f"!! WARNING: predicted {name} {addr[name]} pre-funded "
                  f"with {bal} wei (precommitment griefing; accounting is "
                  f"internal-ledger, but see it before you deploy)",
                  file=sys.stderr)
    if not rpc.code(ext["multisig"]):
        if chain_id == 1 and deploy_mode and not args.multisig_codeless_ok:
            die("multisig has no code on mainnet — expected a deployed "
                "Safe. If counterfactual-by-design, pass "
                "--multisig-codeless-ok deliberately")
        print("!! WARNING: multisig has no code on this chain "
              "(EOA or undeployed Safe)", file=sys.stderr)

    estimates = estimate_all(rpc, deployer, init) if not missing else {}
    total_est = 0
    for name in ORDER:
        if name in estimates:
            total_est += estimates[name]
            print(f"{name:18s}  est gas {estimates[name]:,}")
        else:
            print(f"{name:18s}  no estimate (missing bin)")
    print(f"{'TOTAL':18s}  est gas {total_est:,}"
          + ("  [PARTIAL]" if missing else ""))

    if args.estimate:
        return 2 if missing else 0

    if args.fork_simulation:
        runtime_hashes = expected_runtime_hashes(addr, ext, launch_ts)
        for name in ORDER:
            out = rpc.call("eth_call",
                           [{"from": deployer,
                             "data": "0x" + init[name].hex()}, "latest"])
            sim_runtime = bytes.fromhex(out[2:])
            if not sim_runtime:
                die(f"simulation: {name} creation returned no runtime code")
            exp = expected_runtime(name,
                                   ctor_args(name, addr, ext, launch_ts))
            if exp is not None and sim_runtime != exp:
                die(f"simulation: {name} runtime != template++trailer "
                    f"({len(sim_runtime)}B vs {len(exp)}B)")
            runtime_hashes[name] = keccak_hex(sim_runtime)
            print(f"sim {name:18s}  runtime {len(sim_runtime)}B  "
                  f"hash {runtime_hashes[name]}"
                  + ("  (byte-exact vs template)" if exp is not None
                     else "  (seeder, captured)"))
        print("FORK SIMULATION OK — all 8 creations simulate; nothing sent")
        if args.canonical_out:
            write_canonical(args.canonical_out, plan, "PRE-DEPLOY",
                            runtime_hashes, config_hash=args.config_hash)
        return 0

    # ============================ DEPLOY ============================
    head, dirty = git_state()
    if dirty and not args.allow_dirty_tree:
        die(f"git tree dirty ({len(dirty)} paths, e.g. {dirty[0]}); "
            f"freeze means clean. Rehearsal only: --allow-dirty-tree")
    if dirty:
        print(f"!! WARNING: dirty git tree ({len(dirty)} paths) — "
              f"rehearsal override", file=sys.stderr)

    confirmations = args.confirmations
    if confirmations is None:
        confirmations = {1: 2, 11155111: 1, 31337: 0}[chain_id]
    if chain_id == 31337 and confirmations > 0:
        die("--confirmations >0 on anvil would hang (automine only on tx)")

    max_fee, priority_fee = derive_fees(rpc, args.max_fee_gwei,
                                        args.priority_fee_gwei)
    limits_list, required = required_balance(
        [estimates[n] for n in ORDER], args.gas_buffer_pct, max_fee)
    limits = dict(zip(ORDER, limits_list))
    balance = rpc.balance(deployer)
    if rpc2 and rpc2.balance(deployer) < required:
        die("second RPC: deployer balance below required")
    print(f"fees: max {max_fee / 1e9:.3f} gwei, priority "
          f"{priority_fee / 1e9:.3f} gwei; gas limits "
          f"(est+{args.gas_buffer_pct}%): {sum(limits_list):,} total")
    print(f"deployer balance {balance / 1e18:.6f} ETH; worst-case "
          f"required {required / 1e18:.6f} ETH")
    if balance < required:
        die("deployer balance below worst-case deploy cost "
            "(sum gas_limit*max_fee); fund before starting — discovering "
            "this mid-sequence burns nonces")
    if chain_id == 1 and balance > 3 * required:
        print("!! WARNING: deployer holds >3x worst-case cost; excess "
              "sits on a hot key — sweep after deploy", file=sys.stderr)

    # ---- typed confirmation ----
    if chain_id == 1:
        want = confirmation_string(ext["multisig"], ext["mdinu_treasury"])
        print("\nMAINNET DEPLOY. This is immutable. Type exactly:\n"
              f"  {want}")
        if not sys.stdin.isatty():
            die("mainnet confirmation requires an interactive TTY")
        typed = input("> ").strip()
        if typed != want:
            die("typed confirmation mismatch; nothing sent")
    elif not args.yes:
        want = f"DEPLOY {CHAIN_NAMES[chain_id]} {to_checksum(ext['multisig'])}"
        print(f"\nDeploy to {CHAIN_NAMES[chain_id]}. Type exactly:\n  {want}")
        if not sys.stdin.isatty():
            die("confirmation requires a TTY or --yes (non-mainnet only)")
        if input("> ").strip() != want:
            die("typed confirmation mismatch; nothing sent")

    journal_path = args.journal or os.path.join(
        ROOT, "deploy",
        f"journal-{chain_id}-{plan['plan_hash'][2:10]}.jsonl")
    lock_path = args.lockfile or os.path.join(ROOT, "deploy", ".deploy.lock")
    acquire_lock(lock_path, plan["plan_hash"])
    journal = Journal(journal_path)
    tx_hashes = {}
    try:
        journal.log("plan", plan=plan, git_head=head, dirty_paths=dirty,
                    max_fee=max_fee, priority_fee=priority_fee,
                    gas_limits=limits, estimates=estimates,
                    required_balance=str(required))
        print(f"journal {journal_path}")
        total_gas = 0
        for i, name in enumerate(ORDER):
            nonce = start_nonce + i
            raw, tx_hash = sign_create_tx(priv, chain_id, nonce,
                                          priority_fee, max_fee,
                                          limits[name], init[name])
            journal.log("tx_signed", contract=name, nonce=nonce,
                        predicted=addr[name], tx_hash=tx_hash,
                        gas_limit=limits[name])
            try:
                sent = rpc.call("eth_sendRawTransaction",
                                ["0x" + raw.hex()])
            except DeployError as e:
                journal.log("tx_send_failed", contract=name, nonce=nonce,
                            tx_hash=tx_hash, error=str(e))
                die(f"broadcast failed at {name} (nonce {nonce}): {e}\n"
                    f"Tx may or may not be in mempool. STOP. Check "
                    f"{tx_hash} on-chain and the journal before anything "
                    f"else. Do not continue the sequence blind.")
            if sent.lower() != tx_hash:
                journal.log("tx_hash_mismatch", contract=name,
                            expected=tx_hash, got=sent)
                die(f"RPC returned tx hash {sent} != signed {tx_hash}; STOP")
            tx_hashes[name] = tx_hash
            receipt = wait_receipt(rpc, tx_hash, args.receipt_timeout)
            if receipt is None:
                journal.log("receipt_timeout", contract=name, nonce=nonce,
                            tx_hash=tx_hash)
            landed = validate_receipt(receipt, addr[name], tx_hash)
            gas = int(receipt["gasUsed"], 16)
            total_gas += gas
            block_no = int(receipt["blockNumber"], 16)
            journal.log("tx_landed", contract=name, nonce=nonce,
                        tx_hash=tx_hash, address=landed, gas_used=gas,
                        block=block_no)
            print(f"deployed {name:18s}  {to_checksum(landed)}  "
                  f"gas {gas:,}  tx {tx_hash}")
            wait_confirmations(rpc, block_no, confirmations,
                               args.receipt_timeout)
        print(f"TOTAL deploy gas {total_gas:,}")

        # ---- post-deploy verification (read-only, both RPCs) ----
        runtime_hashes = {}
        seeder_tpl, seeder_ranges = seeder_masked_template()
        for name in ORDER:
            code = rpc.code(addr[name])
            if not code:
                die(f"post-check: {name} has no runtime code")
            if rpc2 and rpc2.code(addr[name]) != code:
                die(f"post-check: second RPC runtime mismatch for {name}")
            exp = expected_runtime(name,
                                   ctor_args(name, addr, ext, launch_ts))
            if exp is not None and code != exp:
                die(f"post-check: {name} runtime != template++trailer")
            if name == "LiquiditySeeder" and seeder_tpl is not None and \
                    not masked_equal(code, seeder_tpl, seeder_ranges):
                die("post-check: LiquiditySeeder runtime != artifact "
                    "template (immutable-masked)")
            runtime_hashes[name] = keccak_hex(code)
            print(f"runtime {name:18s}  {len(code)}B  "
                  f"hash {runtime_hashes[name]}")
        journal.log("runtime_hashes", hashes=runtime_hashes)

        failures = []
        for label_rpc, r in [("primary", rpc)] + \
                ([("second", rpc2)] if rpc2 else []):
            for label, ok, detail in run_readbacks(r, addr, ext, launch_ts,
                                                   deployer):
                print(f"check [{label_rpc}] {label}: "
                      f"{'OK' if ok else 'FAIL ' + detail}")
                if not ok:
                    failures.append(f"[{label_rpc}] {label}: {detail}")
        journal.log("readbacks", failures=failures)
        if failures:
            die("post-deploy readback failures:\n  - "
                + "\n  - ".join(failures)
                + "\nContracts are deployed and immutable; do NOT announce "
                  "until understood. Journal has the full record.")
        journal.log("deploy_ok", tx_hashes=tx_hashes, total_gas=total_gas)
    finally:
        journal.close()
        try:
            os.unlink(lock_path)
        except FileNotFoundError:
            pass

    if args.canonical_out:
        write_canonical(args.canonical_out, plan, "DEPLOYED",
                        runtime_hashes, tx_hashes=tx_hashes,
                        config_hash=args.config_hash, git_head=head)
    print("DEPLOY OK — publish CANONICAL.md (repo first), then flip "
          "frontend per LAUNCH_RUNBOOK §8.4")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DeployError as e:
        print(f"ABORT (fail closed): {e}", file=sys.stderr)
        sys.exit(2)
