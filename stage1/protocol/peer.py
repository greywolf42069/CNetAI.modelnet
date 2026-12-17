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

Hardening (v0.3 audit LOWs): every read is bounded — /announce bodies by
MAX_ANNOUNCE_BYTES (Content-Length parsed strictly, oversize refused
before reading), client responses by the size the manifest format allows
(manifest <= 1 MiB, chunk <= one leaf + capped proof, hash list sized by
the manifest's leafCount) — and every client request and server handler
carries a timeout. A held leaf whose proof cannot be produced is a clean
409, never an uncaught handler exception.
"""

import json
import math
import threading
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import cbor_det, merkle
from .manifest import (decode_and_validate, artifact_id, ManifestError,
                       expected_leaf_length, MAX_MANIFEST_BYTES)
from .merkle import LEAF_SIZE
from .slices import SliceStore

MAX_ANNOUNCE_BYTES = 64 * 1024
MAX_MANIFEST_RESPONSE_BYTES = MAX_MANIFEST_BYTES
MAX_PROOF_SIBLINGS = 64
# One leaf + CBOR overhead for a capped list of 32-byte siblings.
MAX_CHUNK_RESPONSE_BYTES = LEAF_SIZE + MAX_PROOF_SIBLINGS * 33 + 64
MAX_ANNOUNCE_RESPONSE_BYTES = 64 * 1024
DEFAULT_TIMEOUT = 10.0
ANNOUNCE_TIMEOUT = 5.0


def _validate_timeout(timeout) -> float:
    if (isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError(f"timeout must be a positive number: {timeout!r}")
    return float(timeout)


def _validate_aid_hex(aid_hex: str) -> str:
    if (not isinstance(aid_hex, str) or len(aid_hex) != 64
            or any(c not in "0123456789abcdef" for c in aid_hex)):
        raise ValueError(f"artifactId must be 64 lowercase hex chars: {aid_hex!r}")
    return aid_hex


def _read_bounded(resp, cap: int, error=ValueError) -> bytes:
    """Read at most cap bytes from a response; refuse larger bodies.

    A declared Content-Length over the cap is refused up front, and the
    read itself is capped at cap+1 so a lying/absent header cannot make
    us buffer an unbounded body.
    """
    headers = getattr(resp, "headers", None)
    declared = headers.get("Content-Length") if headers is not None else None
    if declared is not None:
        try:
            declared_len = int(declared)
        except (TypeError, ValueError):
            declared_len = None  # garbage header; bounded read decides
        if declared_len is not None and declared_len > cap:
            raise error(f"response too large: {declared} > {cap} bytes")
    data = resp.read(cap + 1)
    if len(data) > cap:
        raise error(f"response too large: > {cap} bytes")
    return data


def _get_bounded(url: str, cap: int, timeout, error=ValueError) -> bytes:
    with urllib.request.urlopen(url, timeout=_validate_timeout(timeout)) as resp:
        return _read_bounded(resp, cap, error)


def encode_chunk_response(leaf: bytes, proof) -> bytes:
    if not isinstance(leaf, bytes) or len(leaf) > LEAF_SIZE:
        raise ValueError("leaf too large for chunk response")
    proof = list(proof)
    if (len(proof) > MAX_PROOF_SIBLINGS
            or not all(isinstance(h, bytes) and len(h) == 32 for h in proof)):
        raise ValueError("proof malformed for chunk response")
    # deterministically CBOR-encoded [leaf, [sibling hashes]]
    return cbor_det.encode([leaf, proof])


def decode_chunk_response(data: bytes):
    if len(data) > MAX_CHUNK_RESPONSE_BYTES:
        raise ValueError("chunk response too large")
    obj = cbor_det.decode(data)
    if (not isinstance(obj, list) or len(obj) != 2
            or not isinstance(obj[0], bytes) or len(obj[0]) > LEAF_SIZE
            or not isinstance(obj[1], list)
            or len(obj[1]) > MAX_PROOF_SIBLINGS
            or not all(isinstance(h, bytes) and len(h) == 32
                       for h in obj[1])):
        raise ValueError("malformed chunk response")
    return obj[0], obj[1]


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Handler socket timeouts / vanished peers are expected stub
        # weather, not tracebacks. Anything else still surfaces.
        import sys
        exc = sys.exc_info()[1]
        if not isinstance(exc, (TimeoutError, ConnectionError, OSError)):
            super().handle_error(request, client_address)


class Node:
    def __init__(self, host="127.0.0.1", port=0,
                 request_timeout=DEFAULT_TIMEOUT,
                 announce_timeout=ANNOUNCE_TIMEOUT):
        # artifacts: artifactIdHex -> {"manifest": dict, "bytes": bytes,
        #                              "store": SliceStore}
        self.artifacts = {}
        self.peers = set()          # gossip stub: "host:port" strings
        self._lock = threading.Lock()
        self.request_timeout = _validate_timeout(request_timeout)
        self.announce_timeout = _validate_timeout(announce_timeout)
        self.httpd = _QuietThreadingHTTPServer(
            (host, port), self._make_handler())
        self.port = self.httpd.server_address[1]
        self.host = host
        self._serve_thread = None

    # -- artifact management -------------------------------------------------

    def add_artifact(self, manifest_bytes: bytes, file_leaves: dict = None,
                     ranges: dict = None):
        """Register an artifact. file_leaves: {fileIndex: [leaf bytes]} for a
        full copy (origin) — the list must be complete and every leaf must
        have the exact length its manifest position implies. ranges is a
        legacy no-op kept for call-site compatibility."""
        m = decode_and_validate(manifest_bytes)
        aid = artifact_id(manifest_bytes).hex()
        store = SliceStore()
        for fi, f in enumerate(m["files"]):
            store.register_file(fi, f["leafCount"], f["merkleRoot"])
            if file_leaves and fi in file_leaves:
                leaves = list(file_leaves[fi])
                if len(leaves) != f["leafCount"]:
                    raise ManifestError(
                        f"file {fi}: {len(leaves)} leaves for leafCount "
                        f"{f['leafCount']}")
                for idx, leaf in enumerate(leaves):
                    if (not isinstance(leaf, bytes)
                            or len(leaf) != expected_leaf_length(
                                f["size"], f["leafCount"], idx)):
                        raise ManifestError(
                            f"file {fi} leaf {idx}: length "
                            f"{len(leaf) if isinstance(leaf, bytes) else '?'} "
                            f"!= manifest position length")
                hashes = [merkle.leaf_hash(l) for l in leaves]
                if leaves and merkle.root_from_leaf_hashes(hashes) != f["merkleRoot"]:
                    raise ManifestError(
                        f"file {fi}: leaves do not match manifest root")
                store.store_leaf_hashes(fi, hashes)
                for idx, leaf in enumerate(leaves):
                    proof = merkle.generate_proof(hashes, idx)
                    if not store.store_leaf(fi, idx, leaf, proof):
                        raise ManifestError(
                            f"file {fi} leaf {idx}: proof verification failed")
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
            # Socket timeout for handler reads/writes (slow-loris bound).
            timeout = node.request_timeout

            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", ctype="application/octet-stream"):
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass  # peer went away; nothing else to do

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
                    if len(hs) < leaf_count or any(
                            i not in hs for i in range(leaf_count)):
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
                    try:
                        proof = store.make_proof(fi, leaf_idx)
                        leaf = store.leaves[fi][leaf_idx]
                        body = encode_chunk_response(leaf, proof)
                    except (ValueError, KeyError, IndexError, TypeError):
                        # Held but unprovable (e.g. partial holder without
                        # a stored proof or complete hash list): clean
                        # error response, never a crashed handler.
                        return self._send(409, b"proof unavailable")
                    return self._send(200, body)
                return self._send(404, b"not found")

            def do_POST(self):
                parts = self.path.strip("/").split("/")
                if parts == ["announce"]:
                    declared = self.headers.get("Content-Length")
                    if declared is None:
                        self.close_connection = True
                        return self._send(411, b"content-length required")
                    if not declared.isdigit():
                        # Rejects negatives, signs, whitespace, junk.
                        self.close_connection = True
                        return self._send(400, b"bad content-length")
                    length = int(declared)
                    if length > MAX_ANNOUNCE_BYTES:
                        # Refuse before reading a single body byte.
                        self.close_connection = True
                        return self._send(413, b"announce too large")
                    try:
                        body = self.rfile.read(length) if length else b""
                    except OSError:
                        return self._send(400, b"body read failed")
                    if len(body) != length:
                        return self._send(400, b"truncated body")
                    try:
                        msg = json.loads(body or b"{}")
                    except ValueError:
                        return self._send(400, b"bad json")
                    if not isinstance(msg, dict):
                        return self._send(400, b"announce must be an object")
                    node.receive_announce(msg,
                                          exclude=self.headers.get("X-Origin"))
                    return self._send(200, b"ok")
                self.close_connection = True
                return self._send(404, b"not found")

        return Handler

    def url(self):
        return f"http://{self.host}:{self.port}"

    def serve_background(self):
        t = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._serve_thread = t
        t.start()
        return t

    def stop(self):
        # httpd.shutdown() blocks until serve_forever runs and exits,
        # so only call it when actually serving — stopping a node that
        # was never served (or stopping twice) must not deadlock.
        if self._serve_thread is not None:
            self.httpd.shutdown()
            self._serve_thread.join(timeout=5)
            self._serve_thread = None
        self.httpd.server_close()

    # -- gossip stub ----------------------------------------------------------

    def add_peer(self, url: str):
        self.peers.add(url)

    def receive_announce(self, msg, exclude=None, timeout=None):
        """Gossip stub: note the summary, re-propagate to known peers once."""
        if not isinstance(msg, dict):
            return
        hop = msg.get("_hop", 0)
        if (not isinstance(hop, int) or isinstance(hop, bool)
                or hop < 0 or hop >= 2):
            # Tiny TTL to avoid infinite loops; junk hops dropped.
            # Negative hops especially: forwarded incremented, a hop of
            # -1000000 would defeat the TTL for a million relays.
            return
        fwd = dict(msg)
        fwd["_hop"] = hop + 1
        body = json.dumps(fwd).encode()
        for peer in list(self.peers):
            if exclude and peer == exclude:
                continue
            _post_json(peer + "/announce", body,
                       timeout=self.announce_timeout if timeout is None
                       else timeout)

    def announce_have(self, summary: dict, timeout=None):
        msg = {"type": "have-summary", "from": self.url(), "have": summary,
               "_hop": 0}
        body = json.dumps(msg).encode()
        for peer in list(self.peers):
            _post_json(peer + "/announce", body,
                       headers={"X-Origin": self.url()},
                       timeout=self.announce_timeout if timeout is None
                       else timeout)


def _post_json(url, body, headers=None, timeout=ANNOUNCE_TIMEOUT) -> bool:
    """Best-effort gossip POST: bounded body, bounded response, timeout."""
    if len(body) > MAX_ANNOUNCE_BYTES:
        return False  # never send what our own handler would refuse
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json",
                                          **(headers or {})})
    try:
        with urllib.request.urlopen(
                req, timeout=_validate_timeout(timeout)) as resp:
            _read_bounded(resp, MAX_ANNOUNCE_RESPONSE_BYTES)
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return False  # gossip is best-effort


def fetch_manifest(base_url: str, aid_hex: str,
                   timeout=DEFAULT_TIMEOUT) -> bytes:
    _validate_aid_hex(aid_hex)
    data = _get_bounded(f"{base_url}/manifest/{aid_hex}",
                        MAX_MANIFEST_RESPONSE_BYTES, timeout,
                        error=ManifestError)
    decode_and_validate(data)  # raises ManifestError if invalid
    if artifact_id(data).hex() != aid_hex:
        raise ManifestError("served manifest does not match requested artifactId")
    return data


def fetch_chunk(base_url: str, aid_hex: str, file_index: int, leaf_index: int,
                timeout=DEFAULT_TIMEOUT):
    _validate_aid_hex(aid_hex)
    for idx in (file_index, leaf_index):
        if not isinstance(idx, int) or isinstance(idx, bool) or idx < 0:
            raise ValueError(f"bad index: {idx!r}")
    data = _get_bounded(
        f"{base_url}/chunk/{aid_hex}/{file_index}/{leaf_index}",
        MAX_CHUNK_RESPONSE_BYTES, timeout)
    return decode_chunk_response(data)


def fetch_and_store(base_url: str, node: "Node", manifest_bytes: bytes,
                    aid_hex: str, ranges: dict, timeout=DEFAULT_TIMEOUT):
    """Fetch leaf ranges {fileIndex: [(start,end)]} from a peer.

    VERIFY-BEFORE-STORE: each chunk's proof is checked against the manifest
    root before being admitted to the local store, and each leaf must have
    the exact length its manifest position implies. Returns count stored.
    Raises on any verification failure (fail-closed)."""
    _validate_aid_hex(aid_hex)
    timeout = _validate_timeout(timeout)
    m = decode_and_validate(manifest_bytes)
    if artifact_id(manifest_bytes).hex() != aid_hex:
        raise ManifestError("manifest does not match artifactId")
    art = node.artifact(aid_hex)
    if art is None:
        node.add_artifact(manifest_bytes)
        art = node.artifact(aid_hex)
    store = art["store"]
    # Fetch full leaf-hash lists so this node can later serve proofs for the
    # leaves it holds. Hash lists are verified against the manifest root
    # (merkle.root_from_leaf_hashes) before trusting them — fail-closed.
    # The read is bounded by the manifest's own leafCount.
    for fi, f in enumerate(m["files"]):
        if fi not in ranges:
            continue
        cap = f["leafCount"] * 33 + 64  # CBOR bytes(32) entries + head
        data = _get_bounded(f"{base_url}/hashes/{aid_hex}/{fi}", cap,
                            timeout, error=ManifestError)
        hash_list = cbor_det.decode(data)
        if (not isinstance(hash_list, list) or len(hash_list) != f["leafCount"]
                or not all(isinstance(h, bytes) and len(h) == 32
                           for h in hash_list)):
            raise ManifestError(f"malformed hash list for file {fi}")
        if f["leafCount"] and merkle.root_from_leaf_hashes(hash_list) != f["merkleRoot"]:
            raise ManifestError(
                f"hash list for file {fi} does not match manifest root")
        store.store_leaf_hashes(fi, hash_list)
    count = 0
    for fi, f in enumerate(m["files"]):
        for s, e in ranges.get(fi, []):
            for idx in range(s, min(e, f["leafCount"])):
                leaf, proof = fetch_chunk(base_url, aid_hex, fi, idx,
                                          timeout=timeout)
                if len(leaf) != expected_leaf_length(
                        f["size"], f["leafCount"], idx):
                    raise ManifestError(
                        f"peer {base_url} served leaf of wrong length "
                        f"for file {fi} leaf {idx} — rejected, not stored")
                if not store.store_leaf(fi, idx, leaf, proof):
                    raise ManifestError(
                        f"peer {base_url} served invalid leaf/proof "
                        f"for file {fi} leaf {idx} — rejected, not stored")
                count += 1
    return count
