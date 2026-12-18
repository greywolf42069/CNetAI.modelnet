"""Lane 4 census + repair prototype — per-chunk replica counting,
Sybil-discounted (diversity-weighted) census, under-replication detection,
rendezvous-hash slice suggestion, and repair jobs priced by an ascending
procurement clock (SPEC §5.1/§5.5/§5.7, PROTOCOL_ROADMAP Lane 4).

HONEST LABEL: this is the sensor/actuator *arithmetic*, not a live network
service. There is no gossip, no DHT lookup, no job announcement, no escrow,
no bond, and no payment here. Inputs are provider statements as produced
and verified by transport.py (signed claims — a statement proves a peer
*claims* ranges, never that it holds bytes; possession is §5.3 challenges,
payment is Lane 5). Everything in this module is a pure function of its
inputs so any node deriving a census from the same statement set gets the
same answer, and so the whole lane is testable against ground truth in a
controlled swarm before a single real peer exists.

CUSTODY EVIDENCE (v0.3 gate H2, fixed): diversity comes ONLY from
observer-measured hints (observed connection address / ASN / operator
cluster, supplied by the observer — transport.canonical_observed_addr_key
normalizes or rejects format variants). Self-reported statement addrs
and payout addresses NEVER create diversity: fabricated distinct /24s
and payout rotation are free, so they count for nothing here. The
arithmetic counts (raw / effective / rarity) remain arithmetic over
claims + observer hints. The custody predicate is stricter in both
halves: a holder counts toward in_custody() ONLY with (a) a real
observer diversity key — no hint, a private-IP hint, or a relay hint
produce no key and count for NOTHING (absence of diversity evidence
is not perfect diversity) — and (b) a fresh HOLDER-BOUND possession
transcript (v0.6 audit H1): the holder's own Ed25519 signature,
under the key its PeerId derives from, over (peer, artifact, file,
range, seed, challenger nonce, short issue window, responses
digest), with verified_at inside that signed window — PLUS either
the sampled leaf+proof responses themselves, re-verified here
against the file root with responses_digest recomputed over them,
or a challenger attestation signed by a key on the caller's
trusted_challengers allowlist. Knowing the epoch seed and the
public leaves is NOT enough to forge custody for a peer that was
never challenged: without the holder's key there is no transcript.
A transcript minted with an arbitrary responses_digest and no
challenge ever run fails. Seven empty or fabricated identities
fail it. arithmetic_in_custody()
is the old claims-only predicate, kept under an honest name for
simulation/repair sizing; it is NOT custody evidence and must not
be quoted as such. See CENSUS.md §6.

The three counts, kept distinct everywhere (conflating them is how fake
custody happens):

  * raw count       — distinct PeerIds claiming a chunk. Ground-truth
                      checkable; also trivially Sybil-inflated.
  * effective count — raw holders grouped into diversity components
                      by OBSERVER-measured hints only (observed /24 or
                      /64, ASN, operator cluster); self-reported addrs
                      and payout never link or unlink anyone. A
                      component of n holders contributes sqrt(n), not n.
                      Under-replication and rarity are computed on the
                      effective count; custody additionally requires
                      possession transcripts (in_custody). See
                      diversity_keys() for exactly what links two peers.
  * rarity          — scarcity weight in [0, 1]: 0 at/above target, rising
                      quadratically as effective count falls to 0. This is
                      the §5.7 chunkWeight shape; it is an input to Lane 5
                      scoring, never a payment by itself.

Repair jobs are derived deterministically from an under-replicated census
and priced by the §5.1 ascending procurement clock: a pure rate schedule
(start -> ceiling, geometric rise per tick) plus a simulated acceptance
function. Simulated acceptance models willing providers revealing a
reservation price; it is NOT an acceptance protocol — races, front-running,
bonds, and proof-of-service are explicitly out of scope here (CENSUS.md).
"""

import hashlib
import math
from dataclasses import dataclass

from . import merkle as _merkle
from . import transport as _transport
from .merkle import LEAF_SIZE

# Custody threshold: SPEC §5.7 — an artifact is "in custody" when its
# *minimum* per-chunk (effective) replica count reaches 7.
DEFAULT_TARGET = 7

# Rendezvous suggestion granularity. 1024 chunks = 256 MiB: small enough
# that a 7 GiB slice (28,672 chunks) is 28 blocks and spreads well, large
# enough that suggested slices are contiguous runs (sequential disk reads,
# simple proofs — §5.7 prefers contiguous).
DEFAULT_BLOCK_CHUNKS = 1024

# Repair jobs are capped at one transport shard (4096 chunks = 1 GiB,
# transport.SHARD_LEAVES) so a job maps onto one provider-record shard key
# and one provider can plausibly fill it.
DEFAULT_MAX_JOB_CHUNKS = _transport.SHARD_LEAVES

# Procurement-clock defaults are PROPOSED placeholders in abstract rate
# units (read: wei per GiB-epoch when Lane 5 wires real money). They exist
# so the schedule shape is testable; the values are market-making
# parameters pending sim (SPEC §5.1), not economics anyone should ship.
DEFAULT_START_RATE = 1
DEFAULT_CEILING_RATE = 1024
DEFAULT_RISE_BPS = 1000          # +10% per tick, geometric
DEFAULT_MAX_TICKS = 512

_RARITY_BIAS = 9.0               # rendezvous weight = 1 + 9 * block rarity
_JOB_DOMAIN = b"modelnet/1/repair-job\x00"
_RENDEZVOUS_DOMAIN = b"modelnet/1/rendezvous\x00"


class CensusError(ValueError):
    pass


# Bounds for typed validation (LOW): every public entry point raises
# CensusError — never a raw OverflowError from to_bytes, never a float
# money path — on negative / huge / non-int epoch, target, rates.
MAX_TARGET = 1 << 20
MAX_EPOCH = (1 << 64) - 1
MAX_RATE = (1 << 256) - 1       # wei-denominated rates fit uint256
MAX_CLOCK_TICKS = 2_000_000     # clock_rate loop cap (see clock_rate)
# Transcript TTL cap (v0.6 audit H1/H2): 15 minutes, not 24h. A
# transcript is evidence of possession at one instant; a day-long
# TTL let one instant (or one forged-under-known-seed transcript)
# stand as custody long after the bytes could be gone. The default
# TTL equals the cap; settlement re-challenges for fresh evidence.
MAX_TRANSCRIPT_TTL = 15 * 60
DEFAULT_TRANSCRIPT_TTL = MAX_TRANSCRIPT_TTL
# Holder challenge window cap (H1/H2): the signed issue window a
# holder signature binds must be short — verified_at must lie
# inside it — so a signature cannot be harvested slowly or
# replayed as fresh. The challenger default is <=10s (observer.py);
# 60s is the hard cap any transcript may carry.
MAX_HOLDER_WINDOW_SECONDS = 60
DEFAULT_HOLDER_WINDOW_SECONDS = 10
MAX_CHALLENGE_COUNT = 10_000
# Transcript-strength floor (LOW, audit FINAL2 §3): a 1- or 2-leaf
# sample satisfying custody for a large range was unenforced caller
# policy. The predicate now enforces challenge_count >= 3
# (PROPOSED floor — settlement may pin a higher count, never a
# lower one; storing fraction p passes with probability ~p^count,
# so 3 is a floor against degenerate transcripts, not a strength
# claim). Enforced at mint (possession_challenge_seed /
# build_possession_transcript) and at verify (transcript_valid),
# so a hand-built low-count transcript is not evidence either.
MIN_CHALLENGE_COUNT = 3


def _check_int(name, value, lo, hi):
    if not isinstance(value, int) or isinstance(value, bool) \
            or not lo <= value <= hi:
        raise CensusError(f"{name} must be an int in [{lo}, {hi}], "
                          f"got {value!r}")
    return value


def _check_target(target):
    return _check_int("target", target, 1, MAX_TARGET)


def _lp(data):
    """Length-prefixed field for hashing: variable-length ids can never
    collide across field boundaries (LOW)."""
    data = bytes(data)
    return len(data).to_bytes(8, "big") + data


# --------------------------------------------------------------------------
# Diversity keys — observer-measured ONLY (v0.3 gate H2).
#
# A holder's diversity keys come exclusively from hints the OBSERVER
# measured: the address the connection actually arrived from (canonical
# /24 or /64 via transport.canonical_observed_addr_key, which
# normalizes uppercase/leading-zero/reordered variants and rejects
# dns-only/relay/private/malformed hints), an ASN, or an operator /
# uptime cluster id. Self-reported statement fields NEVER create
# diversity — not the addr list (fabricated distinct /24s are free),
# not the payout address (rotation is free, and claiming a victim's
# payout must not link anyone to the victim). diversity_keys() ignores
# the statement entirely; it is kept in the signature so call sites
# cannot accidentally pass statement data as a hint.
#
# ANTI-BRIDGING (v0.3 gate H1): linkage is NOT transitive union-find.
# Each holder joins exactly ONE component, chosen by its
# highest-priority observer key that at least one other holder shares
# (operator > asn > observed net; DNS never keys — gate G1 — and
# a key nobody else shares links
# nothing). No holder can merge two other holders' components. The
# cost, stated plainly: genuine chain linkage (A shares ASN with B, B
# shares /24 with C) is discounted less than transitive closure would.
#
# Absence of observer evidence: a peer with no hint (or only a
# rejected private/relay hint) forms its own component and counts
# 1.0 in the ARITHMETIC effective count — repair sizing only. It
# counts for NOTHING in in_custody(): custody requires a non-empty
# observer diversity key per counted holder, so one machine behind
# one NAT/relay answering under 7 PeerIds is not 7 copies.
#
# A component of n holders contributes sqrt(n) effective replicas:
# 1 -> 1.0, 2 -> 1.41, 4 -> 2.0, 7 -> 2.65, 49 -> 7.0. Concave, so
# splitting one operator into more PeerIds buys ever less census, but
# never zero. The exponent is a PROPOSED parameter.
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class ObserverHint:
    """Observer-measured diversity evidence for one peer. Every field
    is measured by the observing node (connection source address, ASN
    lookup, uptime/operator clustering) — never copied from the peer's
    statement. Any subset may be present."""
    observed_addr: str = None    # multiaddr or bare IP, as observed
    asn: str = None              # e.g. "AS64500"
    operator: str = None         # operator / uptime cluster id


def diversity_keys(stmt, operator_hint=None):
    """Diversity keys for one peer: observer-hint keys ONLY.

    `stmt` is accepted for call-site compatibility and deliberately
    ignored — its self-reported addrs and payout create no diversity
    (H2). `operator_hint` is an ObserverHint, a dict with
    observed_addr/asn/operator, a multiaddr/IP string (observed
    address), an "ASnnnn" string, an operator cluster id string, or a
    list/tuple/set of those. Malformed observed addrs are rejected as
    hints by the strict canonical parser (transport module). Bare-
    string dispatch is an allowlist (gates H3-1/H4-1): only a token
    matching ^[A-Za-z0-9][A-Za-z0-9_-]*$ classifies as operator/ASN;
    every other string (addr-shaped in any alphabet, whitespace or
    zero-width anywhere, empty) routes to that parser, fail-closed,
    and non-string scalars (bytes, int, ...) yield no key. Exotic
    operator ids use the explicit `operator` field. A single-label
    token ("node1") is indistinguishable from an operator id and
    stays a caller assertion."""
    return _transport.observer_hint_keys(operator_hint)


# Component-assignment priority among observer-measured keys.
_KEY_PRIORITY = {"operator": 0, "asn": 1, "net4": 2, "net6": 2}


def effective_count(holders, keys_by_peer):
    """Diversity-discounted replica count for one chunk's holder set.

    Anti-bridging assignment (H1): each holder joins exactly one
    component — the one named by its highest-priority diversity key
    that at least one other holder also carries. Holders with no shared
    key are singletons. There is no transitive closure, so no single
    holder (however many keys it claims) can merge two other holders'
    components; adding a holder can only join it to one existing
    component or start its own. Each component of size n contributes
    sqrt(n). Pure function of (holders, keys)."""
    holders = list(dict.fromkeys(holders))   # a peer counts once
    if not holders:
        return 0.0
    key_holders = {}
    for peer in holders:
        for key in keys_by_peer.get(peer, ()):
            key_holders.setdefault(key, []).append(peer)
    sizes = {}
    for peer in holders:
        shared = [k for k in keys_by_peer.get(peer, ())
                  if len(key_holders.get(k, ())) > 1]
        if shared:
            component = min(shared,
                            key=lambda k: (_KEY_PRIORITY.get(k[0], 3),
                                           k[0], repr(k[1])))
        else:
            component = ("self", peer)
        sizes[component] = sizes.get(component, 0) + 1
    return sum(math.sqrt(n) for n in sizes.values())


# Honest alias: this is arithmetic over claims + observer hints. It is
# not, by itself, custody evidence — see Census.in_custody.
arithmetic_effective_count = effective_count


# --------------------------------------------------------------------------
# Possession transcripts (H2 + v0.6 audit H1): the evidence half of
# custody.
#
# A transcript records that a verifier challenged `peer` for leaves in
# [range_lo, range_hi) of one file, sampled from a challenge seed bound
# to (epoch seed material, artifact, peer, file, range, count), and
# verified `challenge_count` (>= MIN_CHALLENGE_COUNT, <= range size,
# distinct indices) responses at `verified_at`.
#
# HOLDER BINDING IS MANDATORY (H1): every transcript carries the
# holder's signature + the challenger nonce + the issue window it
# signed over, and the census verifies that signature under the
# Ed25519 key the holder PeerId derives from, with verified_at
# inside the signed window (<= MAX_HOLDER_WINDOW_SECONDS). Before
# this, the observer verified the holder signature on the wire and
# then DROPPED it: anyone who learned the epoch seed (it was
# published on CensusInputs) plus the public leaves could mint
# transcripts for seven identities that were never challenged and
# reach custody. Seed knowledge + public data now forges nothing
# without each holder's key.
#
# On top of holder binding, authentication of the responses is
# mandatory — a bare responses_digest assertion is NOT evidence
# (anyone can mint one with 0x00..00 and no challenge ever run).
# A transcript counts only via one of two verifiable paths:
#
#   1. Response data: `responses` carries the sampled
#      (leaf_index, leaf_bytes, proof) tuples. The census re-derives
#      the sampled indices from the seed (sampled_leaf_indices,
#      hash-counter sampling WITHOUT replacement), re-verifies
#      every proof against the caller-supplied file root, and
#      recomputes responses_digest over the exact response bytes —
#      a forged/arbitrary digest, a wrong leaf, or a proof for
#      another tree fails.
#   2. Challenger attestation: `challenger_pubkey` +
#      `challenger_signature` (Ed25519) over the canonical transcript
#      payload including responses_digest, where the pubkey is on
#      the caller's trusted_challengers allowlist. The challenger
#      verified the responses off-census and stakes its key on it;
#      an unlisted or unsigned attestation counts for nothing, and
#      neither does SELF-attestation: the attester must not be the
#      holder (challenger PeerId / pubkey != holder peer, enforced
#      at mint and at verify — LOW).
#
# If both paths are present, both must verify (fail closed).
# Transcript TTL is capped at MAX_TRANSCRIPT_TTL (15 min).
# --------------------------------------------------------------------------

_TRANSCRIPT_DOMAIN = b"modelnet/1/possession-challenge\x00"
_RESPONSES_DOMAIN = b"modelnet/1/possession-responses\x00"
_ATTESTATION_DOMAIN = b"modelnet/1/possession-attestation\x00"
_HOLDER_DOMAIN = b"modelnet/1/possession-holder-sig\x00"
_SAMPLE_DOMAIN = b"modelnet/1/possession-sample\x00"


@dataclass(frozen=True)
class PossessionTranscript:
    peer: bytes
    artifact_id: bytes
    file_index: int
    range_lo: int
    range_hi: int
    challenge_seed: bytes
    challenge_count: int
    verified_at: int
    expires_at: int
    responses_digest: bytes     # commitment to the verified responses
    # Holder binding (H1, mandatory): the holder's signature over
    # possession_holder_payload(...) including nonce + window.
    # Defaults are empty so a hand-built transcript without them is
    # simply not evidence.
    holder_nonce: bytes = b""
    holder_issued_at: int = 0
    holder_expires_at: int = 0
    holder_signature: bytes = b""
    # Authentication (at least one path required for custody):
    responses: tuple = ()       # ((leaf_index, leaf_bytes, proof), ...)
    challenger_pubkey: bytes = b""    # Ed25519 pubkey, attestation path
    challenger_signature: bytes = b""


def possession_challenge_seed(epoch_seed, artifact_id, peer, file_index,
                              range_lo, range_hi, challenge_count):
    """Challenge seed bound to one assignment (length-prefixed fields,
    LOW): replaying a transcript across peers, artifacts, ranges,
    counts, or epoch seeds changes the seed and fails verification."""
    if not isinstance(epoch_seed, (bytes, bytearray)) \
            or not 16 <= len(epoch_seed) <= 64:
        raise CensusError("epoch_seed must be 16..64 bytes")
    if not isinstance(artifact_id, (bytes, bytearray)) \
            or len(artifact_id) != 32:
        raise CensusError("artifact_id must be 32 bytes")
    _check_int("file_index", file_index, 0, _transport.MAX_FILES_PER_ARTIFACT - 1)
    _check_int("range_lo", range_lo, 0, _transport.MAX_LEAVES_PER_FILE)
    _check_int("range_hi", range_hi, 0, _transport.MAX_LEAVES_PER_FILE)
    if range_hi <= range_lo:
        raise CensusError("transcript range must be non-empty")
    # Count capped by range size (v0.6 audit H3): sampling more
    # indices than the range holds forces duplicates, and duplicate
    # indices are a bandwidth-amplification dial on /challenge.
    _check_int("challenge_count", challenge_count,
               MIN_CHALLENGE_COUNT,
               min(MAX_CHALLENGE_COUNT, range_hi - range_lo))
    return hashlib.sha256(
        _TRANSCRIPT_DOMAIN + _lp(epoch_seed) + _lp(artifact_id)
        + _lp(peer) + file_index.to_bytes(8, "big")
        + range_lo.to_bytes(8, "big") + range_hi.to_bytes(8, "big")
        + challenge_count.to_bytes(8, "big")).digest()


def sampled_leaf_indices(challenge_seed, challenge_count,
                         range_lo, range_hi):
    """The deterministic sample a transcript's responses must match:
    hash-counter rejection sampling WITHOUT replacement over the
    transcript range, seeded by the bound challenge seed (v0.6
    audit H3). Distinct indices only — a sample with duplicates
    would let one leaf answer several sample slots and amplify
    /challenge response bandwidth. Raises CensusError unless
    0 <= challenge_count <= range size. (epoch.challenge_indices
    remains the settlement sampler; this is the possession sample,
    and peer.py verifies wire indices against exactly this.)"""
    _check_int("range_lo", range_lo, 0, _transport.MAX_LEAVES_PER_FILE)
    _check_int("range_hi", range_hi, 0, _transport.MAX_LEAVES_PER_FILE)
    if range_hi <= range_lo:
        raise CensusError("sample range must be non-empty")
    size = range_hi - range_lo
    _check_int("challenge_count", challenge_count, 0,
               min(MAX_CHALLENGE_COUNT, size))
    if not isinstance(challenge_seed, (bytes, bytearray)) \
            or not challenge_seed:
        raise CensusError("challenge_seed must be non-empty bytes")
    # Rejection bound kills modulo bias; duplicate ranks are
    # skipped and the counter advances, so the sample is a
    # deterministic function of (seed, count, range) in any
    # language that can SHA-256.
    limit = (1 << 256) - ((1 << 256) % size)
    out, seen, counter = [], set(), 0
    while len(out) < challenge_count:
        digest = hashlib.sha256(
            _SAMPLE_DOMAIN + _lp(challenge_seed)
            + counter.to_bytes(8, "big")).digest()
        counter += 1
        value = int.from_bytes(digest, "big")
        if value >= limit:
            continue
        idx = range_lo + (value % size)
        if idx in seen:
            continue
        seen.add(idx)
        out.append(idx)
    return out


def _norm_responses(responses, challenge_count, range_lo, range_hi):
    """Validate + normalize response tuples, or None if malformed.
    Bounds: exactly challenge_count responses, leaf <= LEAF_SIZE,
    proof <= MAX_PROOF_LENGTH 32-byte hashes, index inside range,
    indices DISTINCT (H3: one leaf must not answer several slots)."""
    if not isinstance(responses, (list, tuple)) \
            or len(responses) != challenge_count:
        return None
    out = []
    seen = set()
    for r in responses:
        try:
            idx, leaf, proof = r
        except (TypeError, ValueError):
            return None
        if not isinstance(idx, int) or isinstance(idx, bool) \
                or not range_lo <= idx < range_hi or idx in seen:
            return None
        seen.add(idx)
        if not isinstance(leaf, (bytes, bytearray)) \
                or len(leaf) > LEAF_SIZE:
            return None
        if not isinstance(proof, (list, tuple)) \
                or len(proof) > _merkle.MAX_PROOF_LENGTH \
                or not all(isinstance(h, (bytes, bytearray))
                           and len(h) == 32 for h in proof):
            return None
        out.append((idx, bytes(leaf), tuple(bytes(h) for h in proof)))
    return tuple(out)


def responses_digest_for(peer, artifact_id, file_index, range_lo,
                         range_hi, challenge_seed, challenge_count,
                         responses):
    """Canonical commitment over the exact verified responses,
    bound to the assignment. The census recomputes this; a digest
    that does not match the carried responses is a forgery."""
    h = hashlib.sha256()
    h.update(_RESPONSES_DOMAIN)
    for field in (peer, artifact_id, challenge_seed):
        h.update(_lp(field))
    for v in (file_index, range_lo, range_hi, challenge_count):
        h.update(v.to_bytes(8, "big"))
    for idx, leaf, proof in responses:
        h.update(idx.to_bytes(8, "big"))
        h.update(_lp(leaf))
        h.update(len(proof).to_bytes(8, "big"))
        for node in proof:
            h.update(_lp(node))
    return h.digest()


def possession_attestation_payload(peer, artifact_id, file_index,
                                   range_lo, range_hi, challenge_seed,
                                   challenge_count, verified_at,
                                   expires_at, responses_digest):
    """Canonical bytes a challenger signs to attest it verified the
    responses behind responses_digest for this exact assignment."""
    h = hashlib.sha256()
    h.update(_ATTESTATION_DOMAIN)
    for field in (peer, artifact_id, challenge_seed, responses_digest):
        h.update(_lp(field))
    for v in (file_index, range_lo, range_hi, challenge_count,
              verified_at, expires_at):
        h.update(v.to_bytes(8, "big"))
    return h.digest()


def possession_holder_payload(peer, artifact_id, file_index,
                              range_lo, range_hi, challenge_seed,
                              challenge_count, holder_nonce,
                              holder_issued_at, holder_expires_at,
                              responses_digest):
    """Canonical bytes the HOLDER signs (H1): binds the responses
    digest to this peer identity, artifact, file, range, challenge
    seed, challenger nonce, and the short issue window. This is
    the exact payload peer.py signs on the wire and the census
    re-verifies under the PeerId — one definition, no drift."""
    h = hashlib.sha256()
    h.update(_HOLDER_DOMAIN)
    for field in (peer, artifact_id, challenge_seed, holder_nonce,
                  responses_digest):
        h.update(_lp(field))
    for v in (file_index, range_lo, range_hi, challenge_count,
              holder_issued_at, holder_expires_at):
        h.update(int(v).to_bytes(8, "big"))
    return h.digest()


def _holder_binding_ok(peer, artifact_id, file_index, range_lo,
                       range_hi, seed, challenge_count, verified_at,
                       nonce, issued_at, expires_at, signature,
                       responses_digest):
    """Holder-binding check shared by mint and verify: nonce shape,
    window shape (positive, <= MAX_HOLDER_WINDOW_SECONDS),
    verified_at INSIDE the signed window, and the signature valid
    under the Ed25519 key the holder PeerId derives from."""
    if not isinstance(nonce, (bytes, bytearray)) \
            or not 16 <= len(nonce) <= 64:
        return False
    if not isinstance(signature, (bytes, bytearray)) \
            or len(signature) != 64:
        return False
    for v in (issued_at, expires_at, verified_at):
        if not isinstance(v, int) or isinstance(v, bool) \
                or not 0 <= v <= MAX_EPOCH:
            return False
    if not issued_at <= verified_at <= expires_at:
        return False
    if not 0 < expires_at - issued_at <= MAX_HOLDER_WINDOW_SECONDS:
        return False
    try:
        pubkey = _transport.pubkey_from_peer_id(bytes(peer))
    except _transport.TransportError:
        return False            # peer is not a holder identity at all
    payload = possession_holder_payload(
        peer, artifact_id, file_index, range_lo, range_hi, seed,
        challenge_count, bytes(nonce), issued_at, expires_at,
        responses_digest)
    return _transport.ed25519_verify(pubkey, payload, bytes(signature))


def build_possession_transcript(peer, artifact_id, file_index, range_lo,
                                range_hi, *, epoch_seed, challenge_count,
                                verified_at, ttl, responses=None,
                                responses_digest=None,
                                challenger_identity=None, file_root=None,
                                file_leaf_count=None,
                                holder_identity=None, holder_nonce=None,
                                holder_issued_at=None,
                                holder_expires_at=None,
                                holder_signature=None):
    """Mint a HOLDER-BOUND, AUTHENTICATED transcript (H1).

    Holder binding is mandatory: supply either `holder_identity`
    (a transport.PeerIdentity whose peer_id IS `peer`; it signs
    here — nonce/window default to a fresh nonce and a window
    opening at verified_at) or a wire-collected
    `holder_signature` + `holder_nonce` + `holder_issued_at` +
    `holder_expires_at` (the observer path). verified_at must lie
    inside the signed window. Without the holder's key this
    builder cannot mint evidence for that peer, however well the
    caller knows the epoch seed and the public leaves.

    Responses authentication: supply either:
      * `responses` — the sampled (index, leaf, proof) tuples; the
        digest is computed from them (a supplied responses_digest
        must match it exactly), indices must equal the deterministic
        distinct sample, and if file_root/file_leaf_count are given
        every proof is verified here too; or
      * `responses_digest` + `challenger_identity` (a
        transport.PeerIdentity) — the challenger signs an
        attestation over the digest of responses it verified.
    A bare arbitrary digest with neither responses nor a challenger
    signature is refused at mint time, and counts for nothing at
    census time even if hand-constructed. challenge_count must be
    >= MIN_CHALLENGE_COUNT and <= range size, ttl <=
    MAX_TRANSCRIPT_TTL (15 min), and a challenger attesting for
    its own peer id (self-attestation) is refused at mint time."""
    _check_int("verified_at", verified_at, 0, MAX_EPOCH)
    _check_int("ttl", ttl, 1, MAX_TRANSCRIPT_TTL)
    seed = possession_challenge_seed(
        epoch_seed, artifact_id, peer, file_index, range_lo, range_hi,
        challenge_count)
    norm = ()
    if responses is not None:
        norm = _norm_responses(responses, challenge_count,
                               range_lo, range_hi)
        if norm is None:
            raise CensusError("malformed challenge responses")
        if [r[0] for r in norm] != sampled_leaf_indices(
                seed, challenge_count, range_lo, range_hi):
            raise CensusError(
                "responses do not match the deterministic sample")
        digest = responses_digest_for(
            peer, artifact_id, file_index, range_lo, range_hi, seed,
            challenge_count, norm)
        if responses_digest is not None \
                and bytes(responses_digest) != digest:
            raise CensusError(
                "responses_digest does not commit to the responses")
        if file_root is not None:
            if file_leaf_count is None or not all(
                    _merkle.verify_proof(file_root, leaf, idx, proof,
                                         file_leaf_count)
                    for idx, leaf, proof in norm):
                raise CensusError(
                    "challenge response proof does not verify")
    elif responses_digest is not None:
        if not isinstance(responses_digest, (bytes, bytearray)) \
                or len(responses_digest) != 32:
            raise CensusError("responses_digest must be 32 bytes")
        digest = bytes(responses_digest)
        if challenger_identity is None:
            raise CensusError(
                "unauthenticated transcript refused: supply responses "
                "or a challenger_identity attestation")
    else:
        raise CensusError(
            "unauthenticated transcript refused: supply responses "
            "or responses_digest + challenger_identity")
    pubkey, signature = b"", b""
    if challenger_identity is not None:
        if bytes(peer) in (challenger_identity.peer_id,
                           challenger_identity.pubkey):
            raise CensusError(
                "self-attestation refused: challenger is the holder")
        payload = possession_attestation_payload(
            peer, artifact_id, file_index, range_lo, range_hi, seed,
            challenge_count, verified_at, verified_at + ttl, digest)
        pubkey = challenger_identity.pubkey
        signature = challenger_identity.sign(payload)
    # Holder binding (H1): resolve nonce/window/signature, then
    # verify exactly as the census will — a transcript this builder
    # mints must be evidence, never builder-asserted.
    if holder_identity is not None:
        if bytes(peer) != holder_identity.peer_id:
            raise CensusError(
                "holder_identity does not match peer: refusing to "
                "mint custody evidence for another identity")
        if holder_signature is not None:
            raise CensusError(
                "supply holder_identity or holder_signature, not both")
        import secrets as _secrets
        nonce = _secrets.token_bytes(32) if holder_nonce is None \
            else bytes(holder_nonce)
        issued_at = verified_at if holder_issued_at is None \
            else holder_issued_at
        expires_at = issued_at + DEFAULT_HOLDER_WINDOW_SECONDS \
            if holder_expires_at is None else holder_expires_at
        holder_sig = holder_identity.sign(possession_holder_payload(
            peer, artifact_id, file_index, range_lo, range_hi, seed,
            challenge_count, nonce, issued_at, expires_at, digest))
    elif holder_signature is not None:
        if holder_nonce is None or holder_issued_at is None \
                or holder_expires_at is None:
            raise CensusError(
                "holder_signature requires holder_nonce + "
                "holder_issued_at + holder_expires_at")
        nonce = bytes(holder_nonce)
        issued_at, expires_at = holder_issued_at, holder_expires_at
        holder_sig = bytes(holder_signature)
    else:
        raise CensusError(
            "holder binding required: supply holder_identity or a "
            "wire-collected holder_signature (seed knowledge + "
            "public leaves must not forge custody)")
    if not _holder_binding_ok(
            peer, artifact_id, file_index, range_lo, range_hi, seed,
            challenge_count, verified_at, nonce, issued_at,
            expires_at, holder_sig, digest):
        raise CensusError(
            "holder signature does not verify under the peer "
            "identity, or verified_at is outside the signed window")
    return PossessionTranscript(
        peer=bytes(peer), artifact_id=bytes(artifact_id),
        file_index=file_index, range_lo=range_lo, range_hi=range_hi,
        challenge_seed=seed, challenge_count=challenge_count,
        verified_at=verified_at, expires_at=verified_at + ttl,
        responses_digest=digest,
        holder_nonce=nonce, holder_issued_at=issued_at,
        holder_expires_at=expires_at, holder_signature=holder_sig,
        responses=norm,
        challenger_pubkey=pubkey, challenger_signature=signature)


def _transcript_authenticated(t, file_roots, file_leaf_counts,
                              trusted_challengers):
    """True iff holder binding verifies AND at least one responses
    authentication path verifies, and every path present verifies.
    Response data needs the file root; attestation needs the
    challenger on the allowlist."""
    # Holder binding first (H1): no holder signature under the
    # PeerId, no evidence — however genuine the leaves, however
    # well the presenter knows the epoch seed.
    if not _holder_binding_ok(
            t.peer, t.artifact_id, t.file_index, t.range_lo,
            t.range_hi, t.challenge_seed, t.challenge_count,
            t.verified_at, getattr(t, "holder_nonce", b""),
            getattr(t, "holder_issued_at", 0),
            getattr(t, "holder_expires_at", 0),
            getattr(t, "holder_signature", b""),
            bytes(t.responses_digest)):
        return False
    has_responses = bool(getattr(t, "responses", ()))
    has_attestation = bool(getattr(t, "challenger_pubkey", b"")
                           or getattr(t, "challenger_signature", b""))
    if not has_responses and not has_attestation:
        return False            # bare digest assertion: not evidence
    if has_responses:
        norm = _norm_responses(t.responses, t.challenge_count,
                               t.range_lo, t.range_hi)
        if norm is None:
            return False
        if [r[0] for r in norm] != sampled_leaf_indices(
                t.challenge_seed, t.challenge_count,
                t.range_lo, t.range_hi):
            return False
        if responses_digest_for(
                t.peer, t.artifact_id, t.file_index, t.range_lo,
                t.range_hi, t.challenge_seed, t.challenge_count,
                norm) != bytes(t.responses_digest):
            return False
        root = None
        if isinstance(file_roots, dict):
            root = file_roots.get(t.file_index)
        elif isinstance(file_roots, (list, tuple)) \
                and 0 <= t.file_index < len(file_roots):
            root = file_roots[t.file_index]
        if root is None or file_leaf_counts is None \
                or not 0 <= t.file_index < len(file_leaf_counts):
            return False        # cannot re-verify: fail closed
        leaf_count = file_leaf_counts[t.file_index]
        if not all(_merkle.verify_proof(root, leaf, idx, proof,
                                        leaf_count)
                   for idx, leaf, proof in norm):
            return False
    if has_attestation:
        trusted = {bytes(k) for k in (trusted_challengers or ())
                   if isinstance(k, (bytes, bytearray))
                   and len(k) == 32}
        if bytes(t.challenger_pubkey) not in trusted:
            return False
        # Self-attestation is not evidence (LOW): the attester must
        # not be the holder, even if its key is allowlisted. Holder
        # peer ids are libp2p PeerIds derived from the pubkey; also
        # reject a holder field carrying the raw pubkey itself.
        if bytes(t.peer) in (bytes(t.challenger_pubkey),
                             _transport.peer_id_bytes(
                                 bytes(t.challenger_pubkey))):
            return False
        payload = possession_attestation_payload(
            t.peer, t.artifact_id, t.file_index, t.range_lo,
            t.range_hi, t.challenge_seed, t.challenge_count,
            t.verified_at, t.expires_at, bytes(t.responses_digest))
        if not _transport.ed25519_verify(
                bytes(t.challenger_pubkey), payload,
                bytes(t.challenger_signature)):
            return False
    return True


def transcript_valid(t, artifact_id, epoch_seed, now, file_roots=None,
                     file_leaf_counts=None, trusted_challengers=()):
    """Holder binding + seed binding + freshness + AUTHENTICATION
    check for one transcript. Never raises: malformed, mis-bound,
    zero-count, future, stale, over-long-TTL (>15 min), missing/
    forged holder signature, verified_at outside the signed
    window, or unauthenticated (bare/forged digest, unlisted
    challenger) transcripts are simply not evidence."""
    try:
        if not isinstance(t, PossessionTranscript):
            return False
        if bytes(t.artifact_id) != bytes(artifact_id):
            return False
        if not isinstance(t.responses_digest, (bytes, bytearray)) \
                or len(t.responses_digest) != 32:
            return False
        if not isinstance(now, int) or isinstance(now, bool):
            return False
        _check_int("verified_at", t.verified_at, 0, MAX_EPOCH)
        _check_int("expires_at", t.expires_at, 0, MAX_EPOCH)
        # Strength floor + range-size cap, checked before seed
        # binding so a low/over-count transcript is not evidence
        # however it was constructed.
        _check_int("range_lo", t.range_lo, 0,
                   _transport.MAX_LEAVES_PER_FILE)
        _check_int("range_hi", t.range_hi, 0,
                   _transport.MAX_LEAVES_PER_FILE)
        if t.range_hi <= t.range_lo:
            return False
        _check_int("challenge_count", t.challenge_count,
                   MIN_CHALLENGE_COUNT,
                   min(MAX_CHALLENGE_COUNT, t.range_hi - t.range_lo))
        if not t.verified_at <= now < t.expires_at:
            return False
        if t.expires_at - t.verified_at > MAX_TRANSCRIPT_TTL:
            return False
        expected = possession_challenge_seed(
            epoch_seed, t.artifact_id, t.peer, t.file_index,
            t.range_lo, t.range_hi, t.challenge_count)
        if not isinstance(t.challenge_seed, (bytes, bytearray)) \
                or bytes(t.challenge_seed) != expected:
            return False
        return _transcript_authenticated(
            t, file_roots, file_leaf_counts, trusted_challengers)
    except (CensusError, TypeError, ValueError, OverflowError):
        return False


def rarity_score(effective, target=DEFAULT_TARGET):
    """Scarcity weight of a chunk in [0, 1] (SPEC §5.7 chunkWeight shape):
    0 at/above target, 1 at zero replicas, quadratic in between so the
    last missing copies are worth steeply more than the first surplus."""
    _check_target(target)
    if not isinstance(effective, (int, float)) \
            or isinstance(effective, bool) or effective != effective:
        raise CensusError("effective must be a number")
    if effective >= target:
        return 0.0
    frac = (target - max(effective, 0.0)) / target
    return frac * frac


# --------------------------------------------------------------------------
# Census construction.
#
# Input statements are dicts in transport.verify_provider_statement output
# shape. The caller is responsible for verification — use
# census_from_envelopes() or census_from_store() to get that for free.
# Dedup: one statement per peer wins (highest seq, then latest expiry);
# a peer re-announcing narrower ranges must not leave its old, wider
# claim counted. Statements for other artifacts are ignored; expired
# statements are excluded only when `now` is given (a store already
# prunes; a pure replay may want the historical set). Ranges are clipped
# to the manifest's leaf counts — claiming leaves past the end of a file
# counts for nothing.
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Segment:
    """Maximal leaf run [lo, hi) of one file with a constant holder set."""
    file_index: int
    lo: int
    hi: int
    holders: tuple          # peer id bytes, sorted
    raw: int
    effective: float

    @property
    def length(self):
        return self.hi - self.lo


@dataclass(frozen=True)
class ChunkCount:
    raw: int
    effective: float


@dataclass(frozen=True)
class UnderRange:
    """A contiguous run below target (merged across holder-set changes)."""
    file_index: int
    lo: int
    hi: int
    min_raw: int
    min_effective: float
    copies_needed: int      # ceil(target - min_effective), at least 1
    chunk_deficit: float    # sum over chunks of max(0, target - effective)
    rarity: float           # mean rarity_score over the run

    @property
    def length(self):
        return self.hi - self.lo


@dataclass(frozen=True)
class RangeRarity:
    mean: float             # length-weighted mean rarity in [0, 1]
    total: float            # sum of per-chunk rarity (score mass)
    min_effective: float
    min_raw: int


def file_leaf_counts_from_manifest(manifest):
    """[leafCount per file] from a decoded manifest dict (manifest.py)."""
    return [int(f["leafCount"]) for f in manifest["files"]]


class Census:
    """Per-chunk replica census of one artifact, as constant-holder
    segments per file. Segment form (not per-leaf arrays) keeps a
    500 GB artifact's census proportional to statement count, not size;
    per-leaf views are materialized only on request."""

    def __init__(self, artifact_id, file_leaf_counts, segments_by_file,
                 statements, rejected=0, keys_by_peer=None,
                 possession_transcripts=(), challenge_epoch_seed=None,
                 file_roots=None, trusted_challengers=()):
        self.artifact_id = bytes(artifact_id)
        self.file_leaf_counts = tuple(file_leaf_counts)
        self._segments = segments_by_file     # file_index -> [Segment]
        self.statements = tuple(statements)   # deduped, counted statements
        self.rejected = rejected              # envelopes refused upstream
        self._keys_by_peer = dict(keys_by_peer or {})
        self.possession_transcripts = tuple(possession_transcripts)
        # Seed material is verification input, never a public
        # attribute (H1): publishing it before transcript expiry
        # would let anyone compute future samples. Callers who
        # supplied it already know it; nobody reads it back here.
        self._challenge_epoch_seed = challenge_epoch_seed
        # Custody authentication inputs: file Merkle roots (list by
        # file_index or {file_index: root}) for re-verifying carried
        # challenge responses, and the challenger pubkey allowlist
        # for attestation-path transcripts. Absent both, no
        # transcript authenticates and in_custody fails closed.
        self.file_roots = file_roots
        self.trusted_challengers = tuple(trusted_challengers or ())

    # -- basic views -------------------------------------------------------

    @property
    def peer_count(self):
        return len(self.statements)

    @property
    def total_chunks(self):
        return sum(self.file_leaf_counts)

    def segments(self, file_index):
        self._check_file(file_index)
        return list(self._segments[file_index])

    def _check_file(self, file_index):
        if not 0 <= file_index < len(self.file_leaf_counts):
            raise CensusError(f"file_index {file_index} out of range")

    def chunk_count(self, file_index, leaf_index):
        self._check_file(file_index)
        if not 0 <= leaf_index < self.file_leaf_counts[file_index]:
            raise CensusError(f"leaf_index {leaf_index} out of range")
        for seg in self._segments[file_index]:
            if seg.lo <= leaf_index < seg.hi:
                return ChunkCount(seg.raw, seg.effective)
        raise AssertionError("segments do not tile the file")  # invariant

    def counts(self, file_index):
        """(raw list, effective list), one entry per leaf. Materializes
        leaf_count entries — for tests and small files, not 500 GB ones."""
        self._check_file(file_index)
        raw, eff = [], []
        for seg in self._segments[file_index]:
            raw.extend([seg.raw] * seg.length)
            eff.extend([seg.effective] * seg.length)
        return raw, eff

    def min_counts(self):
        """(min raw, min effective) over every chunk of every file.
        An artifact with no chunks has no custody question: (0, 0.0)."""
        segs = [s for f in self._segments.values() for s in f]
        if not segs:
            return 0, 0.0
        return min(s.raw for s in segs), min(s.effective for s in segs)

    def arithmetic_in_custody(self, target=DEFAULT_TARGET):
        """Claims-only predicate: minimum per-chunk effective count
        (observer-hint diversity over signed claims) reaches target.
        This is arithmetic for simulation/repair sizing, NOT custody
        evidence — seven fabricated identities with no bytes satisfy
        it. Use in_custody() for the evidence predicate."""
        _check_target(target)
        return self.total_chunks > 0 and self.min_counts()[1] >= target

    def verified_effective_counts(self, now, transcripts=None,
                                  epoch_seed=None, file_roots=None,
                                  trusted_challengers=None):
        """Per-segment effective count over holders who EACH carry
        (a) a non-empty observer diversity key — no hint / private /
        relay hints count for nothing here, however many PeerIds
        share them — and (b) fresh HOLDER-BOUND possession
        transcript(s) whose ranges UNION-cover the segment (v0.6
        audit L1: a holder challenged over [0,32) and [32,64)
        covers a [0,64) segment; requiring one transcript to span
        it whole under-counted honest multi-range holders).
        Carried responses are re-verified against file_roots, or
        an allowlisted challenger attestation is checked; a bare
        responses_digest never counts.
        Returns {(file_index, lo, hi): verified_effective}."""
        transcripts = self.possession_transcripts \
            if transcripts is None else transcripts
        epoch_seed = self._challenge_epoch_seed \
            if epoch_seed is None else epoch_seed
        file_roots = self.file_roots if file_roots is None else file_roots
        trusted_challengers = self.trusted_challengers \
            if trusted_challengers is None else trusted_challengers
        valid = [t for t in transcripts
                 if transcript_valid(
                     t, self.artifact_id, epoch_seed, now,
                     file_roots=file_roots,
                     file_leaf_counts=self.file_leaf_counts,
                     trusted_challengers=trusted_challengers)]
        # (peer, file_index) -> sorted transcript ranges, for union
        # coverage checks per segment.
        ranges_by_holder = {}
        for t in valid:
            ranges_by_holder.setdefault(
                (t.peer, t.file_index), []).append(
                (t.range_lo, t.range_hi))
        for ranges in ranges_by_holder.values():
            ranges.sort()

        def union_covers(peer, fi, lo, hi):
            covered_to = lo
            for rlo, rhi in ranges_by_holder.get((peer, fi), ()):
                if rlo > covered_to:
                    break           # gap: union does not cover
                covered_to = max(covered_to, rhi)
                if covered_to >= hi:
                    return True
            return covered_to >= hi

        out = {}
        for fi, segs in self._segments.items():
            for seg in segs:
                counted = [
                    peer for peer in seg.holders
                    if self._keys_by_peer.get(peer)
                    and union_covers(peer, fi, seg.lo, seg.hi)]
                out[(fi, seg.lo, seg.hi)] = effective_count(
                    counted, self._keys_by_peer)
        return out

    def in_custody(self, target=DEFAULT_TARGET, now=None,
                   transcripts=None, epoch_seed=None, file_roots=None,
                   trusted_challengers=None):
        """Custody EVIDENCE predicate (H2 + H1): every chunk's
        effective count over holders with a real observer diversity
        key AND fresh holder-bound possession transcript(s)
        union-covering the chunk (holder signature verified under
        the PeerId, verified_at inside the signed window,
        seed-bound, challenge_count >= MIN_CHALLENGE_COUNT,
        responses re-verified or challenger allowlisted, TTL
        <= 15 min) reaches target. Fails closed: no transcripts,
        no epoch seed, no `now`, no file roots / challenger
        allowlist to authenticate against, stale/mis-bound/
        zero-count/forged-digest/unholder-signed transcripts —
        including transcripts forged from a known epoch seed +
        public leaves for never-challenged identities — holders
        with absent/private/relay hints, or seven empty/fabricated
        identities all return False. Raw/arithmetic custody is
        arithmetic_in_custody(), deliberately named so it cannot be
        mistaken for this."""
        _check_target(target)
        if self.total_chunks == 0 or now is None:
            return False
        transcripts = self.possession_transcripts \
            if transcripts is None else transcripts
        epoch_seed = self._challenge_epoch_seed \
            if epoch_seed is None else epoch_seed
        if not transcripts or epoch_seed is None:
            return False
        verified = self.verified_effective_counts(
            now, transcripts=transcripts, epoch_seed=epoch_seed,
            file_roots=file_roots,
            trusted_challengers=trusted_challengers)
        return bool(verified) and all(
            v >= target for v in verified.values())

    # -- rarity --------------------------------------------------------------

    def chunk_rarity(self, file_index, leaf_index, target=DEFAULT_TARGET):
        return rarity_score(
            self.chunk_count(file_index, leaf_index).effective, target)

    def range_rarity(self, file_index, lo, hi, target=DEFAULT_TARGET):
        self._check_file(file_index)
        if not 0 <= lo < hi <= self.file_leaf_counts[file_index]:
            raise CensusError("range out of bounds")
        total, min_eff, min_raw = 0.0, math.inf, None
        for seg in self._segments[file_index]:
            a, b = max(lo, seg.lo), min(hi, seg.hi)
            if a >= b:
                continue
            total += rarity_score(seg.effective, target) * (b - a)
            min_eff = min(min_eff, seg.effective)
            min_raw = seg.raw if min_raw is None else min(min_raw, seg.raw)
        return RangeRarity(total / (hi - lo), total, min_eff, min_raw)

    def provider_rarity_mass(self, peer, target=DEFAULT_TARGET):
        """Sum of rarity over chunks this peer claims — the §5.7 score
        mass a slice of rare ranges carries vs a saturated mirror.
        Lane 5 input only; not a reward (no service/challenge factor)."""
        mass = 0.0
        for segs in self._segments.values():
            for seg in segs:
                if peer in seg.holders:
                    mass += rarity_score(seg.effective, target) * seg.length
        return mass

    # -- under-replication ---------------------------------------------------

    def under_replicated(self, target=DEFAULT_TARGET):
        """Merged contiguous runs whose effective count is below target,
        rarest first. This is the repair queue's raw material."""
        _check_target(target)
        out = []
        for fi in range(len(self.file_leaf_counts)):
            run = None    # [lo, hi, min_raw, min_eff, deficit, rarity_sum]
            for seg in self._segments[fi]:
                if seg.effective < target:
                    deficit = (target - seg.effective) * seg.length
                    rsum = rarity_score(seg.effective, target) * seg.length
                    if run is not None and run[1] == seg.lo:
                        run[1] = seg.hi
                        run[2] = min(run[2], seg.raw)
                        run[3] = min(run[3], seg.effective)
                        run[4] += deficit
                        run[5] += rsum
                    else:
                        if run is not None:
                            out.append(self._under(fi, run, target))
                        run = [seg.lo, seg.hi, seg.raw, seg.effective,
                               deficit, rsum]
                elif run is not None:
                    out.append(self._under(fi, run, target))
                    run = None
            if run is not None:
                out.append(self._under(fi, run, target))
        out.sort(key=lambda u: (-u.rarity, u.file_index, u.lo))
        return out

    @staticmethod
    def _under(fi, run, target):
        lo, hi, min_raw, min_eff, deficit, rsum = run
        return UnderRange(
            file_index=fi, lo=lo, hi=hi, min_raw=min_raw,
            min_effective=min_eff,
            copies_needed=max(1, math.ceil(target - min_eff)),
            chunk_deficit=deficit, rarity=rsum / (hi - lo))


def _dedupe_statements(statements, artifact_id, now):
    best = {}
    for stmt in statements:
        if stmt.get("artifact") != artifact_id:
            continue
        if now is not None and now >= stmt.get("expires", 0):
            continue
        peer = stmt["peer"]
        rank = (stmt.get("seq", 0), stmt.get("expires", 0))
        if peer not in best or rank > best[peer][0]:
            best[peer] = (rank, stmt)
    return [stmt for _rank, stmt in best.values()]


def census_from_statements(statements, artifact_id, file_leaf_counts,
                           now=None, operator_hints=None, rejected=0,
                           possession_transcripts=(),
                           challenge_epoch_seed=None, file_roots=None,
                           trusted_challengers=()):
    """Build a Census from verified statement dicts. operator_hints maps
    peer id bytes -> OBSERVER-measured hint (ObserverHint / observed
    addr / ASN / operator cluster); statement addrs/payout are ignored
    for diversity (H2). possession_transcripts + challenge_epoch_seed
    feed the in_custody() evidence predicate."""
    if not isinstance(artifact_id, (bytes, bytearray)) \
            or len(artifact_id) != 32:
        raise CensusError("artifactId must be 32 bytes")
    counts = list(file_leaf_counts)
    if len(counts) > _transport.MAX_FILES_PER_ARTIFACT:
        raise CensusError("too many files")
    for c in counts:
        _check_int("leaf_count", c, 0, _transport.MAX_LEAVES_PER_FILE)
    if now is not None:
        _check_int("now", now, 0, MAX_EPOCH)
    hints = operator_hints or {}
    kept = _dedupe_statements(statements, bytes(artifact_id), now)
    keys_by_peer = {s["peer"]: diversity_keys(s, hints.get(s["peer"]))
                    for s in kept}

    segments_by_file = {}
    for fi, leaf_count in enumerate(counts):
        events = {}       # position -> [(peer, +1/-1)]
        for stmt in kept:
            for rfi, lo, hi in stmt.get("ranges") or ():
                if rfi != fi:
                    continue
                lo, hi = max(0, lo), min(leaf_count, hi)
                if lo >= hi:
                    continue
                events.setdefault(lo, []).append((stmt["peer"], 1))
                events.setdefault(hi, []).append((stmt["peer"], -1))
        positions = sorted(set(events) | {0, leaf_count})
        active, segs = {}, []
        for pos, nxt in zip(positions, positions[1:]):
            for peer, delta in events.get(pos, ()):
                active[peer] = active.get(peer, 0) + delta
                if active[peer] <= 0:
                    del active[peer]
            if nxt <= pos:
                continue
            holders = tuple(sorted(active))
            seg = Segment(fi, pos, nxt, holders, len(holders),
                          effective_count(holders, keys_by_peer))
            if segs and segs[-1].holders == holders and segs[-1].hi == pos:
                prev = segs[-1]
                segs[-1] = Segment(fi, prev.lo, nxt, holders,
                                   prev.raw, prev.effective)
            else:
                segs.append(seg)
        segments_by_file[fi] = segs
    return Census(artifact_id, counts, segments_by_file, kept,
                  rejected=rejected, keys_by_peer=keys_by_peer,
                  possession_transcripts=possession_transcripts,
                  challenge_epoch_seed=challenge_epoch_seed,
                  file_roots=file_roots,
                  trusted_challengers=trusted_challengers)


def census_from_envelopes(envelopes, artifact_id, file_leaf_counts,
                          now=None, operator_hints=None,
                          possession_transcripts=(),
                          challenge_epoch_seed=None, file_roots=None,
                          trusted_challengers=()):
    """Verify each signed envelope (transport.verify_provider_statement)
    and census the survivors. Unverifiable/expired envelopes are refused
    and counted in Census.rejected, never silently counted."""
    stmts, rejected = [], 0
    for env in envelopes:
        try:
            stmts.append(_transport.verify_provider_statement(env, now=now))
        except _transport.TransportError:
            rejected += 1
    return census_from_statements(
        stmts, artifact_id, file_leaf_counts, now=now,
        operator_hints=operator_hints, rejected=rejected,
        possession_transcripts=possession_transcripts,
        challenge_epoch_seed=challenge_epoch_seed,
        file_roots=file_roots,
        trusted_challengers=trusted_challengers)


def census_from_store(store, artifact_id, file_leaf_counts,
                      now=None, operator_hints=None,
                      possession_transcripts=(),
                      challenge_epoch_seed=None, file_roots=None,
                      trusted_challengers=()):
    """Census from a transport.ProviderRecordStore's local view. The
    store already verified and expiry-pruned its records; the census is
    exactly as honest as that local view (a partitioned node sees a
    smaller swarm — SPEC §3: partition alone degrades to fewer replicas
    visible; Sybil claims remain the false-custody vector, H2)."""
    stmts = store.providers_for_artifact(artifact_id, now=now)
    return census_from_statements(
        stmts, artifact_id, file_leaf_counts, now=now,
        operator_hints=operator_hints,
        possession_transcripts=possession_transcripts,
        challenge_epoch_seed=challenge_epoch_seed,
        file_roots=file_roots,
        trusted_challengers=trusted_challengers)


# --------------------------------------------------------------------------
# Rendezvous-hash slice suggestion (SPEC §5.7).
#
# The artifact is divided into blocks (default 256 MiB). Each block gets a
# peer-specific rendezvous score from H(domain || peer || artifact ||
# file || blockLo) — highest-random-weight hashing, so two peers' rankings
# are independent and independent small peers spread across the artifact
# instead of all mirroring the head. When a census is supplied, blocks are
# weighted by need: score = -ln(u) / (1 + 9*rarity), the standard weighted
# rendezvous form, so under-replicated blocks are strongly preferred but
# *which* rare block a peer takes still depends on its own hash — a swarm
# of newcomers responding to the same census does not pile onto one range.
#
# Suggestion, not assignment: any slice passing challenges is valid supply.
# --------------------------------------------------------------------------

def _rendezvous_u(peer_id, artifact_id, file_index, block_lo):
    _check_int("file_index", file_index, 0,
               _transport.MAX_FILES_PER_ARTIFACT - 1)
    _check_int("block_lo", block_lo, 0, _transport.MAX_LEAVES_PER_FILE)
    digest = hashlib.sha256(
        _RENDEZVOUS_DOMAIN + _lp(peer_id) + _lp(artifact_id)
        + file_index.to_bytes(8, "big")
        + block_lo.to_bytes(8, "big")).digest()
    # Uniform in (0, 1]; +1 keeps log() finite.
    return (int.from_bytes(digest, "big") + 1) / (1 << 256)


def suggest_slice(peer_id, artifact_id, file_leaf_counts, capacity_chunks,
                  census=None, target=DEFAULT_TARGET,
                  block_chunks=DEFAULT_BLOCK_CHUNKS):
    """Suggest contiguous ranges [(file_index, lo, hi), ...] totalling at
    most capacity_chunks for a (small) peer to hold. Deterministic in
    (peer, artifact, census). The final block may be trimmed so the
    suggestion fills capacity exactly when the artifact is big enough."""
    _check_int("capacity_chunks", capacity_chunks, 1,
               _transport.MAX_LEAVES_PER_FILE
               * _transport.MAX_FILES_PER_ARTIFACT)
    _check_int("block_chunks", block_chunks, 1,
               _transport.MAX_LEAVES_PER_FILE)
    _check_target(target)
    if not isinstance(artifact_id, (bytes, bytearray)) \
            or len(artifact_id) != 32:
        raise CensusError("artifactId must be 32 bytes")
    for c in file_leaf_counts:
        _check_int("leaf_count", c, 0, _transport.MAX_LEAVES_PER_FILE)
    if census is not None and census.artifact_id != bytes(artifact_id):
        raise CensusError("census is for a different artifact")
    blocks = []           # (score, file_index, lo, hi); lower score wins
    for fi, leaf_count in enumerate(file_leaf_counts):
        for lo in range(0, leaf_count, block_chunks):
            hi = min(leaf_count, lo + block_chunks)
            weight = 1.0
            if census is not None:
                weight += _RARITY_BIAS * census.range_rarity(
                    fi, lo, hi, target).mean
            u = _rendezvous_u(peer_id, artifact_id, fi, lo)
            blocks.append((-math.log(u) / weight, fi, lo, hi))
    blocks.sort()
    picked, remaining = [], capacity_chunks
    for _score, fi, lo, hi in blocks:
        if remaining <= 0:
            break
        take = min(hi - lo, remaining)
        picked.append((fi, lo, lo + take))
        remaining -= take
    # Merge adjacent picks in the same file into contiguous ranges.
    picked.sort()
    merged = []
    for fi, lo, hi in picked:
        if merged and merged[-1][0] == fi and merged[-1][2] == lo:
            merged[-1] = (fi, merged[-1][1], hi)
        else:
            merged.append((fi, lo, hi))
    return merged


# --------------------------------------------------------------------------
# Repair jobs + procurement clock (SPEC §5.1).
#
# A repair job is one under-replicated range (capped at one shard),
# the number of *additional independent* copies needed to reach target,
# and the clock parameters it will be priced under. Job IDs are a
# deterministic hash of the job content + epoch, so two nodes deriving
# jobs from the same census and epoch name the same job — announcement
# is permissionless and non-authoritative; identity is content.
#
# The clock is a pure function: rate(tick) rises geometrically from
# start_rate to ceiling_rate and stops there. Providers accept when the
# rate reaches their reservation price; the protocol never pays above
# the ceiling and unspent ceiling stays escrowed. Rates are integers
# (read: wei per GiB-epoch) — no float money anywhere.
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class RepairJob:
    job_id: bytes
    artifact_id: bytes
    file_index: int
    lo: int
    hi: int
    copies_needed: int
    target: int
    epoch: int
    epochs_of_service: int
    min_effective: float
    rarity: float
    existing_holders: tuple     # peers already claiming the range
    start_rate: int
    ceiling_rate: int
    rise_bps: int

    @property
    def chunks(self):
        return self.hi - self.lo

    @property
    def gib(self):
        """Display-only float GiB. Money never flows through this
        (LOW: float ceiling_cost was off by hundreds of wei at ETH
        scale); ceiling_cost/total_cost use integer chunk arithmetic."""
        return self.chunks * LEAF_SIZE / (1 << 30)

    def cost_at_rate(self, rate, copies=1):
        """Integer cost: ceil(copies * chunks*LEAF_SIZE * rate *
        epochs / GiB). Exact at any rate magnitude."""
        _check_int("rate", rate, 0, MAX_RATE)
        _check_int("copies", copies, 0, MAX_TARGET)
        num = (copies * self.chunks * LEAF_SIZE * rate
               * self.epochs_of_service)
        return -(-num // (1 << 30))

    def ceiling_cost(self):
        """Worst-case spend if every copy accepts at the ceiling.
        Integer arithmetic only. This is the number escrow must cover
        before announcing."""
        return self.cost_at_rate(self.ceiling_rate, self.copies_needed)


@dataclass(frozen=True)
class RepairPlan:
    jobs: tuple                 # funded, rarest first
    deferred: tuple             # derived but over budget, rarest first
    ceiling_cost: int           # sum of funded jobs' ceiling_cost()


def _job_id(artifact_id, fi, lo, hi, copies, target, epoch):
    """Length-prefixed job identity (LOW). Typed CensusError — never
    raw OverflowError — on negative/huge epoch/target/range."""
    if not isinstance(artifact_id, (bytes, bytearray)) \
            or len(artifact_id) != 32:
        raise CensusError("artifactId must be 32 bytes")
    _check_int("file_index", fi, 0, _transport.MAX_FILES_PER_ARTIFACT - 1)
    _check_int("lo", lo, 0, _transport.MAX_LEAVES_PER_FILE)
    _check_int("hi", hi, 0, _transport.MAX_LEAVES_PER_FILE)
    _check_int("copies", copies, 1, MAX_TARGET)
    _check_target(target)
    _check_int("epoch", epoch, 0, MAX_EPOCH)
    return hashlib.sha256(
        _JOB_DOMAIN + _lp(artifact_id)
        + fi.to_bytes(8, "big") + lo.to_bytes(8, "big")
        + hi.to_bytes(8, "big") + copies.to_bytes(8, "big")
        + target.to_bytes(8, "big") + epoch.to_bytes(8, "big")).digest()


def generate_repair_jobs(census, target=DEFAULT_TARGET, epoch=0,
                         epochs_of_service=1,
                         max_job_chunks=DEFAULT_MAX_JOB_CHUNKS,
                         start_rate=DEFAULT_START_RATE,
                         ceiling_rate=DEFAULT_CEILING_RATE,
                         rise_bps=DEFAULT_RISE_BPS):
    """Deterministic repair jobs for every under-replicated range,
    rarest first. Long ranges split into <= max_job_chunks jobs; each
    sub-job's copies_needed is recomputed on its own span, so a range
    that is half-dead and half-thin does not over-buy for the thin half."""
    _check_target(target)
    _check_int("epoch", epoch, 0, MAX_EPOCH)
    _check_int("epochs_of_service", epochs_of_service, 1, 1 << 20)
    _check_int("max_job_chunks", max_job_chunks, 1,
               _transport.MAX_LEAVES_PER_FILE)
    _check_clock(start_rate, ceiling_rate, rise_bps)
    jobs = []
    for under in census.under_replicated(target):
        fi = under.file_index
        # Split at holder-count boundaries as well as the size cap: a run
        # that is half-dead (0 copies) and half-thin (2 copies) must not
        # buy 7 copies for the thin half. Adjacent spans needing the same
        # copies re-merge below via the span walk.
        cuts = {under.lo, under.hi}
        for seg in census.segments(fi):
            if under.lo < seg.lo < under.hi:
                cuts.add(seg.lo)
        spans = []
        for lo, hi in zip(sorted(cuts), sorted(cuts)[1:]):
            copies = max(1, math.ceil(
                target - census.range_rarity(fi, lo, hi, target)
                .min_effective))
            if spans and spans[-1][1] == lo and spans[-1][2] == copies \
                    and hi - spans[-1][0] <= max_job_chunks:
                spans[-1] = (spans[-1][0], hi, copies)
            else:
                spans.append((lo, hi, copies))
        for span_lo, span_hi, _copies in spans:
            for lo in range(span_lo, span_hi, max_job_chunks):
                hi = min(span_hi, lo + max_job_chunks)
                rr = census.range_rarity(fi, lo, hi, target)
                holders = set()
                for seg in census.segments(fi):
                    if seg.lo < hi and lo < seg.hi:
                        holders.update(seg.holders)
                copies = max(1, math.ceil(target - rr.min_effective))
                jobs.append(RepairJob(
                    job_id=_job_id(census.artifact_id, fi, lo, hi, copies,
                                   target, epoch),
                    artifact_id=census.artifact_id, file_index=fi, lo=lo, hi=hi,
                    copies_needed=copies, target=target, epoch=epoch,
                    epochs_of_service=epochs_of_service,
                    min_effective=rr.min_effective, rarity=rr.mean,
                    existing_holders=tuple(sorted(holders)),
                    start_rate=start_rate, ceiling_rate=ceiling_rate,
                    rise_bps=rise_bps))
    jobs.sort(key=lambda j: (-j.rarity, j.file_index, j.lo))
    return jobs


def plan_repair(census, budget=None, **job_kwargs):
    """generate_repair_jobs + escrow discipline: with a budget (in rate
    units, total ceiling spend), fund rarest jobs first while their
    ceiling cost fits; the rest are deferred, named, never dropped
    silently. budget=None funds everything derived."""
    jobs = generate_repair_jobs(census, **job_kwargs)
    if budget is None:
        return RepairPlan(tuple(jobs), (),
                          sum(j.ceiling_cost() for j in jobs))
    funded, deferred, spent = [], [], 0
    for job in jobs:
        cost = job.ceiling_cost()
        if spent + cost <= budget:
            funded.append(job)
            spent += cost
        else:
            deferred.append(job)
    return RepairPlan(tuple(funded), tuple(deferred), spent)


def _check_clock(start_rate, ceiling_rate, rise_bps):
    _check_int("start_rate", start_rate, 1, MAX_RATE)
    _check_int("ceiling_rate", ceiling_rate, 1, MAX_RATE)
    if start_rate > ceiling_rate:
        raise CensusError("need 0 < start_rate <= ceiling_rate")
    _check_int("rise_bps", rise_bps, 1, 1_000_000)


def clock_rate(start_rate, ceiling_rate, rise_bps, tick):
    """Rate at a tick: geometric rise, integer arithmetic, capped at
    the ceiling. Pure; tick 0 is the opening (near-zero) rate.

    Bounded work (LOW): tick is capped at MAX_CLOCK_TICKS (typed
    CensusError beyond), rates fit uint256, and two closed-form
    shortcuts avoid the loop entirely when the ceiling is provably
    reached — rate rises by >= 1 per tick, and by a factor
    (1 + rise_bps/10000) per tick once multiplicative. The loop only
    runs while the rate is provably below the ceiling."""
    _check_clock(start_rate, ceiling_rate, rise_bps)
    _check_int("tick", tick, 0, MAX_CLOCK_TICKS)
    if start_rate >= ceiling_rate:
        return ceiling_rate
    if tick >= ceiling_rate - start_rate:
        return ceiling_rate       # +>=1 per tick reaches it
    # Geometric lower bound (exact): with q = 1 + bps/10000 and
    # c = 10000/bps, rate' >= floor(rate*q) implies
    # rate(tick) >= c + (start-c)*q^tick whenever start > c (floor
    # loss is absorbed by the c offset). If that bound clears the
    # ceiling, no loop. Compared in log space to avoid huge powers.
    c = 10000 / rise_bps
    if tick and start_rate > c:
        log_bound = (math.log(start_rate - c)
                     + tick * math.log1p(rise_bps / 10000))
        if log_bound > math.log(ceiling_rate) + 1e-9:
            return ceiling_rate
    rate = start_rate
    for _ in range(tick):
        if rate >= ceiling_rate:
            return ceiling_rate
        rate = max(rate + 1, rate * (10000 + rise_bps) // 10000)
    return min(rate, ceiling_rate)


def price_schedule(start_rate, ceiling_rate, rise_bps,
                   max_ticks=DEFAULT_MAX_TICKS):
    """The full ascending schedule [rate(0), rate(1), ...] up to and
    including the first tick at the ceiling (or max_ticks). Strictly
    increasing until the ceiling — a clock that stalls below ceiling
    would starve repair silently, so every tick rises by at least 1."""
    _check_clock(start_rate, ceiling_rate, rise_bps)
    _check_int("max_ticks", max_ticks, 0, MAX_CLOCK_TICKS)
    rates, rate = [], start_rate
    while len(rates) <= max_ticks:
        rates.append(min(rate, ceiling_rate))
        if rate >= ceiling_rate:
            break
        rate = max(rate + 1, rate * (10000 + rise_bps) // 10000)
    return rates


@dataclass(frozen=True)
class ProviderAsk:
    """A willing provider's reservation price for a repair job, as the
    simulation models it. Only operator_hint (observer-measured) feeds
    diversity; addrs/payout are self-reported and ignored for it (H2),
    kept only to model what a statement would claim."""
    peer: bytes
    ask_rate: int               # min rate (per GiB-epoch) it accepts at
    addrs: tuple = ()
    payout: bytes = b""
    operator_hint: str = None


@dataclass(frozen=True)
class Acceptance:
    peer: bytes
    rate: int                   # clock rate at acceptance tick
    tick: int


@dataclass(frozen=True)
class ClockOutcome:
    job: RepairJob
    acceptances: tuple          # of Acceptance, in acceptance order
    final_rate: int
    ticks_run: int
    filled: bool                # copies_needed acceptances reached

    @property
    def total_cost(self):
        """Simulated spend: sum over acceptances of rate * GiB * epochs,
        rounded up per acceptance. Each provider is paid the rate at
        *its* acceptance tick — early (cheap) acceptors are not repriced
        up to the final rate."""
        return sum(self.job.cost_at_rate(a.rate)
                   for a in self.acceptances)


def simulate_clock(job, asks, max_ticks=DEFAULT_MAX_TICKS):
    """Simulated procurement clock. At each tick, providers whose ask the
    rate has reached accept, cheapest first (peer id breaks ties, so the
    simulation is deterministic), until copies_needed is filled or the
    schedule ends at the ceiling. Existing holders of the range cannot
    sell the network a copy it already counts, and — when operator hints
    or shared payout//24 mark two askers as one operator — only the
    first of that component is accepted: a repair filled by one operator
    wearing seven PeerIds is not filled. Duplicate asks from the SAME
    peer id count once (H5: one PeerId wearing seven ask rows is one
    copy, however the rows differ) — the peer's cheapest ask is the one
    considered. Pure function; no state."""
    schedule = price_schedule(job.start_rate, job.ceiling_rate,
                              job.rise_bps, max_ticks)
    pool = [a for a in asks if a.peer not in job.existing_holders]
    # Cheapest first (deterministic tie-breaks), then one ask per peer:
    # an asker is only ever considered once, and a peer is one copy.
    pool.sort(key=lambda a: (a.ask_rate, a.peer, a.payout, a.addrs,
                             a.operator_hint or ""))
    seen_peers, deduped = set(), []
    for ask in pool:
        if ask.peer not in seen_peers:
            seen_peers.add(ask.peer)
            deduped.append(ask)
    pool = deduped
    accepted, accepted_keys, accepted_peers = [], [], set()
    for tick, rate in enumerate(schedule):
        for ask in list(pool):
            if len(accepted) >= job.copies_needed:
                break
            if ask.ask_rate > rate:
                continue
            keys = diversity_keys(None, ask.operator_hint)
            if ask.peer in accepted_peers:
                continue        # same PeerId as an accepted copy (H5)
            if any(keys & taken for taken in accepted_keys):
                continue        # same operator as an accepted copy
            accepted.append(Acceptance(ask.peer, rate, tick))
            accepted_keys.append(keys)
            accepted_peers.add(ask.peer)
            pool.remove(ask)
        if len(accepted) >= job.copies_needed:
            return ClockOutcome(job, tuple(accepted), rate, tick + 1, True)
    return ClockOutcome(job, tuple(accepted), schedule[-1],
                        len(schedule),
                        len(accepted) >= job.copies_needed)


def apply_simulated_repair(census, outcomes, asks_by_peer,
                           now=None, operator_hints=None):
    """Fold simulated acceptances back into a census: each acceptor
    becomes a statement claiming its job range, merged with the census's
    existing statements (an acceptor already holding other ranges keeps
    them). Returns the new Census — the checkable form of 'the repair
    job filled the range'. Simulation only: real fill requires fetched,
    Merkle-verified bytes and a fresh signed statement (Lane 3)."""
    merged = {s["peer"]: dict(s) for s in census.statements}
    hints = dict(operator_hints or {})
    for outcome in outcomes:
        job = outcome.job
        for acc in outcome.acceptances:
            ask = asks_by_peer[acc.peer]
            if ask.operator_hint:
                hints.setdefault(acc.peer, ask.operator_hint)
            stmt = merged.get(acc.peer)
            if stmt is None:
                stmt = {"peer": acc.peer, "pub": b"", "payout": ask.payout,
                        "artifact": census.artifact_id, "ranges": [],
                        "addrs": list(ask.addrs), "issued": 0,
                        "expires": 1 << 62, "seq": 0}
                merged[acc.peer] = stmt
            ranges = [list(r) for r in stmt["ranges"]]
            ranges.append([job.file_index, job.lo, job.hi])
            # Merge overlaps so the statement stays in transport shape.
            ranges.sort()
            norm = []
            for fi, lo, hi in ranges:
                if norm and norm[-1][0] == fi and lo <= norm[-1][2]:
                    norm[-1][2] = max(norm[-1][2], hi)
                else:
                    norm.append([fi, lo, hi])
            stmt["ranges"] = norm
            stmt["seq"] = stmt.get("seq", 0) + 1
    return census_from_statements(
        list(merged.values()), census.artifact_id,
        census.file_leaf_counts, now=now, operator_hints=hints)
