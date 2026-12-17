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
import ipaddress
import os
import re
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
# Anti-flood (v0.3 gate M3): per-key admission is diversity-aware. One
# observer-measured diversity component (observed /24, /64, ASN, or
# operator cluster) may hold at most this many records in one key
# bucket, and a full bucket UNCONDITIONALLY admits a newcomer by
# evicting the oldest record of its most-represented component
# (Go records.Store parity) — equal expiry, no hint, distinct hints,
# or max-expiry floods cannot refuse the honest 65th provider.
# Admission is newest-wins bounded by the caps below, never
# first-come-forever; a provider evicted by churn re-enters on its
# next republish the same way.
MAX_RECORDS_PER_COMPONENT_PER_KEY = 4
# Global caps (M3): total live (peer, artifact) records, distinct
# DHT buckets, and distinct artifacts are all hard-bounded (Go
# parity: 8192 idents / 65536 buckets), so a flood across many
# artifacts/keys cannot grow store memory without limit. A put that
# would exceed a global cap — after accounting for its own planned
# evictions/replacement — is refused atomically.
MAX_RECORDS_TOTAL = 8192
MAX_BUCKETS_TOTAL = 65536
MAX_ARTIFACTS_TOTAL = 8192
# Statement addr length cap in UTF-8 BYTES, matching Go
# (len(string) is bytes there): a 300-rune/600-byte addr must not
# build in Python and reject in Go (cross-impl divergence, LOW).
MAX_ADDR_BYTES = 512
# Seq tombstones (M3): after a record expires or is evicted, its
# (peer, artifact) seq is remembered only until the statement's own
# expiry, and the tombstone map is hard-capped (oldest-expiring
# evicted first) — no unbounded per-identity memory, and a peer may
# reset seq once its tombstone lapses.
MAX_SEQ_TOMBSTONES = 8192
# Chunk-response caps matching the Go node (MaxChunkLeaves, leaf <=
# LeafSize, frame cap MaxChunkLeaves*(LeafSize+64*32)+4096) plus the
# merkle proof-depth cap (M5).
MAX_PROOF_LENGTH = merkle.MAX_PROOF_LENGTH
MAX_STATEMENT_BYTES = 64 * 1024
MAX_CHUNK_LEAVES = 4         # SPEC §2.3 transfer unit: <=4 leaves/request
MAX_CHUNK_RESPONSE_BYTES = MAX_CHUNK_LEAVES * (merkle.LEAF_SIZE + 64 * 32) + 4096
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
# Canonical observed-address parsing (v0.3 gate H2).
#
# Diversity may only ever be derived from OBSERVER-measured data: the
# address a connection actually arrived from, an ASN lookup, an uptime
# cluster — never the self-reported addr list or payout in a statement
# (fabricated /24s and payout rotation are free). This parser turns one
# observer-supplied multiaddr / IP string into a canonical diversity
# key, or None if it carries no operator signal. It is strict and
# normalizing, so format variants of the same observed address cannot
# dodge linking:
#   * protocol names case-folded (/IP4/... == /ip4/...)
#   * IPv4 leading-zero octets normalized decimally (045 == 45)
#   * components in any order (/tcp/4001/ip4/... finds the ip4)
#   * IPv6 case/compression normalized; IPv4-mapped v6 folds to v4
#   * dns/dns4/dns6 components are validated but NEVER create a key:
#     a hostname is not an observer-measured connection address and
#     distinct subdomains are free (gate G1). Private-IP + DNS and
#     DNS-only hints therefore yield no key; a global IP + DNS keys
#     on the IP alone.
# A key is minted ONLY from a globally routable unicast IP
# (ip.is_global, IANA special-registry) outside every special-use
# range below — Python's is_global alone is NOT sufficient: it is
# True for ORCHIDv2, SRv6 SIDs, site-local, multicast, NAT64, and
# documentation 3fff::/20, and for v4 anycast special ranges, none
# of which an observer can measure as an ordinary public connection
# source, so distinct values there are fabrication, not diversity.
# Embedding prefixes (NAT64 64:ff9b::/96, 6to4 2002::/16, Teredo
# 2001::/32) are unwrapped: the embedded IPv4 must itself be
# globally routable, and the key is the embedded /24 — embedding a
# private/special address yields no key, and embedding variants of
# one /24 link. Local-use NAT64 64:ff9b:1::/48 carries no key: its
# embedded format depends on the configured prefix length, which
# the address alone does not state, so globality cannot be verified.
# Rejected as a hint (None): relay addrs (/p2p-circuit anywhere — the
# IP is the relay's), private/loopback/link-local/CGNAT/special-use
# addresses, DNS-only hints, unknown protocols, empty/missing
# components, whitespace, bad ports, zone ids, anything malformed.
# A rejected hint simply contributes no diversity key; it never
# creates one.
# --------------------------------------------------------------------------

# IANA special-use ranges that never mint a diversity key, on top of
# the is_global requirement (several are is_global=True in Python —
# anycast/ORCHID/SRv6/site-local/multicast/documentation — which is
# exactly why this list exists; gate G1).
_NON_OPERATOR_V4 = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8",                # "this host on this network"
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",   # RFC1918
    "100.64.0.0/10",            # CGNAT shared address space
    "127.0.0.0/8",              # loopback
    "169.254.0.0/16",           # link-local
    "192.0.0.0/24",             # IETF protocol assignments (incl.
                                # 192.0.0.9/.10 anycast, is_global)
    "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24",  # TEST-NET
    "192.12.109.0/24",          # AS112-v4 anycast
    "192.31.196.0/24",          # AS112 anycast
    "192.52.193.0/24",          # AMT anycast
    "192.88.99.0/24",           # deprecated 6to4 relay anycast
    "192.175.48.0/24",          # direct-delegation AS112 anycast
    "198.18.0.0/15",            # benchmarking (RFC 2544)
    "224.0.0.0/4",              # multicast (is_global=True!)
    "240.0.0.0/4",              # reserved, incl. 255.255.255.255
)]
_NON_OPERATOR_V6 = [ipaddress.ip_network(n) for n in (
    "::/128",                   # unspecified
    "::1/128",                  # loopback
    "::ffff:0:0/96",            # IPv4-translated (SIIT), not mapped
    "64:ff9b:1::/48",           # local-use NAT64: unverifiable embed
    "100::/64",                 # discard-only
    "2001:1::1/128", "2001:1::2/128",   # PCP / TURN anycast
    "2001:2::/48",              # benchmarking
    "2001:3::/32",              # AMT
    "2001:4:112::/48",          # AS112 anycast
    "2001:5::/32",              # EID space (LISP), not ordinary unicast
    "2001:10::/28",             # ORCHIDv1 (deprecated)
    "2001:20::/28",             # ORCHIDv2 (is_global=True!)
    "2001:db8::/32",            # documentation
    "2620:4f:8000::/48",        # direct-delegation AS112 anycast
    "3fff::/20",                # documentation (is_global=True!)
    "5f00::/16",                # SRv6 SIDs (is_global=True!)
    "fc00::/7",                 # unique-local
    "fe80::/10",                # link-local
    "fec0::/10",                # site-local, deprecated (is_global!)
    "ff00::/8",                 # multicast (is_global=True!)
)]
# Ordinary global unicast IPv6 lives in 2000::/3; anything outside
# it (and outside the embedding prefixes handled before this check)
# is special-use by construction and mints no key.
_GLOBAL_UNICAST_V6 = ipaddress.ip_network("2000::/3")
_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_SIXTOFOUR = ipaddress.ip_network("2002::/16")
_TEREDO = ipaddress.ip_network("2001::/32")
# NOTE: TEST-NET / documentation ranges are non-operator only as
# special space; test fixtures in this repo use 45.x for public
# addrs. 203.0.113.x etc. in statement addrs are self-reported and
# never parsed for diversity anyway.

_ADDR_VALUE_PROTOS = {"ip4", "ip6", "tcp", "udp", "dns", "dns4", "dns6",
                      "p2p", "ipfs", "sni", "certhash"}
_ADDR_FLAG_PROTOS = {"p2p-circuit", "quic", "quic-v1", "webtransport",
                     "ws", "wss", "tls", "noise", "yamux", "webrtc",
                     "webrtc-direct"}


def _parse_ipv4_strict_normalized(host):
    """Dotted-quad -> IPv4Address, normalizing leading zeros decimally.
    Rejects anything that is not exactly four decimal octets 0..255."""
    parts = host.split(".")
    if len(parts) != 4:
        return None
    octets = []
    for p in parts:
        if not p or len(p) > 3 or not p.isascii() or not p.isdigit():
            return None
        v = int(p, 10)          # 045 -> 45: variant cannot dodge linking
        if v > 255:
            return None
        octets.append(v)
    return ipaddress.IPv4Address(bytes(octets))


def _ipv4_diversity_key(ip):
    """("net4", /24) iff ip is globally routable unicast outside
    every special-use range; else None. is_global is necessary but
    not sufficient (multicast and anycast specials pass it)."""
    if not ip.is_global or ip.is_multicast or ip.is_reserved \
            or ip.is_loopback or ip.is_link_local or ip.is_private \
            or ip.is_unspecified:
        return None
    if any(ip in net for net in _NON_OPERATOR_V4):
        return None
    return ("net4", str(ipaddress.IPv4Network(
        (int(ip) & 0xFFFFFF00, 24))))


def _embedded_ipv4_key(ip):
    """Diversity key for an embedding-prefix address (NAT64 / 6to4 /
    Teredo), or None if not such an address. The embedded IPv4 is
    extracted and must itself be globally routable; the key is the
    embedded /24, so embedding a private/special address mints
    nothing and variants embedding one /24 link (gate G1)."""
    if ip in _NAT64_WELL_KNOWN:
        # 64:ff9b::/96: embedded IPv4 is the low 32 bits.
        return _ipv4_diversity_key(
            ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    if ip in _SIXTOFOUR:
        # 2002:<ipv4>::/48: embedded IPv4 is bits 16..48.
        return _ipv4_diversity_key(
            ipaddress.IPv4Address((int(ip) >> 80) & 0xFFFFFFFF))
    if ip in _TEREDO:
        # 2001:0000:<server v4>:...:<client v4 XOR ffffffff>. The
        # peer's external address is the client field; BOTH embedded
        # addresses must be globally routable (fail closed — a
        # private server or a private client mints nothing).
        server, client = ip.teredo
        if _ipv4_diversity_key(server) is None:
            return None
        return _ipv4_diversity_key(client)
    return None


def _ip_diversity_key(ip):
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped     # ::ffff:45.9.1.5 == 45.9.1.5
    if isinstance(ip, ipaddress.IPv4Address):
        return _ipv4_diversity_key(ip)
    if ip in _NAT64_WELL_KNOWN or ip in _SIXTOFOUR or ip in _TEREDO:
        return _embedded_ipv4_key(ip)
    if ip not in _GLOBAL_UNICAST_V6 or not ip.is_global \
            or ip.is_multicast or ip.is_reserved or ip.is_loopback \
            or ip.is_link_local or ip.is_private or ip.is_unspecified \
            or ip.is_site_local:
        return None
    if any(ip in net for net in _NON_OPERATOR_V6):
        return None
    return ("net6", str(ipaddress.IPv6Network(
        (int(ip) & (((1 << 64) - 1) << 64), 64))))


def canonical_observed_addr_key(addr):
    """Canonical diversity key for ONE observer-measured address, or
    None if it carries no operator signal / is malformed. Accepts a
    multiaddr string (components in any order) or a bare IP string.
    Strict: unknown protocols, missing values, empty components,
    whitespace, bad ports/hosts, relay addrs, and private space all
    yield None — a hint is normalized or rejected, never half-parsed."""
    if not isinstance(addr, str) or not addr \
            or len(addr.encode("utf-8", "surrogatepass")) > MAX_ADDR_BYTES:
        return None
    if addr != addr.strip() or any(c.isspace() for c in addr):
        return None
    if not addr.startswith("/"):
        # Bare IP as observed by the transport (no multiaddr wrapper).
        ip = _parse_ipv4_strict_normalized(addr)
        if ip is not None:
            return _ip_diversity_key(ip)
        if "%" in addr:
            return None
        try:
            return _ip_diversity_key(ipaddress.IPv6Address(addr))
        except ValueError:
            return None
    parts = addr.split("/")[1:]
    if not parts or any(p == "" for p in parts):
        return None
    components = []             # (proto_lower, value_or_None)
    i = 0
    while i < len(parts):
        proto = parts[i].lower()
        if proto in _ADDR_FLAG_PROTOS:
            components.append((proto, None))
            i += 1
        elif proto in _ADDR_VALUE_PROTOS:
            if i + 1 >= len(parts):
                return None
            components.append((proto, parts[i + 1]))
            i += 2
        else:
            return None         # unknown protocol: reject whole hint
    if any(p == "p2p-circuit" for p, _v in components):
        return None             # relay address: IP is the relay's
    # Validate every component; collect the IP signal only. DNS
    # components are validated for shape but never key (gate G1):
    # private-IP + DNS and DNS-only hints yield no key.
    ip_key = None
    seen_ip = 0
    for proto, value in components:
        if proto in ("tcp", "udp"):
            if not value.isascii() or not value.isdigit() \
                    or int(value, 10) > 65535:
                return None
        elif proto == "ip4":
            seen_ip += 1
            ip = _parse_ipv4_strict_normalized(value)
            if ip is None:
                return None
            if ip_key is None:
                ip_key = _ip_diversity_key(ip)
        elif proto == "ip6":
            seen_ip += 1
            if "%" in value:
                return None
            try:
                ip = ipaddress.IPv6Address(value)
            except ValueError:
                return None
            if ip_key is None:
                ip_key = _ip_diversity_key(ip)
        elif proto in ("dns", "dns4", "dns6"):
            host = value.lower().rstrip(".")
            if not host or len(host) > 253 or ".." in host \
                    or host.startswith((".", "-")) \
                    or not all(c.isascii() and (c.isalnum() or c in ".-")
                               for c in host):
                return None
        elif proto in ("p2p", "ipfs"):
            if not value or not all(c.isascii() and c.isalnum()
                                    for c in value):
                return None
        # other known value protos (ws/tls/quic-v1/...): value shape is
        # not diversity-bearing; presence alone is accepted.
    if seen_ip > 1:
        return None             # ambiguous: two IPs, no canonical owner
    return ip_key


# Bare-token allowlist (gate H4-1): the ONLY bare-string shape that
# may classify as an operator cluster / ASN id. fullmatch() anchors
# both ends (a bare "$" would let a trailing newline through).
_BARE_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def observer_hint_keys(hint):
    """Diversity keys from ONE observer-supplied hint. Hint shapes:
    a multiaddr/IP string (canonical_observed_addr_key), an operator
    cluster / ASN string, a dict {operator, asn, observed_addr}, an
    object with those attributes, or a list/tuple/set of hints.
    Self-reported statement fields are never passed here.

    Bare-string dispatch is an ALLOWLIST, not a denylist (gates
    H3-1/H4-1): only a bare token matching
    ^[A-Za-z0-9][A-Za-z0-9_-]*$ classifies as an operator cluster /
    ASN id (e.g. "one-operator", "AS64500"). EVERY other string —
    addr-shaped in any alphabet (ASCII or unicode dots/slashes/
    colons, fullwidth forms), whitespace/zero-width-only or
    whitespace anywhere, empty, backslash/middle-dot forms — routes
    to the strict canonical parser and yields its key or no key,
    fail-closed; it is never reclassified as an operator id,
    however malformed/private/DNS-only it is. Non-string scalars
    (bytes, int, ...) are not a documented hint shape and yield no
    key. An exotic operator id keeps the explicit escape hatch:
    the dict/object `operator` field. A single-label token such as
    "node1" is indistinguishable from an operator id and remains a
    caller assertion, like distinct operator/ASN strings generally.
    List/tuple/set hints dispatch each element the same way."""
    if hint is None:
        return set()
    if isinstance(hint, (list, tuple, set, frozenset)):
        keys = set()
        for h in hint:
            keys |= observer_hint_keys(h)
        return keys
    if isinstance(hint, dict):
        keys = set()
        # Explicit fields are the documented escape hatch for exotic
        # operator ids, but still string-typed: a bytes/int value is
        # not a hint shape and mints nothing (H4-1).
        if isinstance(hint.get("operator"), str) and hint["operator"]:
            keys.add(("operator", hint["operator"]))
        if isinstance(hint.get("asn"), str) and hint["asn"]:
            keys.add(("asn", hint["asn"].upper()))
        if hint.get("observed_addr"):
            key = canonical_observed_addr_key(hint["observed_addr"])
            if key is not None:
                keys.add(key)
        return keys
    if isinstance(hint, str):
        if _BARE_TOKEN_RE.fullmatch(hint):
            if hint.upper().startswith("AS") and hint[2:].isdigit():
                return {("asn", hint.upper())}
            return {("operator", hint)}
        # Not a bare token: canonical parser or nothing (H3-1/H4-1).
        key = canonical_observed_addr_key(hint)
        return {key} if key is not None else set()
    if hasattr(hint, "observed_addr") or hasattr(hint, "operator") \
            or hasattr(hint, "asn"):
        return observer_hint_keys({
            "operator": getattr(hint, "operator", None),
            "asn": getattr(hint, "asn", None),
            "observed_addr": getattr(hint, "observed_addr", None),
        })
    return set()                # non-string scalar: no key (H4-1)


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


def _addr_shape_ok(addr):
    """Multiaddr string shape: leading '/', length capped in UTF-8
    BYTES (MAX_ADDR_BYTES) exactly as Go's len(string) check, so a
    multibyte addr cannot build here and reject there (LOW).
    Surrogate code points are not encodable UTF-8: shape-invalid,
    so build/verify raise TransportError, never a raw
    UnicodeEncodeError out of the CBOR encoder (LOW)."""
    if not isinstance(addr, str) or not addr.startswith("/"):
        return False
    try:
        return len(addr.encode("utf-8")) <= MAX_ADDR_BYTES
    except UnicodeEncodeError:
        return False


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
            _addr_shape_ok(a) for a in addrs):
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
            or not all(_addr_shape_ok(a) for a in stmt["addrs"])):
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
    is fail-closed: unverifiable, expired, or stale-seq records are
    refused, never stored. Caps are local policy (SPEC §3.4).

    Anti-flood admission (M3, Go records.Store parity): per-key
    buckets are diversity-aware and NOT first-come-forever. The
    caller supplies an observer-measured hint for the connection the
    statement arrived on (observed addr / ASN / operator cluster —
    never the statement's self-reported addrs/payout). One diversity
    component may hold at most max_per_component_per_key records in a
    bucket, so 64 Sybils from one operator cannot fill a 64-record
    bucket. A FULL bucket unconditionally admits a newcomer (subject
    only to the per-component and global caps) by evicting the
    OLDEST-admitted record of its most-represented component —
    no-hint, distinct-hint, and max-expiry floods at equal expiry
    therefore cannot refuse the honest 65th provider, and attackers
    refreshing in place gain no tenure the newcomer cannot break.
    Records with no observer hint form singleton components. The
    trade, stated plainly: admission is newest-wins within the caps,
    so sustained churn can evict honest records — but never
    permanently, because the honest republish re-enters by the same
    eviction. Expired records are pruned on every put.

    Global caps (M3): live records (max_records), distinct buckets
    (max_buckets), and distinct artifacts (max_artifacts) are
    hard-bounded; a put that would exceed any of them after its own
    planned evictions/replacement is refused atomically (nothing
    stored, nobody evicted).

    Seq memory (M3): live records remember (seq, envelope hash). On
    expiry/eviction that becomes a tombstone expiring at the
    statement's own expiry; the tombstone map is hard-capped at
    max_tombstones (oldest-expiring dropped first). Memory is bounded
    and a peer may reset seq after its tombstone lapses."""

    def __init__(self, max_per_key=MAX_RECORDS_PER_KEY,
                 max_per_peer=MAX_RECORDS_PER_PEER,
                 max_per_component_per_key=MAX_RECORDS_PER_COMPONENT_PER_KEY,
                 max_tombstones=MAX_SEQ_TOMBSTONES,
                 max_records=MAX_RECORDS_TOTAL,
                 max_buckets=MAX_BUCKETS_TOTAL,
                 max_artifacts=MAX_ARTIFACTS_TOTAL):
        for name, v in (("max_per_key", max_per_key),
                        ("max_per_peer", max_per_peer),
                        ("max_per_component_per_key",
                         max_per_component_per_key),
                        ("max_tombstones", max_tombstones),
                        ("max_records", max_records),
                        ("max_buckets", max_buckets),
                        ("max_artifacts", max_artifacts)):
            if not isinstance(v, int) or isinstance(v, bool) or v < 1:
                raise TransportError(f"{name} must be a positive int")
        self.max_per_key = max_per_key
        self.max_per_peer = max_per_peer
        self.max_per_component_per_key = max_per_component_per_key
        self.max_tombstones = max_tombstones
        self.max_records = max_records
        self.max_buckets = max_buckets
        self.max_artifacts = max_artifacts
        self._by_key = {}        # dht key -> {(peer, artifact): stmt}
        self._peer_keys = {}     # peer -> set of dht keys it occupies
        self._seq = {}           # ident -> highest seq admitted (live)
        self._env_hash = {}      # ident -> sha256 of admitted envelope
        self._component = {}     # ident -> observer diversity component
        self._admitted = {}      # ident -> admission order (tenure)
        self._admission_counter = 0
        self._tombstones = {}    # ident -> (seq, tombstone_expires)

    # -- diversity components ------------------------------------------------

    @staticmethod
    def _component_of(ident, observer_hint):
        keys = observer_hint_keys(observer_hint)
        if not keys:
            return ("peer", ident[0])
        # One component per record: highest-priority observer key
        # (operator > asn > observed net), deterministic tie-break.
        priority = {"operator": 0, "asn": 1, "net4": 2, "net6": 2}
        return min(keys, key=lambda k: (priority.get(k[0], 4), k[0],
                                        repr(k[1])))

    def _bucket_component_sizes(self, bucket, exclude=None):
        sizes = {}
        for ident in bucket:
            if ident == exclude:
                continue
            comp = self._component.get(ident, ("peer", ident[0]))
            sizes[comp] = sizes.get(comp, 0) + 1
        return sizes

    def _pick_victim(self, bucket, newcomer):
        """Oldest-admitted record of the bucket's most-represented
        component (ties: earliest expiry, then peer/artifact bytes).
        The newcomer itself is never a victim."""
        sizes = self._bucket_component_sizes(bucket, exclude=newcomer)
        return min(
            (v for v in bucket if v != newcomer),
            key=lambda v: (
                -sizes.get(self._component.get(v, ("peer", v[0])), 0),
                self._admitted.get(v, 0),
                bucket[v]["expires"], v[0], v[1]))

    # -- admission -------------------------------------------------------------

    def put(self, envelope: bytes, now=None, observer_hint=None) -> dict:
        now = int(time.time()) if now is None else int(now)
        stmt = verify_provider_statement(envelope, now=now)
        self.prune_expired(now)
        ident = (stmt["peer"], stmt["artifact"])
        env_hash = hashlib.sha256(bytes(envelope)).digest()
        prev_seq = self._seq.get(ident)
        if prev_seq is not None and stmt["seq"] < prev_seq:
            raise TransportError("stale seq: newer statement already held")
        if prev_seq is not None and stmt["seq"] == prev_seq:
            # Equal-seq replay/equivocation (M2): admitted only if
            # byte-identical to what is already held (idempotent
            # re-put). A captured earlier equal-seq statement with
            # different ranges/payout must not roll the record back.
            if env_hash == self._env_hash.get(ident):
                self._touch(ident)   # republish refreshes tenure
                return stmt
            raise TransportError(
                "equal-seq statement conflicts with held statement")
        tomb = self._tombstones.get(ident)
        if tomb is not None and stmt["seq"] <= tomb[0]:
            raise TransportError(
                "seq at or below tombstone for expired/evicted record")
        # Count keys arithmetically before materializing any (H3).
        if statement_key_count(stmt) > self.max_per_peer:
            raise TransportError("per-peer record cap exceeded")
        keys = statement_keys(stmt)
        # Keys this peer occupies via OTHER artifacts still count
        # toward the per-peer cap; keys only this ident occupies are
        # being replaced.
        other_keys = set()
        for key in self._peer_keys.get(stmt["peer"], set()):
            if any(p == stmt["peer"] and a != stmt["artifact"]
                   for p, a in self._by_key.get(key, {})):
                other_keys.add(key)
        if len(other_keys | keys) > self.max_per_peer:
            raise TransportError("per-peer record cap exceeded")
        component = self._component_of(ident, observer_hint)
        # Plan admission per bucket first (atomic: refuse everywhere
        # or admit everywhere). Victims are evicted only if the whole
        # put is admitted.
        victims = set()
        for key in keys:
            bucket = self._by_key.get(key, {})
            if ident in bucket:
                continue
            sizes = self._bucket_component_sizes(bucket, exclude=ident)
            if sizes.get(component, 0) \
                    >= self.max_per_component_per_key:
                raise TransportError(
                    "per-component record cap exceeded for key bucket")
            if len(bucket) < self.max_per_key:
                continue
            # Full bucket: UNCONDITIONAL diversity-aware eviction
            # (M3). No freshness/diversity comparison against the
            # victim — equal-expiry, no-hint, distinct-hint, and
            # max-expiry floods all admit the honest newcomer.
            victims.add(self._pick_victim(bucket, ident))
        self._check_global_caps(ident, keys, victims)
        for victim in victims:
            if victim != ident:
                self._remove(victim, tombstone=True)
        # Admit: replace any older statement from this peer+artifact
        # under every key (including keys no longer claimed).
        self._remove(ident)
        self._tombstones.pop(ident, None)
        for key in keys:
            self._by_key.setdefault(key, {})[ident] = stmt
            self._peer_keys.setdefault(stmt["peer"], set()).add(key)
        self._seq[ident] = stmt["seq"]
        self._env_hash[ident] = env_hash
        self._component[ident] = component
        self._touch(ident)
        return stmt

    def _touch(self, ident):
        self._admission_counter += 1
        self._admitted[ident] = self._admission_counter

    def _check_global_caps(self, ident, keys, victims):
        """Projected live records / buckets / artifacts after this
        put (victims evicted, own old record replaced) must fit the
        global caps, else refuse before mutating anything."""
        live = set(self._seq)
        projected_records = len((live - victims) | {ident})
        if projected_records > self.max_records:
            raise TransportError("global record cap exceeded")
        projected_artifacts = len(
            {a for _p, a in (live - victims)} | {ident[1]})
        if projected_artifacts > self.max_artifacts:
            raise TransportError("global artifact cap exceeded")
        surviving_buckets = {
            key for key, bucket in self._by_key.items()
            if any(v not in victims and v != ident for v in bucket)}
        if len(surviving_buckets | keys) > self.max_buckets:
            raise TransportError("global bucket cap exceeded")

    def _remove(self, ident, tombstone=False):
        peer = ident[0]
        stmt = None
        for key in list(self._peer_keys.get(peer, set())):
            bucket = self._by_key.get(key, {})
            if ident in bucket:
                stmt = bucket.pop(ident)
                if not any(p == peer for p, _a in bucket):
                    self._peer_keys[peer].discard(key)
            if not bucket:
                self._by_key.pop(key, None)
        if not self._peer_keys.get(peer):
            self._peer_keys.pop(peer, None)
        seq = self._seq.pop(ident, None)
        self._env_hash.pop(ident, None)
        self._component.pop(ident, None)
        self._admitted.pop(ident, None)
        if tombstone and seq is not None and stmt is not None:
            self._tombstones[ident] = (seq, stmt["expires"])
            self._bound_tombstones()

    def _bound_tombstones(self):
        while len(self._tombstones) > self.max_tombstones:
            oldest = min(self._tombstones,
                         key=lambda i: (self._tombstones[i][1], i[0]))
            del self._tombstones[oldest]

    def prune_expired(self, now=None) -> int:
        """Drop expired live records (leaving bounded seq tombstones)
        and lapse expired tombstones. Returns live records pruned."""
        now = int(time.time()) if now is None else int(now)
        dead = {ident for bucket in self._by_key.values()
                for ident, stmt in bucket.items()
                if now >= stmt["expires"]}
        for ident in dead:
            self._remove(ident, tombstone=True)
        for ident in [i for i, (_s, exp) in self._tombstones.items()
                      if now >= exp]:
            del self._tombstones[ident]
        self._bound_tombstones()
        return len(dead)

    def providers_for_artifact(self, artifact_id: bytes, now=None):
        self.prune_expired(now)
        bucket = self._by_key.get(artifact_record_key(artifact_id), {})
        return list(bucket.values())

    def providers_for_leaf(self, artifact_id: bytes, file_index: int,
                           leaf_index: int, now=None):
        """Statements claiming the shard containing this leaf, filtered to
        those actually covering it. Claims, not proof — verify chunks."""
        self.prune_expired(now)
        key = range_record_key(artifact_id, file_index,
                               leaf_index // SHARD_LEAVES)
        bucket = self._by_key.get(key, {})
        return [stmt for stmt in bucket.values()
                if statement_covers(stmt, file_index, leaf_index)]

    def __len__(self):
        return len(self._seq)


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
    try:
        obj = cbor_det.decode(data)
    except ValueError as e:
        raise TransportError(f"malformed chunk request: {e}") from e
    if (not isinstance(obj, list) or len(obj) != 5
            or not isinstance(obj[0], bytes) or len(obj[0]) != 32
            or not all(isinstance(x, int) and not isinstance(x, bool)
                       and x >= 0 for x in obj[1:])
            or obj[1] >= MAX_FILES_PER_ARTIFACT
            or obj[2] > MAX_LEAVES_PER_FILE
            or not (1 <= obj[3] <= MAX_CHUNK_LEAVES) or obj[4] not in (0, 1)):
        raise TransportError("malformed chunk request")
    return obj[0], obj[1], obj[2], obj[3], bool(obj[4])


def _check_chunk_payload(leaves, proofs):
    """Caps matching the Go node (M5): <= MAX_CHUNK_LEAVES leaves, each
    <= LEAF_SIZE, each proof <= MAX_PROOF_LENGTH 32-byte hashes."""
    if len(leaves) != len(proofs) or len(leaves) > MAX_CHUNK_LEAVES:
        raise TransportError("chunk response leaf count out of bounds")
    if not all(isinstance(x, (bytes, bytearray))
               and len(x) <= merkle.LEAF_SIZE for x in leaves):
        raise TransportError("chunk response leaf too large")
    if not all(isinstance(p, (list, tuple))
               and len(p) <= MAX_PROOF_LENGTH
               and all(isinstance(h, (bytes, bytearray)) and len(h) == 32
                       for h in p) for p in proofs):
        raise TransportError("chunk response proof out of bounds")


def encode_chunk_response(status: int, leaves=(), proofs=()) -> bytes:
    if status not in (STATUS_OK, STATUS_NOT_HAVE, STATUS_BUSY,
                      STATUS_BAD_REQUEST):
        raise TransportError("unknown status")
    leaves, proofs = list(leaves), [list(p) for p in proofs]
    if status == STATUS_OK or leaves or proofs:
        _check_chunk_payload(leaves, proofs)
    return cbor_det.encode([status, leaves, proofs])


def decode_chunk_response(data: bytes):
    """Decode a chunk response with Go-matching caps (M5): total frame
    <= MAX_CHUNK_RESPONSE_BYTES, <= 4 leaves, leaf <= 256 KiB, proof
    <= 64 hashes. The old decoder accepted 100 leaves x 300,000 B x
    1,000-hash proofs; that is refused here before materializing
    anything beyond the (already length-capped) CBOR value."""
    if not isinstance(data, (bytes, bytearray)) \
            or len(data) > MAX_CHUNK_RESPONSE_BYTES:
        raise TransportError("chunk response too large")
    try:
        obj = cbor_det.decode(bytes(data))
    except ValueError as e:
        raise TransportError(f"malformed chunk response: {e}") from e
    if (not isinstance(obj, list) or len(obj) != 3
            or not isinstance(obj[0], int) or isinstance(obj[0], bool)
            or obj[0] not in (STATUS_OK, STATUS_NOT_HAVE, STATUS_BUSY,
                              STATUS_BAD_REQUEST)
            or not isinstance(obj[1], list) or not isinstance(obj[2], list)):
        raise TransportError("malformed chunk response")
    _check_chunk_payload(obj[1], obj[2])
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
