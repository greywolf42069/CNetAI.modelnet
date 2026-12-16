"""Peer exchange — v0.1 transport stub over stdlib http.server.

HONEST LABEL: libp2p is the Stage1 target transport. This is a v0.1 HTTP stub
that preserves the core invariant: verify-before-store. No encryption, no
peer authentication, no NAT traversal — do not use beyond local/test networks.

Endpoints:
  GET /have                         -> JSON {artifactIdHex: {fileIndex: [[s,e],...]}}
  GET /manifest/<artifactIdHex>     -> manifest CBOR bytes
  POST /announce                    -> gossip stub: receive have-summary, propagate to peers
  GET /chunk/<artifactId>/<file>/<leaf> -> binary: len-prefixed leaf + proof encoding

Client verifies every chunk against the manifest merkle root before storing.
"""

import json
import threading
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import cbor_det, merkle
from .manifest import decode_and_validate, artifact_id, ManifestError
from .slices import SliceStore


def encode_chunk_response(leaf: bytes, proof) -> bytes:
    # deterministically CBOR-encoded [leaf, [sibling hashes]]
    return cbor_det.encode([leaf, list(proof)])


def decode_chunk_response(data: bytes):
    obj = cbor_det.decode(data)
    if (not isinstance(obj, list) or len(obj) != 2
            or not isinstance(obj[0], bytes) or not isinstance(obj[1], list)):
        raise ValueError("malformed chunk response")
    return obj[0], obj[1]


class Node:
    def __init__(self, host="127.0.0.1", port=0):
        # artifacts: artifactIdHex -> {"manifest": dict, "bytes": bytes,
        #                              "store": SliceStore}
        self.artifacts = {}
        self.peers = set()          # gossip stub: "host:port" strings
        self._lock = threading.Lock()
        self.httpd = ThreadingHTTPServer((host, port), self._make_handler())
        self.port = self.httpd.server_address[1]
        self.host = host

    # -- artifact management -------------------------------------------------

    def add_artifact(self, manifest_bytes: bytes, file_leaves: dict = None,
                     ranges: dict = None):
        """Register an artifact. file_leaves: {fileIndex: [leaf bytes]} for a
        full copy (origin). ranges: {fileIndex: [(s,e)]} to pre-mark a partial
        copy — leaves for those ranges must be present in file_leaves entries
        via store_leaf with proofs; simplest: pass full file_leaves."""
        m = decode_and_validate(manifest_bytes)
        aid = artifact_id(manifest_bytes).hex()
        store = SliceStore()
        for fi, f in enumerate(m["files"]):
            store.register_file(fi, f["leafCount"], f["merkleRoot"])
            if file_leaves and fi in file_leaves:
                leaves = file_leaves[fi]
                hashes = [merkle.leaf_hash(l) for l in leaves]
                store.store_leaf_hashes(fi, hashes)
                for idx, leaf in enumerate(leaves):
                    proof = merkle.generate_proof(hashes, idx)
                    assert store.store_leaf(fi, idx, leaf, proof)
        with self._lock:
            self.artifacts[aid] = {
                "manifest": m, "bytes": manifest_bytes, "store": store}
        return aid

    def artifact(self, aid_hex):
        return self.artifacts.get(aid_hex)

    # -- server ---------------------------------------------------------------

    def _make_handler(self):
        node = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", ctype="application/octet-stream"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                parts = self.path.strip("/").split("/")
                if parts == ["have"]:
                    out = {}
                    with node._lock:
                        for aid, art in node.artifacts.items():
                            out[aid] = {
                                str(fi): art["store"].held_ranges(fi)
                                for fi in art["store"].roots
                            }
                    return self._send(200, json.dumps(out).encode(),
                                      "application/json")
                if parts[0] == "manifest" and len(parts) == 2:
                    art = node.artifact(parts[1])
                    if not art:
                        return self._send(404, b"unknown artifact")
                    return self._send(200, art["bytes"])
                if parts[0] == "hashes" and len(parts) == 3:
                    art = node.artifact(parts[1])
                    if not art:
                        return self._send(404, b"unknown artifact")
                    try:
                        fi = int(parts[2])
                    except ValueError:
                        return self._send(400, b"bad file index")
                    store = art["store"]
                    if fi not in store.roots:
                        return self._send(404, b"unknown file")
                    root, leaf_count = store.roots[fi]
                    hs = store.leaf_hashes.get(fi, {})
                    if len(hs) < leaf_count:
                        return self._send(404, b"hash list incomplete")
                    return self._send(200, cbor_det.encode(
                        [hs[i] for i in range(leaf_count)]))
                if parts[0] == "chunk" and len(parts) == 4:
                    art = node.artifact(parts[1])
                    if not art:
                        return self._send(404, b"unknown artifact")
                    try:
                        fi, leaf_idx = int(parts[2]), int(parts[3])
                    except ValueError:
                        return self._send(400, b"bad indices")
                    store = art["store"]
                    if not store.has_leaf(fi, leaf_idx):
                        return self._send(404, b"leaf not held")
                    proof = store.make_proof(fi, leaf_idx)
                    leaf = store.leaves[fi][leaf_idx]
                    return self._send(200, encode_chunk_response(leaf, proof))
                return self._send(404, b"not found")

            def do_POST(self):
                parts = self.path.strip("/").split("/")
                if parts == ["announce"]:
                    length = int(self.headers.get("Content-Length", 0))
                    try:
                        msg = json.loads(self.rfile.read(length) or b"{}")
                    except ValueError:
                        return self._send(400, b"bad json")
                    node.receive_announce(msg,
                                          exclude=self.headers.get("X-Origin"))
                    return self._send(200, b"ok")
                return self._send(404, b"not found")

        return Handler

    def url(self):
        return f"http://{self.host}:{self.port}"

    def serve_background(self):
        t = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        t.start()
        return t

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    # -- gossip stub ----------------------------------------------------------

    def add_peer(self, url: str):
        self.peers.add(url)

    def receive_announce(self, msg, exclude=None):
        """Gossip stub: note the summary, re-propagate to known peers once."""
        if msg.get("_hop", 0) >= 2:   # tiny TTL to avoid infinite loops
            return
        fwd = dict(msg)
        fwd["_hop"] = msg.get("_hop", 0) + 1
        body = json.dumps(fwd).encode()
        for peer in list(self.peers):
            if exclude and peer == exclude:
                continue
            _post_json(peer + "/announce", body)

    def announce_have(self, summary: dict):
        msg = {"type": "have-summary", "from": self.url(), "have": summary,
               "_hop": 0}
        body = json.dumps(msg).encode()
        for peer in list(self.peers):
            _post_json(peer + "/announce", body,
                       headers={"X-Origin": self.url()})


def _post_json(url, body, headers=None):
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json",
                                          **(headers or {})})
    try:
        urllib.request.urlopen(req, timeout=5).read()
    except (urllib.error.URLError, OSError):
        pass  # gossip is best-effort


def fetch_manifest(base_url: str, aid_hex: str) -> bytes:
    data = urllib.request.urlopen(f"{base_url}/manifest/{aid_hex}",
                                  timeout=10).read()
    decode_and_validate(data)  # raises ManifestError if invalid
    if artifact_id(data).hex() != aid_hex:
        raise ManifestError("served manifest does not match requested artifactId")
    return data


def fetch_chunk(base_url: str, aid_hex: str, file_index: int, leaf_index: int):
    data = urllib.request.urlopen(
        f"{base_url}/chunk/{aid_hex}/{file_index}/{leaf_index}", timeout=10).read()
    return decode_chunk_response(data)


def fetch_and_store(base_url: str, node: "Node", manifest_bytes: bytes,
                    aid_hex: str, ranges: dict):
    """Fetch leaf ranges {fileIndex: [(start,end)]} from a peer.

    VERIFY-BEFORE-STORE: each chunk's proof is checked against the manifest
    root before being admitted to the local store. Returns count stored.
    Raises on any verification failure (fail-closed)."""
    m = decode_and_validate(manifest_bytes)
    art = node.artifact(aid_hex)
    if art is None:
        node.add_artifact(manifest_bytes)
        art = node.artifact(aid_hex)
    store = art["store"]
    # Fetch full leaf-hash lists so this node can later serve proofs for the
    # leaves it holds. Hash lists are verified against the manifest root
    # (merkle.root_from_leaf_hashes) before trusting them — fail-closed.
    for fi, f in enumerate(m["files"]):
        if fi not in ranges:
            continue
        data = urllib.request.urlopen(
            f"{base_url}/hashes/{aid_hex}/{fi}", timeout=10).read()
        hash_list = cbor_det.decode(data)
        if (not isinstance(hash_list, list) or len(hash_list) != f["leafCount"]
                or not all(isinstance(h, bytes) and len(h) == 32
                           for h in hash_list)):
            raise ManifestError(f"malformed hash list for file {fi}")
        if merkle.root_from_leaf_hashes(hash_list) != f["merkleRoot"]:
            raise ManifestError(
                f"hash list for file {fi} does not match manifest root")
        store.store_leaf_hashes(fi, hash_list)
    count = 0
    for fi, f in enumerate(m["files"]):
        for s, e in ranges.get(fi, []):
            for idx in range(s, min(e, f["leafCount"])):
                leaf, proof = fetch_chunk(base_url, aid_hex, fi, idx)
                if not store.store_leaf(fi, idx, leaf, proof):
                    raise ManifestError(
                        f"peer {base_url} served invalid leaf/proof "
                        f"for file {fi} leaf {idx} — rejected, not stored")
                count += 1
    return count
