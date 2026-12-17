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


def slice_(addr, gib, replicas=1, **kw):
    return ProviderSlice(addr, ART, int(gib * GIB), replicas, **kw)


def alloc(slices, **kw):
    kw.setdefault("net_fees_wei", 10 * ETH)
    kw.setdefault("reserve_wei", 1000 * ETH)
    kw.setdefault("escrow_wei", 1000 * ETH)
    kw.setdefault("settlement_balance_wei", 1000 * ETH)
    return epoch.allocate(slices, **kw)


class TestDemand(unittest.TestCase):
    def test_only_nonrecoverable_counts(self):
        events = [
            SponsoredEvent(ART, A, net_wei=97 * ETH // 100,
                           fee_wei=3 * ETH // 100, epoch=1),
            RefundEvent(ART, A, amount_wei=97 * ETH // 100, epoch=1),
            ProcurementPaidEvent(ART, 5 * ETH, epoch=1),
            ProcurementSpreadEvent(ART2, ETH // 10, epoch=1),
            SponsoredEvent(ART, B, net_wei=ETH, fee_wei=ETH, epoch=2),
        ]
        d = epoch.compute_demand(events, epoch=1)
        # fee + procurement paid; refunded principal exactly 0
        self.assertEqual(d[ART], 3 * ETH // 100 + 5 * ETH)
        self.assertEqual(d[ART2], ETH // 10)

    def test_net_fees_excludes_procurement_principal(self):
        # The anti-wash invariant: paid-away principal is demand, never
        # alpha denominator.
        events = [
            SponsoredEvent(ART, A, net_wei=ETH, fee_wei=3 * ETH // 100, epoch=1),
            ProcurementPaidEvent(ART, 100 * ETH, epoch=1),
            ProcurementSpreadEvent(ART, ETH // 100, epoch=1),
        ]
        self.assertEqual(epoch.net_fees(events, 1), 4 * ETH // 100)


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

    def test_reserve_draw_cap(self):
        # No escrow: pool cannot exceed 2% of reserve however large fees are.
        r = alloc([slice_(A, 7)], net_fees_wei=10_000 * ETH,
                  reserve_wei=100 * ETH, escrow_wei=0)
        self.assertEqual(r.reserve_cap_wei, 2 * ETH)
        self.assertLessEqual(r.pool_wei, 2 * ETH)
        self.assertEqual(r.reserve_sourced_wei, r.pool_wei)
        self.assertEqual(r.escrow_sourced_wei, 0)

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
        events = [SponsoredEvent(ART, A, net_wei=gross - fee, fee_wei=fee,
                                 epoch=1)]
        r = alloc([slice_(A, 7)], net_fees_wei=epoch.net_fees(events, 1))
        self.assertEqual(r.payouts[A], fee * 1500 // 10000)
        self.assertLess(r.payouts[A], fee)          # extraction < cost
        self.assertEqual(fee - r.payouts[A], 255 * ETH // 10000)

    def test_procurement_self_deal_cannot_inflate_pool(self):
        # Paying yourself 100 ETH of procurement principal adds demand but
        # zero alpha headroom.
        events = [SponsoredEvent(ART, A, net_wei=ETH, fee_wei=3 * ETH // 100,
                                 epoch=1),
                  ProcurementPaidEvent(ART, 100 * ETH, epoch=1)]
        r = alloc([slice_(A, 7)], net_fees_wei=epoch.net_fees(events, 1))
        self.assertEqual(r.alpha_cap_wei, 45 * ETH // 10000)  # 0.15*0.03


class TestScoring(unittest.TestCase):
    def test_concave_past_7gib(self):
        tier = epoch.SLICE_TIER_BYTES
        self.assertEqual(epoch.concave_bytes(tier), tier)          # linear to tier
        big = epoch.concave_bytes(70 * GIB)
        self.assertLess(big, 70 * GIB)                             # diminishing
        self.assertLess(big, 2 * tier)                             # asymptote
        # 10x the bytes earns far less than 10x the score
        scores = epoch.provider_scores([slice_(A, 7), slice_(B, 70)])
        self.assertLess(scores[B], 2 * scores[A])
        self.assertGreater(scores[B], scores[A])

    def test_concavity_is_per_identity_not_per_slice(self):
        # Splitting 70 GiB across artifacts under one identity does not
        # reset the tier; splitting across identities does (priced by
        # bond/challenge cost per identity — EPOCH.md §5).
        one = epoch.provider_scores([slice_(A, 70)])
        split_art = epoch.provider_scores([
            ProviderSlice(A, ART, 35 * GIB, 1),
            ProviderSlice(A, ART2, 35 * GIB, 1)])
        self.assertEqual(one[A], split_art[A])

    def test_rarity_beats_capacity(self):
        # 7 GiB of sole-copy ranges outscores 70 GiB of 500-replica ranges.
        scores = epoch.provider_scores([slice_(A, 7, replicas=1),
                                        slice_(B, 70, replicas=500)])
        self.assertGreater(scores[A], scores[B])

    def test_seat_multiplier_on_rarity_never_capacity(self):
        # Max seat multiplier on zero rarity (failed challenges) = zero.
        scores = epoch.provider_scores([
            slice_(A, 500, possession_bps=0, seat_multiplier_bps=15000),
            slice_(B, 7)])
        self.assertEqual(scores[A], 0)
        r = alloc([slice_(A, 500, possession_bps=0, seat_multiplier_bps=15000),
                   slice_(B, 7)])
        self.assertNotIn(A, r.payouts)
        # And the multiplier is bounded.
        self.assertEqual(epoch.seat_multiplier_bps(0), 10000)
        self.assertLessEqual(epoch.seat_multiplier_bps(10 ** 9), 15000)
        with self.assertRaises(ValueError):
            epoch.provider_scores([slice_(A, 7, seat_multiplier_bps=20000)])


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
