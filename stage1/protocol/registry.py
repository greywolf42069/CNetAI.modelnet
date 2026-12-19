"""Registry read: read-only JSON-RPC queries to the Sepolia SponsorshipVault.

Contract: 0xC485cF13B19eed31AA9170AAc56F4E2B794c95aD
Reads eth_getLogs for `Sponsored` events -> artifact hash floor list.

Event verified against ref/reference/SponsorshipVault.sol (2026-12-16):
    Sponsored(bytes32 indexed artifactId, address indexed sponsor,
              uint128 net, uint128 fee, string manifestURI)
keccak256 is pure Python (hashlib.sha3_256 is NOT Ethereum keccak).
FAIL SOFT OFFLINE: any RPC/network error returns an empty list with a note.

PRINCIPAL vs FEE GUARD (v0.3 gate M4): the old record carried
``"amount": net`` — refundable principal under an ambiguous name,
exactly the field that must never be wired into demand/net-fees
(EPOCH.md §1). Records now name the fields for what they are:
``net_principal_wei`` (refundable, demand 0) and ``fee_wei`` (the
non-recoverable 3%, the only demand). There is no ``amount`` field.
Each record also carries full provenance (txHash, logIndex,
blockNumber, chainId) so epoch accounting can dedupe and derive the
epoch from the block, and logs whose fee is not exactly
floor((net+fee)*3/100) are rejected as malformed, never counted.
A log whose emitting address is not the SponsorshipVault itself is
dropped, never relabeled as vault provenance (M4): a lying or
confused RPC cannot dress another contract's log in the vault's
address, however correct its topic and fee ratio look.
"""

import json
import urllib.request

CONTRACT = "0xC485cF13B19eed31AA9170AAc56F4E2B794c95aD"
SPONSORED_SIGNATURE = "Sponsored(bytes32,address,uint128,uint128,string)"
DEFAULT_RPC = "https://ethereum-sepolia-rpc.publicnode.com"
SEPOLIA_CHAIN_ID = 11155111
FEE_NUMERATOR = 3            # SponsorshipVault: fee = gross*3//100
FEE_DENOMINATOR = 100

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


def _parse_sponsored_log(log, chain_id):
    """One eth_getLogs entry -> provenance-carrying record, or None if
    malformed / reorg-removed / fee-ratio-violating. Fail-closed per
    log: a bad log is dropped and counted, never half-parsed."""
    if not isinstance(log, dict) or log.get("removed"):
        return None
    # Emitting-contract check (M4): log.address must BE the vault
    # (case-insensitive; checksummed forms accepted). Missing or
    # wrong-contract logs are dropped — sourceContract below is
    # this verified address, never a hardcoded relabel.
    address = log.get("address")
    if not isinstance(address, str) \
            or address.lower() != CONTRACT.lower():
        return None
    topics = log.get("topics", [])
    if len(topics) != 3 or topics[0] != sponsored_topic():
        return None
    artifact, sponsor_topic = topics[1], topics[2]
    if not (isinstance(artifact, str) and len(artifact) == 66
            and artifact.startswith("0x")):
        return None
    if not (isinstance(sponsor_topic, str) and len(sponsor_topic) == 66
            and sponsor_topic[:26] == "0x" + "0" * 24):
        return None
    try:
        artifact_bytes = bytes.fromhex(artifact[2:])
        sponsor = "0x" + sponsor_topic[-40:].lower()
        bytes.fromhex(sponsor[2:])
        data = bytes.fromhex((log.get("data") or "0x")[2:])
        tx_hash = log["transactionHash"]
        if not (isinstance(tx_hash, str) and len(tx_hash) == 66
                and tx_hash.startswith("0x")):
            return None
        bytes.fromhex(tx_hash[2:])
        log_index = int(log["logIndex"], 16)
        block_number = int(log["blockNumber"], 16)
    except (ValueError, KeyError, TypeError):
        return None
    if log_index < 0 or block_number < 0 or len(data) < 96:
        return None
    # Sponsored(bytes32 indexed, address indexed, uint128 net,
    #           uint128 fee, string manifestURI)
    net = int.from_bytes(data[0:32], "big")
    fee = int.from_bytes(data[32:64], "big")
    if net >= 1 << 128 or fee >= 1 << 128:
        return None
    # Fee-ratio sanity (M4): contract fee = floor(gross*3/100) with
    # gross = net+fee exactly. Anything else is not a Sponsored log
    # this contract emitted (or is a lying RPC) — reject, don't count.
    if fee != (net + fee) * FEE_NUMERATOR // FEE_DENOMINATOR:
        return None
    off = int.from_bytes(data[64:96], "big")
    if off != 96 or off + 32 > len(data):
        return None
    ln = int.from_bytes(data[off:off + 32], "big")
    if ln > 4096 or off + 32 + ln > len(data):
        return None
    uri = data[off + 32:off + 32 + ln].decode("utf-8", "replace")
    return {
        "artifactId": "0x" + artifact_bytes.hex(),
        "sponsor": sponsor,
        # Named for what they are (M4 guard): principal is refundable
        # and counts 0 demand; only the fee is non-recoverable.
        "net_principal_wei": net,
        "fee_wei": fee,
        "manifestURI": uri,
        "txHash": tx_hash.lower(),
        "logIndex": log_index,
        "blockNumber": block_number,
        "chainId": chain_id,
        "sourceContract": address.lower(),
        "sourceEvent": SPONSORED_SIGNATURE,
    }


def read_sponsored_events(rpc_url=DEFAULT_RPC, from_block="0x0",
                          timeout=15, chain_id=SEPOLIA_CHAIN_ID,
                          to_block=None) -> dict:
    """Returns {"ok": bool, "events": [record, ...], "note": str} where
    each record carries artifactId, sponsor, net_principal_wei,
    fee_wei, manifestURI, and provenance (txHash, logIndex,
    blockNumber, chainId, sourceContract, sourceEvent). Duplicate
    (txHash, logIndex) logs are deduped; malformed logs are dropped
    and counted in the note. There is deliberately no "amount" field.

    FAIL SOFT: offline or RPC errors return ok=False with empty events."""
    try:
        # Verify the RPC is actually on the expected chain before
        # trusting its logs under that chainId provenance.
        rpc_chain = int(_rpc(rpc_url, "eth_chainId", [], timeout=timeout), 16)
        if rpc_chain != chain_id:
            return {"ok": False, "events": [],
                    "note": f"registry chain mismatch: rpc={rpc_chain} "
                            f"expected={chain_id}"}
        if from_block == "0x0":
            # public RPCs cap getLogs range (~50k blocks); scan recent window
            latest = int(_rpc(rpc_url, "eth_blockNumber", [], timeout=timeout), 16)
            from_block = hex(max(0, latest - 45000))
        # Pin toBlock when the caller knows the range: an open-ended
        # historical scan (fromBlock..latest) intermittently fails on
        # public RPCs ("pruned history unavailable" / dropped
        # connection, observed 2026-12-18 on publicnode), while a
        # narrow pinned range is a small, cacheable query. Epoch
        # accounting always knows its block range, so it should pin.
        query = {
            "address": CONTRACT,
            "topics": [sponsored_topic()],
            "fromBlock": from_block,
        }
        if to_block is not None:
            query["toBlock"] = to_block
        logs = _rpc(rpc_url, "eth_getLogs", [query], timeout=timeout)
    except Exception as e:  # noqa: BLE001 — intentionally fail-soft on anything
        return {"ok": False, "events": [], "note": f"registry read failed soft: {e}"}
    events, seen, dropped = [], set(), 0
    for log in logs if isinstance(logs, list) else []:
        record = _parse_sponsored_log(log, chain_id)
        if record is None:
            dropped += 1
            continue
        key = (record["chainId"], record["txHash"], record["logIndex"])
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        events.append(record)
    return {"ok": True, "events": events,
            "note": f"topic0={sponsored_topic()} dropped={dropped}"}
