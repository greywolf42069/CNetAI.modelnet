#!/usr/bin/env python3
"""ModelNet leaderboard indexer — zero-backend static JSON generator.

Reads SponsorshipEscrow (reference: SponsorshipVault) events with
eth_getLogs over plain JSON-RPC and writes one static leaderboard.json
whose `rows` match the frontend row shape exactly
(frontend/config.js `leaderboard`, rendered by frontend/app.js):

    {"model": str, "sizeGb": number, "escrowEth": number,
     "sponsors": int, "status": str}

Extra per-row fields (artifactId, escrowWei, ...) are additive; the
current frontend ignores them. See README.md for the fetch adapter.

Events (topics verified against huff/SponsorshipEscrow.huff constants
and `cast keccak` of the reference signatures, 2026-12-13):

    Sponsored(bytes32 indexed artifactId, address indexed sponsor,
              uint128 net, uint128 fee, string manifestURI)
      topic0 0xd47946d1378639564baf0ac416167dc261e63c8607c52f22898fc6d31e49afe3
      data   word0 net | word1 fee | word2 offset(0x60) | word3 len | bytes
    Withdrawn(bytes32 indexed artifactId, address indexed sponsor,
              uint128 amount)
      topic0 0x0e004cd71c4bcffcf87df6df4ac4ed21a877a5a3050aed769d951a68fa62a5e3
      data   word0 amount

Semantics mirror the contract: escrow per artifact = sum(net) -
sum(withdrawn); `sponsors` = distinct sponsors whose current position
(net - withdrawn for that artifact) is > 0. Fees are cumulative demand
signal, reported separately, never counted as escrow. SurplusSwept is
not a leaderboard input and is not fetched.

Stdlib only. No keys, no signing, read-only RPC. Rotatable endpoints
and vault addresses via config file / env / CLI (CLI > env > config >
defaults). Pre-launch (zero / unset vault address) writes an honest
empty board and makes NO network call.

Usage:
    generate.py [--config config.json] [--out leaderboard.json]
    generate.py --fixture fixtures/logs.fixture.json --out /tmp/lb.json
    MODELNET_SPONSOR_VAULT=0x... MODELNET_FROM_BLOCK=123 generate.py
"""
import argparse
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

SPONSORED_TOPIC = "0xd47946d1378639564baf0ac416167dc261e63c8607c52f22898fc6d31e49afe3"
WITHDRAWN_TOPIC = "0x0e004cd71c4bcffcf87df6df4ac4ed21a877a5a3050aed769d951a68fa62a5e3"
ZERO_ADDRESS = "0x" + "0" * 40

# Defaults mirror frontend/config.js (chainId + rpcEndpoints rotation).
DEFAULTS = {
    "chainId": 1,
    "rpcUrls": [
        "https://ethereum-rpc.publicnode.com",
        "https://eth.llamarpc.com",
        "https://1rpc.io/eth",
    ],
    "sponsorVaults": [],          # empty/zero => pre-launch empty board
    "fromBlock": 0,               # set to the vault deploy block at launch
    "toBlock": None,              # None => latest - confirmations
    "confirmations": 12,          # reorg buffer on the head block
    "chunkBlocks": 10000,         # eth_getLogs range per request
    "labels": {},                 # artifactId -> {model,sizeGb,status}
    "includeEmpty": False,        # keep artifacts fully withdrawn to 0
    "timeoutSeconds": 30,
}


class IndexerError(Exception):
    pass


# --------------------------------------------------------------------------
# config: defaults < config file < env < CLI
# --------------------------------------------------------------------------

def _split_list(value):
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [v.strip() for v in str(value).split(",") if v.strip()]


def load_config(args):
    cfg = dict(DEFAULTS)
    cfg["rpcUrls"] = list(DEFAULTS["rpcUrls"])
    cfg["labels"] = {}

    config_path = args.config
    if config_path is None:
        candidate = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "config.json")
        config_path = candidate if os.path.exists(candidate) else None
    if config_path:
        with open(config_path) as f:
            file_cfg = json.load(f)
        if not isinstance(file_cfg, dict):
            raise IndexerError(f"{config_path}: top level must be an object")
        unknown = set(file_cfg) - set(DEFAULTS) - {"out"}
        if unknown:
            raise IndexerError(
                f"{config_path}: unknown keys {sorted(unknown)} "
                f"(known: {sorted(set(DEFAULTS) | {'out'})})")
        cfg.update(file_cfg)
        if "out" in file_cfg and args.out is None:
            args.out = file_cfg["out"]

    env = os.environ
    if env.get("MODELNET_RPC_URLS"):
        cfg["rpcUrls"] = _split_list(env["MODELNET_RPC_URLS"])
    elif env.get("MODELNET_RPC_URL"):
        cfg["rpcUrls"] = _split_list(env["MODELNET_RPC_URL"])
    if env.get("MODELNET_SPONSOR_VAULTS"):
        cfg["sponsorVaults"] = _split_list(env["MODELNET_SPONSOR_VAULTS"])
    elif env.get("MODELNET_SPONSOR_VAULT"):
        cfg["sponsorVaults"] = _split_list(env["MODELNET_SPONSOR_VAULT"])
    if env.get("MODELNET_CHAIN_ID"):
        cfg["chainId"] = int(env["MODELNET_CHAIN_ID"])
    if env.get("MODELNET_FROM_BLOCK"):
        cfg["fromBlock"] = int(env["MODELNET_FROM_BLOCK"])
    if env.get("MODELNET_LABELS"):
        with open(env["MODELNET_LABELS"]) as f:
            cfg["labels"] = json.load(f)

    if args.rpc_url:
        cfg["rpcUrls"] = _split_list(args.rpc_url)
    if args.vault:
        cfg["sponsorVaults"] = _split_list(args.vault)
    if args.chain_id is not None:
        cfg["chainId"] = args.chain_id
    if args.from_block is not None:
        cfg["fromBlock"] = args.from_block
    if args.to_block is not None:
        cfg["toBlock"] = args.to_block
    if args.confirmations is not None:
        cfg["confirmations"] = args.confirmations
    if args.chunk_blocks is not None:
        cfg["chunkBlocks"] = args.chunk_blocks
    if args.labels:
        with open(args.labels) as f:
            cfg["labels"] = json.load(f)
    if args.include_empty:
        cfg["includeEmpty"] = True

    cfg["rpcUrls"] = _split_list(cfg["rpcUrls"])
    cfg["sponsorVaults"] = [normalize_address(a) for a in
                             _split_list(cfg["sponsorVaults"])]
    # Zero addresses are the pre-launch placeholder (frontend/config.js),
    # not vaults to query.
    cfg["sponsorVaults"] = [a for a in cfg["sponsorVaults"]
                             if a != ZERO_ADDRESS]
    if not isinstance(cfg["labels"], dict):
        raise IndexerError("labels must be an object keyed by artifactId")
    cfg["labels"] = {str(k).lower(): v for k, v in cfg["labels"].items()}
    return cfg


def normalize_address(addr):
    a = str(addr).strip().lower()
    if len(a) != 42 or not a.startswith("0x"):
        raise IndexerError(f"bad address: {addr!r}")
    try:
        int(a[2:], 16)
    except ValueError:
        raise IndexerError(f"bad address: {addr!r}")
    return a


# --------------------------------------------------------------------------
# JSON-RPC (stdlib urllib, endpoint rotation)
# --------------------------------------------------------------------------

class Rpc:
    """Tries each endpoint in order per call; first success wins.

    A JSON-RPC *error response* (e.g. range too large) is not rotated
    away silently for getLogs chunking — it is raised as RpcError so the
    caller can halve the range. Transport failures rotate endpoints.
    """

    def __init__(self, urls, timeout):
        if not urls:
            raise IndexerError("no RPC URLs configured")
        self.urls = urls
        self.timeout = timeout
        self._id = 0
        self.last_url = None

    def call(self, method, params):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id,
                           "method": method, "params": params}).encode()
        errors = []
        for url in self.urls:
            req = urllib.request.Request(
                url, data=body,
                headers={"Content-Type": "application/json",
                         "User-Agent": "modelnet-leaderboard-indexer/1"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    payload = json.loads(r.read().decode())
            except (urllib.error.URLError, TimeoutError, ValueError) as e:
                errors.append(f"{url}: {e}")
                continue
            if "error" in payload:
                # Deterministic answer from a live endpoint: surface it.
                raise RpcError(f"{method} via {url}: {payload['error']}")
            if "result" not in payload:
                errors.append(f"{url}: malformed response {payload!r:.200}")
                continue
            self.last_url = url
            return payload["result"]
        raise IndexerError(f"{method}: all RPC endpoints failed: "
                           + "; ".join(errors))


class RpcError(IndexerError):
    pass


def fetch_logs(rpc, vaults, from_block, to_block, chunk_blocks):
    """eth_getLogs over [from_block, to_block], halving the range when an
    endpoint rejects it (range/result limits vary by provider)."""
    logs = []
    start = from_block
    chunk = max(1, chunk_blocks)
    while start <= to_block:
        end = min(start + chunk - 1, to_block)
        try:
            batch = rpc.call("eth_getLogs", [{
                "address": vaults,
                "topics": [[SPONSORED_TOPIC, WITHDRAWN_TOPIC]],
                "fromBlock": hex(start),
                "toBlock": hex(end),
            }])
        except RpcError:
            if end == start:
                raise
            chunk = max(1, (end - start + 1) // 2)
            continue
        if not isinstance(batch, list):
            raise IndexerError(f"eth_getLogs: result is not a list: {batch!r:.200}")
        logs.extend(batch)
        start = end + 1
    return logs


# --------------------------------------------------------------------------
# log decoding + aggregation (pure; fixture-testable offline)
# --------------------------------------------------------------------------

def _word(data_hex, index):
    start = index * 64
    chunk = data_hex[start:start + 64]
    if len(chunk) != 64:
        raise IndexerError(f"log data too short for word {index}: "
                           f"{len(data_hex) // 2} bytes")
    return int(chunk, 16)


def decode_log(log):
    """Decode one Sponsored/Withdrawn log dict (eth_getLogs shape).
    Returns None for logs that are not ours; raises on malformed ours."""
    topics = [str(t).lower() for t in log.get("topics", [])]
    if not topics or topics[0] not in (SPONSORED_TOPIC, WITHDRAWN_TOPIC):
        return None
    if log.get("removed"):
        return None  # reorged-out; canonical getLogs should not send these
    if len(topics) != 3:
        raise IndexerError(f"log {log.get('transactionHash')}: expected 3 "
                           f"topics, got {len(topics)}")
    artifact_id = topics[1]
    sponsor = "0x" + topics[2][-40:]
    data = str(log.get("data", "0x")).lower()
    if not data.startswith("0x"):
        raise IndexerError(f"log {log.get('transactionHash')}: data not hex")
    data = data[2:]
    if len(data) % 2:
        raise IndexerError(f"log {log.get('transactionHash')}: odd-length data")

    base = {
        "artifactId": artifact_id,
        "sponsor": sponsor,
        "blockNumber": int(log["blockNumber"], 16)
                       if isinstance(log.get("blockNumber"), str)
                       else int(log.get("blockNumber", 0)),
        "logIndex": int(log["logIndex"], 16)
                    if isinstance(log.get("logIndex"), str)
                    else int(log.get("logIndex", 0)),
        "transactionHash": log.get("transactionHash"),
        "address": str(log.get("address", "")).lower(),
    }
    if topics[0] == WITHDRAWN_TOPIC:
        base.update(kind="withdrawn", amountWei=_word(data, 0))
        return base

    net, fee, offset = _word(data, 0), _word(data, 1), _word(data, 2)
    if offset != 0x60:
        raise IndexerError(f"Sponsored log {base['transactionHash']}: "
                           f"string offset {offset:#x} != 0x60")
    length = _word(data, 3)
    raw = bytes.fromhex(data[4 * 64:4 * 64 + length * 2])
    if len(raw) != length:
        raise IndexerError(f"Sponsored log {base['transactionHash']}: "
                           f"manifestURI truncated ({len(raw)}/{length} bytes)")
    # manifestURI is sponsor-supplied garbage-tolerant input (§5.1):
    # never let invalid UTF-8 kill the board.
    uri = raw.decode("utf-8", errors="replace")
    base.update(kind="sponsored", netWei=net, feeWei=fee, manifestURI=uri)
    return base


def aggregate(events, labels, include_empty=False):
    """events: decoded logs. Returns frontend-shaped rows, ranked by
    escrow desc, ties broken by first-seen block then artifactId."""
    artifacts = {}
    seen = set()
    for ev in sorted(events, key=lambda e: (e["blockNumber"], e["logIndex"])):
        key = (ev["address"], ev["transactionHash"], ev["logIndex"])
        if ev["transactionHash"] is not None:
            if key in seen:
                continue  # overlapping chunks / provider dupes
            seen.add(key)
        art = artifacts.setdefault(ev["artifactId"], {
            "artifactId": ev["artifactId"],
            "escrowWei": 0,
            "feesWei": 0,
            "positions": {},       # sponsor -> current wei
            "sponsorsEver": set(),
            "manifestURI": "",
            "firstBlock": ev["blockNumber"],
            "lastBlock": ev["blockNumber"],
            "deposits": 0,
            "withdrawals": 0,
        })
        art["lastBlock"] = max(art["lastBlock"], ev["blockNumber"])
        if ev["kind"] == "sponsored":
            art["escrowWei"] += ev["netWei"]
            art["feesWei"] += ev["feeWei"]
            art["positions"][ev["sponsor"]] = \
                art["positions"].get(ev["sponsor"], 0) + ev["netWei"]
            art["sponsorsEver"].add(ev["sponsor"])
            if ev["manifestURI"]:
                art["manifestURI"] = ev["manifestURI"]  # latest non-empty
            art["deposits"] += 1
        else:
            art["escrowWei"] -= ev["amountWei"]
            art["positions"][ev["sponsor"]] = \
                art["positions"].get(ev["sponsor"], 0) - ev["amountWei"]
            art["withdrawals"] += 1
        if art["escrowWei"] < 0 or art["positions"][ev["sponsor"]] < 0:
            raise IndexerError(
                f"negative escrow for {ev['artifactId']} at block "
                f"{ev['blockNumber']} — fromBlock is after the vault's "
                f"first deposits, or logs are inconsistent. Refusing to "
                f"publish a wrong board.")

    rows = []
    for art in artifacts.values():
        if art["escrowWei"] == 0 and not include_empty:
            continue
        label = labels.get(art["artifactId"], {}) or {}
        # model: curated label wins; else the sponsor's manifestURI is
        # the only human string on-chain; else short artifactId. The
        # artifactId is a hash — the name cannot be recovered from it.
        model = label.get("model") or art["manifestURI"] or \
            (art["artifactId"][:10] + "…" + art["artifactId"][-4:])
        rows.append({
            # --- frontend row shape (config.js leaderboard) ---
            "model": model,
            "sizeGb": label.get("sizeGb", 0),
            "escrowEth": art["escrowWei"] / 10**18,
            "sponsors": sum(1 for v in art["positions"].values() if v > 0),
            "status": label.get("status", "ESCROWED"),
            # --- additive fields; current frontend ignores them ---
            "artifactId": art["artifactId"],
            "escrowWei": str(art["escrowWei"]),
            "feesWei": str(art["feesWei"]),
            "feesEth": art["feesWei"] / 10**18,
            "sponsorsEver": len(art["sponsorsEver"]),
            "manifestURI": art["manifestURI"],
            "deposits": art["deposits"],
            "withdrawals": art["withdrawals"],
            "firstBlock": art["firstBlock"],
            "lastBlock": art["lastBlock"],
            "_sort": (-art["escrowWei"], art["firstBlock"], art["artifactId"]),
        })
    rows.sort(key=lambda r: r["_sort"])
    for r in rows:
        del r["_sort"]
    return rows


# --------------------------------------------------------------------------
# board assembly + atomic write
# --------------------------------------------------------------------------

def build_board(cfg, rows, meta_extra):
    board = {
        "schema": "modelnet-leaderboard/1",
        "generatedAtUtc": datetime.now(timezone.utc)
                            .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "chainId": cfg["chainId"],
        "sponsorVaults": cfg["sponsorVaults"],
        "fromBlock": cfg["fromBlock"],
        "toBlock": None,
        "preLaunch": not cfg["sponsorVaults"],
        "rows": rows,
    }
    board.update(meta_extra)
    board["totals"] = {
        "artifacts": len(rows),
        "escrowWei": str(sum(int(r["escrowWei"]) for r in rows)),
        "escrowEth": sum(r["escrowEth"] for r in rows),
        "feesWei": str(sum(int(r["feesWei"]) for r in rows)),
        "sponsors": sum(r["sponsors"] for r in rows),
    }
    return board


def write_atomic(path, payload):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".leaderboard-",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(payload, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_fixture(path):
    """Offline input: a bare eth_getLogs result list, or
    {"logs": [...], "chainId": n, "toBlock": n}."""
    with open(path) as f:
        data = json.load(f)
    if isinstance(data, list):
        return data, {}
    if isinstance(data, dict) and isinstance(data.get("logs"), list):
        return data["logs"], {k: data[k] for k in ("chainId", "toBlock")
                              if k in data}
    raise IndexerError(f"{path}: expected a log list or {{'logs': [...]}}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--config", help="config JSON (default: ./config.json "
                                    "next to this script, if present)")
    p.add_argument("--out", help="output path (default leaderboard.json "
                                 "next to this script)")
    p.add_argument("--rpc-url", help="comma-separated RPC URLs, tried in order")
    p.add_argument("--vault", help="comma-separated SponsorshipEscrow "
                                   "address(es)")
    p.add_argument("--chain-id", type=int)
    p.add_argument("--from-block", type=int,
                   help="vault deploy block (scanning earlier is wasteful; "
                        "scanning later fails closed on negative escrow)")
    p.add_argument("--to-block", type=int,
                   help="default: latest minus --confirmations")
    p.add_argument("--confirmations", type=int)
    p.add_argument("--chunk-blocks", type=int)
    p.add_argument("--labels", help="JSON: artifactId -> {model,sizeGb,status}")
    p.add_argument("--include-empty", action="store_true",
                   help="keep artifacts withdrawn back to zero escrow")
    p.add_argument("--fixture", help="offline: read eth_getLogs-shaped logs "
                                     "from this file instead of RPC")
    args = p.parse_args(argv)

    cfg = load_config(args)
    out = args.out or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "leaderboard.json")

    if args.fixture:
        logs, fixture_meta = load_fixture(args.fixture)
        if "chainId" in fixture_meta:
            cfg["chainId"] = fixture_meta["chainId"]
        events = [e for e in (decode_log(l) for l in logs) if e]
        if not cfg["sponsorVaults"]:
            cfg["sponsorVaults"] = sorted({e["address"] for e in events
                                            if e["address"]})
        rows = aggregate(events, cfg["labels"], cfg["includeEmpty"])
        to_block = fixture_meta.get(
            "toBlock", max((e["blockNumber"] for e in events), default=None))
        board = build_board(cfg, rows, {
            "toBlock": to_block,
            "preLaunch": False,
            "source": f"fixture:{os.path.basename(args.fixture)}",
            "eventsIndexed": len(events),
        })
    elif not cfg["sponsorVaults"]:
        # Honest pre-launch: no vault deployed => empty board, no RPC.
        board = build_board(cfg, [], {"source": "pre-launch (no vault "
                                                "configured)", "eventsIndexed": 0})
    else:
        rpc = Rpc(cfg["rpcUrls"], cfg["timeoutSeconds"])
        chain_id = int(rpc.call("eth_chainId", []), 16)
        if chain_id != cfg["chainId"]:
            raise IndexerError(
                f"RPC chainId {chain_id} != configured {cfg['chainId']} — "
                f"refusing to index the wrong chain")
        if cfg["toBlock"] is not None:
            to_block = cfg["toBlock"]
        else:
            latest = int(rpc.call("eth_blockNumber", []), 16)
            to_block = latest - cfg["confirmations"]
        if to_block < cfg["fromBlock"]:
            raise IndexerError(f"toBlock {to_block} < fromBlock "
                               f"{cfg['fromBlock']}")
        started = time.time()
        logs = fetch_logs(rpc, cfg["sponsorVaults"], cfg["fromBlock"],
                          to_block, cfg["chunkBlocks"])
        events = [e for e in (decode_log(l) for l in logs) if e]
        rows = aggregate(events, cfg["labels"], cfg["includeEmpty"])
        board = build_board(cfg, rows, {
            "toBlock": to_block,
            "source": rpc.last_url,
            "eventsIndexed": len(events),
            "scanSeconds": round(time.time() - started, 3),
        })

    write_atomic(out, board)
    print(f"wrote {out}: {len(board['rows'])} row(s), "
          f"escrow {board['totals']['escrowEth']} ETH, "
          f"preLaunch={board['preLaunch']}, toBlock={board['toBlock']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except IndexerError as e:
        print(f"ABORT (fail closed, nothing written): {e}", file=sys.stderr)
        sys.exit(2)
