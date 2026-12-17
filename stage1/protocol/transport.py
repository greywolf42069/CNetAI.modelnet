"""Lane 3 transport primitives — peer identity, signed provider statements,
provider-record store (Kademlia keying), and wire codecs for the libp2p
protocol IDs specified in stage1/TRANSPORT.md.

HONEST LABEL: this is NOT a libp2p node. There is no socket code here, no
Noise handshake, no yamux, no DHT RPC, no NAT traversal. What this module
pins down — language-neutrally, so a go-libp2p / rust-libp2p node implements
byte-identical records — is the part that must not drift between
implementations:

  * Ed25519 peer identity with libp2p-compatible PeerId derivation
    (identity multihash of the protobuf-encoded public key, base58btc).
  * Signed provider statements (SPEC §5.2/§5.7 slice statements) in
    deterministic CBOR, domain-separated signatures.
  * Provider-record keying for the Kademlia DHT: per-artifact keys and
    per-range shard keys (artifactId + fileIndex + shardIndex), with a
    local record store enforcing expiry, sequence freshness, and
    per-key / per-peer caps (SPEC §3.4).
  * Request/response codecs for /modelnet/chunk/1.0.0 and friends, and a
    verify-before-store admission helper: bytes are stored only after the
    Merkle proof checks against the manifest root (SPEC §3.6 invariant,
    unchanged from the v0.1 HTTP stub in peer.py).

Why stdlib Python: py-libp2p is immature and this package is zero-dependency
by design; the production node language is still OPEN (SPEC §3.1, go-libp2p
most mature). Ed25519 below is a pure-Python RFC 8032 implementation using
hashlib SHA-512 — correct against the RFC test vectors, but NOT constant
time and NOT side-channel hardened. It is for prototyping record formats
and test vectors. A production node must use its libp2p stack's audited
Ed25519; signatures produced here verify there and vice versa.
"""

import hashlib
import os
import time

from . import cbor_det, merkle

# --------------------------------------------------------------------------
# Protocol IDs (TRANSPORT.md §3). Versioned strings; a v2 speaks alongside.
# --------------------------------------------------------------------------

PROTO_CHUNK = "/modelnet/chunk/1.0.0"        # leaf range request/response
PROTO_MANIFEST = "/modelnet/manifest/1.0.0"  # manifest fetch by artifactId
PROTO_HAVE = "/modelnet/have/1.0.0"          # signed have-summary exchange
PROTO_KAD = "/modelnet/kad/1.0.0"            # private Kademlia DHT (not IPFS)
# Stock libp2p protocols the node enables (implemented by the libp2p stack,
# not by this module): identify, ping, autonat, circuit relay v2, dcutr.
PROTO_IDENTIFY = "/ipfs/id/1.0.0"
PROTO_PING = "/ipfs/ping/1.0.0"
PROTO_AUTONAT = "/libp2p/autonat/1.0.0"
PROTO_RELAY_HOP = "/libp2p/circuit/relay/0.2.0/hop"
PROTO_RELAY_STOP = "/libp2p/circuit/relay/0.2.0/stop"
PROTO_DCUTR = "/libp2p/dcutr"

# Gossipsub topics (SPEC §3.3, unchanged).
TOPIC_MANIFEST_ANNOUNCE = "/modelnet/1/manifest-announce"
TOPIC_JOBS = "/modelnet/1/jobs"
TOPIC_HAVE = "/modelnet/1/have"
TOPIC_EPOCH = "/modelnet/1/epoch"
TOPIC_CHALLENGES = "/modelnet/1/challenges"

# Provider-record parameters (PROPOSED in TRANSPORT.md §4; local policy
# caps are not consensus — nodes may be stricter).
SHARD_LEAVES = 4096          # 4096 x 256 KiB = 1 GiB range-record shard
RECORD_TTL_SECONDS = 24 * 3600
MAX_RANGES_PER_STATEMENT = 1024
MAX_ADDRS_PER_STATEMENT = 16
MAX_RECORDS_PER_KEY = 64
MAX_RECORDS_PER_PEER = 512
MAX_STATEMENT_BYTES = 64 * 1024
MAX_CHUNK_LEAVES = 4         # SPEC §2.3 transfer unit: <=4 leaves/request
# Range bounds (v0.3 gate H3), mirroring the manifest caps
# (manifest.MAX_FILES / MAX_FILE_SIZE at 256 KiB leaves): a statement
# range must name a file that could exist and leaves that could exist,
# so key derivation is bounded arithmetic, never an attacker-sized
# materialization. fileIndex < 4096, hi <= 2^22 leaves (1 TiB file).
MAX_FILES_PER_ARTIFACT = 4096
MAX_LEAVES_PER_FILE = (1 << 40) // merkle.LEAF_SIZE   # 2^22

_STMT_DOMAIN = b"modelnet/1/provider-statement\x00"
_HAVE_DOMAIN = b"modelnet/1/have-summary\x00"


class TransportError(ValueError):
    pass


# --------------------------------------------------------------------------
# Ed25519 (RFC 8032), pure Python. Extended twisted-Edwards coordinates so
# scalar multiplication needs no per-addition modular inversion.
# NOT constant-time. Prototype / test-vector use only (see module docstring).
# --------------------------------------------------------------------------

_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _xrecover(y):
    xx = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = (x * _I) % _P
    if (x * x - xx) % _P != 0:
        raise TransportError("point not on curve")
    if x % 2 != 0:
        x = _P - x
    return x


_BY = (4 * pow(5, _P - 2, _P)) % _P
_BX = _xrecover(_BY)
# Extended coordinates (X, Y, Z, T) with x=X/Z, y=Y/Z, T=XY/Z.
_B = (_BX, _BY, 1, (_BX * _BY) % _P)
_IDENTITY = (0, 1, 1, 0)


def _ed_add(Pt, Qt):
    # add-2008-hwcd for a = -1 twisted Edwards.
    x1, y1, z1, t1 = Pt
    x2, y2, z2, t2 = Qt
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (2 * _D * t1 * t2) % _P
    d = (2 * z1 * z2) % _P
    e, f, g, h = (b - a) % _P, (d - c) % _P, (d + c) % _P, (b + a) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _scalarmult(Pt, e):
    q = _IDENTITY
    while e > 0:
        if e & 1:
            q = _ed_add(q, Pt)
        Pt = _ed_add(Pt, Pt)
        e >>= 1
    return q


def _encode_point(Pt):
    x, y, z, _t = Pt
    zi = pow(z, _P - 2, _P)
    ax, ay = (x * zi) % _P, (y * zi) % _P
    bits = [(ay >> i) & 1 for i in range(255)] + [ax & 1]
    return bytes(sum(bits[i * 8 + j] << j for j in range(8))
                 for i in range(32))


def _decode_point(s):
    if len(s) != 32:
        raise TransportError("encoded point must be 32 bytes")
    y = int.from_bytes(s, "little") & ((1 << 255) - 1)
    sign = s[31] >> 7
    if y >= _P:
        raise TransportError("non-canonical y coordinate")
    x = _xrecover(y)  # returns the even-x root
    if (x & 1) != sign:
        x = _P - x
    return (x, y, 1, (x * y) % _P)


def _hint(m):
    return int.from_bytes(hashlib.sha512(m).digest(), "little")


def _clamp(h32):
    a = int.from_bytes(h32, "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a


def ed25519_public_key(seed: bytes) -> bytes:
    if len(seed) != 32:
        raise TransportError("Ed25519 seed must be 32 bytes")
    a = _clamp(hashlib.sha512(seed).digest()[:32])
    return _encode_point(_scalarmult(_B, a))


def ed25519_sign(seed: bytes, msg: bytes) -> bytes:
    if len(seed) != 32:
        raise TransportError("Ed25519 seed must be 32 bytes")
    h = hashlib.sha512(seed).digest()
    a = _clamp(h[:32])
    pub = _encode_point(_scalarmult(_B, a))
    r = _hint(h[32:] + msg) % _L
    r_enc = _encode_point(_scalarmult(_B, r))
    k = _hint(r_enc + pub + msg) % _L
    s = (r + k * a) % _L
    return r_enc + s.to_bytes(32, "little")


def ed25519_verify(pub: bytes, msg: bytes, sig: bytes) -> bool:
    """Strict-ish verification: canonical point encodings, S < L, and the
    cofactorless equation [S]B = R + [k]A. Returns False, never raises, on
    malformed input (fail-closed for record admission)."""
    try:
        if len(pub) != 32 or len(sig) != 64:
            return False
        r_enc, s = sig[:32], int.from_bytes(sig[32:], "little")
        if s >= _L:
            return False
        a_pt = _decode_point(pub)
        r_pt = _decode_point(r_enc)
        # Reject small-order public keys / R (identity and friends): a
        # small-order A makes the equation forgeable. [8]P == identity
        # with P != identity means order dividing 8.
        for pt in (a_pt, r_pt):
            if _encode_point(_scalarmult(pt, 8)) == _encode_point(_IDENTITY):
                return False
        k = _hint(r_enc + pub + msg) % _L
        lhs = _scalarmult(_B, s)
        rhs = _ed_add(r_pt, _scalarmult(a_pt, k))
        return _encode_point(lhs) == _encode_point(rhs)
    except (TransportError, ValueError, OverflowError):
        return False


# --------------------------------------------------------------------------
# Peer identity: libp2p PeerId for an Ed25519 key.
# PeerId = identity multihash (0x00 || varint(len) || protobuf pubkey),
# protobuf = field 1 varint KeyType=1 (Ed25519), field 2 bytes pubkey.
# Because the protobuf is 36 bytes (<= 42), libp2p inlines it as an
# identity multihash instead of hashing. Rendered base58btc ("12D3KooW...").
# --------------------------------------------------------------------------

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58encode(data: bytes) -> str:
    n = int.from_bytes(data, "big")
    out = ""
    while n > 0:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    pad = len(data) - len(data.lstrip(b"\x00"))
    return "1" * pad + out


def b58decode(text: str) -> bytes:
    n = 0
    for ch in text:
        if ch not in _B58:
            raise TransportError("invalid base58 character")
        n = n * 58 + _B58.index(ch)
    pad = len(text) - len(text.lstrip("1"))
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\x00" * pad + body


def peer_id_bytes(pubkey: bytes) -> bytes:
    if len(pubkey) != 32:
        raise TransportError("Ed25519 public key must be 32 bytes")
    proto = b"\x08\x01\x12\x20" + pubkey     # field1 varint 1, field2 len 32
    return b"\x00" + bytes([len(proto)]) + proto


def pubkey_from_peer_id(peer_id: bytes) -> bytes:
    if (len(peer_id) != 38 or peer_id[0] != 0x00 or peer_id[1] != 36
            or peer_id[2:6] != b"\x08\x01\x12\x20"):
        raise TransportError("not an inlined Ed25519 libp2p PeerId")
    return peer_id[6:]


class PeerIdentity:
    """A node's Ed25519 identity. The seed is the private key material —
    a production node stores it in its keystore, never in records."""

    def __init__(self, seed: bytes):
        if len(seed) != 32:
            raise TransportError("identity seed must be 32 bytes")
        self._seed = seed
        self.pubkey = ed25519_public_key(seed)
        self.peer_id = peer_id_bytes(self.pubkey)

    @classmethod
    def generate(cls):
        return cls(os.urandom(32))

    @property
    def peer_id_b58(self) -> str:
        return b58encode(self.peer_id)

    def sign(self, msg: bytes) -> bytes:
        return ed25519_sign(self._seed, msg)


# --------------------------------------------------------------------------
# Signed provider statements (SPEC §5.2 provider statement + §5.7 slice
# statement, one record). Canonical form: deterministic CBOR map.
#
#   {
#     "v": 1,                       # record version
#     "peer": bytes,                # libp2p PeerId (multihash bytes)
#     "pub": bytes32,               # Ed25519 pubkey; must derive "peer"
#     "payout": bytes20 | b"",      # ETH payout address claim, may be empty
#     "artifact": bytes32,          # artifactId
#     "ranges": [[file, lo, hi]],   # leaf ranges [lo, hi), sorted, disjoint
#     "addrs": [text],              # multiaddrs incl. relay addrs, hints
#     "issued": uint, "expires": uint,   # unix seconds
#     "seq": uint,                  # per (peer, artifact) monotonic
#   }
# Envelope: CBOR [1, statementBytes, signature] where signature is Ed25519
# over domain || statementBytes. statementBytes is signed as-is; verifiers
# never re-encode (re-encoding is how canonicalization bugs get in).
# --------------------------------------------------------------------------

def _norm_ranges(ranges):
    out = []
    for r in ranges:
        if (not isinstance(r, (list, tuple)) or len(r) != 3
                or not all(isinstance(x, int) and not isinstance(x, bool)
                           and x >= 0 for x in r)):
            raise TransportError("range must be [fileIndex, lo, hi] uints")
        fi, lo, hi = r
        if hi <= lo:
            raise TransportError("range hi must exceed lo")
        if fi >= MAX_FILES_PER_ARTIFACT:
            raise TransportError("range fileIndex out of bounds")
        if hi > MAX_LEAVES_PER_FILE:
            raise TransportError("range hi out of bounds")
        out.append([fi, lo, hi])
    out.sort()
    for prev, cur in zip(out, out[1:]):
        if prev[0] == cur[0] and cur[1] < prev[2]:
            raise TransportError("ranges overlap")
    if len(out) > MAX_RANGES_PER_STATEMENT:
        raise TransportError("too many ranges")
    return out


def build_provider_statement(identity: PeerIdentity, artifact_id: bytes,
                             ranges, addrs=(), payout=b"", seq=0,
                             ttl=RECORD_TTL_SECONDS, now=None) -> bytes:
    """Returns the signed envelope bytes, ready to publish to the DHT /
    gossip. Raises TransportError on malformed inputs (fail-closed)."""
    if len(artifact_id) != 32:
        raise TransportError("artifactId must be 32 bytes")
    if payout and len(payout) != 20:
        raise TransportError("payout must be a 20-byte ETH address or empty")
    addrs = list(addrs)
    if len(addrs) > MAX_ADDRS_PER_STATEMENT or not all(
            isinstance(a, str) and a.startswith("/") and len(a) <= 512
            for a in addrs):
        raise TransportError("addrs must be <=16 multiaddr strings")
    now = int(time.time()) if now is None else int(now)
    if ttl <= 0 or ttl > RECORD_TTL_SECONDS:
        raise TransportError("ttl out of bounds")
    stmt = {
        "v": 1,
        "peer": identity.peer_id,
        "pub": identity.pubkey,
        "payout": bytes(payout),
        "artifact": bytes(artifact_id),
        "ranges": _norm_ranges(ranges),
        "addrs": addrs,
        "issued": now,
        "expires": now + ttl,
        "seq": int(seq),
    }
    stmt_bytes = cbor_det.encode(stmt)
    sig = identity.sign(_STMT_DOMAIN + stmt_bytes)
    envelope = cbor_det.encode([1, stmt_bytes, sig])
    if len(envelope) > MAX_STATEMENT_BYTES:
        raise TransportError("statement too large")
    return envelope


def verify_provider_statement(envelope: bytes, now=None) -> dict:
    """Verify signature, peer/pubkey binding, schema, and expiry.
    Returns the statement dict; raises TransportError on any failure.
    A statement proves only that this peer *claims* these ranges until
    expiry — possession is proven by challenges (SPEC §5.3), never by
    this record."""
    if len(envelope) > MAX_STATEMENT_BYTES:
        raise TransportError("statement too large")
    try:
        obj = cbor_det.decode(envelope)
    except ValueError as e:
        raise TransportError(f"malformed envelope: {e}") from e
    if (not isinstance(obj, list) or len(obj) != 3 or obj[0] != 1
            or not isinstance(obj[1], bytes) or not isinstance(obj[2], bytes)):
        raise TransportError("malformed envelope")
    stmt_bytes, sig = obj[1], obj[2]
    try:
        stmt = cbor_det.decode(stmt_bytes)
    except ValueError as e:
        raise TransportError(f"malformed statement: {e}") from e
    if not isinstance(stmt, dict) or set(stmt) != {
            "v", "peer", "pub", "payout", "artifact", "ranges", "addrs",
            "issued", "expires", "seq"}:
        raise TransportError("statement schema mismatch")
    if stmt["v"] != 1:
        raise TransportError("unknown statement version")
    if not (isinstance(stmt["pub"], bytes) and len(stmt["pub"]) == 32):
        raise TransportError("bad pubkey")
    if stmt["peer"] != peer_id_bytes(stmt["pub"]):
        raise TransportError("peer id does not derive from pubkey")
    if not (isinstance(stmt["artifact"], bytes)
            and len(stmt["artifact"]) == 32):
        raise TransportError("bad artifactId")
    if not (isinstance(stmt["payout"], bytes)
            and len(stmt["payout"]) in (0, 20)):
        raise TransportError("bad payout")
    stmt["ranges"] = _norm_ranges(stmt["ranges"])
    if (not isinstance(stmt["addrs"], list)
            or len(stmt["addrs"]) > MAX_ADDRS_PER_STATEMENT
            or not all(isinstance(a, str) and a.startswith("/")
                       and len(a) <= 512 for a in stmt["addrs"])):
        raise TransportError("bad addrs")
    for k in ("issued", "expires", "seq"):
        if not isinstance(stmt[k], int) or isinstance(stmt[k], bool) \
                or stmt[k] < 0:
            raise TransportError(f"bad {k}")
    if stmt["expires"] <= stmt["issued"] or \
            stmt["expires"] - stmt["issued"] > RECORD_TTL_SECONDS:
        raise TransportError("expiry window out of bounds")
    now = int(time.time()) if now is None else int(now)
    if now >= stmt["expires"]:
        raise TransportError("statement expired")
    if stmt["issued"] > now + 3600:   # tolerate modest clock skew only
        raise TransportError("statement issued in the future")
    if not ed25519_verify(stmt["pub"], _STMT_DOMAIN + stmt_bytes, sig):
        raise TransportError("bad signature")
    return stmt


def statement_covers(stmt: dict, file_index: int, leaf_index: int) -> bool:
    return any(fi == file_index and lo <= leaf_index < hi
               for fi, lo, hi in stmt["ranges"])


# --------------------------------------------------------------------------
# Kademlia provider-record keying (SPEC §3.4, TRANSPORT.md §4).
# DHT key = SHA-256(domain || key-material). Two record families:
#   per-artifact: domain "modelnet/1/provider/artifact" || artifactId
#   per-range:    domain "modelnet/1/provider/range"    || artifactId
#                 || fileIndex u32be || shardIndex u32be
# where shardIndex = leafIndex // SHARD_LEAVES (1 GiB shards). A statement
# is stored under its artifact key and under every shard key its ranges
# overlap, so a fetcher who needs leaf i does one DHT lookup, not a scan.
# --------------------------------------------------------------------------

def artifact_record_key(artifact_id: bytes) -> bytes:
    return hashlib.sha256(
        b"modelnet/1/provider/artifact" + artifact_id).digest()


def range_record_key(artifact_id: bytes, file_index: int,
                     shard_index: int) -> bytes:
    if not (isinstance(file_index, int) and not isinstance(file_index, bool)
            and 0 <= file_index < MAX_FILES_PER_ARTIFACT):
        raise TransportError("fileIndex out of bounds")
    max_shard = MAX_LEAVES_PER_FILE // SHARD_LEAVES
    if not (isinstance(shard_index, int)
            and not isinstance(shard_index, bool)
            and 0 <= shard_index < max_shard):
        raise TransportError("shardIndex out of bounds")
    return hashlib.sha256(
        b"modelnet/1/provider/range" + artifact_id
        + file_index.to_bytes(4, "big")
        + shard_index.to_bytes(4, "big")).digest()


def statement_key_count(stmt: dict) -> int:
    """How many DHT keys statement_keys() would materialize, computed
    arithmetically (merged shard intervals per file) WITHOUT building
    any key. Admission checks this against the per-peer cap first, so a
    statement spanning many shards is refused by counting, not by
    allocating (H3)."""
    intervals = {}    # file_index -> [(first_shard, last_shard)]
    for fi, lo, hi in stmt["ranges"]:
        intervals.setdefault(fi, []).append(
            (lo // SHARD_LEAVES, (hi - 1) // SHARD_LEAVES))
    count = 1         # the artifact key
    for spans in intervals.values():
        spans.sort()
        cur_lo, cur_hi = spans[0]
        for lo, hi in spans[1:]:
            if lo <= cur_hi + 1:
                cur_hi = max(cur_hi, hi)
            else:
                count += cur_hi - cur_lo + 1
                cur_lo, cur_hi = lo, hi
        count += cur_hi - cur_lo + 1
    return count


def statement_keys(stmt: dict):
    """All DHT keys a statement is published under. Refuses (rather
    than materializing) a statement whose key count exceeds the
    per-peer record cap — such a statement can never be admitted to a
    record store or published to the DHT (H3)."""
    if statement_key_count(stmt) > MAX_RECORDS_PER_PEER:
        raise TransportError("statement spans too many record keys")
    keys = {artifact_record_key(stmt["artifact"])}
    for fi, lo, hi in stmt["ranges"]:
        for shard in range(lo // SHARD_LEAVES, (hi - 1) // SHARD_LEAVES + 1):
            keys.add(range_record_key(stmt["artifact"], fi, shard))
    return keys


class ProviderRecordStore:
    """Local view of provider records — what a DHT node stores for the keys
    it is responsible for, and what a client caches from lookups. Admission
    is fail-closed: unverifiable, expired, stale-seq, or over-cap records
    are refused, never stored. Caps are local policy (SPEC §3.4): a peer
    flooding records gets its own records evicted/refused."""

    def __init__(self, max_per_key=MAX_RECORDS_PER_KEY,
                 max_per_peer=MAX_RECORDS_PER_PEER):
        self.max_per_key = max_per_key
        self.max_per_peer = max_per_peer
        self._by_key = {}        # dht key -> {(peer, artifact): (stmt, env)}
        self._peer_keys = {}     # peer -> set of dht keys it occupies
        self._seq = {}           # (peer, artifact) -> highest seq admitted
        self._envelopes = {}     # (peer, artifact) -> admitted envelope

    def put(self, envelope: bytes, now=None) -> dict:
        stmt = verify_provider_statement(envelope, now=now)
        ident = (stmt["peer"], stmt["artifact"])
        prev_seq = self._seq.get(ident)
        if prev_seq is not None and stmt["seq"] < prev_seq:
            raise TransportError("stale seq: newer statement already held")
        if prev_seq is not None and stmt["seq"] == prev_seq:
            # Equal-seq replay/equivocation (M2): admitted only if
            # byte-identical to what is already held (idempotent
            # re-put). A captured earlier equal-seq statement with
            # different ranges/payout must not roll the record back.
            if bytes(envelope) == self._envelopes.get(ident):
                return stmt
            raise TransportError(
                "equal-seq statement conflicts with held statement")
        # Count keys arithmetically before materializing any (H3).
        if statement_key_count(stmt) > self.max_per_peer:
            raise TransportError("per-peer record cap exceeded")
        keys = statement_keys(stmt)
        new_keys = keys - self._peer_keys.get(stmt["peer"], set())
        if len(self._peer_keys.get(stmt["peer"], set())) + len(new_keys) \
                > self.max_per_peer:
            raise TransportError("per-peer record cap exceeded")
        for key in keys:
            bucket = self._by_key.get(key, {})
            if ident not in bucket and len(bucket) >= self.max_per_key:
                raise TransportError("per-key record cap exceeded")
        # Admit: replace any older statement from this peer+artifact under
        # every key (including keys the new statement no longer claims).
        self._remove(ident)
        for key in keys:
            self._by_key.setdefault(key, {})[ident] = (stmt, envelope)
            self._peer_keys.setdefault(stmt["peer"], set()).add(key)
        self._seq[ident] = stmt["seq"]
        self._envelopes[ident] = bytes(envelope)
        return stmt

    def _remove(self, ident):
        peer = ident[0]
        for key in list(self._peer_keys.get(peer, set())):
            bucket = self._by_key.get(key, {})
            if ident in bucket:
                del bucket[ident]
                if not any(p == peer for p, _a in bucket):
                    self._peer_keys[peer].discard(key)
            if not bucket:
                self._by_key.pop(key, None)

    def prune_expired(self, now=None) -> int:
        now = int(time.time()) if now is None else int(now)
        dead = {ident for bucket in self._by_key.values()
                for ident, (stmt, _e) in bucket.items()
                if now >= stmt["expires"]}
        for ident in dead:
            self._remove(ident)
        return len(dead)

    def providers_for_artifact(self, artifact_id: bytes, now=None):
        self.prune_expired(now)
        bucket = self._by_key.get(artifact_record_key(artifact_id), {})
        return [stmt for stmt, _e in bucket.values()]

    def providers_for_leaf(self, artifact_id: bytes, file_index: int,
                           leaf_index: int, now=None):
        """Statements claiming the shard containing this leaf, filtered to
        those actually covering it. Claims, not proof — verify chunks."""
        self.prune_expired(now)
        key = range_record_key(artifact_id, file_index,
                               leaf_index // SHARD_LEAVES)
        bucket = self._by_key.get(key, {})
        return [stmt for stmt, _e in bucket.values()
                if statement_covers(stmt, file_index, leaf_index)]

    def __len__(self):
        return len({ident for bucket in self._by_key.values()
                    for ident in bucket})


# --------------------------------------------------------------------------
# Kademlia routing helpers (keyspace math only; RPC is the libp2p stack's).
# Node ID in the DHT keyspace = SHA-256(PeerId), per libp2p kad-dht.
# --------------------------------------------------------------------------

def dht_node_id(peer_id: bytes) -> bytes:
    return hashlib.sha256(peer_id).digest()


def xor_distance(a: bytes, b: bytes) -> int:
    return int.from_bytes(a, "big") ^ int.from_bytes(b, "big")


def closest_peers(key: bytes, peer_ids, k=20):
    """The k peer IDs whose DHT node IDs are closest (XOR) to key —
    the set a record is published to / a lookup converges on."""
    return sorted(peer_ids,
                  key=lambda p: xor_distance(dht_node_id(p), key))[:k]


# --------------------------------------------------------------------------
# Wire codecs for the application protocols. All deterministic CBOR, all
# length-prefixed by the libp2p stream framing (varint) in a real node;
# here the codec is the payload only. Status codes are first-class:
# NOT_HAVE and BUSY are honest answers, not errors (SPEC §3.6).
# --------------------------------------------------------------------------

STATUS_OK = 0
STATUS_NOT_HAVE = 1
STATUS_BUSY = 2
STATUS_BAD_REQUEST = 3


def encode_chunk_request(artifact_id: bytes, file_index: int,
                         leaf_start: int, leaf_count: int = 1,
                         want_proof: bool = True) -> bytes:
    if len(artifact_id) != 32:
        raise TransportError("artifactId must be 32 bytes")
    if not (1 <= leaf_count <= MAX_CHUNK_LEAVES):
        raise TransportError("leaf_count must be 1..4 (SPEC §2.3)")
    if file_index < 0 or leaf_start < 0:
        raise TransportError("negative index")
    return cbor_det.encode([artifact_id, file_index, leaf_start,
                            leaf_count, 1 if want_proof else 0])


def decode_chunk_request(data: bytes):
    obj = cbor_det.decode(data)
    if (not isinstance(obj, list) or len(obj) != 5
            or not isinstance(obj[0], bytes) or len(obj[0]) != 32
            or not all(isinstance(x, int) and x >= 0 for x in obj[1:])
            or not (1 <= obj[3] <= MAX_CHUNK_LEAVES) or obj[4] not in (0, 1)):
        raise TransportError("malformed chunk request")
    return obj[0], obj[1], obj[2], obj[3], bool(obj[4])


def encode_chunk_response(status: int, leaves=(), proofs=()) -> bytes:
    if status not in (STATUS_OK, STATUS_NOT_HAVE, STATUS_BUSY,
                      STATUS_BAD_REQUEST):
        raise TransportError("unknown status")
    if status == STATUS_OK and len(leaves) != len(proofs):
        raise TransportError("leaves/proofs length mismatch")
    return cbor_det.encode([status, list(leaves),
                            [list(p) for p in proofs]])


def decode_chunk_response(data: bytes):
    obj = cbor_det.decode(data)
    if (not isinstance(obj, list) or len(obj) != 3
            or obj[0] not in (STATUS_OK, STATUS_NOT_HAVE, STATUS_BUSY,
                              STATUS_BAD_REQUEST)
            or not isinstance(obj[1], list) or not isinstance(obj[2], list)
            or len(obj[1]) != len(obj[2])
            or not all(isinstance(x, bytes) for x in obj[1])
            or not all(isinstance(p, list)
                       and all(isinstance(h, bytes) and len(h) == 32
                               for h in p) for p in obj[2])):
        raise TransportError("malformed chunk response")
    return obj[0], obj[1], obj[2]


def admit_chunk(store, file_index: int, leaf_index: int, leaf: bytes,
                proof) -> bool:
    """Verify-before-store, the invariant every transport must preserve
    (SPEC §3.6): a leaf enters the slice store only if its Merkle proof
    verifies against the manifest root the store holds for that file.
    Returns False (stores nothing) on any verification failure."""
    return store.store_leaf(file_index, leaf_index, leaf, proof)


def verify_chunk(root: bytes, leaf_count: int, leaf_index: int,
                 leaf: bytes, proof) -> bool:
    return merkle.verify_proof(root, leaf, leaf_index, proof, leaf_count)


def encode_manifest_request(artifact_id: bytes) -> bytes:
    if len(artifact_id) != 32:
        raise TransportError("artifactId must be 32 bytes")
    return cbor_det.encode([artifact_id])


def encode_manifest_response(status: int, manifest_bytes: bytes = b"") -> bytes:
    """Receiver MUST check SHA-256(manifest_bytes) == requested artifactId
    before use (SPEC §2.6) — the hash is the truth, the source is a hint."""
    return cbor_det.encode([status, manifest_bytes])


def decode_manifest_response(data: bytes, expected_artifact_id: bytes):
    obj = cbor_det.decode(data)
    if (not isinstance(obj, list) or len(obj) != 2
            or obj[0] not in (STATUS_OK, STATUS_NOT_HAVE, STATUS_BUSY)
            or not isinstance(obj[1], bytes)):
        raise TransportError("malformed manifest response")
    if obj[0] == STATUS_OK and \
            hashlib.sha256(obj[1]).digest() != expected_artifact_id:
        raise TransportError("manifest bytes do not hash to artifactId")
    return obj[0], obj[1]
