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
from protocol import merkle
from protocol import transport as tr

NOW = 1_800_000_000
AID = hashlib.sha256(b"census-artifact").digest()
AID2 = hashlib.sha256(b"other-artifact").digest()


_IDENTITIES = {}    # peer_id -> PeerIdentity (holder-bound transcripts)
_IDENTITY_BY_N = {}


def identity_for(n):
    """Deterministic real holder identity for swarm peer n. Custody
    transcripts are holder-signed (v0.6 audit H1), so test peers
    must be real PeerIds with keys, not b"peer-001" strings."""
    if n not in _IDENTITY_BY_N:
        ident = tr.PeerIdentity(
            hashlib.sha256(b"census-peer-%d" % n).digest())
        _IDENTITY_BY_N[n] = ident
        _IDENTITIES[ident.peer_id] = ident
    return _IDENTITY_BY_N[n]


def identity_for_peer(peer):
    """Holder identity for a peer id, deriving (and registering) a
    fresh identity for unknown ids — transcripts minted for it are
    then genuinely holder-bound, just for a different peer."""
    if peer not in _IDENTITIES:
        ident = tr.PeerIdentity(hashlib.sha256(
            b"census-unknown-peer:" + bytes(peer)).digest())
        _IDENTITIES[ident.peer_id] = ident
        return ident
    return _IDENTITIES[peer]


def stmt(n, ranges, payout=None, addrs=None, artifact=AID, seq=0,
         expires=NOW + 86400):
    """A verified-statement-shaped dict. Default: distinct payout and
    distinct public /24 per peer, so effective count == raw count."""
    ident = identity_for(n)
    return {
        "v": 1,
        "peer": ident.peer_id,
        "pub": ident.pubkey,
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


EPOCH_SEED = b"\x07" * 32


_FILE_FIXTURES = {}


def file_fixture(leaf_count):
    """Deterministic leaves/hashes/root for a leaf_count-leaf file."""
    if leaf_count not in _FILE_FIXTURES:
        leaves = [b"leaf-%d" % i for i in range(leaf_count)]
        hashes = [merkle.leaf_hash(x) for x in leaves]
        _FILE_FIXTURES[leaf_count] = (
            leaves, hashes, merkle.root_from_leaf_hashes(hashes))
    return _FILE_FIXTURES[leaf_count]


def file_roots_for(leaf_counts):
    return [file_fixture(c)[2] if c else merkle.EMPTY_ROOT
            for c in leaf_counts]


def transcripts_for(peers, leaf_counts, verified_at=NOW, ttl=900,
                    count=4, epoch_seed=EPOCH_SEED):
    """Fresh HOLDER-BOUND transcripts covering every file: the
    sampled leaf+proof responses themselves, holder-signed, so the
    census can re-verify proofs, recompute responses_digest, and
    verify the holder signature under the PeerId (H1/H2)."""
    out = []
    for peer in peers:
        ident = identity_for_peer(peer)
        peer = ident.peer_id
        for fi, c in enumerate(leaf_counts):
            if c:
                leaves, hashes, root = file_fixture(c)
                seed = cen.possession_challenge_seed(
                    epoch_seed, AID, peer, fi, 0, c, count)
                responses = [
                    (i, leaves[i], merkle.generate_proof(hashes, i))
                    for i in cen.sampled_leaf_indices(seed, count, 0, c)]
                out.append(cen.build_possession_transcript(
                    peer, AID, fi, 0, c, epoch_seed=epoch_seed,
                    challenge_count=count, verified_at=verified_at,
                    ttl=ttl, responses=responses, file_root=root,
                    file_leaf_count=c, holder_identity=ident))
    return out


def distinct_hints(peers):
    """Observer-measured distinct public /24 per peer."""
    return {peer: cen.ObserverHint(
        observed_addr="/ip4/45.%d.1.5/tcp/4001" % (i + 1))
        for i, peer in enumerate(peers)}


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
            _IDENTITIES[ident.peer_id] = ident   # holder signing (H1)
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
        # Arithmetic reaches target; custody evidence does not (no
        # observer hints, no possession transcripts yet) — H2.
        self.assertTrue(c.arithmetic_in_custody())
        self.assertFalse(c.in_custody(now=NOW))
        peers = [s["peer"] for s in c.statements]
        evidenced = cen.census_from_envelopes(
            envs, AID, [64], now=NOW, operator_hints=distinct_hints(peers),
            possession_transcripts=transcripts_for(peers, [64]),
            challenge_epoch_seed=EPOCH_SEED,
            file_roots=file_roots_for([64]))
        self.assertTrue(evidenced.in_custody(now=NOW))
        from_store = cen.census_from_store(store, AID, [64], now=NOW)
        self.assertEqual(from_store.counts(0), c.counts(0))


class TestSybilDiscount(unittest.TestCase):
    def test_same_slash24_counts_sqrt_not_n(self):
        # Self-reported same-/24 addrs create NO diversity (H2): the
        # arithmetic count is 7 and custody evidence fails outright.
        swarm = [stmt(i + 1, [[0, 0, 64]],
                      addrs=["/ip4/45.9.1.%d/tcp/4001" % (10 + i)])
                 for i in range(7)]
        c = cen.census_from_statements(swarm, AID, [64], now=NOW)
        self.assertEqual(c.chunk_count(0, 0), cen.ChunkCount(7, 7.0))
        self.assertFalse(c.in_custody(now=NOW))
        # Observer-measured same /24 (connection source) discounts to
        # sqrt(7): NOT custody even with possession transcripts, and
        # repair is owed.
        peers = [s["peer"] for s in swarm]
        hints = {peer: cen.ObserverHint(
            observed_addr="/ip4/45.9.1.%d/tcp/4001" % (10 + i))
            for i, peer in enumerate(peers)}
        c = cen.census_from_statements(
            swarm, AID, [64], now=NOW, operator_hints=hints,
            possession_transcripts=transcripts_for(peers, [64]),
            challenge_epoch_seed=EPOCH_SEED)
        count = c.chunk_count(0, 0)
        self.assertEqual(count.raw, 7)
        self.assertAlmostEqual(count.effective, math.sqrt(7))
        self.assertFalse(c.in_custody(now=NOW))
        under = c.under_replicated()
        self.assertEqual(len(under), 1)
        self.assertEqual(under[0].copies_needed,
                         math.ceil(7 - math.sqrt(7)))

    def test_same_payout_and_same_operator_hint_discount(self):
        # Shared self-reported payout creates NO diversity (H2):
        # payout rotation/claiming is free.
        by_payout = [stmt(i + 1, [[0, 0, 8]], payout=b"\xaa" * 20)
                     for i in range(4)]
        c = cen.census_from_statements(by_payout, AID, [8], now=NOW)
        self.assertAlmostEqual(c.chunk_count(0, 0).effective, 4.0)
        self.assertEqual(cen.diversity_keys(by_payout[0]), set())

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
        hints = {}
        for i, s_ in enumerate(swarm[:3]):
            hints[s_["peer"]] = cen.ObserverHint(
                observed_addr="/ip4/45.9.1.%d/tcp/4001" % (10 + i))
        for i, s_ in enumerate(swarm[3:]):
            hints[s_["peer"]] = cen.ObserverHint(
                observed_addr="/ip4/45.%d.1.5/tcp/4001" % (20 + i))
        c = cen.census_from_statements(swarm, AID, [8], now=NOW,
                                       operator_hints=hints)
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
        # Self-reported addrs create no diversity keys at all (H2),
        # so there is nothing to bridge with.
        self.assertEqual(cen.diversity_keys(attacker), set())
        c = cen.census_from_statements(honest + [attacker], AID, [64],
                                       now=NOW)
        count = c.chunk_count(0, 0)
        self.assertEqual(count.raw, 8)
        self.assertAlmostEqual(count.effective, 8.0)
        self.assertTrue(c.arithmetic_in_custody())
        self.assertFalse(c.in_custody(now=NOW))   # no evidence yet
        self.assertEqual(c.under_replicated(), [])
        self.assertEqual(cen.generate_repair_jobs(c), [])
        # With observer hints + transcripts for the honest seven, the
        # attacker's claim neither collapses nor is needed for custody.
        peers = [s["peer"] for s in honest]
        evidenced = cen.census_from_statements(
            honest + [attacker], AID, [64], now=NOW,
            operator_hints=distinct_hints(peers),
            possession_transcripts=transcripts_for(peers, [64]),
            challenge_epoch_seed=EPOCH_SEED,
            file_roots=file_roots_for([64]))
        self.assertTrue(evidenced.in_custody(now=NOW))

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
        self.assertTrue(c.arithmetic_in_custody())
        self.assertFalse(c.in_custody(now=NOW))

    def test_relay_and_private_addrs_do_not_discount(self):
        # Shared relay IP and shared RFC1918 /24 are not one operator:
        # NATed home peers must count in full.
        swarm = [stmt(i + 1, [[0, 0, 8]], payout=b"",
                      addrs=["/ip4/192.168.1.5/tcp/4001",
                             "/ip4/45.200.1.1/tcp/4001/p2p-circuit"])
                 for i in range(7)]
        c = cen.census_from_statements(swarm, AID, [8], now=NOW)
        self.assertEqual(c.chunk_count(0, 0), cen.ChunkCount(7, 7.0))
        self.assertTrue(c.arithmetic_in_custody())
        self.assertFalse(c.in_custody(now=NOW))
        # Observer hints that are relay/private are rejected as hints.
        hints = {s["peer"]: cen.ObserverHint(
            observed_addr="/ip4/45.200.1.1/tcp/4001/p2p-circuit")
            for s in swarm}
        c2 = cen.census_from_statements(swarm, AID, [8], now=NOW,
                                        operator_hints=hints)
        self.assertEqual(c2.chunk_count(0, 0), cen.ChunkCount(7, 7.0))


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
        self.assertFalse(c.arithmetic_in_custody())
        self.assertFalse(c.in_custody(now=NOW))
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
        self.assertTrue(repaired.arithmetic_in_custody())
        # Simulated fill is not possession evidence.
        self.assertFalse(repaired.in_custody(now=NOW))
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


class TestCustodyEvidence(unittest.TestCase):
    """H2 regressions: custody requires observer diversity + fresh
    seed-bound possession transcripts per counted holder."""

    def evidenced(self, swarm, hints=None, transcripts=None,
                  seed=EPOCH_SEED, file_roots="default", trusted=()):
        return cen.census_from_statements(
            swarm, AID, [64], now=NOW, operator_hints=hints,
            possession_transcripts=transcripts or [],
            challenge_epoch_seed=seed,
            file_roots=(file_roots_for([64])
                        if file_roots == "default" else file_roots),
            trusted_challengers=trusted)

    def test_seven_empty_or_fabricated_identities_fail_custody(self):
        empty = [stmt(i + 1, [[0, 0, 64]], payout=b"", addrs=[])
                 for i in range(7)]
        fabricated = [stmt(i + 1, [[0, 0, 64]],
                           addrs=["/ip4/45.%d.1.5/tcp/4001" % (i + 1)])
                      for i in range(7)]
        for swarm in (empty, fabricated):
            c = self.evidenced(swarm)
            self.assertEqual(c.chunk_count(0, 0).effective, 7.0)
            self.assertTrue(c.arithmetic_in_custody())
            self.assertFalse(c.in_custody(now=NOW))
            # Transcripts with a wrong epoch seed are not evidence;
            # and even genuine transcripts with NO observer
            # diversity key count for nothing (see
            # test_absent_private_relay_hints_do_not_count).
            peers = [s["peer"] for s in swarm]
            bad = transcripts_for(peers, [64], epoch_seed=b"\x08" * 32)
            self.assertFalse(self.evidenced(
                swarm, transcripts=bad).in_custody(now=NOW))

    def test_honest_seven_with_hints_and_transcripts_pass(self):
        swarm = full_swarm(7, [64])
        peers = [s["peer"] for s in swarm]
        c = self.evidenced(swarm, hints=distinct_hints(peers),
                           transcripts=transcripts_for(peers, [64]))
        self.assertTrue(c.in_custody(now=NOW))
        # Six transcripts: the seventh holder is not counted.
        c6 = self.evidenced(swarm, hints=distinct_hints(peers),
                            transcripts=transcripts_for(peers[:6], [64]))
        self.assertFalse(c6.in_custody(now=NOW))
        # Same operator hint for all seven: verified effective sqrt(7).
        same = {p: "one-operator" for p in peers}
        c_same = self.evidenced(swarm, hints=same,
                                transcripts=transcripts_for(peers, [64]))
        self.assertFalse(c_same.in_custody(now=NOW))

    def test_absent_private_relay_hints_do_not_count_as_diversity(self):
        # H2 residual regression: genuine transcripts + NO hint, the
        # same private-IP hint, or the same relay hint used to reach
        # custody (absence scored as perfect diversity). One machine
        # behind one NAT/relay holding bytes once is not 7 copies.
        swarm = full_swarm(7, [64])
        peers = [s["peer"] for s in swarm]
        good = transcripts_for(peers, [64])
        variants = (
            None,
            {p: cen.ObserverHint(observed_addr="192.168.1.5")
             for p in peers},
            {p: cen.ObserverHint(
                observed_addr="/ip4/192.168.%d.5/tcp/4001" % (i + 1))
             for i, p in enumerate(peers)},
            {p: cen.ObserverHint(
                observed_addr="/ip4/45.200.1.1/tcp/4001/p2p-circuit")
             for p in peers},
        )
        for hints in variants:
            c = self.evidenced(swarm, hints=hints, transcripts=good)
            self.assertFalse(c.in_custody(now=NOW), hints)
        # Six real keys + one absent: verified count is 6, not 7.
        hints = distinct_hints(peers[:6])
        c = self.evidenced(swarm, hints=hints, transcripts=good)
        self.assertFalse(c.in_custody(now=NOW))
        # All seven real distinct keys: custody (control).
        c = self.evidenced(swarm, hints=distinct_hints(peers),
                           transcripts=good)
        self.assertTrue(c.in_custody(now=NOW))

    def test_dns_and_special_use_hints_fail_custody(self):
        # Gate G1 seven-identity probes (FINAL2): genuine
        # transcripts, one operator, hints that used to mint full
        # diversity. All must verify-effective 0.0, custody False.
        swarm = full_swarm(7, [64])
        peers = [s["peer"] for s in swarm]
        good = transcripts_for(peers, [64])
        variants = (
            # same private IP, distinct free subdomains
            ["/ip4/192.168.1.5/dns/node%d.example.com" % i
             for i in range(7)],
            ["/ip4/100.64.1.5/dns/node%d.example.com" % i
             for i in range(7)],
            # DNS-only, distinct subdomains
            ["/dns/node%d.example.com/tcp/4001" % i for i in range(7)],
            # benchmarking space, distinct /24s
            ["/ip4/198.18.%d.5/tcp/4001" % i for i in range(7)],
            # v4 special-use, distinct prefixes
            ["/ip4/%s/tcp/4001" % a for a in (
                "192.0.0.5", "192.31.196.5", "192.52.193.5",
                "192.88.99.5", "192.175.48.5", "192.0.2.5",
                "224.0.0.5")],
            # v6 special-use, distinct prefixes
            ["/ip6/%s/tcp/4001" % a for a in (
                "100::1", "2001:2::1", "2001:20::1", "5f00::1",
                "fec0::1", "2001:0::1", "64:ff9b::c0a8:105")],
            ["/ip6/%s/tcp/4001" % a for a in (
                "2002:c0a8:0105::1", "ff02::1", "3fff::1",
                "2001:db8::1", "fe80::1", "::1", "fd00::1")],
        )
        for addrs in variants:
            hints = {p: cen.ObserverHint(observed_addr=a)
                     for p, a in zip(peers, addrs)}
            c = self.evidenced(swarm, hints=hints, transcripts=good)
            self.assertFalse(c.in_custody(now=NOW), addrs)
            self.assertEqual(
                set(c.verified_effective_counts(NOW).values()), {0.0},
                addrs)

    def test_slashless_addr_shaped_string_hints_fail_custody(self):
        # Gate H3-1 (FINAL3): addr-shaped bare strings that merely
        # omit the leading multiaddr slash used to fall through to
        # the operator-cluster fallback, so 7 identities of one
        # operator minted verified-effective 7.0 / custody True from
        # DNS/private/benchmarking non-evidence. Any string
        # containing "/" or "." (or ":") now routes to the strict
        # canonical parser and fails closed — bare and in a list.
        swarm = full_swarm(7, [64])
        peers = [s["peer"] for s in swarm]
        good = transcripts_for(peers, [64])
        variants = (
            # same private IP, distinct free subdomains, no slash
            ["192.168.1.5/dns/node%d.example.com" % i for i in range(7)],
            # hostname only
            ["node%d.example.com" % i for i in range(7)],
            # multiaddr fragment without the leading slash
            ["dns/node%d.example.com/tcp/4001" % i for i in range(7)],
            # benchmarking /24s without the /ip4 wrapper
            ["198.18.%d.5/tcp/4001" % i for i in range(7)],
        )
        for addrs in variants:
            for wrap in (lambda a: a, lambda a: [a]):
                hints = {p: wrap(a) for p, a in zip(peers, addrs)}
                for a in addrs:
                    self.assertEqual(cen.diversity_keys(None, wrap(a)),
                                     set(), a)
                c = self.evidenced(swarm, hints=hints, transcripts=good)
                self.assertFalse(c.in_custody(now=NOW), addrs)
                self.assertEqual(
                    set(c.verified_effective_counts(NOW).values()),
                    {0.0}, addrs)
        # Bare-token operator fallback intact: one shared token
        # still links all seven into one component (sqrt(7)).
        same = {p: "one-operator" for p in peers}
        c_same = self.evidenced(swarm, hints=same, transcripts=good)
        self.assertFalse(c_same.in_custody(now=NOW))
        self.assertEqual(
            set(c_same.verified_effective_counts(NOW).values()),
            {math.sqrt(7)})
        self.assertEqual(cen.diversity_keys(None, "AS64500"),
                         {("asn", "AS64500")})
        # Global control: distinct global bare-IP strings route to
        # the parser and still key — custody True.
        global_hints = {p: "45.%d.1.5" % (i + 1)
                        for i, p in enumerate(peers)}
        c_global = self.evidenced(swarm, hints=global_hints,
                                  transcripts=good)
        self.assertTrue(c_global.in_custody(now=NOW))
        self.assertEqual(
            set(c_global.verified_effective_counts(NOW).values()),
            {7.0})

    def test_bare_token_allowlist_unicode_and_scalar_hints_fail(self):
        # Gate H4-1 (FINAL4): the H3-1 dispatch was a denylist
        # (ASCII "/", ".", ":"), so addr-shaped strings in another
        # alphabet, whitespace/zero-width-only strings, and bytes
        # scalars fell through to operator keys and minted
        # verified-effective 7.0 / custody True from non-evidence.
        # Bare-string fallback is now an allowlist: only
        # ^[A-Za-z0-9][A-Za-z0-9_-]*$ classifies as operator/ASN;
        # everything else routes to the canonical parser or yields
        # no key, and non-string scalars yield no key. Every shape
        # below, bare and list-wrapped: 0.0, custody False.
        swarm = full_swarm(7, [64])
        peers = [s["peer"] for s in swarm]
        good = transcripts_for(peers, [64])
        variants = (
            # IDNA label separators / unicode dots in a hostname
            ["node%d\u3002example\u3002com" % i for i in range(7)],
            ["node%d\uff0eexample\uff0ecom" % i for i in range(7)],
            ["node%d\uff61example\uff61com" % i for i in range(7)],
            ["node%d\u2024example\u2024com" % i for i in range(7)],
            # fully-fullwidth hostname (NFKC -> node{i}.example.com)
            ["\uff4e\uff4f\uff44\uff45%d\uff0e\uff45\uff58\uff41"
             "\uff4d\uff50\uff4c\uff45\uff0e\uff43\uff4f\uff4d" % i
             for i in range(7)],
            # private-IP-shaped with unicode dots
            ["192\u3002168\u30021\u3002%d" % i for i in range(7)],
            # fullwidth slash / colon forms
            ["dns\uff0fnode%dexamplecom" % i for i in range(7)],
            ["fd00\uff1a\uff1a%d" % i for i in range(7)],
            ["node%d\uff1aexample\uff1acom" % i for i in range(7)],
            # whitespace-only: distinct counts, then mixed kinds
            [" " * (i + 1) for i in range(7)],
            [" ", "  ", "\t", "\n", "\r\n", "\u00a0", "\u3000"],
            # zero-width-only: distinct counts, then mixed kinds
            ["\u200b" * (i + 1) for i in range(7)],
            ["\u200b", "\u200c", "\u200d", "\ufeff", "\u2060",
             "\u00ad", "\u180e"],
            # non-string scalars: bytes hostname, bytes global IP,
            # distinct ints — no documented hint shape, no key
            [b"node%d.example.com" % i for i in range(7)],
            [b"45.%d.1.5" % (i + 1) for i in range(7)],
            [1000 + i for i in range(7)],
            # backslash / middle-dot addr-ish forms
            ["dns\\node%d-example-com" % i for i in range(7)],
            ["node%d\u00b7example\u00b7com" % i for i in range(7)],
            # whitespace anywhere, incl. padded single-label tokens
            [" node%d " % i for i in range(7)],
            # empty-ish
            [""] * 7,
            [None] * 7,
        )
        for addrs in variants:
            for wrap in (lambda a: a, lambda a: [a]):
                hints = {p: wrap(a) for p, a in zip(peers, addrs)}
                for a in addrs:
                    self.assertEqual(cen.diversity_keys(None, wrap(a)),
                                     set(), repr(a))
                c = self.evidenced(swarm, hints=hints, transcripts=good)
                self.assertFalse(c.in_custody(now=NOW), addrs)
                self.assertEqual(
                    set(c.verified_effective_counts(NOW).values()),
                    {0.0}, addrs)
        # Other wrappers / scalar shapes yield no key either.
        for hint in (("node1\u3002example\u3002com",),
                     {"node1\u3002example\u3002com"},
                     [["node1\u3002example\u3002com"]],
                     b"", bytearray(b"op-a"), 0, True, 1.5,
                     "-op", "_op", "op a", "op-a\n", "op-a\u200b"):
            self.assertEqual(cen.diversity_keys(None, hint), set(),
                             repr(hint))
        # Controls: bare-token operator/ASN fallback intact. One
        # shared token (bare or list) links all seven -> sqrt(7).
        for wrap in (lambda a: a, lambda a: [a]):
            same = {p: wrap("one-operator") for p in peers}
            c_same = self.evidenced(swarm, hints=same, transcripts=good)
            self.assertFalse(c_same.in_custody(now=NOW))
            self.assertEqual(
                set(c_same.verified_effective_counts(NOW).values()),
                {math.sqrt(7)})
        same_asn = {p: "AS64500" for p in peers}
        c_asn = self.evidenced(swarm, hints=same_asn, transcripts=good)
        self.assertFalse(c_asn.in_custody(now=NOW))
        self.assertEqual(
            set(c_asn.verified_effective_counts(NOW).values()),
            {math.sqrt(7)})
        self.assertEqual(cen.diversity_keys(None, "op-a_1"),
                         {("operator", "op-a_1")})
        self.assertEqual(cen.diversity_keys(None, "as64500"),
                         {("asn", "AS64500")})
        # Explicit operator field remains the escape hatch for an
        # exotic id: shared, it still links all seven -> sqrt(7).
        exotic = {p: {"operator": "node1.example.com"} for p in peers}
        c_exotic = self.evidenced(swarm, hints=exotic, transcripts=good)
        self.assertFalse(c_exotic.in_custody(now=NOW))
        self.assertEqual(
            set(c_exotic.verified_effective_counts(NOW).values()),
            {math.sqrt(7)})
        # Distinct operator tokens and distinct global addresses
        # (bare IP and multiaddr) still key -> 7.0, custody True.
        for hints in (
                {p: "op-%d" % i for i, p in enumerate(peers)},
                {p: "45.%d.1.5" % (i + 1)
                 for i, p in enumerate(peers)},
                {p: "/ip4/45.%d.1.5/tcp/4001" % (i + 1)
                 for i, p in enumerate(peers)}):
            c = self.evidenced(swarm, hints=hints, transcripts=good)
            self.assertTrue(c.in_custody(now=NOW), hints)
            self.assertEqual(
                set(c.verified_effective_counts(NOW).values()), {7.0},
                hints)

    def test_challenge_count_floor_and_self_attestation(self):
        # LOW (FINAL2 §3): challenge_count=1 satisfied custody for
        # a 100-leaf range and an allowlisted holder key could
        # self-attest. Floor is MIN_CHALLENGE_COUNT=3, enforced at
        # mint and verify; attester != holder, enforced both ways.
        swarm = full_swarm(7, [64])
        peers = [s["peer"] for s in swarm]
        hints = distinct_hints(peers)
        for count in (1, 2):
            with self.assertRaises(cen.CensusError):
                transcripts_for(peers, [64], count=count)
        # Hand-built low-count transcripts are not evidence either.
        import dataclasses
        good = transcripts_for(peers, [64])
        for count in (1, 2):
            low = [dataclasses.replace(t, challenge_count=count)
                   for t in good]
            self.assertFalse(cen.transcript_valid(
                low[0], AID, EPOCH_SEED, NOW,
                file_roots=file_roots_for([64]), file_leaf_counts=[64]))
            self.assertFalse(self.evidenced(
                swarm, hints, low).in_custody(now=NOW))
        # Count == floor is evidence (control).
        self.assertTrue(self.evidenced(
            swarm, hints,
            transcripts_for(peers, [64],
                            count=cen.MIN_CHALLENGE_COUNT)
        ).in_custody(now=NOW))

        # Self-attestation: holder identities are real PeerIds.
        holders = [tr.PeerIdentity(bytes([0x40 + i]) * 32)
                   for i in range(7)]
        hpeers = [h.peer_id for h in holders]
        hswarm = [dict(s, peer=p) for s, p in zip(swarm, hpeers)]
        hhints = distinct_hints(hpeers)
        # Builder refuses to mint a self-attestation.
        with self.assertRaises(cen.CensusError):
            cen.build_possession_transcript(
                hpeers[0], AID, 0, 0, 64, epoch_seed=EPOCH_SEED,
                challenge_count=4, verified_at=NOW, ttl=900,
                responses_digest=b"\x09" * 32,
                challenger_identity=holders[0],
                holder_identity=holders[0])
        # Hand-minted validly-signed self-attestations (holder key
        # allowlisted) still count for nothing.
        self_attested = []
        for h in holders:
            seed = cen.possession_challenge_seed(
                EPOCH_SEED, AID, h.peer_id, 0, 0, 64, 4)
            payload = cen.possession_attestation_payload(
                h.peer_id, AID, 0, 0, 64, seed, 4, NOW, NOW + 900,
                b"\x09" * 32)
            nonce = b"\x05" * 32
            holder_payload = cen.possession_holder_payload(
                h.peer_id, AID, 0, 0, 64, seed, 4, nonce, NOW,
                NOW + 10, b"\x09" * 32)
            self_attested.append(cen.PossessionTranscript(
                peer=h.peer_id, artifact_id=AID, file_index=0,
                range_lo=0, range_hi=64, challenge_seed=seed,
                challenge_count=4, verified_at=NOW,
                expires_at=NOW + 900, responses_digest=b"\x09" * 32,
                holder_nonce=nonce, holder_issued_at=NOW,
                holder_expires_at=NOW + 10,
                holder_signature=h.sign(holder_payload),
                challenger_pubkey=h.pubkey,
                challenger_signature=h.sign(payload)))
        self.assertFalse(cen.transcript_valid(
            self_attested[0], AID, EPOCH_SEED, NOW,
            file_roots=file_roots_for([64]), file_leaf_counts=[64],
            trusted_challengers=[holders[0].pubkey]))
        self.assertFalse(self.evidenced(
            hswarm, hhints, self_attested,
            trusted=[h.pubkey for h in holders]).in_custody(now=NOW))
        # A distinct allowlisted challenger still attests (control).
        challenger = tr.PeerIdentity(b"\x99" * 32)
        attested = [cen.build_possession_transcript(
            p, AID, 0, 0, 64, epoch_seed=EPOCH_SEED,
            challenge_count=4, verified_at=NOW, ttl=900,
            responses_digest=b"\x09" * 32,
            challenger_identity=challenger,
            holder_identity=h) for p, h in zip(hpeers, holders)]
        self.assertTrue(self.evidenced(
            hswarm, hhints, attested,
            trusted=[challenger.pubkey]).in_custody(now=NOW))

    def test_forged_digest_transcript_fails(self):
        # H2 residual regression: a transcript minted with an
        # arbitrary responses_digest (0x00..00, no challenge run)
        # plus distinct hints used to pass. Now the digest must be
        # recomputed over carried responses, or attested by an
        # allowlisted challenger.
        swarm = full_swarm(7, [64])
        peers = [s["peer"] for s in swarm]
        hints = distinct_hints(peers)
        forged = [cen.PossessionTranscript(
            peer=peer, artifact_id=AID, file_index=0, range_lo=0,
            range_hi=64,
            challenge_seed=cen.possession_challenge_seed(
                EPOCH_SEED, AID, peer, 0, 0, 64, 4),
            challenge_count=4, verified_at=NOW,
            expires_at=NOW + 3600, responses_digest=b"\x00" * 32)
            for peer in peers]
        self.assertFalse(self.evidenced(
            swarm, hints, forged).in_custody(now=NOW))
        # The builder refuses to mint a bare-digest transcript.
        with self.assertRaises(cen.CensusError):
            cen.build_possession_transcript(
                peers[0], AID, 0, 0, 64, epoch_seed=EPOCH_SEED,
                challenge_count=4, verified_at=NOW, ttl=900,
                responses_digest=b"\x00" * 32,
                holder_identity=identity_for_peer(peers[0]))
        # Tampered carried response: digest no longer commits.
        import dataclasses
        good = transcripts_for(peers, [64])
        idx, leaf, proof = good[0].responses[0]
        tampered = [dataclasses.replace(
            good[0], responses=((idx, b"forged-leaf", proof),)
            + good[0].responses[1:])] + good[1:]
        self.assertFalse(self.evidenced(
            swarm, hints, tampered).in_custody(now=NOW))
        # Genuine responses but no file root to re-verify against:
        # fail closed, never trust the digest alone.
        self.assertFalse(self.evidenced(
            swarm, hints, good, file_roots=None).in_custody(now=NOW))
        self.assertFalse(self.evidenced(
            swarm, hints, good,
            file_roots=[b"\x00" * 32]).in_custody(now=NOW))

    def test_challenger_attestation_allowlist(self):
        # Attestation path: challenger signs over the digest; only
        # an allowlisted challenger key counts.
        swarm = full_swarm(7, [64])
        peers = [s["peer"] for s in swarm]
        hints = distinct_hints(peers)
        challenger = tr.PeerIdentity(b"\x99" * 32)
        attested = [cen.build_possession_transcript(
            peer, AID, 0, 0, 64, epoch_seed=EPOCH_SEED,
            challenge_count=4, verified_at=NOW, ttl=900,
            responses_digest=b"\x09" * 32,
            challenger_identity=challenger,
            holder_identity=identity_for_peer(peer))
            for peer in peers]
        self.assertTrue(self.evidenced(
            swarm, hints, attested,
            trusted=[challenger.pubkey]).in_custody(now=NOW))
        # No allowlist / wrong allowlist: not evidence.
        self.assertFalse(self.evidenced(
            swarm, hints, attested).in_custody(now=NOW))
        other = tr.PeerIdentity(b"\x98" * 32)
        self.assertFalse(self.evidenced(
            swarm, hints, attested,
            trusted=[other.pubkey]).in_custody(now=NOW))
        # Tampered signature from the allowlisted key: not evidence.
        import dataclasses
        bad_sig = bytes([attested[0].challenger_signature[0] ^ 1]) \
            + attested[0].challenger_signature[1:]
        tampered = [dataclasses.replace(
            attested[0], challenger_signature=bad_sig)] + attested[1:]
        self.assertFalse(self.evidenced(
            swarm, hints, tampered,
            trusted=[challenger.pubkey]).in_custody(now=NOW))

    def test_transcript_binding_and_freshness(self):
        swarm = full_swarm(7, [64])
        peers = [s["peer"] for s in swarm]
        hints = distinct_hints(peers)
        good = transcripts_for(peers, [64])
        # Stale: verified long ago, expired by now.
        stale = transcripts_for(peers, [64], verified_at=NOW - 7200,
                                ttl=900)
        self.assertFalse(self.evidenced(
            swarm, hints, stale).in_custody(now=NOW))
        # Future-dated.
        future = transcripts_for(peers, [64], verified_at=NOW + 3600)
        self.assertFalse(self.evidenced(
            swarm, hints, future).in_custody(now=NOW))
        # Zero-count transcript (hand-built; builder refuses count=0).
        zero = [cen.PossessionTranscript(
            peer=t.peer, artifact_id=AID, file_index=0, range_lo=0,
            range_hi=64, challenge_seed=t.challenge_seed,
            challenge_count=0, verified_at=NOW, expires_at=NOW + 3600,
            responses_digest=b"\x09" * 32) for t in good]
        self.assertFalse(self.evidenced(
            swarm, hints, zero).in_custody(now=NOW))
        with self.assertRaises(cen.CensusError):
            transcripts_for(peers, [64], count=0)
        # Mis-bound range: transcript covers only half the segment.
        half = transcripts_for(peers, [32])
        self.assertFalse(self.evidenced(
            swarm, hints, half).in_custody(now=NOW))
        # Mis-bound peer: transcripts for other peer ids.
        others = transcripts_for([b"other-%d" % i for i in range(7)], [64])
        self.assertFalse(self.evidenced(
            swarm, hints, others).in_custody(now=NOW))
        # No now / no seed: fail closed.
        c = self.evidenced(swarm, hints, good)
        self.assertFalse(c.in_custody())        # no now
        no_seed = cen.census_from_statements(
            swarm, AID, [64], now=NOW, operator_hints=hints,
            possession_transcripts=good)
        self.assertFalse(no_seed.in_custody(now=NOW))


class TestObservedAddrCanonicalization(unittest.TestCase):
    """H2: observed-addr variants normalize or are rejected as hints;
    self-reported variants create nothing."""

    def key(self, addr):
        return tr.canonical_observed_addr_key(addr)

    def test_variants_of_one_slash24_link(self):
        variants = [
            "/ip4/45.9.1.5/tcp/4001",
            "/IP4/45.9.1.6/tcp/4001",          # uppercase proto
            "/ip4/045.9.1.7/tcp/4001",         # leading zero octet
            "/tcp/4001/ip4/45.9.1.8",          # reordered components
            "/ip4/45.9.1.9/udp/4001/quic-v1",
            "45.9.1.10",                       # bare observed IP
            "/ip6/::ffff:45.9.1.11/tcp/4001",  # v4-mapped v6
        ]
        keys = {self.key(v) for v in variants}
        self.assertEqual(keys, {("net4", "45.9.1.0/24")})
        # Seven holders observed via seven variants: one component.
        swarm = full_swarm(7, [8])
        hints = {s["peer"]: cen.ObserverHint(observed_addr=v)
                 for s, v in zip(swarm, variants)}
        c = cen.census_from_statements(swarm, AID, [8], now=NOW,
                                       operator_hints=hints)
        self.assertAlmostEqual(c.chunk_count(0, 0).effective,
                               math.sqrt(7))

    def test_dns_and_rejected_hints(self):
        # Gate G1: DNS never keys. A hostname is not an
        # observer-measured connection address; distinct subdomains
        # are free. DNS-only and private/CGNAT-IP + DNS yield no
        # key (the private hint must not be laundered by appending
        # a hostname); global IP + DNS keys on the IP alone.
        for addr in ("/dns4/Node.Example.COM/tcp/4001",
                     "/DNS6/node.example.com./tcp/4001",
                     "/dns/node1.example.com/tcp/4001",
                     "/ip4/192.168.1.5/dns/node1.example.com",
                     "/ip4/100.64.1.5/dns/x.example.com",
                     "/ip4/10.0.0.5/dns/node1.example.com/tcp/4001"):
            self.assertIsNone(self.key(addr), addr)
        self.assertEqual(
            self.key("/ip4/45.9.1.5/dns/node.example.com/tcp/4001"),
            ("net4", "45.9.1.0/24"))
        for bad in (
                "/ip4/45.9.1.5/tcp/4001/p2p-circuit",   # relay
                "/p2p-circuit/ip4/45.9.1.5/tcp/4001",
                "/ip4/192.168.1.5/tcp/4001",            # private
                "/ip4/127.0.0.1/tcp/4001",
                "/ip4/100.64.1.5/tcp/4001",             # CGNAT
                "/ip4/45.9.1.999/tcp/4001",
                "/ip4/45.9.1/tcp/4001",
                "/ip4/45.9.1.5/tcp/99999",
                "/ip4/45.9.1.5/bogusproto/1",
                "/ip4//tcp/4001",
                "/ip4/45.9.1.5/tcp",                    # missing value
                " /ip4/45.9.1.5/tcp/4001",
                "/ip4/45.9.1.5/tcp/4001/",
                "/ip6/fe80::1/tcp/4001",
                "/ip6/2001:db8::1/tcp/4001",
                "", None, 42):
            self.assertIsNone(self.key(bad), repr(bad))
        # IPv6 /64 normalization.
        self.assertEqual(
            self.key("/ip6/2606:4700:4700::1111/tcp/4001"),
            self.key("/IP6/2606:4700:4700:0:0:0:0:2222/tcp/4001"))

    def test_special_use_space_never_keys(self):
        # Gate G1: only globally routable unicast IPs key. Every
        # special-use shape from the FINAL2 audit (several are
        # ip.is_global=True in Python — ORCHID, SRv6, site-local,
        # multicast, anycast specials) yields no key, v4 and v6.
        for addr in (
                # v4: benchmarking, protocol assignments, anycast
                # specials, documentation, multicast, reserved,
                # loopback, link-local, CGNAT, private, this-host
                "198.18.1.5", "198.19.9.5", "192.0.0.5", "192.0.0.9",
                "192.0.0.10", "192.31.196.5", "192.52.193.5",
                "192.88.99.5", "192.175.48.5", "192.12.109.5",
                "192.0.2.1", "198.51.100.1", "203.0.113.1",
                "224.0.0.1", "239.1.1.1", "240.0.0.1",
                "255.255.255.255", "127.0.0.1", "169.254.1.1",
                "100.64.1.5", "10.1.2.3", "172.16.1.1",
                "192.168.1.5", "0.0.0.0", "0.1.2.3",
                # v6: discard, benchmarking, ORCHIDv1/v2, SRv6,
                # site-local, documentation, multicast, loopback,
                # link-local, ULA, unspecified, anycast specials,
                # local-use NAT64, v4-translated/compatible
                "100::1", "2001:2::1", "2001:20::1", "2001:2f::1",
                "2001:10::1", "5f00::1", "fec0::1", "2001:db8::1",
                "3fff::1", "ff02::1", "ff0e::1", "::1", "fe80::1",
                "fc00::1", "fd00::1", "::", "2001:1::1",
                "2001:1::2", "2001:3::1", "2001:4:112::1",
                "2620:4f:8000::1", "64:ff9b:1:c0a8:105::1",
                "::ffff:0:2d09:105", "::45.9.1.5",
                "::ffff:192.168.1.5", "::ffff:198.18.1.5"):
            hint = ("/ip6/%s/tcp/4001" % addr if ":" in addr else addr)
            self.assertIsNone(self.key(hint), addr)
        # Controls: ordinary global unicast still keys, both families.
        self.assertEqual(self.key("45.9.1.5"), ("net4", "45.9.1.0/24"))
        self.assertEqual(self.key("/ip6/2606:4700:4700::1111/tcp/4001"),
                         ("net6", "2606:4700:4700::/64"))

    def test_embedded_ipv4_must_be_global(self):
        # Gate G1: NAT64 / 6to4 / Teredo embed an IPv4; it is
        # extracted and must itself be globally routable, and the
        # key is the embedded /24 (variants embedding one /24 link
        # with the plain address).
        for addr in ("64:ff9b::c0a8:105",      # NAT64 -> 192.168.1.5
                     "64:ff9b::c612:105",      # NAT64 -> 198.18.1.5
                     "2002:c0a8:0105::1",      # 6to4 -> 192.168.1.5
                     "2002:6440:0105::1",      # 6to4 -> 100.64.1.5
                     "2001:0::1"):             # Teredo, embeds junk
            self.assertIsNone(self.key("/ip6/%s/tcp/4001" % addr), addr)

        def teredo(server, client):
            # 2001:0000:<server>:0:0:<client XOR ffffffff>
            def words(ip):
                v = int.from_bytes(bytes(int(x) for x in ip.split(".")),
                                   "big")
                return v
            c = words(client) ^ 0xFFFFFFFF
            return "2001:0:%x:%x:0:0:%x:%x" % (
                words(server) >> 16, words(server) & 0xFFFF,
                c >> 16, c & 0xFFFF)

        # Teredo: private client or private server mints nothing.
        self.assertIsNone(self.key(
            "/ip6/%s/tcp/4001" % teredo("45.9.1.5", "192.168.1.5")))
        self.assertIsNone(self.key(
            "/ip6/%s/tcp/4001" % teredo("192.168.1.5", "45.10.1.5")))
        # Global embedded addresses key as the embedded /24.
        self.assertEqual(self.key("/ip6/64:ff9b::2d09:0105/tcp/4001"),
                         ("net4", "45.9.1.0/24"))   # NAT64 -> 45.9.1.5
        self.assertEqual(self.key("/ip6/2002:2d09:0105::1/tcp/4001"),
                         ("net4", "45.9.1.0/24"))   # 6to4 -> 45.9.1.5
        self.assertEqual(
            self.key("/ip6/%s/tcp/4001" % teredo("45.9.1.5", "45.10.1.5")),
            ("net4", "45.10.1.0/24"))               # Teredo client


class TestCensusLows(unittest.TestCase):
    def test_ceiling_cost_integer_exact_at_eth_scale(self):
        c = cen.census_from_statements([], AID, [4096], now=NOW)
        job = cen.generate_repair_jobs(
            c, ceiling_rate=10 ** 18, epochs_of_service=52)[0]
        self.assertEqual(job.copies_needed, 7)
        # Exact integer ceil: 7 copies * 1 GiB * 1 ETH * 52.
        self.assertEqual(job.ceiling_cost(), 7 * 52 * 10 ** 18)
        # Non-round chunks/rate: compare against Fraction arithmetic.
        from fractions import Fraction
        job2 = cen.RepairJob(
            job_id=b"\x00" * 32, artifact_id=AID, file_index=0, lo=0,
            hi=1000, copies_needed=3, target=7, epoch=0,
            epochs_of_service=7, min_effective=0.0, rarity=1.0,
            existing_holders=(), start_rate=1,
            ceiling_rate=10 ** 18 + 12345, rise_bps=1000)
        exact = Fraction(3 * 1000 * 262144 * (10 ** 18 + 12345) * 7,
                         1 << 30)
        self.assertEqual(job2.ceiling_cost(),
                         -(-exact.numerator // exact.denominator))

    def test_clock_rate_cap_and_typed_errors(self):
        with self.assertRaises(cen.CensusError):
            cen.clock_rate(1, 1024, 1000, cen.MAX_CLOCK_TICKS + 1)
        with self.assertRaises(cen.CensusError):
            cen.clock_rate(1, 1024, 1000, -1)
        with self.assertRaises(cen.CensusError):
            cen.clock_rate(1, 1 << 256, 1000, 10)
        with self.assertRaises(cen.CensusError):
            cen.clock_rate(0, 1024, 1000, 10)
        # Closed-form shortcuts agree with the schedule everywhere.
        schedule = cen.price_schedule(3, 100000, 777)
        for tick, rate in enumerate(schedule):
            self.assertEqual(cen.clock_rate(3, 100000, 777, tick), rate)
        # Naive geometric bound counterexample stays exact.
        self.assertEqual(cen.clock_rate(3, 150, 5000, 10), 141)

    def test_negative_huge_epoch_target_typed(self):
        c = cen.census_from_statements([], AID, [64], now=NOW)
        for kw in ({"epoch": -1}, {"epoch": 1 << 64},
                   {"target": 0}, {"target": -3},
                   {"target": cen.MAX_TARGET + 1},
                   {"epochs_of_service": 0}):
            with self.assertRaises(cen.CensusError, msg=repr(kw)):
                cen.generate_repair_jobs(c, **kw)
        with self.assertRaises(cen.CensusError):
            cen.rarity_score(1, target=0)
        with self.assertRaises(cen.CensusError):
            c.arithmetic_in_custody(target=1 << 40)
        with self.assertRaises(cen.CensusError):
            cen.census_from_statements([], AID, [-1], now=NOW)
        with self.assertRaises(cen.CensusError):
            cen.census_from_statements([], AID, [1 << 40], now=NOW)

    def test_length_prefixed_hashes_no_boundary_collision(self):
        # peer/artifact boundary shift must change the rendezvous hash.
        a = cen._rendezvous_u(b"ab", AID, 0, 0)
        b = cen._rendezvous_u(b"a", b"b" + AID[1:], 0, 0)
        self.assertNotEqual(a, b)
        # Possession seed binds every field.
        base = cen.possession_challenge_seed(EPOCH_SEED, AID, b"peer",
                                             0, 0, 64, 4)
        for args in ((b"\x08" * 32, AID, b"peer", 0, 0, 64, 4),
                     (EPOCH_SEED, AID2, b"peer", 0, 0, 64, 4),
                     (EPOCH_SEED, AID, b"peer2", 0, 0, 64, 4),
                     (EPOCH_SEED, AID, b"peer", 1, 0, 64, 4),
                     (EPOCH_SEED, AID, b"peer", 0, 0, 32, 4),
                     (EPOCH_SEED, AID, b"peer", 0, 0, 64, 5)):
            self.assertNotEqual(
                base, cen.possession_challenge_seed(*args))


def transcript_range(peer, lo, hi, count=4, verified_at=NOW, ttl=900):
    """One holder-bound transcript over [lo, hi) of the 64-leaf file."""
    ident = identity_for_peer(peer)
    leaves, hashes, root = file_fixture(64)
    seed = cen.possession_challenge_seed(
        EPOCH_SEED, AID, ident.peer_id, 0, lo, hi, count)
    responses = [(i, leaves[i], merkle.generate_proof(hashes, i))
                 for i in cen.sampled_leaf_indices(seed, count, lo, hi)]
    return cen.build_possession_transcript(
        ident.peer_id, AID, 0, lo, hi, epoch_seed=EPOCH_SEED,
        challenge_count=count, verified_at=verified_at, ttl=ttl,
        responses=responses, file_root=root, file_leaf_count=64,
        holder_identity=ident)


class TestHolderBindingH1(unittest.TestCase):
    """v0.6 audit H1: transcripts are holder-bound. Seed knowledge
    + public leaves must not forge custody for never-challenged
    identities; verified_at is bound to the signed window; TTL is
    capped at 15 minutes."""

    def evidenced(self, swarm, hints, transcripts):
        return cen.census_from_statements(
            swarm, AID, [64], now=NOW, operator_hints=hints,
            possession_transcripts=transcripts,
            challenge_epoch_seed=EPOCH_SEED,
            file_roots=file_roots_for([64]))

    def test_known_seed_public_leaves_never_challenged_no_custody(self):
        # THE H1 probe: 7 identities that were never challenged,
        # attacker knows the epoch seed AND every public leaf/proof,
        # distinct observer hints. Pre-fix this reached custody.
        swarm = full_swarm(7, [64])
        peers = [s["peer"] for s in swarm]
        hints = distinct_hints(peers)
        leaves, hashes, _root = file_fixture(64)
        attacker = tr.PeerIdentity(b"\xa7" * 32)
        for sign_as_attacker in (False, True):
            forged = []
            for peer in peers:
                seed = cen.possession_challenge_seed(
                    EPOCH_SEED, AID, peer, 0, 0, 64, 4)
                responses = tuple(
                    (i, leaves[i], tuple(merkle.generate_proof(
                        hashes, i)))
                    for i in cen.sampled_leaf_indices(seed, 4, 0, 64))
                digest = cen.responses_digest_for(
                    peer, AID, 0, 0, 64, seed, 4, responses)
                nonce = b"\x01" * 32
                sig = b""
                if sign_as_attacker:
                    # Attacker signs the exact holder payload with
                    # the WRONG key: still not the holder.
                    sig = attacker.sign(cen.possession_holder_payload(
                        peer, AID, 0, 0, 64, seed, 4, nonce, NOW,
                        NOW + 10, digest))
                forged.append(cen.PossessionTranscript(
                    peer=peer, artifact_id=AID, file_index=0,
                    range_lo=0, range_hi=64, challenge_seed=seed,
                    challenge_count=4, verified_at=NOW,
                    expires_at=NOW + 900, responses_digest=digest,
                    holder_nonce=nonce, holder_issued_at=NOW,
                    holder_expires_at=NOW + 10,
                    holder_signature=sig, responses=responses))
            self.assertFalse(
                self.evidenced(swarm, hints, forged).in_custody(
                    now=NOW),
                f"sign_as_attacker={sign_as_attacker}")
        # The builder likewise refuses to mint without the holder,
        # and refuses a mismatched holder identity.
        leaves, hashes, root = file_fixture(64)
        seed = cen.possession_challenge_seed(
            EPOCH_SEED, AID, peers[0], 0, 0, 64, 4)
        responses = [(i, leaves[i], merkle.generate_proof(hashes, i))
                     for i in cen.sampled_leaf_indices(seed, 4, 0, 64)]
        with self.assertRaises(cen.CensusError):
            cen.build_possession_transcript(
                peers[0], AID, 0, 0, 64, epoch_seed=EPOCH_SEED,
                challenge_count=4, verified_at=NOW, ttl=900,
                responses=responses, file_root=root,
                file_leaf_count=64)
        with self.assertRaises(cen.CensusError):
            cen.build_possession_transcript(
                peers[0], AID, 0, 0, 64, epoch_seed=EPOCH_SEED,
                challenge_count=4, verified_at=NOW, ttl=900,
                responses=responses, file_root=root,
                file_leaf_count=64, holder_identity=attacker)
        # Control: genuinely holder-signed transcripts pass.
        self.assertTrue(self.evidenced(
            swarm, hints, transcripts_for(peers, [64])).in_custody(
                now=NOW))

    def test_verified_at_bound_to_signed_window_and_ttl_capped(self):
        import dataclasses
        swarm = full_swarm(7, [64])
        peers = [s["peer"] for s in swarm]
        hints = distinct_hints(peers)
        good = transcripts_for(peers, [64])
        t = good[0]
        self.assertTrue(cen.transcript_valid(
            t, AID, EPOCH_SEED, NOW, file_roots=file_roots_for([64]),
            file_leaf_counts=[64]))
        # verified_at moved outside the signed window (still inside
        # the transcript TTL): builder-asserted time is not evidence.
        moved = dataclasses.replace(
            t, verified_at=NOW + 100, expires_at=NOW + 1000)
        self.assertFalse(cen.transcript_valid(
            moved, AID, EPOCH_SEED, NOW + 100,
            file_roots=file_roots_for([64]), file_leaf_counts=[64]))
        # TTL over the 15-min cap: invalid even though unexpired.
        long_ttl = dataclasses.replace(t, expires_at=NOW + 24 * 3600)
        self.assertFalse(cen.transcript_valid(
            long_ttl, AID, EPOCH_SEED, NOW,
            file_roots=file_roots_for([64]), file_leaf_counts=[64]))
        with self.assertRaises(cen.CensusError):
            transcripts_for(peers[:1], [64], ttl=901)
        # Over-long signed window refused at mint.
        with self.assertRaises(cen.CensusError):
            cen.build_possession_transcript(
                peers[0], AID, 0, 0, 64, epoch_seed=EPOCH_SEED,
                challenge_count=4, verified_at=NOW, ttl=900,
                responses=list(t.responses),
                holder_identity=identity_for_peer(peers[0]),
                holder_issued_at=NOW,
                holder_expires_at=NOW + 3600)
        # Tampered holder signature / nonce: not evidence.
        for forged in (
                dataclasses.replace(
                    t, holder_signature=bytes(
                        [t.holder_signature[0] ^ 1])
                    + t.holder_signature[1:]),
                dataclasses.replace(t, holder_nonce=b"\x02" * 32),
                dataclasses.replace(t, holder_signature=b"")):
            self.assertFalse(cen.transcript_valid(
                forged, AID, EPOCH_SEED, NOW,
                file_roots=file_roots_for([64]),
                file_leaf_counts=[64]))

    def test_count_capped_by_range_and_sample_distinct(self):
        # H3 (census half): count > range size refused at seed
        # derivation; the sample never repeats an index.
        with self.assertRaises(cen.CensusError):
            cen.possession_challenge_seed(
                EPOCH_SEED, AID, b"peer", 0, 0, 4, 5)
        with self.assertRaises(cen.CensusError):
            cen.sampled_leaf_indices(b"\x01" * 32, 5, 0, 4)
        for size in (3, 4, 8, 64, 1000):
            sample = cen.sampled_leaf_indices(
                b"\x03" * 32, size, 10, 10 + size)
            self.assertEqual(sorted(sample), list(range(10, 10 + size)))
        # Duplicate response indices refused at mint.
        peer = identity_for(1).peer_id
        leaves, hashes, root = file_fixture(64)
        seed = cen.possession_challenge_seed(
            EPOCH_SEED, AID, peer, 0, 0, 64, 4)
        idx = cen.sampled_leaf_indices(seed, 4, 0, 64)
        dup = [(idx[0], leaves[idx[0]],
                merkle.generate_proof(hashes, idx[0]))] * 4
        with self.assertRaises(cen.CensusError):
            cen.build_possession_transcript(
                peer, AID, 0, 0, 64, epoch_seed=EPOCH_SEED,
                challenge_count=4, verified_at=NOW, ttl=900,
                responses=dup, file_root=root, file_leaf_count=64,
                holder_identity=identity_for(1))


class TestMultiRangeUnionCoverageL1(unittest.TestCase):
    """v0.6 audit L1: segment coverage is the UNION of a holder's
    transcript ranges, not one transcript spanning the segment."""

    def evidenced(self, swarm, hints, transcripts):
        return cen.census_from_statements(
            swarm, AID, [64], now=NOW, operator_hints=hints,
            possession_transcripts=transcripts,
            challenge_epoch_seed=EPOCH_SEED,
            file_roots=file_roots_for([64]))

    def test_split_transcripts_union_cover_segment(self):
        swarm = full_swarm(7, [64])
        peers = [s["peer"] for s in swarm]
        hints = distinct_hints(peers)
        split = []
        for peer in peers:
            split.append(transcript_range(peer, 0, 32))
            split.append(transcript_range(peer, 32, 64))
        self.assertTrue(self.evidenced(
            swarm, hints, split).in_custody(now=NOW))
        # Overlapping union also covers.
        overlap = []
        for peer in peers:
            overlap.append(transcript_range(peer, 0, 40))
            overlap.append(transcript_range(peer, 24, 64))
        self.assertTrue(self.evidenced(
            swarm, hints, overlap).in_custody(now=NOW))
        # A gap in the union does not cover, however many pieces.
        gapped = []
        for peer in peers:
            gapped.append(transcript_range(peer, 0, 32))
            gapped.append(transcript_range(peer, 40, 64))
        self.assertFalse(self.evidenced(
            swarm, hints, gapped).in_custody(now=NOW))
        # One holder gapped, six whole: verified count 6, no custody.
        mixed = transcripts_for(peers[1:], [64]) + [
            transcript_range(peers[0], 0, 32),
            transcript_range(peers[0], 40, 64)]
        self.assertFalse(self.evidenced(
            swarm, hints, mixed).in_custody(now=NOW))


if __name__ == "__main__":
    unittest.main()
