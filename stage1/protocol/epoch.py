"""Lane 5 epoch accounting prototype — pure, off-chain, NO chain writes.

Implements the locked economics of SPEC §5.7/§6.3/§6.4 as a recomputable
reference calculation (design: ../EPOCH.md):

  * Demand D(A, e) = net non-recoverable ETH spent only: Sponsored fees
    + procurement actually paid away + procurement spread collected.
    Refunded / escrowed principal counts 0. Downloads count 0 (not an
    input type at all).
  * Alpha cap denominator is net FEES only, never procurement principal.
    Counting paid-away principal in the denominator would let a wash
    sponsor pay themselves and extract alpha of it — see EPOCH.md §5.
  * Pool <= alpha * netFees(e), alpha <= 0.15 (LOCKED), and the
    reserve-sourced portion <= 2% of reserve / epoch (LOCKED), and
    pool <= escrow + reserve cap and <= settlement balance.
  * Score is rarity-weighted verified bytes, concave per payout identity
    past the 7 GiB slice tier, seat multiplier applied to the
    rarity-weighted score only — never to raw capacity. A provider with
    zero rarity score earns zero however many seats they hold.
  * Payout Merkle tree with domain-separated leaves binding
    (epochId, payoutAddress, amountWei). Prototype hash is SHA-256;
    the on-chain leaf is PROPOSED keccak256(abi.encode(...)) (SPEC §6.4)
    — hashlib.sha3_256 is NIST SHA-3, NOT keccak, so this module does
    not pretend to produce on-chain leaves. Tree shape (positional,
    RFC 6962 split) is the part meant to carry over.

All money is integer wei. All scores are integer scaled units. No floats
anywhere in the money path: two honest implementations must produce
byte-identical payout sets (SPEC §6.3 determinism requirement).
"""

import hashlib
from dataclasses import dataclass

from . import merkle as _merkle

WEI_PER_ETH = 10 ** 18
GIB = 1024 ** 3
SLICE_TIER_BYTES = 7 * GIB          # SPEC §5.7 entry tier, LOCKED shape
ALPHA_MAX_BPS = 1500                # alpha <= 0.15, LOCKED §5.4
RESERVE_DRAW_MAX_BPS = 200          # <= 2% of reserve / epoch, LOCKED §5.4
SEAT_MULTIPLIER_MAX_BPS = 15000     # PROPOSED cap 1.5x, sim/Wolf-lock pending
BPS = 10000
MAX_LIVE_REPLICAS = 1_000_000       # sanity bound on asserted census count
MAX_VERIFIED_BYTES = 1 << 42        # manifest total-size cap (4 TiB)
MAX_PROOF_LENGTH = 64               # payout-tree depth cap for verifiers


# --------------------------------------------------------------------------
# Demand (SPEC §4): net non-recoverable spend only
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class SponsoredEvent:
    """Stage 0/1 Sponsored(artifactId, sponsor, net, fee, manifestURI).

    Only `fee_wei` is demand: it is gone forever. `net_wei` principal is
    refundable after the lock and counts 0 whether still escrowed or
    already refunded — retroactively, per §5.4.
    """
    artifact_id: bytes
    sponsor: str
    net_wei: int
    fee_wei: int
    epoch: int


@dataclass(frozen=True)
class ProcurementPaidEvent:
    """ETH actually paid away to providers for an artifact (SPEC §4).

    Demand, but NOT net fees: it must never enter the alpha denominator.
    """
    artifact_id: bytes
    amount_wei: int
    epoch: int


@dataclass(frozen=True)
class ProcurementSpreadEvent:
    """Procurement-clock spread actually collected (SPEC §4). Demand;
    treated as a fee for the alpha denominator only if it was collected
    by the protocol and is non-recoverable — caller asserts that by
    using this type rather than ProcurementPaidEvent."""
    artifact_id: bytes
    amount_wei: int
    epoch: int


@dataclass(frozen=True)
class RefundEvent:
    """Refunded sponsorship principal. Demand contribution: exactly 0.
    Present as a type so indexers can feed the full event stream and the
    zero is explicit, not an omission."""
    artifact_id: bytes
    sponsor: str
    amount_wei: int
    epoch: int


def _check_amount(name, value):
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} must be a non-negative int (wei), got {value!r}")


def compute_demand(events, epoch):
    """D(A, epoch) in wei, per artifact. Only events in `epoch` count;
    demand is attributed to the epoch the spend became non-recoverable."""
    demand = {}
    for ev in events:
        if ev.epoch != epoch:
            continue
        if isinstance(ev, SponsoredEvent):
            _check_amount("fee_wei", ev.fee_wei)
            _check_amount("net_wei", ev.net_wei)
            amount = ev.fee_wei
        elif isinstance(ev, (ProcurementPaidEvent, ProcurementSpreadEvent)):
            _check_amount("amount_wei", ev.amount_wei)
            amount = ev.amount_wei
        elif isinstance(ev, RefundEvent):
            _check_amount("amount_wei", ev.amount_wei)
            amount = 0
        else:
            raise TypeError(f"unknown demand event type: {type(ev).__name__}")
        if amount:
            demand[ev.artifact_id] = demand.get(ev.artifact_id, 0) + amount
    return demand


def net_fees(events, epoch):
    """netFees(epoch): the alpha-cap denominator. Sponsorship fees plus
    collected procurement spread ONLY. Procurement principal paid away
    is excluded on purpose — including it breaks anti-wash (EPOCH.md §5).
    """
    total = 0
    for ev in events:
        if ev.epoch != epoch:
            continue
        if isinstance(ev, SponsoredEvent):
            _check_amount("fee_wei", ev.fee_wei)
            total += ev.fee_wei
        elif isinstance(ev, ProcurementSpreadEvent):
            _check_amount("amount_wei", ev.amount_wei)
            total += ev.amount_wei
    return total


# --------------------------------------------------------------------------
# Scoring (SPEC §5.7): rarity-weighted, concave past 7 GiB, seat on rarity
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class ProviderSlice:
    """One provider's verified contribution for one artifact in an epoch.

    verified_bytes: bytes that passed possession challenges (§5.3).
    live_replicas:  census count for the ranges held (incl. self), >= 1.
    possession_bps / service_bps: challenge pass rate / audit factor.
    seat_multiplier_bps: 10000 = no seat. Applied to rarity score only.
    file_index / range_lo / range_hi: range identity of the slice
    (leaf range [range_lo, range_hi) of one file). All three set, or
    all three left at the -1 "unidentified" sentinel. Identified slices
    get duplicate/overlap rejection and a live_replicas consistency
    check against the other claimants in the same scoring set (H4);
    unidentified slices are limited to one per (payout, artifact), so
    the same bytes cannot be submitted twice under two rows. Either
    way these are caller-asserted inputs: settlement must derive them
    from (censusHash, transcriptsRoot, stake snapshot), not trust the
    assertion (EPOCH.md §2/§8 — epoch-money gate).
    """
    payout_address: str
    artifact_id: bytes
    verified_bytes: int
    live_replicas: int
    possession_bps: int = BPS
    service_bps: int = BPS
    seat_multiplier_bps: int = BPS
    file_index: int = -1
    range_lo: int = -1
    range_hi: int = -1

    @property
    def has_range_identity(self):
        return self.file_index >= 0


def scarcity_bps(live_replicas):
    """PROPOSED rarity weight: 1/live_replicas, in bps. The 1st copy is
    worth 10000, the 7th (custody threshold) ~1428, the 500th 20 (~0).
    Exact curve is sim/Wolf-lock; the shape (->0 as replicas grow) is
    the §5.7 requirement."""
    if (not isinstance(live_replicas, int)
            or isinstance(live_replicas, bool)
            or not 1 <= live_replicas <= MAX_LIVE_REPLICAS):
        raise ValueError(
            f"live_replicas must be an int in [1, {MAX_LIVE_REPLICAS}] "
            f"(provider itself is live), got {live_replicas!r}")
    return BPS // live_replicas


def concave_bytes(rarity_weighted_bytes, tier_bytes=SLICE_TIER_BYTES):
    """Diminishing returns per identity past the 7 GiB slice tier.

    Linear to the tier, then tier + excess*tier/(excess+tier): marginal
    rate 1 at the tier, decaying toward 0, asymptote 2*tier. Integer
    arithmetic only (a log curve would need a pinned fixed-point spec
    to stay byte-identical across implementations)."""
    _check_amount("rarity_weighted_bytes", rarity_weighted_bytes)
    if rarity_weighted_bytes <= tier_bytes:
        return rarity_weighted_bytes
    excess = rarity_weighted_bytes - tier_bytes
    return tier_bytes + (excess * tier_bytes) // (excess + tier_bytes)


def seat_multiplier_bps(staked_mnst_milli):
    """PROPOSED bounded-concave seat curve: 1 + 0.5 * s/(s + 1 MNST),
    capped at 1.5x. Input is milli-MNST (1000 = 1 MNST; min stake is
    0.1 MNST = 100). Curve and cap are sim/Wolf-lock parameters; the
    bounds (no-seat = 1.0x, never unbounded) are the design rule."""
    _check_amount("staked_mnst_milli", staked_mnst_milli)
    bonus = (5000 * staked_mnst_milli) // (staked_mnst_milli + 1000)
    return min(SEAT_MULTIPLIER_MAX_BPS, BPS + bonus)


def _check_slice(s):
    """Validate one ProviderSlice's asserted inputs (H4). Returns the
    normalized payout address. Fail-closed: anything out of shape is a
    ValueError, never a silently-scored slice."""
    addr = _norm_address(s.payout_address)
    if not isinstance(s.artifact_id, (bytes, bytearray)) \
            or len(s.artifact_id) != 32:
        raise ValueError("artifact_id must be 32 bytes")
    _check_amount("verified_bytes", s.verified_bytes)
    if s.verified_bytes > MAX_VERIFIED_BYTES:
        raise ValueError("verified_bytes exceeds manifest total-size cap")
    scarcity_bps(s.live_replicas)      # type + range validation
    for name in ("possession_bps", "service_bps"):
        v = getattr(s, name)
        if not isinstance(v, int) or isinstance(v, bool) \
                or not (0 <= v <= BPS):
            raise ValueError(f"{name} must be an int in [0, {BPS}], got {v!r}")
    if not isinstance(s.seat_multiplier_bps, int) \
            or isinstance(s.seat_multiplier_bps, bool) \
            or not (BPS <= s.seat_multiplier_bps <= SEAT_MULTIPLIER_MAX_BPS):
        raise ValueError(
            f"seat_multiplier_bps must be an int in [{BPS}, "
            f"{SEAT_MULTIPLIER_MAX_BPS}], got {s.seat_multiplier_bps!r}")
    identity = (s.file_index, s.range_lo, s.range_hi)
    if identity != (-1, -1, -1):
        if not all(isinstance(x, int) and not isinstance(x, bool)
                   for x in identity) \
                or s.file_index < 0 or not 0 <= s.range_lo < s.range_hi:
            raise ValueError(
                "range identity must be file_index >= 0 and "
                "0 <= range_lo < range_hi, or all -1 (unidentified)")
        if s.verified_bytes > (s.range_hi - s.range_lo) * _merkle.LEAF_SIZE:
            raise ValueError(
                "verified_bytes exceeds the identified range's size")
    return addr


def provider_scores(slices):
    """Aggregate slices per payout identity -> integer score.

    Order matters (SPEC §5.7): rarity-weight each slice, sum per
    identity, apply concavity to the identity total (so splitting one
    disk across artifacts does not reset the tier), then apply the seat
    multiplier to that rarity score. Capacity with zero rarity (fully
    saturated replicas / failed challenges) scores zero at any seat
    multiplier.

    Duplicate/overlap discipline (H4): the same bytes must not score
    twice. Identified slices (range identity set) may not overlap
    another slice of the same payout+artifact+file; unidentified
    slices are limited to one per (payout, artifact) — aggregate, or
    identify the ranges. And an identified slice's asserted
    live_replicas must be at least the number of distinct payout
    identities claiming an overlapping range in this scoring set, so
    N providers cannot each assert sole-copy scarcity (live_replicas=1)
    for the same range. What this cannot check: claimants omitted from
    the set, and splitting across payout identities (free addresses
    reset concavity — EPOCH.md §2, epoch-money gate).
    """
    slices = list(slices)
    addrs = [_check_slice(s) for s in slices]

    unidentified = set()
    for s, addr in zip(slices, addrs):
        if not s.has_range_identity:
            key = (addr, bytes(s.artifact_id))
            if key in unidentified:
                raise ValueError(
                    "duplicate unidentified slice for payout+artifact; "
                    "aggregate it or give slices range identity")
            unidentified.add(key)
    for i, (s, addr) in enumerate(zip(slices, addrs)):
        if not s.has_range_identity:
            continue
        claimants = {addr}
        for j, (t, t_addr) in enumerate(zip(slices, addrs)):
            if j == i or not t.has_range_identity \
                    or bytes(t.artifact_id) != bytes(s.artifact_id) \
                    or t.file_index != s.file_index \
                    or t.range_lo >= s.range_hi or s.range_lo >= t.range_hi:
                continue
            if t_addr == addr:
                raise ValueError(
                    "overlapping slices for one payout+artifact+file: "
                    "the same bytes would score twice")
            claimants.add(t_addr)
        if s.live_replicas < len(claimants):
            raise ValueError(
                f"live_replicas={s.live_replicas} asserted but "
                f"{len(claimants)} payout identities claim overlapping "
                f"ranges in this scoring set")

    rarity = {}
    seat = {}
    for s, addr in zip(slices, addrs):
        if addr in seat and seat[addr] != s.seat_multiplier_bps:
            raise ValueError(f"inconsistent seat multiplier for {addr}")
        seat[addr] = s.seat_multiplier_bps
        weighted = (s.verified_bytes * scarcity_bps(s.live_replicas)
                    * s.possession_bps * s.service_bps) // (BPS ** 3)
        rarity[addr] = rarity.get(addr, 0) + weighted
    return {addr: concave_bytes(r) * seat[addr] // BPS
            for addr, r in rarity.items()}


# --------------------------------------------------------------------------
# Allocation under the locked caps (SPEC §6.3)
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Allocation:
    payouts: dict          # payout_address -> wei (positive amounts only)
    pool_wei: int          # total actually allocated (<= every cap)
    alpha_cap_wei: int
    reserve_cap_wei: int
    reserve_sourced_wei: int
    escrow_sourced_wei: int
    unallocated_wei: int   # floor-division dust; stays in pool, never swept


def allocate(slices, *, net_fees_wei, reserve_wei, escrow_wei,
             settlement_balance_wei, alpha_bps=ALPHA_MAX_BPS):
    """Deterministic epoch payout set. Most restrictive cap wins:

      pool <= alpha * netFees        (alpha <= 0.15 LOCKED)
      reserve portion <= 2% reserve  (LOCKED)
      pool <= reserve cap + escrow   (per-artifact escrow is the caller's
                                      aggregate; see EPOCH.md §3)
      pool <= settlement balance     (solvency by construction)

    Floor at every division; remainder is unallocated dust.
    """
    if not (0 <= alpha_bps <= ALPHA_MAX_BPS):
        raise ValueError(f"alpha_bps must be in [0, {ALPHA_MAX_BPS}] "
                         f"(alpha <= 0.15 LOCKED), got {alpha_bps}")
    for name, v in (("net_fees_wei", net_fees_wei), ("reserve_wei", reserve_wei),
                    ("escrow_wei", escrow_wei),
                    ("settlement_balance_wei", settlement_balance_wei)):
        _check_amount(name, v)

    alpha_cap = net_fees_wei * alpha_bps // BPS
    reserve_cap = reserve_wei * RESERVE_DRAW_MAX_BPS // BPS
    pool_cap = min(alpha_cap, reserve_cap + escrow_wei, settlement_balance_wei)

    scores = provider_scores(slices)
    total_score = sum(scores.values())
    payouts = {}
    if pool_cap > 0 and total_score > 0:
        for addr in sorted(scores):
            amount = pool_cap * scores[addr] // total_score
            if amount > 0:
                payouts[addr] = amount
    pool = sum(payouts.values())
    reserve_sourced = min(pool, reserve_cap)
    return Allocation(
        payouts=payouts,
        pool_wei=pool,
        alpha_cap_wei=alpha_cap,
        reserve_cap_wei=reserve_cap,
        reserve_sourced_wei=reserve_sourced,
        escrow_sourced_wei=pool - reserve_sourced,
        unallocated_wei=pool_cap - pool,
    )


# --------------------------------------------------------------------------
# Payout Merkle tree (SPEC §6.4 shape; SHA-256 prototype hash)
# --------------------------------------------------------------------------

_LEAF_DOMAIN = b"modelnet/epoch-payout-leaf/v1"
_EMPTY_DOMAIN = b"modelnet/epoch-payout-empty/v1"


def _norm_address(address):
    if not isinstance(address, str):
        raise ValueError(f"payout address must be str, got {type(address).__name__}")
    a = address.lower()
    if len(a) != 42 or not a.startswith("0x"):
        raise ValueError(f"payout address must be 0x + 40 hex chars: {address!r}")
    try:
        bytes.fromhex(a[2:])
    except ValueError:
        raise ValueError(f"payout address is not hex: {address!r}")
    return a


def payout_leaf_hash(epoch_id, payout_address, amount_wei):
    """Domain-separated leaf binding epoch, payee, and amount, so a proof
    cannot be replayed across epochs, payees, or amounts. Out-of-range
    epoch/amount raise ValueError (never OverflowError)."""
    _check_amount("epoch_id", epoch_id)
    _check_amount("amount_wei", amount_wei)
    if epoch_id >= 1 << 64:
        raise ValueError("epoch_id must fit uint64")
    if amount_wei >= 1 << 256:
        raise ValueError("amount_wei must fit uint256")
    addr = _norm_address(payout_address)
    return hashlib.sha256(
        _LEAF_DOMAIN
        + epoch_id.to_bytes(8, "big")
        + bytes.fromhex(addr[2:])
        + amount_wei.to_bytes(32, "big")
    ).digest()


class PayoutTree:
    """Positional Merkle tree over payout leaves sorted by address.

    Duplicate payees are rejected: allocation aggregates per identity
    first, and a tree with two leaves for one payee is exactly the
    double-count fraud proof type (b) in SPEC §6.5.
    """

    def __init__(self, epoch_id, payouts):
        _check_amount("epoch_id", epoch_id)
        self.epoch_id = epoch_id
        items = []
        seen = set()
        for addr, amount in payouts.items():
            norm = _norm_address(addr)
            if norm in seen:
                raise ValueError(f"duplicate payout leaf for {norm}")
            seen.add(norm)
            _check_amount("amount_wei", amount)
            if amount == 0:
                raise ValueError("zero-amount payout leaf is not claimable; omit it")
            items.append((norm, amount))
        items.sort()
        self.items = items
        self.leaf_hashes = [payout_leaf_hash(epoch_id, a, amt)
                            for a, amt in items]
        self.root = (_merkle.root_from_leaf_hashes(self.leaf_hashes)
                     if self.leaf_hashes
                     else hashlib.sha256(_EMPTY_DOMAIN).digest())
        self.total_wei = sum(amt for _, amt in items)

    def proof_for(self, payout_address):
        addr = _norm_address(payout_address)
        for i, (a, amount) in enumerate(self.items):
            if a == addr:
                return {
                    "epoch_id": self.epoch_id,
                    "payout_address": addr,
                    "amount_wei": amount,
                    "leaf_index": i,
                    "leaf_count": len(self.items),
                    "proof": _merkle.generate_proof(self.leaf_hashes, i),
                }
        raise KeyError(f"no payout leaf for {addr}")


def _root_from_leaf_hash(leaf_hash, index, proof, leaf_count):
    if leaf_count == 1:
        if proof:
            raise ValueError("unexpected proof for single leaf")
        return leaf_hash
    k = _merkle._split(leaf_count)
    if not proof:
        raise ValueError("truncated proof")
    if index < k:
        sub = _root_from_leaf_hash(leaf_hash, index, proof[:-1], k)
        return _merkle.node_hash(sub, proof[-1])
    sub = _root_from_leaf_hash(leaf_hash, index - k, proof[:-1], leaf_count - k)
    return _merkle.node_hash(proof[-1], sub)


def verify_payout_proof(root, epoch_id, payout_address, amount_wei,
                        leaf_index, proof, leaf_count):
    """True iff (epoch, payee, amount) is the leaf at leaf_index under root.

    Never raises (M5): any tampering or malformed input — out-of-range
    epoch/amount, non-int index/count, oversized or non-bytes proof,
    wrong-length root — returns False. Proof length is capped before
    any recursion, so a hostile proof cannot exhaust the stack."""
    try:
        if not isinstance(root, (bytes, bytearray)) or len(root) != 32:
            return False
        for v in (leaf_index, leaf_count):
            if not isinstance(v, int) or isinstance(v, bool):
                return False
        if not (0 <= leaf_index < leaf_count) or leaf_count > (1 << 64):
            return False
        if not isinstance(proof, (list, tuple)) \
                or len(proof) > MAX_PROOF_LENGTH \
                or not all(isinstance(h, (bytes, bytearray)) and len(h) == 32
                           for h in proof):
            return False
        leaf = payout_leaf_hash(epoch_id, payout_address, amount_wei)
        return _root_from_leaf_hash(
            leaf, leaf_index, [bytes(h) for h in proof],
            leaf_count) == bytes(root)
    except (ValueError, TypeError, OverflowError, RecursionError):
        return False


# --------------------------------------------------------------------------
# Challenge sampling (SPEC §5.3 seed; language-independent derivation)
# --------------------------------------------------------------------------

def challenge_indices(seed_material, count, ranges):
    """Deterministically sample `count` leaf indices within ranges
    [(start, end), ...] from seed_material bytes.

    Hash-counter rejection sampling, NOT random.Random: the epoch bundle
    must be recomputable byte-identically by a stranger in any language
    (SPEC §6.3/§7). slices.sample_indices (Mersenne) is v0.1 demo-grade
    and must not be the settlement sampling rule.
    """
    pool = []
    for start, end in sorted(ranges):
        if end > start:
            pool.extend(range(start, end))
    if not pool or count <= 0:
        return []
    n = len(pool)
    limit = (1 << 64) - ((1 << 64) % n)   # rejection bound, no modulo bias
    out = []
    counter = 0
    while len(out) < count:
        digest = hashlib.sha256(
            b"modelnet/challenge-sample/v1" + seed_material
            + counter.to_bytes(8, "big")).digest()
        counter += 1
        for off in range(0, 32, 8):
            x = int.from_bytes(digest[off:off + 8], "big")
            if x < limit:
                out.append(pool[x % n])
                if len(out) == count:
                    break
    return out


def challenge_seed(prevrandao, epoch_id, artifact_id, payout_address):
    """Seed material binding the prevrandao draw to one assignment, so a
    seed cannot be replayed across epochs/artifacts/providers. Bias
    analysis of prevrandao itself: EPOCH.md §6."""
    if not isinstance(prevrandao, (bytes, bytearray)) or len(prevrandao) != 32:
        raise ValueError("prevrandao must be 32 bytes")
    addr = _norm_address(payout_address)
    return hashlib.sha256(
        b"modelnet/challenge-seed/v1" + bytes(prevrandao)
        + epoch_id.to_bytes(8, "big") + artifact_id
        + bytes.fromhex(addr[2:])).digest()


# --------------------------------------------------------------------------
# Claim gas floor-case model (EPOCH.md §4) — estimates, not measurements
# --------------------------------------------------------------------------

def claim_gas_estimate(leaf_count):
    """Estimated L1 gas for one pull-claim tx. Component model, PROPOSED
    constants to be replaced by Huff measurements before any deployment:

      21000  tx intrinsic
      ~2600  cold account access (settlement contract / payee)
      ~2100  cold SLOAD of epoch root
      20000  SSTORE claimed-bitmap word (zero->nonzero; amortizes across
             claims sharing a 256-leaf word, worst case per claim here)
       9000  value-bearing CALL to payee
      calldata: selector + epoch/amount/index + proof hashes, 16 gas/byte
      keccak per tree level + execution overhead allowance
    """
    if leaf_count < 1:
        raise ValueError("leaf_count must be >= 1")
    depth = max(0, (leaf_count - 1).bit_length())
    calldata_bytes = 4 + 32 * 4 + 32 * depth
    breakdown = {
        "intrinsic": 21000,
        "cold_access": 2600,
        "root_sload": 2100,
        "claimed_sstore": 20000,
        "value_call": 9000,
        "calldata": calldata_bytes * 16,
        "hashing_and_execution": 2000 + depth * 200,
        "proof_depth": depth,
    }
    breakdown["total"] = sum(v for k, v in breakdown.items()
                             if k != "proof_depth")
    return breakdown


def floor_case(seats, sponsor_eth_each_wei, providers, gas_price_gwei):
    """Floor-case epoch economics: every seat sponsors `sponsor_eth_each`
    gross (3% fee), pool = alpha_max * netFees, split equally across
    providers (equal split is the generous case for the median peer),
    one L1 claim each. Returns wei figures for EPOCH.md §4's table."""
    _check_amount("sponsor_eth_each_wei", sponsor_eth_each_wei)
    if seats < 1 or providers < 1:
        raise ValueError("seats and providers must be >= 1")
    fee_each = sponsor_eth_each_wei * 3 // 100
    fees = fee_each * seats
    pool = fees * ALPHA_MAX_BPS // BPS
    per_provider = pool // providers
    gas = claim_gas_estimate(providers)["total"]
    claim_cost = gas * gas_price_gwei * 10 ** 9
    return {
        "seats": seats,
        "providers": providers,
        "net_fees_wei": fees,
        "pool_wei": pool,
        "per_provider_wei": per_provider,
        "claim_gas": gas,
        "claim_cost_wei": claim_cost,
        "claim_share_bps": (claim_cost * BPS // per_provider
                            if per_provider else None),
        "net_after_claim_wei": per_provider - claim_cost,
    }
