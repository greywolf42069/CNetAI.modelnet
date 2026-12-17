"""Lane 4 census + repair: ground-truth counting in a controlled swarm,
Sybil diversity discount, under-replication detection, rendezvous spread,
and procurement-clock repair that fills a range (simulated)."""

import hashlib
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from protocol import census as cen
from protocol import transport as tr

NOW = 1_800_000_000
AID = hashlib.sha256(b"census-artifact").digest()
AID2 = hashlib.sha256(b"other-artifact").digest()


def stmt(n, ranges, payout=None, addrs=None, artifact=AID, seq=0,
         expires=NOW + 86400):
    """A verified-statement-shaped dict. Default: distinct payout and
    distinct public /24 per peer, so effective count == raw count."""
    return {
        "v": 1,
        "peer": b"peer-%03d" % n,
        "pub": b"",
        "payout": bytes([n]) * 20 if payout is None else payout,
        "artifact": artifact,
        "ranges": [list(r) for r in ranges],
        "addrs": ["/ip4/45.%d.1.5/tcp/4001" % n] if addrs is None else addrs,
        "issued": NOW,
        "expires": expires,
        "seq": seq,
    }


def full_swarm(n_peers, leaf_counts):
    ranges = [[fi, 0, c] for fi, c in enumerate(leaf_counts)]
    return [stmt(i + 1, ranges) for i in range(n_peers)]


class TestGroundTruth(unittest.TestCase):
    def test_counts_match_brute_force_ground_truth(self):
        leaf_counts = [100, 50]
        swarm = [
            stmt(1, [[0, 0, 100], [1, 0, 50]]),
            stmt(2, [[0, 0, 60]]),
            stmt(3, [[0, 40, 100], [1, 25, 50]]),
            stmt(4, [[0, 40, 60], [1, 0, 25]]),
            stmt(5, [[1, 10, 20]]),
        ]
        c = cen.census_from_statements(swarm, AID, leaf_counts, now=NOW)
        for fi, count in enumerate(leaf_counts):
            # Independent brute-force ground truth from the swarm spec.
            truth = [sum(1 for s in swarm
                         for rfi, lo, hi in s["ranges"]
                         if rfi == fi and lo <= leaf < hi)
                     for leaf in range(count)]
            raw, eff = c.counts(fi)
            self.assertEqual(raw, truth)
            # All peers diversity-distinct: effective == raw exactly.
            self.assertEqual(eff, [float(x) for x in truth])
            # Segments tile the file with no gaps or overlaps.
            segs = c.segments(fi)
            self.assertEqual(segs[0].lo, 0)
            self.assertEqual(segs[-1].hi, count)
            for a, b in zip(segs, segs[1:]):
                self.assertEqual(a.hi, b.lo)
        self.assertEqual(c.peer_count, 5)
        self.assertEqual(c.chunk_count(0, 50), cen.ChunkCount(4, 4.0))
        self.assertEqual(c.min_counts(), (2, 2.0))

    def test_dedupe_newer_seq_and_clipping_and_foreign_artifact(self):
        swarm = [
            stmt(1, [[0, 0, 100]], seq=1),
            stmt(1, [[0, 0, 10]], seq=2),        # narrower re-announce wins
            stmt(2, [[0, 90, 10_000]]),          # clipped to leaf count
            stmt(3, [[0, 0, 100]], artifact=AID2),   # other artifact: ignored
            stmt(4, [[0, 0, 100]], expires=NOW),     # expired at now: excluded
        ]
        c = cen.census_from_statements(swarm, AID, [100], now=NOW)
        self.assertEqual(c.peer_count, 2)
        self.assertEqual(c.chunk_count(0, 5).raw, 1)
        self.assertEqual(c.chunk_count(0, 50).raw, 0)
        self.assertEqual(c.chunk_count(0, 95).raw, 1)

    def test_envelopes_verified_and_store_census(self):
        store = tr.ProviderRecordStore()
        envs = []
        for i in range(1, 8):
            ident = tr.PeerIdentity(bytes([i]) * 32)
            env = tr.build_provider_statement(
                ident, AID, [[0, 0, 64]],
                addrs=["/ip4/45.%d.1.5/tcp/4001" % i],
                payout=bytes([i]) * 20, now=NOW)
            envs.append(env)
            store.put(env, now=NOW)
        forged = bytearray(envs[0])
        forged[-1] ^= 1
        c = cen.census_from_envelopes(envs + [bytes(forged)], AID, [64],
                                      now=NOW)
        self.assertEqual(c.rejected, 1)
        self.assertEqual(c.chunk_count(0, 0), cen.ChunkCount(7, 7.0))
        self.assertTrue(c.in_custody())          # default target 7 met
        from_store = cen.census_from_store(store, AID, [64], now=NOW)
        self.assertEqual(from_store.counts(0), c.counts(0))


class TestSybilDiscount(unittest.TestCase):
    def test_same_slash24_counts_sqrt_not_n(self):
        swarm = [stmt(i + 1, [[0, 0, 64]],
                      addrs=["/ip4/45.9.1.%d/tcp/4001" % (10 + i)])
                 for i in range(7)]
        c = cen.census_from_statements(swarm, AID, [64], now=NOW)
        count = c.chunk_count(0, 0)
        self.assertEqual(count.raw, 7)
        self.assertAlmostEqual(count.effective, math.sqrt(7))
        # Seven PeerIds, one subnet: NOT custody, and repair is owed.
        self.assertFalse(c.in_custody())
        under = c.under_replicated()
        self.assertEqual(len(under), 1)
        self.assertEqual(under[0].copies_needed,
                         math.ceil(7 - math.sqrt(7)))

    def test_same_payout_and_same_operator_hint_discount(self):
        by_payout = [stmt(i + 1, [[0, 0, 8]], payout=b"\xaa" * 20)
                     for i in range(4)]
        c = cen.census_from_statements(by_payout, AID, [8], now=NOW)
        self.assertAlmostEqual(c.chunk_count(0, 0).effective, 2.0)

        swarm = full_swarm(4, [8])
        hints = {s["peer"]: "AS64500" for s in swarm}
        c = cen.census_from_statements(swarm, AID, [8], now=NOW,
                                       operator_hints=hints)
        self.assertAlmostEqual(c.chunk_count(0, 0).effective, 2.0)

    def test_mixed_components_sum_sqrt_per_component(self):
        swarm = [stmt(i + 1, [[0, 0, 8]],
                      addrs=["/ip4/45.9.1.%d/tcp/4001" % (10 + i)])
                 for i in range(3)]
        swarm += [stmt(i + 10, [[0, 0, 8]]) for i in range(4)]
        c = cen.census_from_statements(swarm, AID, [8], now=NOW)
        self.assertEqual(c.chunk_count(0, 0).raw, 7)
        self.assertAlmostEqual(c.chunk_count(0, 0).effective,
                               math.sqrt(3) + 4)

    def test_bridging_statement_cannot_collapse_honest_holders(self):
        # H1 regression: 7 honest holders, distinct payouts + /24s.
        # One attacker statement listing an addr inside EACH honest
        # /24 must not merge them (was: effective sqrt(8) = 2.83,
        # custody arithmetic destroyed, repair for 5 copies owed).
        honest = full_swarm(7, [64])
        attacker = stmt(99, [[0, 0, 64]], payout=b"",
                        addrs=["/ip4/45.%d.1.9/tcp/4001" % (i + 1)
                               for i in range(7)])
        # At most one addr key per peer, however many addrs are listed.
        addr_keys = [k for k in cen.diversity_keys(attacker)
                     if k[0] in ("net4", "net6")]
        self.assertEqual(len(addr_keys), 1)
        c = cen.census_from_statements(honest + [attacker], AID, [64],
                                       now=NOW)
        count = c.chunk_count(0, 0)
        self.assertEqual(count.raw, 8)
        # Attacker joins exactly one honest component: 6 + sqrt(2).
        self.assertAlmostEqual(count.effective, 6 + math.sqrt(2))
        self.assertTrue(c.in_custody())
        self.assertEqual(c.under_replicated(), [])
        self.assertEqual(cen.generate_repair_jobs(c), [])

    def test_payout_addr_chain_cannot_bridge_components(self):
        # H1 chain variant: attacker i claims honest i's payout and an
        # addr in honest i+1's /24, trying to chain all honest holders
        # into one transitive component. Each holder joins one
        # component, so the chain never forms.
        honest = full_swarm(7, [64])
        attackers = [
            stmt(50 + i, [[0, 0, 64]],
                 payout=bytes([i + 1]) * 20,
                 addrs=["/ip4/45.%d.1.9/tcp/4001" % ((i + 1) % 7 + 1)])
            for i in range(7)]
        c = cen.census_from_statements(honest + attackers, AID, [64],
                                       now=NOW)
        count = c.chunk_count(0, 0)
        self.assertEqual(count.raw, 14)
        self.assertGreaterEqual(count.effective, 7.0)
        self.assertTrue(c.in_custody())

    def test_relay_and_private_addrs_do_not_discount(self):
        # Shared relay IP and shared RFC1918 /24 are not one operator:
        # NATed home peers must count in full.
        swarm = [stmt(i + 1, [[0, 0, 8]], payout=b"",
                      addrs=["/ip4/192.168.1.5/tcp/4001",
                             "/ip4/45.200.1.1/tcp/4001/p2p-circuit"])
                 for i in range(7)]
        c = cen.census_from_statements(swarm, AID, [8], now=NOW)
        self.assertEqual(c.chunk_count(0, 0), cen.ChunkCount(7, 7.0))
        self.assertTrue(c.in_custody())


class TestUnderReplicationAndRarity(unittest.TestCase):
    def test_under_replicated_ranges_merged_and_ranked(self):
        swarm = full_swarm(7, [100])                       # saturated base
        swarm = [dict(s, ranges=[[0, 0, 40]]) for s in swarm]
        swarm += [stmt(20 + i, [[0, 40, 70]]) for i in range(2)]
        # [70, 100) has nobody; [40, 70) has 2; [0, 40) has 7.
        c = cen.census_from_statements(swarm, AID, [100], now=NOW)
        under = c.under_replicated()                       # default target 7
        # One contiguous below-target run, merged across the holder-count
        # change at 70; copies_needed is the run's worst-case need.
        self.assertEqual([(u.lo, u.hi) for u in under], [(40, 100)])
        self.assertEqual(under[0].copies_needed, 7)
        self.assertEqual(under[0].min_effective, 0.0)
        self.assertAlmostEqual(under[0].chunk_deficit, 5 * 30 + 7 * 30)
        self.assertFalse(c.in_custody())
        self.assertEqual(c.under_replicated(target=2)[0].lo, 70)
        # But repair jobs split at the count boundary: the thin half
        # buys 5 copies, the dead half buys 7 — no over-buying.
        jobs = cen.generate_repair_jobs(c)
        self.assertEqual({(j.lo, j.hi): j.copies_needed for j in jobs},
                         {(40, 70): 5, (70, 100): 7})

    def test_rarity_shape(self):
        self.assertEqual(cen.rarity_score(7), 0.0)
        self.assertEqual(cen.rarity_score(50), 0.0)
        self.assertEqual(cen.rarity_score(0), 1.0)
        scores = [cen.rarity_score(e) for e in (0, 1, 3, 6, 7)]
        self.assertEqual(scores, sorted(scores, reverse=True))
        c = cen.census_from_statements(full_swarm(3, [16]), AID, [16],
                                       now=NOW)
        rr = c.range_rarity(0, 0, 16)
        self.assertAlmostEqual(rr.mean, cen.rarity_score(3))
        self.assertAlmostEqual(rr.total, 16 * cen.rarity_score(3))
        # A rare slice carries more score mass than a saturated mirror.
        rare_peer = c.statements[0]["peer"]
        saturated = cen.census_from_statements(full_swarm(7, [16]), AID,
                                               [16], now=NOW)
        self.assertGreater(c.provider_rarity_mass(rare_peer), 0)
        self.assertEqual(
            saturated.provider_rarity_mass(
                saturated.statements[0]["peer"]), 0.0)


class TestRendezvous(unittest.TestCase):
    def test_deterministic_and_capacity_exact(self):
        peer = hashlib.sha256(b"small-peer").digest()
        a = cen.suggest_slice(peer, AID, [100_000], 28_672)   # 7 GiB slice
        b = cen.suggest_slice(peer, AID, [100_000], 28_672)
        self.assertEqual(a, b)
        self.assertEqual(sum(hi - lo for _fi, lo, hi in a), 28_672)
        other = cen.suggest_slice(hashlib.sha256(b"other").digest(), AID,
                                  [100_000], 28_672)
        self.assertNotEqual(a, other)

    def test_spread_across_swarm(self):
        # 200 small peers, one 16-chunk block each, 64 blocks available:
        # rendezvous hashing spreads them instead of piling on the head.
        picks = []
        for i in range(200):
            peer = hashlib.sha256(b"peer-%d" % i).digest()
            got = cen.suggest_slice(peer, AID, [1024], 16, block_chunks=16)
            self.assertEqual(len(got), 1)
            picks.append(got[0][1] // 16)
        distinct = len(set(picks))
        worst = max(picks.count(b) for b in set(picks))
        self.assertGreaterEqual(distinct, 50)     # of 64 blocks
        self.assertLessEqual(worst, 15)           # no block takes the swarm
        self.assertGreater(len({p for p in picks if p >= 32}), 20)

    def test_biased_toward_under_replicated(self):
        # First half saturated (7 holders), second half empty. With the
        # census supplied, suggestions land overwhelmingly in the empty
        # half — but still spread within it.
        swarm = [stmt(i + 1, [[0, 0, 512]]) for i in range(7)]
        c = cen.census_from_statements(swarm, AID, [1024], now=NOW)
        picks = []
        for i in range(200):
            peer = hashlib.sha256(b"joiner-%d" % i).digest()
            got = cen.suggest_slice(peer, AID, [1024], 16, census=c,
                                    block_chunks=16)
            picks.append(got[0][1])
        in_empty = sum(1 for lo in picks if lo >= 512)
        self.assertGreaterEqual(in_empty, 150)    # >=75% into the rare half
        self.assertGreaterEqual(len({lo for lo in picks if lo >= 512}), 25)


class TestRepairClock(unittest.TestCase):
    def thin_census(self, holders=2, chunks=8192):
        swarm = [stmt(i + 1, [[0, 0, chunks]]) for i in range(holders)]
        return cen.census_from_statements(swarm, AID, [chunks], now=NOW)

    def asks(self, n, base=10, step=10, start=50):
        return [cen.ProviderAsk(
            peer=b"asker-%03d" % (start + i), ask_rate=base + step * i,
            addrs=("/ip4/45.%d.1.5/tcp/4001" % (start + i),),
            payout=bytes([start + i]) * 20) for i in range(n)]

    def test_schedule_ascending_to_ceiling(self):
        schedule = cen.price_schedule(1, 1024, 1000)
        self.assertEqual(schedule[0], 1)
        self.assertEqual(schedule[-1], 1024)
        self.assertTrue(all(b > a for a, b in zip(schedule, schedule[1:])))
        for tick, rate in enumerate(schedule):
            self.assertEqual(cen.clock_rate(1, 1024, 1000, tick), rate)
        self.assertEqual(cen.clock_rate(1, 1024, 1000, 10_000), 1024)
        with self.assertRaises(cen.CensusError):
            cen.price_schedule(100, 10, 1000)

    def test_jobs_split_copies_and_determinism(self):
        c = self.thin_census(holders=2, chunks=8192)
        jobs = cen.generate_repair_jobs(c, epoch=3)
        self.assertEqual([(j.lo, j.hi) for j in jobs],
                         [(0, 4096), (4096, 8192)])   # one shard each
        self.assertTrue(all(j.copies_needed == 5 for j in jobs))
        self.assertTrue(all(j.target == 7 for j in jobs))
        again = cen.generate_repair_jobs(c, epoch=3)
        self.assertEqual([j.job_id for j in jobs],
                         [j.job_id for j in again])
        self.assertNotEqual(jobs[0].job_id, jobs[1].job_id)
        # Saturated census derives no jobs.
        full = cen.census_from_statements(full_swarm(7, [64]), AID, [64],
                                          now=NOW)
        self.assertEqual(cen.generate_repair_jobs(full), [])

    def test_budget_defers_instead_of_dropping(self):
        c = self.thin_census(holders=0, chunks=8192)
        one_job = cen.generate_repair_jobs(c)[0].ceiling_cost()
        plan = cen.plan_repair(c, budget=one_job)
        self.assertEqual(len(plan.jobs), 1)
        self.assertEqual(len(plan.deferred), 1)
        self.assertLessEqual(plan.ceiling_cost, one_job)

    def test_simulated_clock_fills_range(self):
        c = self.thin_census(holders=2, chunks=4096)
        job = cen.generate_repair_jobs(c)[0]
        asks = self.asks(9)                    # asks 10..90, need 5 copies
        outcome = cen.simulate_clock(job, asks)
        self.assertTrue(outcome.filled)
        self.assertEqual(len(outcome.acceptances), 5)
        # Cheapest five win, each at the first rate reaching its ask,
        # never above ceiling; early acceptors keep their early rate.
        self.assertEqual([a.peer for a in outcome.acceptances],
                         [a.peer for a in asks[:5]])
        rates = [a.rate for a in outcome.acceptances]
        self.assertEqual(rates, sorted(rates))
        self.assertTrue(all(r <= job.ceiling_rate for r in rates))
        for acc, ask in zip(outcome.acceptances, asks):
            self.assertGreaterEqual(acc.rate, ask.ask_rate)
            if acc.tick > 0:
                self.assertLess(
                    cen.clock_rate(job.start_rate, job.ceiling_rate,
                                   job.rise_bps, acc.tick - 1),
                    ask.ask_rate)
        self.assertGreater(outcome.total_cost, 0)
        self.assertLessEqual(outcome.total_cost, job.ceiling_cost())

        # Fold acceptances back: the range actually reaches target.
        asks_by_peer = {a.peer: a for a in asks}
        repaired = cen.apply_simulated_repair(c, [outcome], asks_by_peer,
                                              now=NOW)
        self.assertEqual(repaired.min_counts(), (7, 7.0))
        self.assertTrue(repaired.in_custody())
        self.assertEqual(repaired.under_replicated(), [])

    def test_clock_respects_ceiling_and_existing_holders(self):
        c = self.thin_census(holders=2, chunks=4096)
        job = cen.generate_repair_jobs(c, ceiling_rate=64)[0]
        pricey = self.asks(9, base=1000)       # nobody accepts <= 64
        outcome = cen.simulate_clock(job, pricey)
        self.assertFalse(outcome.filled)
        self.assertEqual(outcome.acceptances, ())
        self.assertEqual(outcome.final_rate, 64)

        # An existing holder cannot sell back a copy already counted.
        holder_ask = cen.ProviderAsk(peer=c.statements[0]["peer"],
                                     ask_rate=1)
        outcome = cen.simulate_clock(job, [holder_ask] + self.asks(9))
        self.assertNotIn(holder_ask.peer,
                         [a.peer for a in outcome.acceptances])
        self.assertTrue(outcome.filled)

    def test_sybil_acceptances_do_not_fill(self):
        c = self.thin_census(holders=2, chunks=4096)
        job = cen.generate_repair_jobs(c)[0]
        sybils = [cen.ProviderAsk(
            peer=b"sybil-%d" % i, ask_rate=10,
            addrs=("/ip4/45.9.1.%d/tcp/4001" % (10 + i),),
            payout=b"\xbb" * 20, operator_hint="one-operator")
            for i in range(9)]
        outcome = cen.simulate_clock(job, sybils)
        self.assertFalse(outcome.filled)
        self.assertEqual(len(outcome.acceptances), 1)

    def test_same_peer_asks_do_not_fill(self):
        # H5 regression: seven ask rows, ONE peer id, no payout/addrs
        # to link them. One PeerId is one copy, however many rows.
        c = self.thin_census(holders=0, chunks=4096)
        job = cen.generate_repair_jobs(c)[0]
        self.assertEqual(job.copies_needed, 7)
        asks = [cen.ProviderAsk(peer=b"one-peer", ask_rate=10 + i)
                for i in range(7)]
        outcome = cen.simulate_clock(job, asks)
        self.assertFalse(outcome.filled)
        self.assertEqual(len(outcome.acceptances), 1)
        self.assertEqual(outcome.acceptances[0].peer, b"one-peer")
        # The peer's cheapest ask is the one considered.
        asks.append(cen.ProviderAsk(peer=b"one-peer", ask_rate=1))
        outcome = cen.simulate_clock(job, asks)
        self.assertEqual(len(outcome.acceptances), 1)
        self.assertEqual(outcome.acceptances[0].tick, 0)


if __name__ == "__main__":
    unittest.main()
