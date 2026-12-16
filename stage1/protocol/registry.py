"""Registry read: read-only JSON-RPC queries to the Sepolia SponsorshipVault.

Contract: 0xC485cF13B19eed31AA9170AAc56F4E2B794c95aD
Reads eth_getLogs for `Sponsored` events -> artifact hash floor list
(artifactId, sponsor, amount).

Event verified against ref/reference/SponsorshipVault.sol (2026-12-16):
    Sponsored(bytes32 indexed artifactId, address indexed sponsor,
              uint128 net, uint128 fee, string manifestURI)
keccak256 is pure Python (hashlib.sha3_256 is NOT Ethereum keccak).
FAIL SOFT OFFLINE: any RPC/network error returns an empty list with a note.
"""

import json
import urllib.request

CONTRACT = "0xC485cF13B19eed31AA9170AAc56F4E2B794c95aD"
SPONSORED_SIGNATURE = "Sponsored(bytes32,address,uint128,uint128,string)"
DEFAULT_RPC = "https://ethereum-sepolia-rpc.publicnode.com"

# --- pure-python keccak256 (Ethereum variant) --------------------------------

_RC = [
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A,
    0x8000000080008000, 0x000000000000808B, 0x0000000080000001,
    0x8000000080008081, 0x8000000000008009, 0x000000000000008A,
    0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089,
    0x8000000000008003, 0x8000000000008002, 0x8000000000000080,
    0x000000000000800A, 0x800000008000000A, 0x8000000080008081,
    0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
]
_ROT = [
    [0, 36, 3, 41, 18],
    [1, 44, 10, 45, 2],
    [62, 6, 43, 15, 61],
    [28, 55, 25, 21, 56],
    [27, 20, 39, 8, 14],
]
_MASK = (1 << 64) - 1


def _rotl(x, n):
    return ((x << n) | (x >> (64 - n))) & _MASK


def _keccak_f(state):
    for rc in _RC:
        # theta
        c = [state[x] ^ state[x + 5] ^ state[x + 10] ^ state[x + 15] ^ state[x + 20]
             for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rotl(c[(x + 1) % 5], 1) for x in range(5)]
        for x in range(5):
            for y in range(5):
                state[x + 5 * y] ^= d[x]
        # rho + pi
        b = [0] * 25
        for x in range(5):
            for y in range(5):
                b[y + 5 * ((2 * x + 3 * y) % 5)] = _rotl(
                    state[x + 5 * y], _ROT[x][y])
        # chi
        for x in range(5):
            for y in range(5):
                state[x + 5 * y] = b[x + 5 * y] ^ (
                    (~b[(x + 1) % 5 + 5 * y]) & b[(x + 2) % 5 + 5 * y])
        # iota
        state[0] ^= rc
    return state


def keccak256(data: bytes) -> bytes:
    rate = 136  # 1088-bit rate for keccak-256
    padded = bytearray(data)
    padded.append(0x01)  # keccak legacy padding, not SHA-3's 0x06
    while len(padded) % rate != rate - 1:
        padded.append(0)
    padded.append(0x80)
    state = [0] * 25
    for off in range(0, len(padded), rate):
        block = padded[off:off + rate]
        for i in range(rate // 8):
            state[i] ^= int.from_bytes(block[i * 8:i * 8 + 8], "little")
        _keccak_f(state)
    out = b"".join(state[i].to_bytes(8, "little") for i in range(rate // 8))
    return out[:32]


def sponsored_topic() -> str:
    return "0x" + keccak256(SPONSORED_SIGNATURE.encode()).hex()


def _rpc(rpc_url, method, params, timeout=15):
    payload = json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
    }).encode()
    req = urllib.request.Request(
        rpc_url, data=payload, headers={"Content-Type": "application/json"})
    resp = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
    if "error" in resp:
        raise RuntimeError(resp["error"])
    return resp["result"]


def read_sponsored_events(rpc_url=DEFAULT_RPC, from_block="0x0",
                          timeout=15) -> dict:
    """Returns {"ok": bool, "events": [{"artifactId","sponsor","amount"}], "note": str}.

    FAIL SOFT: offline or RPC errors return ok=False with empty events."""
    try:
        if from_block == "0x0":
            # public RPCs cap getLogs range (~50k blocks); scan recent window
            latest = int(_rpc(rpc_url, "eth_blockNumber", [], timeout=timeout), 16)
            from_block = hex(max(0, latest - 45000))
        logs = _rpc(rpc_url, "eth_getLogs", [{
            "address": CONTRACT,
            "topics": [sponsored_topic()],
            "fromBlock": from_block,
        }], timeout=timeout)
    except Exception as e:  # noqa: BLE001 — intentionally fail-soft on anything
        return {"ok": False, "events": [], "note": f"registry read failed soft: {e}"}
    events = []
    for log in logs:
        topics = log.get("topics", [])
        data = bytes.fromhex(log.get("data", "0x")[2:] or "0")
        artifact = None
        sponsor = None
        amount = 0
        # Sponsored(bytes32 indexed, address indexed, uint128 net,
        #           uint128 fee, string manifestURI)
        net = fee = 0; uri = ""
        if len(topics) >= 3:
            artifact = topics[1]
            sponsor = "0x" + topics[2][-40:]
            if len(data) >= 96:
                net = int.from_bytes(data[0:32], "big")
                fee = int.from_bytes(data[32:64], "big")
                off = int.from_bytes(data[64:96], "big")
                if off + 32 <= len(data):
                    ln = int.from_bytes(data[off:off+32], "big")
                    uri = data[off+32:off+32+ln].decode("utf-8", "replace")
        amount = net
        events.append({"artifactId": artifact, "sponsor": sponsor,
                       "amount": amount, "net": net, "fee": fee, "manifestURI": uri,
                       "txHash": log.get("transactionHash")})
    return {"ok": True, "events": events,
            "note": f"topic0={sponsored_topic()}"}
