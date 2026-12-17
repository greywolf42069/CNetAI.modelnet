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

ARITHMETIC-ONLY CUSTODY (v0.3 gate H2): the effective count and the
in_custody() predicate are arithmetic over self-reported claims. Seven
free PeerIds with empty payout and no addresses — or fabricated distinct
/24s, which are never checked against anything — reach effective 7.0 and
in_custody() == True for one operator. Effective count is therefore NOT
custody evidence, and no downstream consumer (epoch scoring, repair
escrow, any public claim) may treat it as such until diversity hints are
observer-measured (observed connection address / ASN / uptime) and
possession is challenge-verified. The word "custody" must not leave this
prototype until then. See CENSUS.md §6.

The three counts, kept distinct everywhere (conflating them is how fake
custody happens):

  * raw count       — distinct PeerIds claiming a chunk. Ground-truth
                      checkable; also trivially Sybil-inflated.
  * effective count — raw holders grouped into diversity components
                      (shared payout address, shared public /24 (v6 /64),
                      or a shared observer-supplied operator hint); a
                      component of n holders contributes sqrt(n), not n.
                      Custody, under-replication, and rarity are computed
                      on the effective count. See diversity_keys() for
                      exactly what does and does not link two peers.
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
import ipaddress
import math
from dataclasses import dataclass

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


# --------------------------------------------------------------------------
# Diversity keys — the Sybil discount heuristic, in full.
#
# A holder carries up to three diversity keys:
#   * an operator hint supplied by the *observer* (operator_hints mapping,
#     e.g. ASN or correlated-uptime cluster id from Lane 3 observation).
#     Hints are never read from the statement itself — self-reported
#     diversity is worthless (SPEC §5.5: "as observed, never self-reported").
#   * payout address (non-empty): one operator collecting for many PeerIds
#     is the cheapest Sybil tell there is (SPEC §5.5 names it first).
#   * ONE public IPv4 /24 or IPv6 /64, from the first *direct* multiaddr
#     in the statement that carries one: one rack / one VPS subnet
#     fronting many PeerIds. At most one addr key per peer, ever — see
#     the anti-bridging rule below.
#
# ANTI-BRIDGING (v0.3 gate H1): linkage is NOT transitive union-find.
# Each holder joins exactly ONE component, chosen by its highest-priority
# key that at least one other holder shares (observer hint > payout >
# addr prefix; a key nobody else shares links nothing). One statement
# therefore cannot merge other holders into each other: an attacker
# listing addrs inside seven honest holders' /24s contributes one addr
# key and joins one honest component (effective 6 + sqrt(2), custody
# arithmetic intact), instead of collapsing all seven into sqrt(8).
# Likewise a peer carrying both a payout key and an addr key bridges
# neither group into the other — it sits in one. The cost, stated
# plainly: genuine chain linkage (A shares payout with B, B shares /24
# with C) is discounted less than transitive closure would. That errs
# toward a higher effective count, which is exactly why effective count
# is arithmetic only, not custody evidence (H2, module docstring).
#
# Deliberately NOT linking:
#   * relay addresses (/p2p-circuit): the IP is the relay's, shared by
#     unrelated NATed peers by design. Counting it would punish exactly
#     the home-node supply §5.7 wants.
#   * private / loopback / link-local / CGNAT addresses: 192.168.1.0/24
#     is a million different households, not one operator.
#   * absence of evidence: a peer with no payout and no direct address
#     forms its own component and counts a full 1.0. That is a known,
#     documented bypass (omit hints, dodge the discount) — closing it
#     requires observer-side address/ASN data from a live transport,
#     which this prototype does not have. See CENSUS.md honest limits.
#
# A component of n holders contributes sqrt(n) effective replicas:
# 1 -> 1.0, 2 -> 1.41, 4 -> 2.0, 7 -> 2.65, 49 -> 7.0. Concave, so
# splitting one operator into more PeerIds buys ever less census, but
# never zero — a genuinely large honest operator (university, co-op)
# still counts for something. The exponent is a PROPOSED parameter.
# --------------------------------------------------------------------------

_NON_OPERATOR_V4 = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",   # RFC 1918
    "127.0.0.0/8", "169.254.0.0/16",                    # loopback, link-local
    "100.64.0.0/10",                                    # CGNAT shared space
    "0.0.0.0/8",
)]
_NON_OPERATOR_V6 = [ipaddress.ip_network(n) for n in (
    "::1/128", "fe80::/10", "fc00::/7", "::/128",
)]


def _addr_prefix_key(addr):
    """Diversity key for one multiaddr string, or None if the address
    carries no operator signal (relay, private, dns, malformed)."""
    if not isinstance(addr, str) or "/p2p-circuit" in addr:
        return None
    parts = addr.split("/")
    # ['', 'ip4', 'a.b.c.d', 'tcp', '4001', ...]
    if len(parts) < 3:
        return None
    proto, host = parts[1], parts[2]
    try:
        if proto == "ip4":
            ip = ipaddress.IPv4Address(host)
            if any(ip in net for net in _NON_OPERATOR_V4):
                return None
            return ("net4", str(ipaddress.IPv4Network(
                (int(ip) & 0xFFFFFF00, 24))))
        if proto == "ip6":
            ip = ipaddress.IPv6Address(host)
            if any(ip in net for net in _NON_OPERATOR_V6):
                return None
            return ("net6", str(ipaddress.IPv6Network(
                (int(ip) & (((1 << 64) - 1) << 64), 64))))
    except ValueError:
        return None
    return None


def diversity_keys(stmt, operator_hint=None):
    """Diversity keys for one statement's peer: at most one operator-hint
    key, one payout key, and ONE addr-prefix key (the first direct public
    multiaddr that carries one; the rest of the self-reported addr list
    is ignored for diversity). The one-addr cap is the H1 anti-bridging
    rule: a statement listing addrs in many /24s must not link those
    /24s' holders to each other. operator_hint is observer-supplied
    (ASN, uptime cluster, ...); it is never taken from the statement."""
    keys = set()
    payout = stmt.get("payout") or b""
    if payout:
        keys.add(("payout", bytes(payout)))
    for addr in stmt.get("addrs") or ():
        key = _addr_prefix_key(addr)
        if key is not None:
            keys.add(key)
            break           # one addr key per peer — never bridge /24s
    if operator_hint:
        keys.add(("operator", str(operator_hint)))
    return keys


# Component-assignment priority: observer-measured hint beats the
# self-reported payout claim, which beats the self-reported addr prefix.
_KEY_PRIORITY = {"operator": 0, "payout": 1, "net4": 2, "net6": 2}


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


def rarity_score(effective, target=DEFAULT_TARGET):
    """Scarcity weight of a chunk in [0, 1] (SPEC §5.7 chunkWeight shape):
    0 at/above target, 1 at zero replicas, quadratic in between so the
    last missing copies are worth steeply more than the first surplus."""
    if target <= 0:
        raise CensusError("target must be positive")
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
                 statements, rejected=0):
        self.artifact_id = bytes(artifact_id)
        self.file_leaf_counts = tuple(file_leaf_counts)
        self._segments = segments_by_file     # file_index -> [Segment]
        self.statements = tuple(statements)   # deduped, counted statements
        self.rejected = rejected              # envelopes refused upstream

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

    def in_custody(self, target=DEFAULT_TARGET):
        """Arithmetic predicate ONLY (H2): minimum per-chunk *effective*
        count reaches target, over self-reported claims. This is not
        custody evidence — seven free PeerIds satisfy it (module
        docstring) — and must not be quoted outside the prototype as
        "the artifact is in custody" until observer-measured diversity
        hints and possession challenges exist. Raw custody is
        deliberately not offered as a predicate either."""
        return self.total_chunks > 0 and self.min_counts()[1] >= target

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
        if target <= 0:
            raise CensusError("target must be positive")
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
                           now=None, operator_hints=None, rejected=0):
    """Build a Census from verified statement dicts. operator_hints maps
    peer id bytes -> observer-supplied hint (ASN / cluster id)."""
    if len(artifact_id) != 32:
        raise CensusError("artifactId must be 32 bytes")
    counts = [int(c) for c in file_leaf_counts]
    if any(c < 0 for c in counts):
        raise CensusError("leaf counts must be non-negative")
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
                  rejected=rejected)


def census_from_envelopes(envelopes, artifact_id, file_leaf_counts,
                          now=None, operator_hints=None):
    """Verify each signed envelope (transport.verify_provider_statement)
    and census the survivors. Unverifiable/expired envelopes are refused
    and counted in Census.rejected, never silently counted."""
    stmts, rejected = [], 0
    for env in envelopes:
        try:
            stmts.append(_transport.verify_provider_statement(env, now=now))
        except _transport.TransportError:
            rejected += 1
    return census_from_statements(stmts, artifact_id, file_leaf_counts,
                                  now=now, operator_hints=operator_hints,
                                  rejected=rejected)


def census_from_store(store, artifact_id, file_leaf_counts,
                      now=None, operator_hints=None):
    """Census from a transport.ProviderRecordStore's local view. The
    store already verified and expiry-pruned its records; the census is
    exactly as honest as that local view (a partitioned node sees a
    smaller swarm — SPEC §3: partition alone degrades to fewer replicas
    visible; Sybil claims remain the false-custody vector, H2)."""
    stmts = store.providers_for_artifact(artifact_id, now=now)
    return census_from_statements(stmts, artifact_id, file_leaf_counts,
                                  now=now, operator_hints=operator_hints)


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
    digest = hashlib.sha256(
        _RENDEZVOUS_DOMAIN + bytes(peer_id) + bytes(artifact_id)
        + file_index.to_bytes(4, "big")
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
    if capacity_chunks <= 0:
        raise CensusError("capacity_chunks must be positive")
    if block_chunks <= 0:
        raise CensusError("block_chunks must be positive")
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
        return self.chunks * LEAF_SIZE / (1 << 30)

    def ceiling_cost(self):
        """Worst-case spend if every copy accepts at the ceiling:
        copies * GiB * ceiling_rate * epochs, rounded up to whole units.
        This is the number escrow must cover before announcing."""
        return math.ceil(self.copies_needed * self.gib
                         * self.ceiling_rate * self.epochs_of_service)


@dataclass(frozen=True)
class RepairPlan:
    jobs: tuple                 # funded, rarest first
    deferred: tuple             # derived but over budget, rarest first
    ceiling_cost: int           # sum of funded jobs' ceiling_cost()


def _job_id(artifact_id, fi, lo, hi, copies, target, epoch):
    return hashlib.sha256(
        _JOB_DOMAIN + bytes(artifact_id)
        + fi.to_bytes(4, "big") + lo.to_bytes(8, "big")
        + hi.to_bytes(8, "big") + copies.to_bytes(4, "big")
        + target.to_bytes(4, "big") + epoch.to_bytes(8, "big")).digest()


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
    if max_job_chunks <= 0 or epochs_of_service <= 0:
        raise CensusError("job size / service epochs must be positive")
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
    if not (0 < start_rate <= ceiling_rate):
        raise CensusError("need 0 < start_rate <= ceiling_rate")
    if rise_bps <= 0:
        raise CensusError("rise_bps must be positive")


def clock_rate(start_rate, ceiling_rate, rise_bps, tick):
    """Rate at a tick: geometric rise, integer arithmetic, capped at the
    ceiling. Pure; tick 0 is the opening (near-zero) rate."""
    _check_clock(start_rate, ceiling_rate, rise_bps)
    if tick < 0:
        raise CensusError("tick must be non-negative")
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
    simulation models it. addrs/payout/operator_hint feed the post-repair
    census so Sybil acceptances discount exactly like existing holders."""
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
        return sum(math.ceil(a.rate * self.job.gib
                             * self.job.epochs_of_service)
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
            keys = diversity_keys(
                {"payout": ask.payout, "addrs": list(ask.addrs)},
                ask.operator_hint)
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
