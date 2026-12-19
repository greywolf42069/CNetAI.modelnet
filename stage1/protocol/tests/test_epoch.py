"""Lane 5 epoch accounting tests: caps, wash, concavity, payout proofs,
floor-case gas sanity. Pure prototype — no chain writes."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from protocol import epoch
from protocol.epoch import (
    GIB, WEI_PER_ETH as ETH, ProviderSlice, ProcurementPaidEvent,
    ProcurementSpreadEvent, RefundEvent, SponsoredEvent,
)

ART = b"\xaa" * 32
ART2 = b"\xbb" * 32
A = "0x" + "11" * 20
B = "0x" + "22" * 20
C = "0x" + "33" * 20


LEAF = 262144


def slice_(addr, gib, replicas=1, **kw):
    """Identified slice (H4: range identity required). Distinct file
    per payout byte so unrelated slices don't overlap-claim; tests
    that want overlap construct ProviderSlice explicitly."""
    verified = int(gib * GIB)
    kw.setdefault("file_index", int(addr[2:4], 16))
    kw.setdefault("range_lo", 0)
    kw.setdefault("range_hi", -(-verified // LEAF))
    return ProviderSlice(addr, ART, verified, replicas, **kw)


_tx_counter = [0]
CONTRACT = "0x" + "cc" * 20


def prov(block=100, chain_id=11155111, source_event=None, tx=None,
         log_index=0):
    _tx_counter[0] += 1
    return {
        "tx_hash": tx if tx is not None
        else _tx_counter[0].to_bytes(32, "big"),
        "log_index": log_index,
        "block_number": block,
        "chain_id": chain_id,
        "source_contract": CONTRACT,
        "source_event": source_event,
    }


def sponsored(art, sponsor, gross, block=100, **kw):
    fee = gross * 3 // 100
    return SponsoredEvent(
        art, sponsor, net_wei=gross - fee, fee_wei=fee,
        **prov(block=block,
               source_event=SponsoredEvent.EXPECTED_SOURCE_EVENT, **kw))


def paid(art, amount, block=100, **kw):
    return ProcurementPaidEvent(
        art, amount,
        **prov(block=block,
               source_event=ProcurementPaidEvent.EXPECTED_SOURCE_EVENT,
               **kw))


def spread(art, amount, block=100, **kw):
    return ProcurementSpreadEvent(
        art, amount,
        **prov(block=block,
               source_event=ProcurementSpreadEvent.EXPECTED_SOURCE_EVENT,
               **kw))


def refund(art, sponsor, amount, block=100, **kw):
    return RefundEvent(
        art, sponsor, amount,
        **prov(block=block,
               source_event=RefundEvent.EXPECTED_SOURCE_EVENT, **kw))


# Tests use 100-block epochs: block 100..199 = epoch 1, 200.. = epoch 2.
# allowed_source_contracts is mandatory for net_fees (M4) and
# compute_demand (G2); the test
# events all claim CONTRACT as their source.
EPOCH_KW = {"blocks_per_epoch": 100,
            "allowed_source_contracts": [CONTRACT]}


def components_for(slices, comp=None):
    """Observer components: distinct operator per payout by default,
    or one shared component `comp` for every identity."""
    return {s.payout_address: (comp if comp is not None
                               else ("op", s.payout_address))
            for s in slices}


def scores(slices, **kw):
    kw.setdefault("operator_components", components_for(slices))
    return epoch.provider_scores(slices, **kw)


def alloc(slices, **kw):
    kw.setdefault("operator_components", components_for(slices))
    kw.setdefault("net_fees_wei", 10 * ETH)
    kw.setdefault("escrow_wei", 1000 * ETH)
    kw.setdefault("settlement_balance_wei", 1000 * ETH)
    return epoch.allocate(slices, **kw)


class TestDemand(unittest.TestCase):
    def test_only_nonrecoverable_counts(self):
        events = [
            sponsored(ART, A, ETH),                    # fee 0.03
            refund(ART, A, 97 * ETH // 100),
            paid(ART, 5 * ETH),
            spread(ART2, ETH // 10),
            sponsored(ART, B, 100 * ETH // 3, block=200),   # epoch 2
        ]
        d = epoch.compute_demand(events, epoch=1, **EPOCH_KW)
        # fee + procurement paid; refunded principal exactly 0
        self.assertEqual(d[ART], 3 * ETH // 100 + 5 * ETH)
        self.assertEqual(d[ART2], ETH // 10)
        # Epoch is derived from block: the epoch-2 sponsorship is
        # demand in epoch 2 only.
        d2 = epoch.compute_demand(events, epoch=2, **EPOCH_KW)
        self.assertEqual(d2[ART], (100 * ETH // 3) * 3 // 100)

    def test_net_fees_excludes_procurement_principal(self):
        # The anti-wash invariant: paid-away principal is demand, never
        # alpha denominator.
        events = [
            sponsored(ART, A, ETH),
            paid(ART, 100 * ETH),
            spread(ART, ETH // 100),
        ]
        self.assertEqual(epoch.net_fees(events, 1, **EPOCH_KW),
                         4 * ETH // 100)

    def test_provenance_dedupe_and_conflict(self):
        # M4: same event fed twice counts once (was: double demand
        # and double alpha headroom).
        ev = sponsored(ART, A, ETH)
        events = [ev, ev]
        self.assertEqual(epoch.compute_demand(events, 1, **EPOCH_KW)[ART],
                         3 * ETH // 100)
        self.assertEqual(epoch.net_fees(events, 1, **EPOCH_KW),
                         3 * ETH // 100)
        # Same provenance, different payload: conflict, reject.
        clash = sponsored(ART, A, 2 * ETH, tx=ev.tx_hash,
                          log_index=ev.log_index)
        with self.assertRaises(ValueError):
            epoch.compute_demand([ev, clash], 1, **EPOCH_KW)
        # Same log claimed as a different type: conflict, reject.
        reclass = spread(ART, 97 * ETH // 100, tx=ev.tx_hash,
                         log_index=ev.log_index)
        with self.assertRaises(ValueError):
            epoch.net_fees([ev, reclass], 1, **EPOCH_KW)

    def test_fee_ratio_sanity_and_source_binding(self):
        # M4: fee must be exactly floor(gross*3/100).
        for net, fee in ((0, ETH), (ETH, 3 * ETH // 100),
                         (ETH, ETH), (97, 4)):
            bad = SponsoredEvent(
                ART, A, net_wei=net, fee_wei=fee,
                **prov(source_event=SponsoredEvent.EXPECTED_SOURCE_EVENT))
            with self.assertRaises(ValueError, msg=(net, fee)):
                epoch.compute_demand([bad], 1, **EPOCH_KW)
        # Procurement principal cannot reclassify as spread: the
        # typed source signature must bind to the class.
        forged_spread = ProcurementSpreadEvent(
            ART, ETH,
            **prov(source_event=ProcurementPaidEvent.EXPECTED_SOURCE_EVENT))
        with self.assertRaises(ValueError):
            epoch.net_fees([forged_spread], 1, **EPOCH_KW)
        forged_paid = ProcurementPaidEvent(
            ART, ETH,
            **prov(source_event=(
                ProcurementSpreadEvent.EXPECTED_SOURCE_EVENT)))
        with self.assertRaises(ValueError):
            epoch.compute_demand([forged_paid], 1, **EPOCH_KW)
        # Provenance is required by the type itself.
        with self.assertRaises(TypeError):
            SponsoredEvent(ART, A, net_wei=97, fee_wei=3)
        # Mixed chains reject; pinned chain rejects foreign events.
        foreign = sponsored(ART, A, ETH, chain_id=1)
        with self.assertRaises(ValueError):
            epoch.compute_demand([sponsored(ART, A, ETH), foreign],
                                 1, **EPOCH_KW)
        with self.assertRaises(ValueError):
            epoch.compute_demand([foreign], 1, chain_id=11155111,
                                 **EPOCH_KW)
        # Source-contract allowlist pinning.
        ev = sponsored(ART, A, ETH)
        epoch.compute_demand([ev], 1, **EPOCH_KW)
        with self.assertRaises(ValueError):
            epoch.compute_demand(
                [ev], 1, blocks_per_epoch=100,
                allowed_source_contracts=["0x" + "dd" * 20])

    def test_net_fees_allowlist_mandatory_no_default_accept(self):
        # M4: net_fees feeds the pool cap, so the source allowlist
        # is a mandatory parameter — omitting it is a TypeError,
        # an empty allowlist rejects, and an invented spread event
        # from an unlisted contract manufactures no denominator.
        ev = spread(ART, ETH)
        with self.assertRaises(TypeError):
            epoch.net_fees([ev], 1, blocks_per_epoch=100)
        with self.assertRaises(ValueError):
            epoch.net_fees([ev], 1, blocks_per_epoch=100,
                           allowed_source_contracts=[])
        with self.assertRaises(ValueError):
            epoch.net_fees([ev], 1, blocks_per_epoch=100,
                           allowed_source_contracts=["0x" + "dd" * 20])
        self.assertEqual(epoch.net_fees([ev], 1, **EPOCH_KW), ETH)
        # Explicit None is not a default-accept either.
        with self.assertRaises(ValueError):
            epoch.net_fees([ev], 1, blocks_per_epoch=100,
                           allowed_source_contracts=None)

    def test_compute_demand_allowlist_mandatory_no_default_accept(self):
        # Gate G2: demand is the allocation-weight input; the
        # allowlist is mandatory exactly as on net_fees. Omitting
        # it is a TypeError, None/empty/string rejects, and forged
        # events from an unlisted contract count for nothing.
        def forged(cls, amount):
            kw = prov(source_event=cls.EXPECTED_SOURCE_EVENT)
            kw["source_contract"] = "0x" + "de" * 20
            if cls is SponsoredEvent:
                fee = amount * 3 // 100
                return cls(ART, A, net_wei=amount - fee, fee_wei=fee,
                           **kw)
            return cls(ART, amount, **kw)

        for ev in (paid(ART, 1000 * ETH), spread(ART, 30 * ETH),
                   sponsored(ART, A, 1000 * ETH)):
            with self.assertRaises(TypeError):
                epoch.compute_demand([ev], 1, blocks_per_epoch=100)
            for bad_allow in (None, [], CONTRACT, ["not-an-address"]):
                with self.assertRaises(ValueError):
                    epoch.compute_demand(
                        [ev], 1, blocks_per_epoch=100,
                        allowed_source_contracts=bad_allow)
        # Invented events claiming an unlisted contract reject in
        # full, however large (was: counted 1,000 ETH of demand).
        for cls, amount in ((ProcurementPaidEvent, 1000 * ETH),
                            (ProcurementSpreadEvent, 1000 * ETH),
                            (SponsoredEvent, 1000 * ETH)):
            with self.assertRaises(ValueError):
                epoch.compute_demand([forged(cls, amount)], 1,
                                     **EPOCH_KW)
        # Control: allowlisted source counts as before.
        self.assertEqual(
            epoch.compute_demand([paid(ART, 5 * ETH)], 1,
                                 **EPOCH_KW)[ART], 5 * ETH)


class TestCaps(unittest.TestCase):
    def test_alpha_cap_binds_and_sums(self):
        r = alloc([slice_(A, 7), slice_(B, 7)], net_fees_wei=ETH)
        self.assertEqual(r.alpha_cap_wei, 15 * ETH // 100)  # 0.15 * 1 ETH
        self.assertLessEqual(r.pool_wei, r.alpha_cap_wei)
        self.assertEqual(sum(r.payouts.values()), r.pool_wei)
        self.assertEqual(r.payouts[A], r.payouts[B])

    def test_alpha_above_locked_max_rejected(self):
        with self.assertRaises(ValueError):
            alloc([slice_(A, 7)], alpha_bps=1501)

    def test_no_reserve_funding_or_parameter(self):
        # No reserve contract exists in genesis (Wolf ruling 2026-12-19):
        # allocate has no reserve input, and zero escrow means zero pool
        # however large net fees are.
        with self.assertRaises(TypeError):
            alloc([slice_(A, 7)], reserve_wei=100 * ETH)
        r = alloc([slice_(A, 7)], net_fees_wei=10_000 * ETH,
                  escrow_wei=0)
        self.assertEqual(r.pool_wei, 0)
        self.assertEqual(r.payouts, {})
        self.assertEqual(r.escrow_sourced_wei, 0)
        # Escrow alone funds the pool (alpha cap still binds first).
        r2 = alloc([slice_(A, 7)], net_fees_wei=ETH, escrow_wei=ETH // 100)
        self.assertEqual(r2.pool_wei, ETH // 100)
        self.assertEqual(r2.escrow_sourced_wei, r2.pool_wei)
        self.assertLessEqual(r2.pool_wei, r2.alpha_cap_wei)

    def test_settlement_balance_cap_and_zero_fees(self):
        r = alloc([slice_(A, 7)], settlement_balance_wei=ETH // 1000)
        self.assertLessEqual(r.pool_wei, ETH // 1000)
        r0 = alloc([slice_(A, 7)], net_fees_wei=0)
        self.assertEqual(r0.pool_wei, 0)
        self.assertEqual(r0.payouts, {})

    def test_dust_unallocated_not_swept(self):
        r = alloc([slice_(A, 7), slice_(B, 7), slice_(C, 7)],
                  net_fees_wei=100)  # alpha cap = 15 wei, split 3 ways
        self.assertEqual(r.pool_wei + r.unallocated_wei, r.alpha_cap_wei)


class TestWash(unittest.TestCase):
    def test_self_sponsorship_extraction_negative(self):
        # Wash sponsor grosses 1 ETH to own artifact, is the ONLY provider,
        # captures the entire pool. Still loses: fee 0.03, max back 0.0045.
        gross = ETH
        fee = gross * 3 // 100
        events = [sponsored(ART, A, gross)]
        r = alloc([slice_(A, 7)],
                  net_fees_wei=epoch.net_fees(events, 1, **EPOCH_KW))
        self.assertEqual(r.payouts[A], fee * 1500 // 10000)
        self.assertLess(r.payouts[A], fee)          # extraction < cost
        self.assertEqual(fee - r.payouts[A], 255 * ETH // 10000)

    def test_procurement_self_deal_cannot_inflate_pool(self):
        # Paying yourself 100 ETH of procurement principal adds demand but
        # zero alpha headroom.
        events = [sponsored(ART, A, ETH), paid(ART, 100 * ETH)]
        r = alloc([slice_(A, 7)],
                  net_fees_wei=epoch.net_fees(events, 1, **EPOCH_KW))
        self.assertEqual(r.alpha_cap_wei, 45 * ETH // 10000)  # 0.15*0.03


class TestScoring(unittest.TestCase):
    def test_concave_past_7gib(self):
        tier = epoch.SLICE_TIER_BYTES
        self.assertEqual(epoch.concave_bytes(tier), tier)          # linear to tier
        big = epoch.concave_bytes(70 * GIB)
        self.assertLess(big, 70 * GIB)                             # diminishing
        self.assertLess(big, 2 * tier)                             # asymptote
        # Gross (identity cost 0): 10x the bytes earns <2x the score.
        gross = scores([slice_(A, 7), slice_(B, 70)],
                                      identity_cost_bps=0)
        self.assertLess(gross[B], 2 * gross[A])
        self.assertGreater(gross[B], gross[A])
        # Net of the proportional identity cost (10% of rarity), the
        # 7 GiB identity keeps 90% of its rarity — no flat toll
        # zeroing small honest slices (H4 re-denomination).
        net = scores([slice_(A, 7), slice_(B, 70)])
        self.assertEqual(net[A], epoch.concave_bytes(
            7 * GIB * (10000 - epoch.DEFAULT_IDENTITY_COST_BPS) // 10000))
        self.assertGreater(net[B], net[A])

    def test_concavity_is_per_identity_not_per_slice(self):
        # Splitting 70 GiB across artifacts under one identity does not
        # reset the tier (one identity, one identity cost).
        leaves35 = 35 * GIB // LEAF
        one = scores([slice_(A, 70)])
        split_art = scores([
            ProviderSlice(A, ART, 35 * GIB, 1, file_index=0,
                          range_lo=0, range_hi=leaves35),
            ProviderSlice(A, ART2, 35 * GIB, 1, file_index=0,
                          range_lo=0, range_hi=leaves35)])
        self.assertEqual(one[A], split_art[A])

    def split_total(self, slices, comp="one-operator", **kw):
        return sum(scores(
            slices, operator_components=components_for(slices, comp),
            **kw).values())

    def test_identity_splitting_is_priced_at_any_scale(self):
        # H4 structural regression. Gross per-payout concavity would
        # reward splitting ~5.26x at 70 GiB (and worse at scale:
        # flat-cost pricing measured 5.58x at 140 GiB, 9.50x at
        # 700 GiB). With mandatory operator-component concavity +
        # proportional identity cost, split net <= single net at
        # EVERY scale — the split identities share one curve.
        for total_gib, n in ((70, 10), (140, 10), (700, 10),
                             (700, 100)):
            each = total_gib // n
            split_slices = [slice_("0x" + "%02x" % (0x40 + i) * 20,
                                   each) for i in range(n)]
            one_net = scores([slice_(A, total_gib)])[A]
            split_net = self.split_total(split_slices)
            self.assertLessEqual(split_net, one_net,
                                 (total_gib, n, split_net, one_net))
            # Unattributed (None) identities share one component too:
            # unlinked Sybils cannot buy separate curves.
            unattributed = sum(scores(
                split_slices,
                operator_components={s.payout_address: None
                                     for s in split_slices}).values())
            self.assertLessEqual(unattributed, one_net, (total_gib, n))
        # 7 TiB: single identity holds 7x1 TiB slices across
        # artifacts; split as 14 identities x 512 GiB, one operator.
        tib = 1024 * GIB
        one_slices = [ProviderSlice(
            A, bytes([0xa0 + i]) * 32, tib, 1, file_index=0,
            range_lo=0, range_hi=tib // LEAF) for i in range(7)]
        split_slices = [slice_("0x" + "%02x" % (0x40 + i) * 20, 512)
                        for i in range(14)]
        self.assertLessEqual(self.split_total(split_slices),
                             scores(one_slices)[A])
        # Max seat on every split identity still cannot beat one
        # max-seat identity, at 700 GiB and at 7 TiB.
        seated_split = [slice_("0x" + "%02x" % (0x40 + i) * 20, 70,
                               seat_multiplier_bps=15000)
                        for i in range(10)]
        seated_one = scores(
            [slice_(A, 700, seat_multiplier_bps=15000)])[A]
        self.assertLessEqual(self.split_total(seated_split), seated_one)
        seated_split_7t = [slice_(s.payout_address, 512,
                                  seat_multiplier_bps=15000)
                           for s in split_slices]
        seated_one_7t = scores([
            ProviderSlice(A, bytes([0xa0 + i]) * 32, tib, 1,
                          seat_multiplier_bps=15000, file_index=0,
                          range_lo=0, range_hi=tib // LEAF)
            for i in range(7)])[A]
        self.assertLessEqual(self.split_total(seated_split_7t),
                             seated_one_7t)
        # Even gross (cost 0) the shared component scores exactly
        # the single-identity gross: one curve, bought once.
        split70 = [slice_("0x" + "%02x" % (0x40 + i) * 20, 7)
                   for i in range(10)]
        self.assertEqual(
            self.split_total(split70, identity_cost_bps=0),
            scores([slice_(A, 70)], identity_cost_bps=0)[A])

    def test_operator_components_mandatory_and_covering(self):
        # No default per-payout curve: omitting components, passing
        # None, or leaving an identity uncovered all reject.
        with self.assertRaises(TypeError):
            epoch.provider_scores([slice_(A, 7)])
        with self.assertRaises(ValueError):
            epoch.provider_scores([slice_(A, 7)],
                                  operator_components=None)
        with self.assertRaises(ValueError):
            epoch.provider_scores(
                [slice_(A, 7), slice_(B, 7)],
                operator_components={A: "op-a"})
        with self.assertRaises(TypeError):
            epoch.allocate([slice_(A, 7)], net_fees_wei=ETH,
                           escrow_wei=ETH, settlement_balance_wei=ETH)
        # Case-variant duplicate component keys must not silently
        # last-win after normalization (LOW) — even agreeing values.
        addr = "0x" + "ab" * 20
        for comps in ({"0x" + "AB" * 20: "op-1",
                       "0x" + "ab" * 20: "op-2"},
                      {"0x" + "AB" * 20: "op-1",
                       "0x" + "aB" * 20: "op-1"}):
            with self.assertRaises(ValueError):
                epoch.provider_scores([slice_(addr, 7)],
                                      operator_components=comps)

    def test_honest_slice_at_target_replication_scores_positive(self):
        # vWolf regression: the old flat cost zeroed a 7 GiB slice
        # at live_replicas=7 (rarity ~1 GiB < 6.8e9 toll) and two
        # 7 GiB claimants at replicas=2. Proportional cost keeps
        # 90% of rarity at any replication.
        self.assertGreater(scores([slice_(A, 7, replicas=7)])[A], 0)
        two = [slice_(A, 7, replicas=2), slice_(B, 7, replicas=2)]
        self.assertTrue(all(v > 0 for v in scores(two).values()))
        self.assertGreater(scores([slice_(A, 1)])[A], 0)

    def test_duplicate_slices_rejected(self):
        # H4: the same bytes submitted twice must not score twice.
        with self.assertRaises(ValueError):
            scores([slice_(A, 7), slice_(A, 7)])
        with self.assertRaises(ValueError):
            scores([slice_(A, 7), slice_(A, 3)])
        leaves = 7 * GIB // LEAF
        s1 = ProviderSlice(A, ART, 7 * GIB, 1,
                           file_index=0, range_lo=0, range_hi=leaves)
        with self.assertRaises(ValueError):   # same object twice
            scores([s1, s1])
        overlap = ProviderSlice(A, ART, GIB, 1, file_index=0,
                                range_lo=leaves - 1, range_hi=leaves + 10)
        with self.assertRaises(ValueError):
            scores([s1, overlap])
        # Disjoint identified ranges for one payout are fine.
        disjoint = ProviderSlice(A, ART, GIB, 1, file_index=0,
                                 range_lo=leaves,
                                 range_hi=leaves + GIB // LEAF)
        got = scores([s1, disjoint],
                                       identity_cost_bps=0)
        self.assertGreater(got[A], 0)
        # verified_bytes larger than the identified range: refused.
        with self.assertRaises(ValueError):
            scores([ProviderSlice(
                A, ART, 8 * GIB, 1, file_index=0, range_lo=0,
                range_hi=leaves)])

    def test_unidentified_and_mixed_slices_rejected(self):
        # H4 / re-audit bypasses: omitting range identity dodged the
        # sole-copy check (100 unidentified sole-copy slices scored
        # in full) and mixing identified+unidentified double-counted.
        # Now every slice requires range identity.
        unidentified = ProviderSlice(A, ART, 7 * GIB, 1)
        with self.assertRaises(ValueError):
            scores([unidentified])
        sole100 = [ProviderSlice("0x" + "%02x" % i * 20, ART,
                                 7 * GIB, 1) for i in range(1, 101)]
        with self.assertRaises(ValueError):
            scores(sole100)
        leaves = 7 * GIB // LEAF
        identified = ProviderSlice(A, ART, 7 * GIB, 1, file_index=0,
                                   range_lo=0, range_hi=leaves)
        with self.assertRaises(ValueError):   # mixed double-count
            scores([identified, unidentified])
        # Partial identity is rejected too.
        with self.assertRaises(ValueError):
            scores([ProviderSlice(
                A, ART, 7 * GIB, 1, file_index=0, range_lo=0)])
        with self.assertRaises(ValueError):
            scores([ProviderSlice(
                A, ART, 7 * GIB, 1, file_index=4096, range_lo=0,
                range_hi=leaves)])
        with self.assertRaises(ValueError):
            scores([ProviderSlice(
                A, ART, 7 * GIB, 1, file_index=0, range_lo=0,
                range_hi=(1 << 22) + 1)])

    def test_live_replicas_validation(self):
        # H4: live_replicas is a typed, bounded int...
        for bad in (0, -1, True, 1.5, "3", epoch.MAX_LIVE_REPLICAS + 1):
            with self.assertRaises(ValueError, msg=repr(bad)):
                scores([slice_(A, 7, replicas=bad)])
        # ...and at least the number of distinct payout identities
        # claiming an overlapping range (sole-copy claimant bound):
        # N providers cannot each assert sole-copy scarcity.
        leaves = 7 * GIB // LEAF
        sole = [ProviderSlice("0x" + "%02x" % (0x60 + i) * 20, ART,
                              7 * GIB, 1, file_index=0, range_lo=0,
                              range_hi=leaves)
                for i in range(5)]
        with self.assertRaises(ValueError):
            scores(sole)
        honest = [ProviderSlice(s.payout_address, ART, 7 * GIB, 5,
                                file_index=0, range_lo=0, range_hi=leaves)
                  for s in sole]
        self.assertEqual(len(scores(honest)), 5)

    def test_rarity_beats_capacity(self):
        # 7 GiB of sole-copy ranges outscores 70 GiB of 500-replica ranges.
        got = scores([slice_(A, 7, replicas=1),
                                        slice_(B, 70, replicas=500)])
        self.assertGreater(got[A], got[B])

    def test_seat_multiplier_on_rarity_never_capacity(self):
        # Max seat multiplier on zero rarity (failed challenges) = zero.
        got = scores([
            slice_(A, 500, possession_bps=0, seat_multiplier_bps=15000),
            slice_(B, 7)])
        self.assertEqual(got[A], 0)
        r = alloc([slice_(A, 500, possession_bps=0, seat_multiplier_bps=15000),
                   slice_(B, 7)])
        self.assertNotIn(A, r.payouts)
        # And the multiplier is bounded.
        self.assertEqual(epoch.seat_multiplier_bps(0), 10000)
        self.assertLessEqual(epoch.seat_multiplier_bps(10 ** 9), 15000)
        with self.assertRaises(ValueError):
            scores([slice_(A, 7, seat_multiplier_bps=20000)])


class TestPayoutTree(unittest.TestCase):
    def setUp(self):
        self.payouts = {A: 100, B: 250, C: 7,
                        "0x" + "44" * 20: 999, "0x" + "55" * 20: 1}
        self.tree = epoch.PayoutTree(epoch_id=3, payouts=self.payouts)

    def test_proof_verifies_for_every_leaf(self):
        self.assertEqual(self.tree.total_wei, sum(self.payouts.values()))
        for addr in self.payouts:
            p = self.tree.proof_for(addr)
            self.assertTrue(epoch.verify_payout_proof(
                self.tree.root, p["epoch_id"], p["payout_address"],
                p["amount_wei"], p["leaf_index"], p["proof"],
                p["leaf_count"]), addr)

    def test_forgery_rejected(self):
        p = self.tree.proof_for(B)
        args = dict(root=self.tree.root, epoch_id=3, payout_address=B,
                    amount_wei=250, leaf_index=p["leaf_index"],
                    proof=p["proof"], leaf_count=p["leaf_count"])
        self.assertTrue(epoch.verify_payout_proof(**args))
        for tamper in ({"amount_wei": 251}, {"payout_address": A},
                       {"epoch_id": 4}, {"leaf_index": p["leaf_index"] + 1},
                       {"proof": p["proof"][:-1]},
                       {"root": epoch.PayoutTree(3, {A: 1}).root}):
            bad = {**args, **tamper}
            self.assertFalse(epoch.verify_payout_proof(**bad), tamper)

    def test_verify_payout_proof_never_raises(self):
        # M5 regression: hostile inputs return False, never raise —
        # epoch_id=2^64 and amount=2^256 used to OverflowError, a
        # 5000-deep proof RecursionError.
        p = self.tree.proof_for(B)
        base = dict(root=self.tree.root, epoch_id=3, payout_address=B,
                    amount_wei=250, leaf_index=p["leaf_index"],
                    proof=p["proof"], leaf_count=p["leaf_count"])
        self.assertTrue(epoch.verify_payout_proof(**base))
        hostile = (
            {"epoch_id": 1 << 64}, {"epoch_id": -1}, {"epoch_id": "3"},
            {"amount_wei": 1 << 256}, {"amount_wei": -5},
            {"proof": [b"\x00" * 32] * 5000},
            {"proof": [b"short"]}, {"proof": "not-a-proof"},
            {"proof": None}, {"leaf_index": True},
            {"leaf_index": 1 << 70}, {"leaf_count": 0},
            {"leaf_count": 1 << 100}, {"root": b"short"},
            {"root": None}, {"payout_address": "garbage"},
        )
        for tamper in hostile:
            self.assertFalse(
                epoch.verify_payout_proof(**{**base, **tamper}), tamper)

    def test_duplicate_and_zero_leaves_rejected(self):
        with self.assertRaises(ValueError):
            epoch.PayoutTree(1, {"0x" + "ab" * 20: 5,
                                 "0x" + "AB" * 20: 6})  # same payee, case-folded
        with self.assertRaises(ValueError):
            epoch.PayoutTree(1, {A: 0})
        empty = epoch.PayoutTree(1, {})
        self.assertEqual(empty.total_wei, 0)


class TestChallengeSampling(unittest.TestCase):
    def test_deterministic_in_range_seed_bound(self):
        seed = epoch.challenge_seed(b"\x01" * 32, 1, ART, A)
        idx = epoch.challenge_indices(seed, 16, [(100, 200), (300, 310)])
        self.assertEqual(idx, epoch.challenge_indices(
            seed, 16, [(300, 310), (100, 200)]))
        self.assertTrue(all(100 <= i < 200 or 300 <= i < 310 for i in idx))
        other = epoch.challenge_seed(b"\x02" * 32, 1, ART, A)
        self.assertNotEqual(idx, epoch.challenge_indices(
            other, 16, [(100, 200), (300, 310)]))

    def test_challenge_indices_robustness(self):
        # M5 regressions: negative starts reject (were sampled),
        # overlapping ranges merge (no double-weighting), huge ranges
        # sample arithmetically (were OOM), count is capped.
        seed = b"\x01" * 32
        with self.assertRaises(ValueError):
            epoch.challenge_indices(seed, 4, [(-100, 100)])
        with self.assertRaises(ValueError):
            epoch.challenge_indices(seed, 4, [(100, 50)])
        with self.assertRaises(ValueError):
            epoch.challenge_indices(seed, epoch.MAX_CHALLENGE_COUNT + 1,
                                    [(0, 100)])
        with self.assertRaises(ValueError):
            epoch.challenge_indices(seed, -1, [(0, 100)])
        self.assertEqual(epoch.challenge_indices(seed, 0, [(0, 100)]), [])
        merged = epoch.challenge_indices(seed, 32, [(0, 100), (50, 150)])
        explicit = epoch.challenge_indices(seed, 32, [(0, 150)])
        self.assertEqual(merged, explicit)
        huge = epoch.challenge_indices(seed, 8, [(0, 1 << 40)])
        self.assertTrue(all(0 <= i < (1 << 40) for i in huge))
        # Seed binding: epoch/artifact/provider all matter.
        base = epoch.challenge_seed(b"\x01" * 32, 1, ART, A)
        self.assertNotEqual(base, epoch.challenge_seed(
            b"\x01" * 32, 2, ART, A))
        self.assertNotEqual(base, epoch.challenge_seed(
            b"\x01" * 32, 1, ART2, A))
        self.assertNotEqual(base, epoch.challenge_seed(
            b"\x01" * 32, 1, ART, B))


class TestFloorCaseGas(unittest.TestCase):
    def test_claim_gas_sanity(self):
        for n in (20, 50, 111):
            gas = epoch.claim_gas_estimate(n)["total"]
            self.assertGreater(gas, 21000)       # more than a bare transfer
            self.assertLess(gas, 100_000)        # sane claim, not a deployment
        # Proof depth grows logarithmically: 111 leaves barely cost more
        # than 20.
        self.assertLess(epoch.claim_gas_estimate(111)["total"],
                        epoch.claim_gas_estimate(20)["total"] + 5000)

    def test_floor_case_minimum_sponsorship_claim_uneconomic(self):
        # Every seat sponsors the 0.005 ETH minimum; equal split. At
        # 5 gwei the claim costs >10x the epoch reward at every seat
        # count — per-capita pool is seat-count-invariant (EPOCH.md §4).
        for seats in (20, 50, 111):
            r = epoch.floor_case(seats, 5 * ETH // 1000, seats, 5)
            self.assertEqual(r["per_provider_wei"], 225 * ETH // 10_000_000)
            self.assertGreater(r["claim_cost_wei"], 10 * r["per_provider_wei"])
            self.assertLess(r["net_after_claim_wei"], 0)

    def test_floor_case_one_eth_sponsorship_claim_viable(self):
        r = epoch.floor_case(111, ETH, 111, 5)
        self.assertEqual(r["per_provider_wei"], 45 * ETH // 10000)
        self.assertLess(r["claim_share_bps"], 1000)  # <10% eaten by gas


if __name__ == "__main__":
    unittest.main()
