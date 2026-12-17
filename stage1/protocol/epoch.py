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
  * Score is rarity-weighted verified bytes, concave per OPERATOR
    COMPONENT past the 7 GiB slice tier, seat multiplier applied to
    the rarity-weighted score only — never to raw capacity. Identity
    splitting is structurally priced (H4): operator_components is a
    MANDATORY argument covering every payout identity (identities the
    observer cannot attribute share one unattributed component), and
    the per-identity bond/challenge cost is PROPORTIONAL to rarity,
    so a split's pre-concavity total is identical to the single
    identity's at any scale and the shared concavity curve is bought
    once, not per identity (proof in provider_scores). A provider
    with zero rarity score earns zero however many seats they hold.
  * Demand events carry chain provenance (txHash, logIndex,
    blockNumber, chainId, typed source contract+event signature);
    duplicates dedupe by provenance, conflicting provenance rejects,
    the epoch is DERIVED from block number, Sponsored fees must match
    the contract's exact 3% rule, and procurement principal cannot be
    reclassified as spread (source-signature binding, M4).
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

import bisect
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
MAX_CHALLENGE_COUNT = 10_000        # challenge_indices count cap (M5)
MAX_RANGES = 1024
# Epoch derivation: 7-day epochs at 12s blocks (EPOCH.md §4, PROPOSED).
DEFAULT_BLOCKS_PER_EPOCH = 50_400
DEFAULT_GENESIS_BLOCK = 0
# Sponsorship fee rule (SponsorshipVault): fee = floor(gross*3/100).
FEE_NUMERATOR = 3
FEE_DENOMINATOR = 100
# Per-identity bond/challenge cost as a PROPORTION of rarity (H4),
# deducted from every payout identity's rarity before seat/concavity.
# The previous flat cost (6.8e9 score units) priced only the measured
# 70 GiB case: against a saturating concave curve (asymptote 2*tier)
# splitting 140 GiB as 10x14 GiB netted 5.58x and 700 GiB as 10x70
# netted 9.50x one identity, while the flat toll zeroed an honest
# 7 GiB slice at the target replication of 7 (rarity ~1 GiB). A
# proportional cost has neither failure: it scales with the holding
# being split, and any positive-rarity slice keeps (1 - bps/BPS) of
# its rarity. Combined with mandatory operator-component concavity
# (provider_scores), splitting is partition-invariant at ANY scale.
# PROPOSED parameter (10%): sim/Wolf-lock sets the real bond/
# challenge denomination; the split-proof property holds for every
# value in [0, BPS).
DEFAULT_IDENTITY_COST_BPS = 1000
# Sentinel component for identities the observer cannot attribute:
# they all share this one concavity curve (see provider_scores).
_UNATTRIBUTED_COMPONENT = object()


# --------------------------------------------------------------------------
# Demand (SPEC §4): net non-recoverable spend only.
#
# Provenance (M4): every event carries (tx_hash, log_index,
# block_number, chain_id) plus a typed source binding
# (source_contract, source_event signature). The epoch is DERIVED
# from block_number — there is no asserted epoch field to lie about.
# Duplicate provenance dedupes (same event fed twice counts once);
# same provenance with a different type/payload is a conflict and
# rejects. Source binding: each class accepts only its own event
# signature, so procurement principal (ProcurementPaid) cannot be
# reclassified as spread (ProcurementSpreadCollected) by relabeling
# the Python type — the signature must match the class, and a second
# event claiming the same log as spread conflicts with the first.
# --------------------------------------------------------------------------

@dataclass(frozen=True, kw_only=True)
class _Provenance:
    tx_hash: bytes              # 32-byte transaction hash
    log_index: int
    block_number: int
    chain_id: int
    source_contract: str        # emitting contract address (0x...)
    source_event: str           # event signature, e.g. "Sponsored(...)"


@dataclass(frozen=True)
class SponsoredEvent(_Provenance):
    """Stage 0/1 Sponsored(artifactId, sponsor, net, fee, manifestURI).

    Only `fee_wei` is demand: it is gone forever. `net_wei` principal is
    refundable after the lock and counts 0 whether still escrowed or
    already refunded — retroactively, per §5.4. Fee must satisfy the
    contract rule fee == floor((net+fee)*3/100) exactly.
    """
    artifact_id: bytes
    sponsor: str
    net_wei: int
    fee_wei: int
    EXPECTED_SOURCE_EVENT = \
        "Sponsored(bytes32,address,uint128,uint128,string)"


@dataclass(frozen=True)
class ProcurementPaidEvent(_Provenance):
    """ETH actually paid away to providers for an artifact (SPEC §4).

    Demand, but NOT net fees: it must never enter the alpha denominator.
    Source-bound to the procurement-paid log; cannot be reclassified
    as spread without forging its source signature, and a forged
    second claim on the same log conflicts at dedupe.
    """
    artifact_id: bytes
    amount_wei: int
    EXPECTED_SOURCE_EVENT = "ProcurementPaid(bytes32,uint256)"


@dataclass(frozen=True)
class ProcurementSpreadEvent(_Provenance):
    """Procurement-clock spread actually collected (SPEC §4). Demand;
    treated as a fee for the alpha denominator only because its typed
    source is the spread-collected log — principal paid away has a
    different signature and cannot enter through this type."""
    artifact_id: bytes
    amount_wei: int
    EXPECTED_SOURCE_EVENT = "ProcurementSpreadCollected(bytes32,uint256)"


@dataclass(frozen=True)
class RefundEvent(_Provenance):
    """Refunded sponsorship principal. Demand contribution: exactly 0.
    Present as a type so indexers can feed the full event stream and the
    zero is explicit, not an omission."""
    artifact_id: bytes
    sponsor: str
    amount_wei: int
    EXPECTED_SOURCE_EVENT = "Refunded(bytes32,address,uint256)"


_EVENT_CLASSES = (SponsoredEvent, ProcurementPaidEvent,
                  ProcurementSpreadEvent, RefundEvent)


def _check_amount(name, value):
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} must be a non-negative int (wei), got {value!r}")
    if value >= 1 << 256:
        raise ValueError(f"{name} must fit uint256, got {value!r}")


def epoch_of_block(block_number, genesis_block=DEFAULT_GENESIS_BLOCK,
                   blocks_per_epoch=DEFAULT_BLOCKS_PER_EPOCH):
    """Epoch derived from block number (M4): never asserted."""
    for name, v in (("block_number", block_number),
                    ("genesis_block", genesis_block),
                    ("blocks_per_epoch", blocks_per_epoch)):
        if not isinstance(v, int) or isinstance(v, bool):
            raise ValueError(f"{name} must be an int, got {v!r}")
    if blocks_per_epoch <= 0 or genesis_block < 0:
        raise ValueError("genesis_block >= 0 and blocks_per_epoch > 0 required")
    if block_number < genesis_block:
        raise ValueError("block_number before genesis_block")
    return (block_number - genesis_block) // blocks_per_epoch


def _validate_event(ev):
    """Full provenance + source + amount validation. Fail-closed."""
    if not isinstance(ev, _EVENT_CLASSES):
        raise TypeError(f"unknown demand event type: {type(ev).__name__}")
    if not isinstance(ev.tx_hash, (bytes, bytearray)) \
            or len(ev.tx_hash) != 32:
        raise ValueError("tx_hash must be 32 bytes (provenance required)")
    for name in ("log_index", "block_number", "chain_id"):
        v = getattr(ev, name)
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            raise ValueError(f"{name} must be a non-negative int, got {v!r}")
    if ev.chain_id == 0:
        raise ValueError("chain_id must be positive")
    _norm_address(ev.source_contract)   # typed source: real address
    if ev.source_event != ev.EXPECTED_SOURCE_EVENT:
        raise ValueError(
            f"source_event {ev.source_event!r} does not bind to "
            f"{type(ev).__name__} (expected "
            f"{ev.EXPECTED_SOURCE_EVENT!r}); reclassification refused")
    if not isinstance(ev.artifact_id, (bytes, bytearray)) \
            or len(ev.artifact_id) != 32:
        raise ValueError("artifact_id must be 32 bytes")
    if isinstance(ev, SponsoredEvent):
        _norm_address(ev.sponsor)
        _check_amount("net_wei", ev.net_wei)
        _check_amount("fee_wei", ev.fee_wei)
        # Fee-ratio sanity (M4): exact contract rule, no tolerance.
        if ev.fee_wei != (ev.net_wei + ev.fee_wei) \
                * FEE_NUMERATOR // FEE_DENOMINATOR:
            raise ValueError(
                "Sponsored fee violates the 3% contract rule: "
                f"net={ev.net_wei} fee={ev.fee_wei}")
    elif isinstance(ev, RefundEvent):
        _norm_address(ev.sponsor)
        _check_amount("amount_wei", ev.amount_wei)
    else:
        _check_amount("amount_wei", ev.amount_wei)


def _validated_epoch_events(events, epoch, genesis_block,
                            blocks_per_epoch, chain_id,
                            allowed_source_contracts):
    """Validate + dedupe all events, return those in `epoch` (derived
    from block). Duplicate provenance with identical payload counts
    once; conflicting provenance raises. Mixed chain_ids raise unless
    chain_id pins the expected chain (then foreign-chain events
    raise too — silently ignoring them would hide indexer bugs).
    `allowed_source_contracts` is mandatory and non-empty on EVERY
    path through here (gates M4/G2): None, empty, a bare string, or
    an invalid address rejects — there is no default-accept."""
    if not isinstance(epoch, int) or isinstance(epoch, bool) or epoch < 0:
        raise ValueError(f"epoch must be a non-negative int, got {epoch!r}")
    seen = {}
    chains = set()
    out = []
    if allowed_source_contracts is None \
            or isinstance(allowed_source_contracts, (str, bytes)):
        raise ValueError(
            "allowed_source_contracts is mandatory: a non-empty "
            "collection of contract addresses, not None or a single "
            "address string (no default-accept)")
    allowed = {_norm_address(a) for a in allowed_source_contracts}
    if not allowed:
        raise ValueError(
            "allowed_source_contracts must be non-empty: an empty "
            "allowlist is not a default-accept")
    for ev in events:
        _validate_event(ev)
        if _norm_address(ev.source_contract) not in allowed:
            raise ValueError(
                f"source_contract {ev.source_contract} not in allowlist")
        chains.add(ev.chain_id)
        key = (ev.chain_id, bytes(ev.tx_hash), ev.log_index)
        if key in seen:
            if seen[key] != ev:
                raise ValueError(
                    f"conflicting events for provenance {key}: "
                    "same log, different type/payload")
            continue            # exact duplicate: count once
        seen[key] = ev
        if epoch_of_block(ev.block_number, genesis_block,
                          blocks_per_epoch) == epoch:
            out.append(ev)
    if chain_id is not None and chains - {chain_id}:
        raise ValueError(f"events from foreign chain(s) {chains - {chain_id}}")
    if chain_id is None and len(chains) > 1:
        raise ValueError(f"mixed chain_ids {chains}: pin chain_id")
    return out


def compute_demand(events, epoch, *, allowed_source_contracts,
                   genesis_block=DEFAULT_GENESIS_BLOCK,
                   blocks_per_epoch=DEFAULT_BLOCKS_PER_EPOCH,
                   chain_id=None):
    """D(A, epoch) in wei, per artifact. Epoch derived from each
    event's block_number; duplicates deduped by provenance.

    `allowed_source_contracts` is MANDATORY (gate G2), exactly as on
    net_fees: demand is the allocation-weight input, so there is no
    default-accept path — an invented procurement/sponsored event
    from an unlisted contract (fabricated txHash, correct signature
    string) must not manufacture demand weight when the caller
    omits the allowlist. The caller pins the deployed
    vault/procurement contract addresses; any event whose
    source_contract is not in the (non-empty) allowlist rejects
    the whole computation."""
    demand = {}
    for ev in _validated_epoch_events(
            events, epoch, genesis_block, blocks_per_epoch, chain_id,
            allowed_source_contracts):
        if isinstance(ev, SponsoredEvent):
            amount = ev.fee_wei
        elif isinstance(ev, (ProcurementPaidEvent, ProcurementSpreadEvent)):
            amount = ev.amount_wei
        else:                   # RefundEvent
            amount = 0
        if amount:
            key = bytes(ev.artifact_id)
            demand[key] = demand.get(key, 0) + amount
    return demand


def net_fees(events, epoch, *, allowed_source_contracts,
             genesis_block=DEFAULT_GENESIS_BLOCK,
             blocks_per_epoch=DEFAULT_BLOCKS_PER_EPOCH, chain_id=None):
    """netFees(epoch): the alpha-cap denominator. Sponsorship fees plus
    collected procurement spread ONLY. Procurement principal paid away
    is excluded on purpose — including it breaks anti-wash (EPOCH.md §5).
    Same provenance/dedupe/derivation discipline as compute_demand.

    `allowed_source_contracts` is MANDATORY (M4): this value feeds the
    reward pool cap, so there is no default-accept path — an invented
    event from an unlisted contract (fabricated txHash, correct
    signature string) must not manufacture alpha denominator. The
    caller pins the deployed vault/procurement contract addresses;
    any event whose source_contract is not in the (non-empty)
    allowlist rejects the whole computation."""
    total = 0
    for ev in _validated_epoch_events(
            events, epoch, genesis_block, blocks_per_epoch, chain_id,
            allowed_source_contracts):
        if isinstance(ev, SponsoredEvent):
            total += ev.fee_wei
        elif isinstance(ev, ProcurementSpreadEvent):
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
    (leaf range [range_lo, range_hi) of one file). REQUIRED for every
    slice (H4): unidentified slices are rejected, so omitting identity
    cannot dodge the sole-copy claimant check, and identified +
    unidentified double-counting is impossible by construction.
    Settlement must still derive these from (censusHash,
    transcriptsRoot, stake snapshot), not trust the assertion
    (EPOCH.md §2/§8 — epoch-money gate).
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
        return self.file_index >= 0 and self.range_lo >= 0 \
            and self.range_hi > self.range_lo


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
    normalized payout address. Fail-closed: anything out of shape —
    including a missing range identity — is a ValueError, never a
    silently-scored slice."""
    addr = _norm_address(s.payout_address)
    if not isinstance(s.artifact_id, (bytes, bytearray)) \
            or len(s.artifact_id) != 32:
        raise ValueError("artifact_id must be 32 bytes")
    _check_amount("verified_bytes", s.verified_bytes)
    if s.verified_bytes == 0:
        raise ValueError("verified_bytes must be positive")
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
    if not all(isinstance(x, int) and not isinstance(x, bool)
               for x in identity) \
            or not 0 <= s.file_index < 4096 \
            or not 0 <= s.range_lo < s.range_hi \
            or s.range_hi > (1 << 22):
        raise ValueError(
            "range identity required for every slice (H4): "
            "file_index in [0, 4096) and 0 <= range_lo < range_hi "
            "<= 2^22; unidentified slices are rejected")
    if s.verified_bytes > (s.range_hi - s.range_lo) * _merkle.LEAF_SIZE:
        raise ValueError(
            "verified_bytes exceeds the identified range's size")
    return addr


def provider_scores(slices, *, operator_components,
                    identity_cost_bps=DEFAULT_IDENTITY_COST_BPS):
    """Aggregate slices per payout identity -> integer NET score.

    Structural split pricing (H4). Two mechanisms, both mandatory:

    1. Operator-component concavity. `operator_components` is a
       REQUIRED mapping payout address -> component id, derived by
       the observer (census diversity hints), covering EVERY payout
       identity in the scoring set; a missing identity rejects the
       whole computation (fail closed — there is no per-payout
       default curve to split into). Identities the observer cannot
       attribute map to None and ALL share one unattributed
       component, so unlinked Sybils still buy the concavity curve
       once between them. Distinct component ids assert the observer
       measured distinct operators; if that measurement is fooled,
       scoring inherits the error exactly as census diversity does —
       that boundary is stated, not hidden.
    2. Proportional identity cost. Each identity keeps
       (BPS - identity_cost_bps)/BPS of its rarity (floored), before
       seat and concavity. No flat toll: the cost scales with the
       holding, and an honest 7 GiB slice at live_replicas=7
       (rarity ~1 GiB) scores strictly positive.

    Proof that split net <= single net at ANY scale. Let identity i
    hold rarity r_i (sum R), seat s_i <= s_max, cost rate p =
    identity_cost_bps/BPS. Its pre-concavity weight is
    w_i = floor(floor(r_i*(1-p)) * s_i) <= r_i*(1-p)*s_max, and
    sum(floor(x_i)) <= floor(sum(x_i)), so the component total
    W = sum(w_i) <= floor(floor(R*(1-p)) * s_max) = the single
    identity's weight at seat s_max. Concavity is monotone and is
    applied ONCE to W for the whole component (split pro-rata,
    floor dust assigned inside the component, total exact), so
    sum of split scores = concave(W) <= concave(single weight) =
    single score. Equality up to integer floors, for every total
    (70 GiB, 140 GiB, 700 GiB, 7 TiB, max seat) and every partition
    — no asymptote is re-bought per identity because there is one
    curve per operator, not per payout. Pass identity_cost_bps=0
    only for gross arithmetic comparisons, never for settlement
    (component concavity is still mandatory even then).

    Duplicate/overlap discipline (H4): every slice carries range
    identity (unidentified rejected in _check_slice). Overlapping
    ranges for one payout+artifact+file reject (same bytes twice).
    An slice's asserted live_replicas must be at least the number of
    distinct payout identities claiming an overlapping range in this
    scoring set (sole-copy claimant bound), so N providers cannot
    each assert live_replicas=1 for the same range — and omitting
    identity no longer dodges that check. verified_bytes is bounded
    by the identified range size per slice and, via disjointness,
    in aggregate per payout+artifact+file. What this cannot check:
    claimants omitted from the set (settlement derivation gate)."""
    if not isinstance(identity_cost_bps, int) \
            or isinstance(identity_cost_bps, bool) \
            or not 0 <= identity_cost_bps < BPS:
        raise ValueError(
            f"identity_cost_bps must be an int in [0, {BPS}), "
            f"got {identity_cost_bps!r}")
    if operator_components is None:
        raise ValueError(
            "operator_components is mandatory (H4): settlement "
            "scoring requires an observer-derived component for "
            "every payout identity; there is no per-payout default")
    slices = list(slices)
    addrs = [_check_slice(s) for s in slices]
    try:
        items = list(operator_components.items())
    except AttributeError:
        raise ValueError(
            "operator_components must be a mapping of payout "
            "address -> component id (None = unattributed)")
    comp_map = {}
    for k, v in items:
        norm = _norm_address(k)
        if norm in comp_map:
            # Case-variant duplicate keys (0xAA.. vs 0xaa..) must not
            # silently last-win after normalization (LOW).
            raise ValueError(
                f"operator_components has duplicate entries for "
                f"{norm} after address normalization")
        comp_map[norm] = v
    missing = sorted(set(addrs) - set(comp_map))
    if missing:
        raise ValueError(
            "operator_components does not cover payout identities "
            f"{missing}: every identity needs an observer-derived "
            "component (None = shared unattributed component)")
    for addr in set(addrs):
        comp = comp_map[addr]
        if comp is not None:
            if isinstance(comp, bool) or comp == "":
                raise ValueError(
                    f"invalid operator component for {addr}: {comp!r}")
            try:
                hash(comp)
            except TypeError:
                raise ValueError(
                    f"operator component for {addr} must be hashable")

    for i, (s, addr) in enumerate(zip(slices, addrs)):
        claimants = {addr}
        for j, (t, t_addr) in enumerate(zip(slices, addrs)):
            if j == i or bytes(t.artifact_id) != bytes(s.artifact_id) \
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

    # Proportional identity cost deducted from rarity BEFORE seat/
    # concavity, so a seat multiplier cannot amplify a split gain
    # back into profit; concavity once per operator component
    # (None = the one shared unattributed component).
    weighted_rarity = {
        addr: (r * (BPS - identity_cost_bps) // BPS)
        * seat[addr] // BPS
        for addr, r in rarity.items()}
    components = {}
    for addr in weighted_rarity:
        comp = comp_map[addr]
        if comp is None:
            comp = _UNATTRIBUTED_COMPONENT
        components.setdefault(comp, []).append(addr)
    gross = {}
    for comp, members in components.items():
        total = sum(weighted_rarity[a] for a in members)
        comp_score = concave_bytes(total)
        if total == 0:
            for a in members:
                gross[a] = 0
            continue
        assigned = 0
        for a in sorted(members):
            share = comp_score * weighted_rarity[a] // total
            gross[a] = share
            assigned += share
        # Floor dust to the largest member (deterministic), so the
        # component total is exact, never inflated.
        if comp_score > assigned:
            largest = max(sorted(members),
                          key=lambda a: weighted_rarity[a])
            gross[largest] += comp_score - assigned
    return {addr: gross[addr] for addr in rarity}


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
             settlement_balance_wei, operator_components,
             alpha_bps=ALPHA_MAX_BPS,
             identity_cost_bps=DEFAULT_IDENTITY_COST_BPS):
    """Deterministic epoch payout set. Most restrictive cap wins.
    `operator_components` is mandatory, exactly as in
    provider_scores (H4) — allocation is settlement scoring, so
    there is no per-payout default curve here either.

      pool <= alpha * netFees        (alpha <= 0.15 LOCKED)
      reserve portion <= 2% reserve  (LOCKED)
      pool <= reserve cap + escrow   (per-artifact escrow is the caller's
                                      aggregate; see EPOCH.md §3)
      pool <= settlement balance     (solvency by construction)

    Floor at every division; remainder is unallocated dust.
    """
    if not isinstance(alpha_bps, int) or isinstance(alpha_bps, bool) \
            or not (0 <= alpha_bps <= ALPHA_MAX_BPS):
        raise ValueError(f"alpha_bps must be in [0, {ALPHA_MAX_BPS}] "
                         f"(alpha <= 0.15 LOCKED), got {alpha_bps}")
    for name, v in (("net_fees_wei", net_fees_wei), ("reserve_wei", reserve_wei),
                    ("escrow_wei", escrow_wei),
                    ("settlement_balance_wei", settlement_balance_wei)):
        _check_amount(name, v)

    alpha_cap = net_fees_wei * alpha_bps // BPS
    reserve_cap = reserve_wei * RESERVE_DRAW_MAX_BPS // BPS
    pool_cap = min(alpha_cap, reserve_cap + escrow_wei, settlement_balance_wei)

    scores = provider_scores(
        slices, identity_cost_bps=identity_cost_bps,
        operator_components=operator_components)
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

def _merged_ranges(ranges):
    """Validate + merge [(start, end), ...]. Negative starts, non-int
    bounds, and end < start reject (M5: negative indices were sampled
    before); overlapping ranges merge so no leaf is double-weighted."""
    ranges = list(ranges)
    if len(ranges) > MAX_RANGES:
        raise ValueError("too many ranges")
    rs = []
    for r in ranges:
        try:
            start, end = r
        except (TypeError, ValueError):
            raise ValueError(f"range must be (start, end), got {r!r}")
        for v in (start, end):
            if not isinstance(v, int) or isinstance(v, bool):
                raise ValueError(f"range bounds must be ints, got {r!r}")
        if start < 0 or end < start:
            raise ValueError(f"range must satisfy 0 <= start <= end, got {r!r}")
        if end > start:
            rs.append((start, end))
    rs.sort()
    out = []
    for start, end in rs:
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def challenge_indices(seed_material, count, ranges):
    """Deterministically sample `count` leaf indices within ranges
    [(start, end), ...] from seed_material bytes.

    Hash-counter rejection sampling, NOT random.Random: the epoch bundle
    must be recomputable byte-identically by a stranger in any language
    (SPEC §6.3/§7). slices.sample_indices (Mersenne) is v0.1 demo-grade
    and must not be the settlement sampling rule.

    Robustness (M5): ranges are merged (no double-weighting), negative
    starts reject, count is capped at MAX_CHALLENGE_COUNT, and sampling
    is arithmetic rank mapping over merged ranges — the pool is never
    materialized, so [(0, 2^40)] costs O(ranges), not OOM. For disjoint
    in-bounds ranges the sampled indices are identical to the old
    pool-based version (same rank sequence, same pool order)."""
    if not isinstance(seed_material, (bytes, bytearray)) \
            or not seed_material:
        raise ValueError("seed_material must be non-empty bytes")
    if not isinstance(count, int) or isinstance(count, bool) \
            or not 0 <= count <= MAX_CHALLENGE_COUNT:
        raise ValueError(
            f"count must be an int in [0, {MAX_CHALLENGE_COUNT}]")
    merged = _merged_ranges(ranges)
    total = sum(end - start for start, end in merged)
    if total == 0 or count == 0:
        return []
    cumulative = []
    acc = 0
    for start, end in merged:
        acc += end - start
        cumulative.append(acc)
    seed = bytes(seed_material)
    limit = (1 << 64) - ((1 << 64) % total)   # rejection bound, no bias
    out = []
    counter = 0
    while len(out) < count:
        digest = hashlib.sha256(
            b"modelnet/challenge-sample/v1"
            + len(seed).to_bytes(8, "big") + seed
            + counter.to_bytes(8, "big")).digest()
        counter += 1
        for off in range(0, 32, 8):
            x = int.from_bytes(digest[off:off + 8], "big")
            if x < limit:
                rank = x % total
                i = bisect.bisect_right(cumulative, rank)
                prev = cumulative[i - 1] if i else 0
                out.append(merged[i][0] + (rank - prev))
                if len(out) == count:
                    break
    return out


def challenge_seed(prevrandao, epoch_id, artifact_id, payout_address):
    """Seed material binding the prevrandao draw to one assignment, so a
    seed cannot be replayed across epochs/artifacts/providers. Fields
    are length-prefixed (LOW) and bounds-checked. Bias analysis of
    prevrandao itself: EPOCH.md §6."""
    if not isinstance(prevrandao, (bytes, bytearray)) or len(prevrandao) != 32:
        raise ValueError("prevrandao must be 32 bytes")
    if not isinstance(artifact_id, (bytes, bytearray)) \
            or len(artifact_id) != 32:
        raise ValueError("artifact_id must be 32 bytes")
    _check_amount("epoch_id", epoch_id)
    if epoch_id >= 1 << 64:
        raise ValueError("epoch_id must fit uint64")
    addr = _norm_address(payout_address)
    def lp(b):
        return len(b).to_bytes(8, "big") + bytes(b)
    return hashlib.sha256(
        b"modelnet/challenge-seed/v1" + lp(prevrandao)
        + epoch_id.to_bytes(8, "big") + lp(artifact_id)
        + lp(bytes.fromhex(addr[2:]))).digest()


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
