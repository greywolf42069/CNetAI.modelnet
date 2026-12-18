"""Peer exchange — v0.1 transport stub over stdlib http.server.

HONEST LABEL: libp2p is the Stage1 target transport. This is a v0.1 HTTP stub
that preserves the core invariant: verify-before-store. No encryption, no
peer authentication, no NAT traversal — do not use beyond local/test networks.

Endpoints:
  GET /have                         -> JSON {artifactIdHex: {fileIndex: [[s,e],...]}}
  GET /manifest/<artifactIdHex>     -> manifest CBOR bytes
  GET /statement/<artifactIdHex>    -> signed provider-statement envelope
                                       (transport.py; ranges = held ranges)
  POST /announce                    -> gossip stub: receive have-summary, propagate to peers
  POST /challenge                   -> possession challenge (protocol 0.6):
                                       JSON {seed, indices, nonce, window,
                                       peerId, artifact, file, range} ->
                                       CBOR [1, peerId, signature,
                                       [[leafIndex, leaf, proof], ...]]
  GET /chunk/<artifactId>/<file>/<leaf> -> binary: len-prefixed leaf + proof encoding

Client verifies every chunk against the manifest merkle root before storing.

Challenge discipline (observer.py is the challenger): the sampled indices
must equal epoch.challenge_indices(seed, count, [(lo, hi)]) — the same
sample census transcripts re-derive — the challenge must be addressed to
this node's own PeerId (an honest node never signs a challenge addressed
to another identity), the issue window is short, and a (seed, nonce) pair
is answered at most once: replaying a captured challenge request is
refused 409. The response signature binds (peer, artifact, file, range,
seed, nonce, window, responses digest) under the node identity key, so a
response cannot be re-credited to another peer/artifact/range/time. It
does NOT stop a relay that copies this node's signed statement and
forwards challenges verbatim — that is bounded by the observer measuring
the relay endpoint's IP for diversity, not by this endpoint (CENSUS.md).

Hardening (v0.3 audit LOWs): every read is bounded — /announce bodies by
MAX_ANNOUNCE_BYTES (Content-Length parsed strictly, oversize refused
before reading), client responses by the size the manifest format allows
(manifest <= 1 MiB, chunk <= one leaf + capped proof, hash list sized by
the manifest's leafCount) — and every client request and server handler
carries a timeout. A held leaf whose proof cannot be produced is a clean
409, never an uncaught handler exception.
"""

import hashlib
import json
import math
import threading
import time
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import cbor_det, epoch, merkle, transport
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
# Possession challenge wire bounds. The count cap is a bandwidth bound:
# each response carries a full 256 KiB leaf, so an uncapped count is a
# bandwidth-amplification dial. 64 leaves (16 MiB) is far above the
# census transcript floor (MIN_CHALLENGE_COUNT=3) and the challenger's
# default sample; settlement wanting a larger sample issues several
# challenges over sub-ranges, never one giant one.
MAX_CHALLENGE_WIRE_COUNT = 64
MAX_CHALLENGE_REQUEST_BYTES = 64 * 1024
MAX_CHALLENGE_RESPONSE_BYTES = (
    MAX_CHALLENGE_WIRE_COUNT * (LEAF_SIZE + MAX_PROOF_SIBLINGS * 33) + 4096)
# A challenge is a freshness proof: the issue window is short, and the
# peer refuses windows that are expired, far-future, or over-long.
MAX_CHALLENGE_WINDOW_SECONDS = 300
CHALLENGE_CLOCK_SKEW_SECONDS = 60
# Replay registry bound: (seed, nonce) pairs answered, kept until the
# challenge window expires. Full-after-prune refuses new challenges
# (fail closed) rather than growing without bound.
MAX_SEEN_CHALLENGES = 8192

_CHALLENGE_RESPONSES_DOMAIN = b"modelnet/1/challenge-responses\x00"
_CHALLENGE_SIGNING_DOMAIN = b"modelnet/1/challenge-response-sig\x00"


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


def _lp(data):
    data = bytes(data)
    return len(data).to_bytes(8, "big") + data


def challenge_responses_digest(peer_id, artifact_id, file_index,
                               range_lo, range_hi, seed, nonce,
                               responses) -> bytes:
    """Commitment over the exact challenge responses, bound to the
    assignment (peer, artifact, file, range, seed, nonce). The
    challenger recomputes this; the peer signs over it."""
    h = hashlib.sha256()
    h.update(_CHALLENGE_RESPONSES_DOMAIN)
    for field in (peer_id, artifact_id, seed, nonce):
        h.update(_lp(field))
    for v in (file_index, range_lo, range_hi, len(responses)):
        h.update(int(v).to_bytes(8, "big"))
    for idx, leaf, proof in responses:
        h.update(int(idx).to_bytes(8, "big"))
        h.update(_lp(leaf))
        h.update(len(proof).to_bytes(8, "big"))
        for node in proof:
            h.update(_lp(node))
    return h.digest()


def challenge_signing_payload(peer_id, artifact_id, file_index,
                              range_lo, range_hi, seed, nonce,
                              issued_at, expires_at,
                              responses_digest) -> bytes:
    """Canonical bytes the holder signs: binds the responses digest to
    this peer identity, artifact, file, range, seed, challenger nonce,
    and issue window. A captured response cannot be re-credited to a
    different peer/artifact/range or a later challenge."""
    h = hashlib.sha256()
    h.update(_CHALLENGE_SIGNING_DOMAIN)
    for field in (peer_id, artifact_id, seed, nonce, responses_digest):
        h.update(_lp(field))
    for v in (file_index, range_lo, range_hi, issued_at, expires_at):
        h.update(int(v).to_bytes(8, "big"))
    return h.digest()


def encode_challenge_response(peer_id: bytes, signature: bytes,
                              responses) -> bytes:
    responses = [(int(idx), bytes(leaf), list(proof))
                 for idx, leaf, proof in responses]
    if not 1 <= len(responses) <= MAX_CHALLENGE_WIRE_COUNT:
        raise ValueError("challenge response count out of bounds")
    for idx, leaf, proof in responses:
        if idx < 0 or len(leaf) > LEAF_SIZE \
                or len(proof) > MAX_PROOF_SIBLINGS \
                or not all(isinstance(h, bytes) and len(h) == 32
                           for h in proof):
            raise ValueError("malformed challenge response entry")
    return cbor_det.encode(
        [1, bytes(peer_id), bytes(signature),
         [[idx, leaf, proof] for idx, leaf, proof in responses]])


def decode_challenge_response(data: bytes):
    """-> (peer_id, signature, [(leaf_index, leaf, proof_tuple), ...]).
    Strict shape/bounds; raises ValueError on anything malformed."""
    if len(data) > MAX_CHALLENGE_RESPONSE_BYTES:
        raise ValueError("challenge response too large")
    obj = cbor_det.decode(data)
    if (not isinstance(obj, list) or len(obj) != 4 or obj[0] != 1
            or not isinstance(obj[1], bytes) or not obj[1]
            or not isinstance(obj[2], bytes) or len(obj[2]) != 64
            or not isinstance(obj[3], list)
            or not 1 <= len(obj[3]) <= MAX_CHALLENGE_WIRE_COUNT):
        raise ValueError("malformed challenge response")
    out = []
    for entry in obj[3]:
        if (not isinstance(entry, list) or len(entry) != 3
                or not isinstance(entry[0], int)
                or isinstance(entry[0], bool) or entry[0] < 0
                or not isinstance(entry[1], bytes)
                or len(entry[1]) > LEAF_SIZE
                or not isinstance(entry[2], list)
                or len(entry[2]) > MAX_PROOF_SIBLINGS
                or not all(isinstance(h, bytes) and len(h) == 32
                           for h in entry[2])):
            raise ValueError("malformed challenge response entry")
        out.append((entry[0], entry[1], tuple(entry[2])))
    return obj[1], obj[2], out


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
                 announce_timeout=ANNOUNCE_TIMEOUT,
                 identity=None, payout=b"", advertised_addrs=()):
        # artifacts: artifactIdHex -> {"manifest": dict, "bytes": bytes,
        #                              "store": SliceStore}
        self.artifacts = {}
        self.peers = set()          # gossip stub: "host:port" strings
        self._lock = threading.Lock()
        # Node identity (Ed25519): signs provider statements and
        # challenge responses. Ephemeral by default — a production
        # node loads its keystore identity and passes it in, so its
        # PeerId survives restarts. payout / advertised_addrs are
        # SELF-REPORTED statement fields: they are carried for the
        # record and must never create census diversity (census H2);
        # the observer measures the connection IP itself.
        self.identity = identity or transport.PeerIdentity.generate()
        if payout and len(payout) != 20:
            raise ValueError("payout must be a 20-byte ETH address or empty")
        self.payout = bytes(payout)
        self.advertised_addrs = list(advertised_addrs)
        self._statement_seq = {}    # artifactIdHex -> next seq
        self._seen_challenges = {}  # sha256(seed||nonce) -> expires_at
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

    @property
    def peer_id(self) -> bytes:
        return self.identity.peer_id

    def statement_envelope(self, aid_hex, now=None) -> bytes:
        """Signed provider statement claiming exactly the ranges this
        node currently holds (transport.build_provider_statement).
        seq increases per artifact so a narrower re-announce wins
        census dedupe. Raises KeyError for an unknown artifact."""
        _validate_aid_hex(aid_hex)
        with self._lock:
            art = self.artifacts.get(aid_hex)
            if art is None:
                raise KeyError(f"unknown artifact {aid_hex}")
            ranges = []
            for fi in sorted(art["store"].roots):
                for lo, hi in art["store"].held_ranges(fi):
                    ranges.append([fi, lo, hi])
            seq = self._statement_seq.get(aid_hex, 0)
            self._statement_seq[aid_hex] = seq + 1
        return transport.build_provider_statement(
            self.identity, bytes.fromhex(aid_hex), ranges,
            addrs=self.advertised_addrs, payout=self.payout,
            seq=seq, now=now)

    def answer_challenge(self, req, now=None):
        """Answer one possession challenge request dict.

        Returns (http_status, body_bytes). Fail-closed at every step:
        malformed request 400, challenge addressed to another PeerId
        403, unknown artifact / unheld leaf 404, replayed (seed,
        nonce) or unprovable leaf 409, expired/over-long window 400.
        A (seed, nonce) pair is burned only by a successful answer,
        so a refused attempt cannot be used to burn a victim's
        challenge; a captured successful request replayed verbatim
        is refused."""
        now = int(time.time()) if now is None else int(now)
        try:
            if not isinstance(req, dict) \
                    or not isinstance(req.get("v"), int) \
                    or isinstance(req.get("v"), bool) \
                    or req.get("v") != 1:
                return 400, b"bad challenge request"
            aid_hex = _validate_aid_hex(req.get("artifactIdHex"))
            peer_hex = req.get("peerIdHex")
            if not isinstance(peer_hex, str):
                return 400, b"bad peerIdHex"
            try:
                addressed = bytes.fromhex(peer_hex)
            except ValueError:
                return 400, b"bad peerIdHex"
            if addressed != self.identity.peer_id:
                # Never sign a challenge addressed to another
                # identity: that is exactly the relay/identity-swap
                # shape possession evidence must not mint.
                return 403, b"challenge addressed to another peer"
            fi, lo, hi = req.get("fileIndex"), req.get("rangeLo"), \
                req.get("rangeHi")
            issued, expires = req.get("issuedAt"), req.get("expiresAt")
            for v in (fi, lo, hi, issued, expires):
                if not isinstance(v, int) or isinstance(v, bool):
                    return 400, b"bad challenge integers"
            if fi < 0 or lo < 0 or hi <= lo:
                return 400, b"bad challenge range"
            if expires <= issued \
                    or expires - issued > MAX_CHALLENGE_WINDOW_SECONDS \
                    or now > expires \
                    or issued > now + CHALLENGE_CLOCK_SKEW_SECONDS:
                return 400, b"challenge window expired or invalid"
            seed_hex, nonce_hex = req.get("seedHex"), req.get("nonceHex")
            if not isinstance(seed_hex, str) \
                    or not isinstance(nonce_hex, str):
                return 400, b"bad seed/nonce"
            try:
                seed, nonce = bytes.fromhex(seed_hex), \
                    bytes.fromhex(nonce_hex)
            except ValueError:
                return 400, b"bad seed/nonce"
            if len(seed) != 32 or not 16 <= len(nonce) <= 32:
                return 400, b"bad seed/nonce length"
            indices = req.get("indices")
            if (not isinstance(indices, list)
                    or not 1 <= len(indices) <= MAX_CHALLENGE_WIRE_COUNT
                    or not all(isinstance(i, int)
                               and not isinstance(i, bool)
                               and lo <= i < hi for i in indices)):
                return 400, b"bad challenge indices"
            # The sample is committed by the seed: a challenger
            # cannot cherry-pick indices, and the census re-derives
            # exactly this sample from the transcript seed.
            if epoch.challenge_indices(seed, len(indices),
                                       [(lo, hi)]) != indices:
                return 400, b"indices do not match seed sample"
        except ValueError:
            return 400, b"bad challenge request"

        art = self.artifact(aid_hex)
        if art is None:
            return 404, b"unknown artifact"
        store = art["store"]
        if fi not in store.roots:
            return 404, b"unknown file"
        _root, leaf_count = store.roots[fi]
        if hi > leaf_count:
            return 400, b"challenge range past end of file"
        replay_key = hashlib.sha256(seed + nonce).digest()
        with self._lock:
            # Prune expired replay entries; bound the registry.
            self._seen_challenges = {
                k: exp for k, exp in self._seen_challenges.items()
                if exp >= now}
            if replay_key in self._seen_challenges:
                return 409, b"challenge replay refused"
            if len(self._seen_challenges) >= MAX_SEEN_CHALLENGES:
                return 503, b"challenge registry full"
        responses = []
        for idx in indices:
            if not store.has_leaf(fi, idx):
                return 404, b"leaf not held"
            try:
                proof = store.make_proof(fi, idx)
            except (ValueError, KeyError, IndexError, TypeError):
                return 409, b"proof unavailable"
            responses.append((idx, store.leaves[fi][idx], proof))
        digest = challenge_responses_digest(
            self.identity.peer_id, bytes.fromhex(aid_hex), fi, lo, hi,
            seed, nonce, responses)
        payload = challenge_signing_payload(
            self.identity.peer_id, bytes.fromhex(aid_hex), fi, lo, hi,
            seed, nonce, issued, expires, digest)
        signature = self.identity.sign(payload)
        with self._lock:
            if replay_key in self._seen_challenges:
                return 409, b"challenge replay refused"
            self._seen_challenges[replay_key] = expires
        return 200, encode_challenge_response(
            self.identity.peer_id, signature, responses)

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
                if parts[0] == "statement" and len(parts) == 2:
                    try:
                        envelope = node.statement_envelope(parts[1])
                    except KeyError:
                        return self._send(404, b"unknown artifact")
                    except ValueError:
                        return self._send(400, b"bad artifact id")
                    return self._send(200, envelope)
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

            def _read_body(self, cap):
                """Bounded strict Content-Length body read. Returns the
                body bytes, or None after sending the refusal."""
                declared = self.headers.get("Content-Length")
                if declared is None:
                    self.close_connection = True
                    self._send(411, b"content-length required")
                    return None
                if not declared.isdigit():
                    # Rejects negatives, signs, whitespace, junk.
                    self.close_connection = True
                    self._send(400, b"bad content-length")
                    return None
                length = int(declared)
                if length > cap:
                    # Refuse before reading a single body byte.
                    self.close_connection = True
                    self._send(413, b"body too large")
                    return None
                try:
                    body = self.rfile.read(length) if length else b""
                except OSError:
                    self._send(400, b"body read failed")
                    return None
                if len(body) != length:
                    self._send(400, b"truncated body")
                    return None
                return body

            def do_POST(self):
                parts = self.path.strip("/").split("/")
                if parts == ["announce"]:
                    body = self._read_body(MAX_ANNOUNCE_BYTES)
                    if body is None:
                        return
                    try:
                        msg = json.loads(body or b"{}")
                    except ValueError:
                        return self._send(400, b"bad json")
                    if not isinstance(msg, dict):
                        return self._send(400, b"announce must be an object")
                    node.receive_announce(msg,
                                          exclude=self.headers.get("X-Origin"))
                    return self._send(200, b"ok")
                if parts == ["challenge"]:
                    body = self._read_body(MAX_CHALLENGE_REQUEST_BYTES)
                    if body is None:
                        return
                    try:
                        req = json.loads(body or b"{}")
                    except ValueError:
                        return self._send(400, b"bad json")
                    status, out = node.answer_challenge(req)
                    return self._send(status, out)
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
