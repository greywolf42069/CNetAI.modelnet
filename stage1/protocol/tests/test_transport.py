"""Lane 3 transport primitives: identity, signed provider statements,
provider-record store, wire codecs, verify-before-store admission."""

import hashlib
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from protocol import cbor_det, merkle, registry, transport as tr
from protocol.slices import SliceStore

NOW = 1_800_000_000
AID = hashlib.sha256(b"artifact").digest()
AID2 = hashlib.sha256(b"other").digest()


def ident(n=1):
    return tr.PeerIdentity(bytes([n]) * 32)


class TestEd25519(unittest.TestCase):
    def test_rfc8032_vector1_verify(self):
        pub = bytes.fromhex(
            "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig = bytes.fromhex(
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        self.assertTrue(tr.ed25519_verify(pub, b"", sig))
        self.assertFalse(tr.ed25519_verify(pub, b"x", sig))

    def test_sign_verify_roundtrip_and_tamper(self):
        a, b = ident(1), ident(2)
        sig = a.sign(b"hello")
        self.assertTrue(tr.ed25519_verify(a.pubkey, b"hello", sig))
        self.assertFalse(tr.ed25519_verify(a.pubkey, b"hellp", sig))
        self.assertFalse(tr.ed25519_verify(b.pubkey, b"hello", sig))
        bad = bytearray(sig); bad[10] ^= 1
        self.assertFalse(tr.ed25519_verify(a.pubkey, b"hello", bytes(bad)))

    def test_rejects_small_order_and_garbage(self):
        self.assertFalse(tr.ed25519_verify(b"\x01" + b"\x00" * 31,
                                           b"m", b"\x00" * 64))
        self.assertFalse(tr.ed25519_verify(b"short", b"m", b"\x00" * 64))
        self.assertFalse(tr.ed25519_verify(ident().pubkey, b"m", b"\xff" * 64))


class TestPeerIdentity(unittest.TestCase):
    def test_libp2p_peer_id_shape(self):
        a = ident(7)
        # Ed25519 libp2p PeerIds are identity multihashes, base58 "12D3KooW.."
        self.assertTrue(a.peer_id_b58.startswith("12D3KooW"))
        self.assertEqual(tr.b58decode(a.peer_id_b58), a.peer_id)
        self.assertEqual(tr.pubkey_from_peer_id(a.peer_id), a.pubkey)
        self.assertEqual(len(a.peer_id), 38)

    def test_distinct_identities_distinct_ids(self):
        self.assertNotEqual(ident(1).peer_id, ident(2).peer_id)


class TestProviderStatement(unittest.TestCase):
    def stmt(self, a=None, **kw):
        kw.setdefault("now", NOW)
        return tr.build_provider_statement(
            a or ident(), AID, [[0, 0, 100], [0, 200, 300], [1, 0, 5]],
            addrs=["/ip4/203.0.113.7/tcp/4001",
                   "/ip4/198.51.100.2/tcp/4001/p2p-circuit"],
            payout=b"\x11" * 20, **kw)

    def test_roundtrip(self):
        s = tr.verify_provider_statement(self.stmt(), now=NOW + 60)
        self.assertEqual(s["artifact"], AID)
        self.assertEqual(s["ranges"], [[0, 0, 100], [0, 200, 300], [1, 0, 5]])
        self.assertTrue(tr.statement_covers(s, 0, 250))
        self.assertFalse(tr.statement_covers(s, 0, 150))

    def test_tampered_statement_rejected(self):
        env = cbor_det.decode(self.stmt())
        stmt = cbor_det.decode(env[1])
        stmt["ranges"] = [[0, 0, 999999]]       # claim more than signed
        forged = cbor_det.encode([1, cbor_det.encode(stmt), env[2]])
        with self.assertRaises(tr.TransportError):
            tr.verify_provider_statement(forged, now=NOW)

    def test_wrong_signer_rejected(self):
        env = cbor_det.decode(self.stmt(ident(1)))
        other = cbor_det.decode(self.stmt(ident(2)))
        forged = cbor_det.encode([1, env[1], other[2]])
        with self.assertRaises(tr.TransportError):
            tr.verify_provider_statement(forged, now=NOW)

    def test_expired_and_future_rejected(self):
        with self.assertRaises(tr.TransportError):
            tr.verify_provider_statement(
                self.stmt(), now=NOW + tr.RECORD_TTL_SECONDS)
        with self.assertRaises(tr.TransportError):
            tr.verify_provider_statement(self.stmt(), now=NOW - 7200)

    def test_range_bounds_fail_closed(self):
        # H3 regression: hi / fileIndex are bounded at build AND verify
        # (manifest caps: <4096 files, <=2^22 leaves per file). A
        # statement claiming [[0,0,2^63]] must be refused by schema,
        # never reach key derivation.
        a = ident()
        for ranges in ([[0, 0, 1 << 63]],
                       [[0, 0, tr.MAX_LEAVES_PER_FILE + 1]],
                       [[tr.MAX_FILES_PER_ARTIFACT, 0, 1]],
                       [[1 << 32, 0, 1]]):
            with self.assertRaises(tr.TransportError):
                tr.build_provider_statement(a, AID, ranges, now=NOW)
        # Boundary values are accepted.
        env = tr.build_provider_statement(
            a, AID, [[tr.MAX_FILES_PER_ARTIFACT - 1, 0,
                      tr.MAX_LEAVES_PER_FILE]], now=NOW)
        s = tr.verify_provider_statement(env, now=NOW)
        self.assertEqual(s["ranges"][0][2], tr.MAX_LEAVES_PER_FILE)
        # A forged-but-signed out-of-bounds statement (signed by hand,
        # bypassing build) is refused at verify.
        stmt = {"v": 1, "peer": a.peer_id, "pub": a.pubkey, "payout": b"",
                "artifact": AID, "ranges": [[0, 0, 1 << 63]], "addrs": [],
                "issued": NOW, "expires": NOW + 3600, "seq": 0}
        stmt_bytes = cbor_det.encode(stmt)
        sig = a.sign(b"modelnet/1/provider-statement\x00" + stmt_bytes)
        forged = cbor_det.encode([1, stmt_bytes, sig])
        with self.assertRaises(tr.TransportError):
            tr.verify_provider_statement(forged, now=NOW)
        store = tr.ProviderRecordStore()
        with self.assertRaises(tr.TransportError):
            store.put(forged, now=NOW)
        self.assertEqual(len(store), 0)

    def test_key_count_arithmetic_and_cap(self):
        # H3: key count is computed without materializing; a statement
        # spanning more shards than the per-peer cap is refused by
        # counting (store put + statement_keys), not by allocating.
        a = ident()
        wide = tr.verify_provider_statement(
            tr.build_provider_statement(
                a, AID, [[0, 0, tr.MAX_LEAVES_PER_FILE]], now=NOW),
            now=NOW)
        # 1 artifact key + 1024 shard keys (1 TiB / 1 GiB shards).
        self.assertEqual(tr.statement_key_count(wide), 1025)
        with self.assertRaises(tr.TransportError):
            tr.statement_keys(wide)
        store = tr.ProviderRecordStore()
        with self.assertRaises(tr.TransportError):
            store.put(tr.build_provider_statement(
                a, AID, [[0, 0, tr.MAX_LEAVES_PER_FILE]], now=NOW),
                now=NOW)
        self.assertEqual(len(store), 0)
        # Overlapping shard spans from adjacent ranges count once.
        s = {"artifact": AID, "ranges": [[0, 0, 100], [0, 200, 300],
                                         [0, 4096, 4200], [1, 0, 10]]}
        self.assertEqual(tr.statement_key_count(s), 4)
        self.assertEqual(len(tr.statement_keys(s)), 4)
        # Out-of-bounds key derivation is a TransportError, never an
        # OverflowError or a truncated collision.
        with self.assertRaises(tr.TransportError):
            tr.range_record_key(AID, 1 << 32, 0)
        with self.assertRaises(tr.TransportError):
            tr.range_record_key(AID, 0, 1 << 32)

    def test_bad_inputs_fail_closed(self):
        a = ident()
        for ranges in ([[0, 5, 5]], [[0, 0, 10], [0, 5, 15]], [[0, -1, 5]]):
            with self.assertRaises(tr.TransportError):
                tr.build_provider_statement(a, AID, ranges, now=NOW)
        with self.assertRaises(tr.TransportError):
            tr.build_provider_statement(a, b"short", [[0, 0, 1]], now=NOW)
        with self.assertRaises(tr.TransportError):
            tr.build_provider_statement(a, AID, [[0, 0, 1]],
                                        payout=b"\x00" * 19, now=NOW)


    def test_addr_length_cap_is_utf8_bytes_like_go(self):
        # LOW divergence: Go caps addr at 512 BYTES (len(string));
        # Python capped chars, so a 300-rune/600-byte addr built
        # here and rejected there. Both build and verify now cap
        # UTF-8 bytes.
        a = ident()
        ok_addr = "/" + "\u00e9" * 255       # 511 bytes, 256 chars
        env = tr.build_provider_statement(
            a, AID, [[0, 0, 1]], addrs=[ok_addr], now=NOW)
        self.assertEqual(
            tr.verify_provider_statement(env, now=NOW)["addrs"],
            [ok_addr])
        big_addr = "/" + "\u00e9" * 300      # 601 bytes, 301 chars
        with self.assertRaises(tr.TransportError):
            tr.build_provider_statement(
                a, AID, [[0, 0, 1]], addrs=[big_addr], now=NOW)
        # Hand-signed statement carrying it: refused at verify.
        stmt = {"v": 1, "peer": a.peer_id, "pub": a.pubkey,
                "payout": b"", "artifact": AID, "ranges": [[0, 0, 1]],
                "addrs": [big_addr], "issued": NOW,
                "expires": NOW + 3600, "seq": 0}
        stmt_bytes = cbor_det.encode(stmt)
        sig = a.sign(b"modelnet/1/provider-statement\x00" + stmt_bytes)
        with self.assertRaises(tr.TransportError):
            tr.verify_provider_statement(
                cbor_det.encode([1, stmt_bytes, sig]), now=NOW)

    def test_surrogate_addr_raises_transport_error(self):
        # LOW: a surrogate code point in an addr used to escape as
        # a raw UnicodeEncodeError from the CBOR encoder. It is a
        # shape-invalid addr: build raises TransportError, and the
        # observed-addr parser rejects it as a hint (None).
        a = ident()
        for bad in ("/ip4/45.9.1.5/tcp/4001\ud800", "/dns/\udfff",
                    "/\ud800"):
            with self.assertRaises(tr.TransportError):
                tr.build_provider_statement(
                    a, AID, [[0, 0, 1]], addrs=[bad], now=NOW)
            self.assertIsNone(tr.canonical_observed_addr_key(bad))


class TestProviderRecordStore(unittest.TestCase):
    def put(self, store, a, aid=AID, ranges=((0, 0, 100),), **kw):
        kw.setdefault("now", NOW)
        env = tr.build_provider_statement(a, aid, [list(r) for r in ranges],
                                          **kw)
        return store.put(env, now=NOW)

    def test_lookup_by_artifact_and_leaf(self):
        store = tr.ProviderRecordStore()
        self.put(store, ident(1), ranges=((0, 0, 100),))
        self.put(store, ident(2), ranges=((0, 100, 200),))
        self.put(store, ident(3), aid=AID2, ranges=((0, 0, 100),))
        self.assertEqual(len(store.providers_for_artifact(AID, now=NOW)), 2)
        hits = store.providers_for_leaf(AID, 0, 150, now=NOW)
        self.assertEqual([h["peer"] for h in hits], [ident(2).peer_id])
        self.assertEqual(store.providers_for_leaf(AID, 0, 500, now=NOW), [])

    def test_shard_keying(self):
        # Leaf in shard 1 (4096..8191) is found via the range key, and the
        # statement is published under both shard keys it overlaps.
        store = tr.ProviderRecordStore()
        s = self.put(store, ident(1), ranges=((0, 4000, 4200),))
        keys = tr.statement_keys(s)
        self.assertIn(tr.range_record_key(AID, 0, 0), keys)
        self.assertIn(tr.range_record_key(AID, 0, 1), keys)
        self.assertIn(tr.artifact_record_key(AID), keys)
        self.assertEqual(
            len(store.providers_for_leaf(AID, 0, 4100, now=NOW)), 1)
        self.assertEqual(
            store.providers_for_leaf(AID, 0, 4300, now=NOW), [])

    def test_newer_seq_replaces_older_and_stale_refused(self):
        store = tr.ProviderRecordStore()
        a = ident(1)
        self.put(store, a, ranges=((0, 0, 100),), seq=1)
        self.put(store, a, ranges=((0, 100, 200),), seq=2)
        self.assertEqual(store.providers_for_leaf(AID, 0, 50, now=NOW), [])
        self.assertEqual(
            len(store.providers_for_leaf(AID, 0, 150, now=NOW)), 1)
        with self.assertRaises(tr.TransportError):
            self.put(store, a, ranges=((0, 0, 100),), seq=1)

    def test_equal_seq_replay_refused_identical_idempotent(self):
        # M2 regression: publish seq=5 ranges [0,10) payout B, then
        # replay a captured seq=5 with ranges [0,5) payout A. The held
        # record must not roll back; only a byte-identical re-put of
        # the held envelope is admitted (idempotent).
        store = tr.ProviderRecordStore()
        a = ident(1)
        held = tr.build_provider_statement(
            a, AID, [[0, 0, 10]], payout=b"\xbb" * 20, seq=5, now=NOW)
        store.put(held, now=NOW)
        replay = tr.build_provider_statement(
            a, AID, [[0, 0, 5]], payout=b"\xaa" * 20, seq=5, now=NOW)
        with self.assertRaises(tr.TransportError):
            store.put(replay, now=NOW)
        got = store.providers_for_artifact(AID, now=NOW)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["ranges"], [[0, 0, 10]])
        self.assertEqual(got[0]["payout"], b"\xbb" * 20)
        # Byte-identical re-put is fine and changes nothing.
        store.put(held, now=NOW)
        self.assertEqual(len(store), 1)
        # A genuinely newer seq still replaces.
        self.put(store, a, ranges=((0, 0, 5),), seq=6)
        self.assertEqual(
            store.providers_for_artifact(AID, now=NOW)[0]["ranges"],
            [[0, 0, 5]])

    def test_expiry_prunes(self):
        store = tr.ProviderRecordStore()
        self.put(store, ident(1), ttl=3600)
        later = NOW + 3601
        self.assertEqual(store.providers_for_artifact(AID, now=later), [])
        self.assertEqual(len(store), 0)

    def test_caps_enforced(self):
        store = tr.ProviderRecordStore(max_per_key=2, max_per_peer=3)
        self.put(store, ident(1))
        self.put(store, ident(2))
        # Per-key cap is a size bound, not first-come-forever (M3):
        # the newcomer is admitted by evicting the oldest record.
        self.put(store, ident(3))
        peers = {s["peer"]
                 for s in store.providers_for_artifact(AID, now=NOW)}
        self.assertEqual(peers, {ident(2).peer_id, ident(3).peer_id})
        store2 = tr.ProviderRecordStore(max_per_peer=2)
        with self.assertRaises(tr.TransportError):   # artifact + 2 shards > 2
            self.put(store2, ident(1), ranges=((0, 0, 9000),))

    def test_forged_record_never_stored(self):
        store = tr.ProviderRecordStore()
        env = tr.build_provider_statement(ident(1), AID, [[0, 0, 10]],
                                          now=NOW)
        bad = bytearray(env); bad[-1] ^= 1
        with self.assertRaises(tr.TransportError):
            store.put(bytes(bad), now=NOW)
        self.assertEqual(len(store), 0)


class TestKademliaKeys(unittest.TestCase):
    def test_domain_separation(self):
        self.assertNotEqual(tr.artifact_record_key(AID),
                            tr.range_record_key(AID, 0, 0))
        self.assertNotEqual(tr.range_record_key(AID, 0, 0),
                            tr.range_record_key(AID, 0, 1))
        self.assertNotEqual(tr.range_record_key(AID, 0, 0),
                            tr.range_record_key(AID2, 0, 0))

    def test_closest_peers_deterministic(self):
        peers = [ident(i).peer_id for i in range(1, 30)]
        key = tr.artifact_record_key(AID)
        got = tr.closest_peers(key, peers, k=5)
        self.assertEqual(len(got), 5)
        dists = [tr.xor_distance(tr.dht_node_id(p), key) for p in got]
        self.assertEqual(dists, sorted(dists))


class TestWireCodecs(unittest.TestCase):
    def test_chunk_request_roundtrip_and_bounds(self):
        data = tr.encode_chunk_request(AID, 2, 100, 4)
        self.assertEqual(tr.decode_chunk_request(data), (AID, 2, 100, 4, True))
        with self.assertRaises(tr.TransportError):
            tr.encode_chunk_request(AID, 0, 0, 5)    # >4 leaves (SPEC §2.3)
        with self.assertRaises(tr.TransportError):
            tr.decode_chunk_request(cbor_det.encode([AID, 0, 0, 99, 1]))

    def test_chunk_response_statuses(self):
        for status in (tr.STATUS_NOT_HAVE, tr.STATUS_BUSY):
            got = tr.decode_chunk_response(tr.encode_chunk_response(status))
            self.assertEqual(got, (status, [], []))
        with self.assertRaises(tr.TransportError):
            tr.decode_chunk_response(cbor_det.encode([99, [], []]))

    def test_manifest_response_hash_checked(self):
        manifest = b"manifest-bytes"
        aid = hashlib.sha256(manifest).digest()
        status, got = tr.decode_manifest_response(
            tr.encode_manifest_response(tr.STATUS_OK, manifest), aid)
        self.assertEqual((status, got), (tr.STATUS_OK, manifest))
        with self.assertRaises(tr.TransportError):
            tr.decode_manifest_response(
                tr.encode_manifest_response(tr.STATUS_OK, b"evil"), aid)


class TestVerifyBeforeStore(unittest.TestCase):
    def test_only_proof_verified_leaves_admitted(self):
        leaves = [b"leaf-%d" % i * 100 for i in range(8)]
        hashes = [merkle.leaf_hash(x) for x in leaves]
        root = merkle.root_from_leaf_hashes(hashes)
        store = SliceStore()
        store.register_file(0, len(leaves), root)
        proof = merkle.generate_proof(hashes, 3)
        self.assertTrue(tr.admit_chunk(store, 0, 3, leaves[3], proof))
        self.assertTrue(store.has_leaf(0, 3))
        # Wrong bytes with a genuine proof, and genuine bytes at the
        # wrong index: both refused, nothing stored.
        self.assertFalse(tr.admit_chunk(store, 0, 4, b"forged",
                                        merkle.generate_proof(hashes, 4)))
        self.assertFalse(tr.admit_chunk(store, 0, 5, leaves[3], proof))
        self.assertFalse(store.has_leaf(0, 4))
        self.assertFalse(store.has_leaf(0, 5))

class TestRecordStoreAntiFlood(unittest.TestCase):
    """M3 regressions: diversity-aware admission/eviction and bounded
    seq tombstones. The honest 65th provider is not refused behind a
    Sybil fill."""

    def env(self, n, seq=0, ttl=tr.RECORD_TTL_SECONDS, now=NOW,
            ranges=((0, 0, 100),)):
        return tr.build_provider_statement(
            ident(n), AID, [list(r) for r in ranges], seq=seq, ttl=ttl,
            now=now)

    def test_sybil_component_cannot_fill_bucket(self):
        store = tr.ProviderRecordStore()   # per-key cap 64
        admitted = 0
        for i in range(1, 65):
            try:
                store.put(self.env(i), now=NOW,
                          observer_hint="/ip4/45.9.1.%d/tcp/4001"
                          % (10 + i % 200))
                admitted += 1
            except tr.TransportError:
                pass
        # One observer-measured /24 component holds at most the
        # per-component cap, however many PeerIds it mints.
        self.assertEqual(admitted, tr.MAX_RECORDS_PER_COMPONENT_PER_KEY)
        # The honest provider from elsewhere is admitted, not eclipsed.
        store.put(self.env(200), now=NOW,
                  observer_hint="/ip4/45.77.1.5/tcp/4001")
        peers = {s["peer"] for s in store.providers_for_artifact(AID, now=NOW)}
        self.assertIn(ident(200).peer_id, peers)

    def test_full_bucket_evicts_oldest_of_most_represented(self):
        store = tr.ProviderRecordStore(max_per_key=4,
                                       max_per_component_per_key=4)
        # Bucket: 3 from one component + 1 singleton, all same expiry.
        for i in (1, 2, 3):
            store.put(self.env(i), now=NOW, observer_hint="one-operator")
        store.put(self.env(4), now=NOW, observer_hint="other-operator")
        # Newcomer evicts the oldest of the most-represented
        # component (ident 1), not the singleton.
        store.put(self.env(5), now=NOW, observer_hint="honest-operator")
        peers = {s["peer"] for s in store.providers_for_artifact(AID, now=NOW)}
        self.assertEqual(peers, {ident(i).peer_id for i in (2, 3, 4, 5)})
        # Equal expiry / no hint: eviction is unconditional (M3) —
        # the newcomer is never refused behind a full bucket.
        store2 = tr.ProviderRecordStore(max_per_key=2)
        store2.put(self.env(1), now=NOW)
        store2.put(self.env(2), now=NOW)
        store2.put(self.env(3), now=NOW)
        peers2 = {s["peer"]
                  for s in store2.providers_for_artifact(AID, now=NOW)}
        self.assertEqual(peers2, {ident(2).peer_id, ident(3).peer_id})

    def test_honest_65th_admitted_behind_floods(self):
        # M3 residual regressions (Go parity): 64 Sybils fill the
        # bucket; the honest 65th is admitted by eviction in every
        # flood shape that used to refuse it.
        # (a) No observer hint, equal expiry.
        store = tr.ProviderRecordStore()
        for i in range(1, 65):
            store.put(self.env(i), now=NOW)
        store.put(self.env(200), now=NOW)
        peers = {s["peer"] for s in store.providers_for_artifact(AID, now=NOW)}
        self.assertIn(ident(200).peer_id, peers)
        self.assertEqual(len(peers), 64)
        # (b) Distinct observed /24 hints, equal expiry.
        store = tr.ProviderRecordStore()
        for i in range(1, 65):
            store.put(self.env(i), now=NOW,
                      observer_hint="/ip4/45.%d.1.5/tcp/4001" % i)
        store.put(self.env(200), now=NOW,
                  observer_hint="/ip4/45.200.1.5/tcp/4001")
        peers = {s["peer"] for s in store.providers_for_artifact(AID, now=NOW)}
        self.assertIn(ident(200).peer_id, peers)
        self.assertEqual(len(peers), 64)
        # (c) Max-expiry flood: issued at the +3600s skew tolerance
        # with 24h TTL. Honest at normal expiry AND at equal max
        # expiry both admitted; attackers refreshing in place gain
        # no permanent eclipse.
        for honest_now in (NOW, NOW + 3600):
            store = tr.ProviderRecordStore()
            for i in range(1, 65):
                store.put(self.env(i, now=NOW + 3600), now=NOW)
            store.put(self.env(200, now=honest_now), now=NOW)
            peers = {s["peer"]
                     for s in store.providers_for_artifact(AID, now=NOW)}
            self.assertIn(ident(200).peer_id, peers, honest_now)
            self.assertEqual(len(peers), 64)

    def test_global_caps_records_artifacts_buckets(self):
        # M3: total records / artifacts / buckets are hard-bounded,
        # refusal is atomic (nobody evicted), and a put whose own
        # eviction frees the slot still fits under the cap.
        aid3 = hashlib.sha256(b"third").digest()
        store = tr.ProviderRecordStore(max_records=3)
        for i, aid in enumerate((AID, AID2, aid3), start=1):
            store.put(tr.build_provider_statement(
                ident(i), aid, [[0, 0, 100]], now=NOW), now=NOW)
        with self.assertRaises(tr.TransportError):
            store.put(tr.build_provider_statement(
                ident(4), AID, [[0, 0, 100]], now=NOW), now=NOW)
        self.assertEqual(len(store), 3)
        # Eviction frees the record slot: full bucket + global cap
        # still admits the newcomer.
        store = tr.ProviderRecordStore(max_per_key=2, max_records=2)
        for i in (1, 2, 3):
            store.put(self.env(i), now=NOW)
        self.assertEqual(len(store), 2)
        self.assertIn(ident(3).peer_id, {s["peer"] for s in
                      store.providers_for_artifact(AID, now=NOW)})
        # Artifact cap: a third artifact refuses even with record
        # headroom; a second provider for a known artifact fits.
        store = tr.ProviderRecordStore(max_artifacts=2)
        store.put(self.env(1), now=NOW)
        store.put(tr.build_provider_statement(
            ident(2), AID2, [[0, 0, 100]], now=NOW), now=NOW)
        with self.assertRaises(tr.TransportError):
            store.put(tr.build_provider_statement(
                ident(3), aid3, [[0, 0, 100]], now=NOW), now=NOW)
        store.put(self.env(4), now=NOW)
        self.assertEqual(len(store), 3)
        # Bucket cap: each statement here occupies 2 buckets
        # (artifact + shard); a new artifact would need 2 more.
        store = tr.ProviderRecordStore(max_buckets=3)
        store.put(self.env(1), now=NOW)
        with self.assertRaises(tr.TransportError):
            store.put(tr.build_provider_statement(
                ident(2), AID2, [[0, 0, 100]], now=NOW), now=NOW)
        self.assertEqual(len(store), 1)   # atomic: nothing stored
        store.put(self.env(3), now=NOW)   # same buckets: fits
        self.assertEqual(len(store), 2)

    def test_expired_pruned_on_put_and_seq_tombstone_bounded(self):
        store = tr.ProviderRecordStore(max_tombstones=3)
        # Fill bucket with short-lived records; after expiry a put
        # prunes them instead of refusing behind stale records.
        small = tr.ProviderRecordStore(max_per_key=2)
        small.put(self.env(1, ttl=60), now=NOW)
        small.put(self.env(2, ttl=60), now=NOW)
        small.put(self.env(3, now=NOW + 61), now=NOW + 61)
        self.assertEqual(
            len(small.providers_for_artifact(AID, now=NOW + 61)), 1)
        # Tombstone: seq cannot roll back while it lives, resets
        # after it lapses, and the map stays bounded.
        store.put(self.env(10, seq=5, ttl=60), now=NOW)
        store.prune_expired(NOW + 61)
        self.assertEqual(len(store), 0)
        # Tombstone expiry = statement expiry (NOW+60), already lapsed
        # at NOW+61: seq reset is allowed again.
        store.put(self.env(10, seq=0, now=NOW + 61), now=NOW + 61)
        # Evicted record leaves a live tombstone: equal seq refused,
        # higher seq admitted.
        store2 = tr.ProviderRecordStore(max_per_key=1)
        store2.put(self.env(20, seq=5), now=NOW, observer_hint="op-a")
        store2.put(self.env(21, seq=0, now=NOW + 10), now=NOW + 10,
                   observer_hint="op-b")   # fresher: evicts ident(20)
        with self.assertRaises(tr.TransportError):
            store2.put(self.env(20, seq=5, now=NOW + 20), now=NOW + 20,
                       observer_hint="op-a")
        store2.put(self.env(20, seq=6, now=NOW + 20), now=NOW + 20,
                   observer_hint="op-a")
        # Bounded: many expired identities leave <= max_tombstones.
        for i in range(30, 40):
            store.put(self.env(i, ttl=60), now=NOW)
        store.prune_expired(NOW + 30)   # tombstones still live window
        store.prune_expired(NOW + 61)
        self.assertLessEqual(len(store._tombstones), 3)


class TestChunkResponseCaps(unittest.TestCase):
    """M5: decode caps match the Go node (leaves/leaf size/proof)."""

    def test_caps_enforced(self):
        leaf = b"x" * 32
        proof = [b"\x01" * 32]
        ok = tr.decode_chunk_response(tr.encode_chunk_response(
            tr.STATUS_OK, [leaf] * 4, [proof] * 4))
        self.assertEqual(len(ok[1]), 4)
        hostile = (
            [tr.STATUS_OK, [leaf] * 5, [proof] * 5],          # >4 leaves
            [tr.STATUS_OK, [b"x" * 300_000], [proof]],        # leaf size
            [tr.STATUS_OK, [leaf], [[b"\x01" * 32] * 65]],   # proof len
            [tr.STATUS_OK, [leaf] * 100,
             [[b"\x01" * 32] * 1000] * 100],                 # audit shape
        )
        for obj in hostile:
            with self.assertRaises(tr.TransportError):
                tr.decode_chunk_response(cbor_det.encode(obj))
        with self.assertRaises(tr.TransportError):
            tr.decode_chunk_response(b"\x00" * (tr.MAX_CHUNK_RESPONSE_BYTES + 1))
        with self.assertRaises(tr.TransportError):
            tr.encode_chunk_response(tr.STATUS_OK, [leaf] * 5, [proof] * 5)


class TestRegistryGuard(unittest.TestCase):
    """M4: registry records name principal vs fee, carry provenance,
    dedupe, and drop fee-ratio-violating logs. No "amount" field."""

    def fake_log(self, net, fee, tx="0x" + "ab" * 32, log_index="0x0",
                 block="0x64"):
        data = (net.to_bytes(32, "big") + fee.to_bytes(32, "big")
                + (96).to_bytes(32, "big") + (3).to_bytes(32, "big")
                + b"uri" + b"\x00" * 29)
        return {
            "address": registry.CONTRACT,
            "topics": [registry.sponsored_topic(),
                       "0x" + "aa" * 32,
                       "0x" + "0" * 24 + "11" * 20],
            "data": "0x" + data.hex(),
            "transactionHash": tx,
            "logIndex": log_index,
            "blockNumber": block,
        }

    def test_principal_fee_provenance_dedupe(self):
        good = self.fake_log(97 * 10 ** 16, 3 * 10 ** 16)
        bad_fee = self.fake_log(0, 10 ** 18, tx="0x" + "cd" * 32)
        # M4 residual: a correct-topic, correct-fee log emitted by
        # ANOTHER contract must be dropped, never relabeled as
        # vault provenance; a log with no address likewise.
        wrong_contract = self.fake_log(
            97 * 10 ** 16, 3 * 10 ** 16, tx="0x" + "ef" * 32)
        wrong_contract["address"] = "0x" + "de" * 20
        no_address = self.fake_log(
            97 * 10 ** 16, 3 * 10 ** 16, tx="0x" + "12" * 32)
        del no_address["address"]
        logs = [good, dict(good), bad_fee, wrong_contract, no_address]
        orig = registry._rpc
        registry._rpc = lambda url, method, params, timeout=15: (
            hex(registry.SEPOLIA_CHAIN_ID) if method == "eth_chainId"
            else logs)
        try:
            out = registry.read_sponsored_events(from_block="0x64")
        finally:
            registry._rpc = orig
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["events"]), 1)   # deduped, bad dropped
        ev = out["events"][0]
        self.assertNotIn("amount", ev)
        self.assertNotIn("net", ev)
        self.assertEqual(ev["net_principal_wei"], 97 * 10 ** 16)
        self.assertEqual(ev["fee_wei"], 3 * 10 ** 16)
        self.assertEqual(ev["txHash"], "0x" + "ab" * 32)
        self.assertEqual(ev["logIndex"], 0)
        self.assertEqual(ev["blockNumber"], 100)
        self.assertEqual(ev["chainId"], registry.SEPOLIA_CHAIN_ID)
        self.assertEqual(ev["sourceEvent"], registry.SPONSORED_SIGNATURE)
        self.assertEqual(ev["sourceContract"],
                         registry.CONTRACT.lower())


if __name__ == "__main__":
    unittest.main()
