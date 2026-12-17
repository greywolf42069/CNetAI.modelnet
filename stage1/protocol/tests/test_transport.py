"""Lane 3 transport primitives: identity, signed provider statements,
provider-record store, wire codecs, verify-before-store admission."""

import hashlib
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from protocol import cbor_det, merkle, transport as tr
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
        with self.assertRaises(tr.TransportError):   # per-key cap
            self.put(store, ident(3))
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


if __name__ == "__main__":
    unittest.main()
