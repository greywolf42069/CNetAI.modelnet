#!/usr/bin/env python3
"""BBS board indexer MVP: eth_getLogs -> threads JSON. Stdlib only.
Usage: bbs_indexer.py <rpc_url> <board_address> [from_block] [to_block]
Decodes Post(address indexed, bytes32 indexed thread, bytes payload),
payload = abi.encode(string name, string subject, string body).
Read-only; no keys, no spending. Boards are undeletable by design —
filtering/hide-lists are a display-layer choice of whoever runs this.
"""
import json, sys, urllib.request

TOPIC = "0xa7f1993da17146972617ad3435ee87c4e3871838ed0f5274e964794b443fc51f"

def rpc(url, method, params):
    req = urllib.request.Request(url, data=json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        out = json.load(r)
    if "error" in out: raise RuntimeError(out["error"])
    return out["result"]

def _str(data, off):
    ln = int.from_bytes(data[off:off+32], "big")
    return data[off+32:off+32+ln].decode("utf-8", "replace")

def decode_payload(payload):
    offs = [int.from_bytes(payload[i*32:(i+1)*32], "big") for i in range(3)]
    return [_str(payload, o) for o in offs]

def main():
    url, board = sys.argv[1], sys.argv[2]
    frm = sys.argv[3] if len(sys.argv) > 3 else "0x0"
    to = sys.argv[4] if len(sys.argv) > 4 else "latest"
    logs = rpc(url, "eth_getLogs", [{"address": board, "topics": [TOPIC],
                                     "fromBlock": frm, "toBlock": to}])
    posts = []
    for lg in logs:
        data = bytes.fromhex(lg["data"][2:])
        off = int.from_bytes(data[:32], "big")
        ln = int.from_bytes(data[off:off+32], "big")
        payload = data[off+32:off+32+ln]
        try: name, subject, body = decode_payload(payload)
        except Exception: name, subject, body = "?", "?", payload.hex()
        posts.append({"author": "0x" + lg["topics"][1][-40:],
                      "thread": lg["topics"][2], "name": name,
                      "subject": subject, "body": body,
                      "block": int(lg["blockNumber"], 16),
                      "tx": lg["transactionHash"]})
    print(json.dumps(posts, indent=1))

if __name__ == "__main__":
    main()
