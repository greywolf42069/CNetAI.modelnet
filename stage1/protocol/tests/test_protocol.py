"""unittest suite for ModelNet protocol v0.1."""

import hashlib
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from protocol import cbor_det, merkle
from protocol.manifest import (build_manifest, encode_manifest, decode_and_validate,
                               artifact_id, ManifestError)
from protocol.slices import SliceStore, sample_indices, verify_challenge_response
from protocol.peer import (Node, fetch_manifest, fetch_and_store,
                           encode_chunk_response, decode_chunk_response)


class TestCbor(unittest.TestCase):
    def test_golden_vector(self):
        # golden vector computed once and pinned
        obj = {"a": 1, "b": [2, b"x"], "files": [], 3: "intkey"}
        enc = cbor_det.encode(obj)
        self.assertEqual(enc, cbor_det.encode(cbor_det.decode(enc)))
        # canonical ordering: integer key 3 (1 byte) sorts before text keys
        self.assertEqual(enc[0], 0xA4)          # map(4)
        self.assertEqual(enc[1], 0x03)          # uint 3 first
        # full pinned hex
        self.assertEqual(enc.hex(),
                         "a4" "03" "66" "696e746b6579"
                         "61" "61" "01"
                         "61" "62" "82" "02" "41" "78"
                         "65" "66696c6573" "80")

    def test_determinism_key_order(self):
        a = cbor_det.encode({"b": 1, "a": 2})
        b = cbor_det.encode({"a": 2, "b": 1})
        self.assertEqual(a, b)

    def test_length_then_lexicographic(self):
        # "z" (1 byte) sorts before "aa" (2 bytes) despite lexicographic order
        enc = cbor_det.encode({"aa": 1, "z": 2})
        self.assertLess(enc.index(b"z"), enc.index(b"aa"))

    def test_reject_unsupported(self):
        for bad in (-1, 1.5, True, None):
            with self.assertRaises(ValueError):
                cbor_det.encode(bad)

    def test_roundtrip(self):
        obj = {"x": [1, 2, {"y": b"\x00\xff"}], "n": 2**40}
        self.assertEqual(cbor_det.decode(cbor_det.encode(obj)), obj)

    def test_hostile_input_raises_valueerror_only(self):
        # M1 regression: deep nesting, unhashable map keys, overlong
        # heads, non-canonical key order, and truncated heads must all
        # raise ValueError — never RecursionError / TypeError /
        # IndexError escaping into verify paths.
        deep = b"\x81" * 5000 + b"\x00"          # 5000-deep nested array
        array_key = b"\xa1\x81\x01\x02"          # {[1]: 2}
        map_key = b"\xa1\xa0\x02"                # {{}: 2}
        overlong_int = b"\x18\x05"               # 5 in 1-byte head form
        overlong_len = b"\x58\x01\x00"           # bytes(1) overlong head
        bad_order = b"\xa2\x61\x62\x01\x61\x61\x02"   # {"b":1,"a":2}
        dup_key = b"\xa2\x61\x61\x01\x61\x61\x02"     # {"a":1,"a":2}
        truncated_head = b"\x18"                 # head byte missing
        truncated_head8 = b"\x1b\x00\x01"        # 8-byte head cut short
        for blob in (deep, array_key, map_key, overlong_int,
                     overlong_len, bad_order, dup_key, truncated_head,
                     truncated_head8):
            with self.assertRaises(ValueError, msg=blob[:16].hex()):
                cbor_det.decode(blob)
        # Nesting at the cap still decodes; one past it does not.
        at_cap = b"\x81" * cbor_det.MAX_DEPTH + b"\x00"
        cbor_det.decode(at_cap)
        with self.assertRaises(ValueError):
            cbor_det.decode(b"\x81" * (cbor_det.MAX_DEPTH + 2) + b"\x00")



def small_leaves(n):
    # small content leaves; tree math doesn't care about size
    return [bytes([i]) * 32 for i in range(n)]


class TestMerkle(unittest.TestCase):
    def test_odd_counts(self):
        for n in (1, 2, 3, 5, 7, 11, 13):
            leaves = small_leaves(n)
            root = merkle.root_from_leaves(leaves)
            hashes = [merkle.leaf_hash(l) for l in leaves]
            for idx in range(n):
                proof = merkle.generate_proof(hashes, idx)
                self.assertTrue(
                    merkle.verify_proof(root, leaves[idx], idx, proof, n),
                    f"n={n} idx={idx}")

    def test_empty_root(self):
        self.assertEqual(merkle.root_from_leaves([]),
                         hashlib.sha256(b"").digest())

    def test_forgery_rejected(self):
        leaves = small_leaves(6)
        root = merkle.root_from_leaves(leaves)
        hashes = [merkle.leaf_hash(l) for l in leaves]
        proof = merkle.generate_proof(hashes, 2)
        # wrong leaf data
        self.assertFalse(merkle.verify_proof(root, b"\xff" * 32, 2, proof, 6))
        # wrong index
        self.assertFalse(merkle.verify_proof(root, leaves[2], 3, proof, 6))
        # corrupted sibling
        bad = [bytes(32)] + list(proof[1:])
        self.assertFalse(merkle.verify_proof(root, leaves[2], 2, bad, 6))
        # truncated proof
        self.assertFalse(merkle.verify_proof(root, leaves[2], 2, proof[:-1], 6))
        # foreign root
        self.assertFalse(merkle.verify_proof(bytes(32), leaves[2], 2, proof, 6))


def mkmanifest(nfiles=1, nleaves=12):
    files = []
    for i in range(nfiles):
        leaves = small_leaves(nleaves)
        files.append({
            "path": f"f{i}.bin",
            "size": nleaves * merkle.LEAF_SIZE,
            "leafCount": nleaves,
            "merkleRoot": merkle.root_from_leaves(leaves),
        })
    return build_manifest(files, created_at=1000), files


class TestManifest(unittest.TestCase):
    def test_roundtrip_and_id(self):
        m, _ = mkmanifest()
        data = encode_manifest(m)
        m2 = decode_and_validate(data)
        self.assertEqual(artifact_id(data), artifact_id(cbor_det.encode(m2)))

    def test_path_rejects(self):
        base = {"size": 0, "leafCount": 0, "merkleRoot": bytes(32)}
        for bad in ("../x", "/abs", "a//b", "a/./b", "a\\b", "", "x" * 513):
            with self.assertRaises(ManifestError, msg=bad):
                build_manifest([dict(base, path=bad)])

    def test_cap_rejects(self):
        base = {"path": "f", "size": 10, "leafCount": 1, "merkleRoot": bytes(32)}
        with self.assertRaises(ManifestError):
            build_manifest([dict(base, size=1 << 41, leafCount=1)])
        with self.assertRaises(ManifestError):
            build_manifest([dict(base, leafCount=5)])   # inconsistent leafCount
        with self.assertRaises(ManifestError):
            build_manifest([dict(base, merkleRoot=b"short")])
        with self.assertRaises(ManifestError):
            build_manifest([])

    def test_noncanonical_rejected(self):
        m, _ = mkmanifest()
        data = encode_manifest(m)
        # append garbage -> decode error
        with self.assertRaises(ManifestError):
            decode_and_validate(data + b"\x00")
        # tampered byte
        with self.assertRaises(ManifestError):
            decode_and_validate(data[:5] + bytes([data[5] ^ 1]) + data[6:])


class TestSlices(unittest.TestCase):
    def setUp(self):
        self.leaves = small_leaves(12)
        self.hashes = [merkle.leaf_hash(l) for l in self.leaves]
        self.root = merkle.root_from_leaf_hashes(self.hashes)
        self.store = SliceStore()
        self.store.register_file(0, 12, self.root)
        self.store.store_leaf_hashes(0, self.hashes)

    def test_store_verified_only(self):
        proof = merkle.generate_proof(self.hashes, 4)
        self.assertTrue(self.store.store_leaf(0, 4, self.leaves[4], proof))
        # forged leaf rejected
        self.assertFalse(self.store.store_leaf(0, 5, b"\x00" * 32, proof))
        self.assertFalse(self.store.has_leaf(0, 5))

    def test_challenge_pass(self):
        for i in range(6):
            proof = merkle.generate_proof(self.hashes, i)
            self.store.store_leaf(0, i, self.leaves[i], proof)
        seed = b"seed-1"
        resp = self.store.answer_challenge(0, seed, 4, [(0, 6)])
        self.assertTrue(verify_challenge_response(self.root, 12, seed, 4,
                                                  [(0, 6)], resp))

    def test_challenge_fail_unheld(self):
        for i in range(3):
            proof = merkle.generate_proof(self.hashes, i)
            self.store.store_leaf(0, i, self.leaves[i], proof)
        seed = b"seed-2"
        # sample over the full file — indices beyond 2 are unheld
        idxs = sample_indices(seed, 5, 12, [(0, 12)])
        if any(i > 2 for i in idxs):
            with self.assertRaises(KeyError):
                self.store.answer_challenge(0, seed, 5, [(0, 12)])

    def test_challenge_fail_forged_response(self):
        for i in range(6):
            proof = merkle.generate_proof(self.hashes, i)
            self.store.store_leaf(0, i, self.leaves[i], proof)
        seed = b"seed-3"
        resp = self.store.answer_challenge(0, seed, 3, [(0, 6)])
        idx, leaf, proof = resp[0]
        forged = [(idx, b"\x00" * len(leaf), proof)] + resp[1:]
        self.assertFalse(verify_challenge_response(self.root, 12, seed, 3,
                                                   [(0, 6)], forged))


class TestPeer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.leaves = small_leaves(12)
        cls.root = merkle.root_from_leaves(cls.leaves)
        m, _ = mkmanifest(nleaves=12)
        # mkmanifest uses same deterministic small_leaves, so roots match
        cls.manifest = m
        cls.mbytes = encode_manifest(m)
        cls.aid = artifact_id(cls.mbytes).hex()

    def setUp(self):
        self.nodes = []

    def tearDown(self):
        for n in self.nodes:
            n.stop()

    def mknode(self, with_data=False):
        n = Node()
        n.serve_background()
        if with_data:
            n.add_artifact(self.mbytes, {0: self.leaves})
        self.nodes.append(n)
        return n

    def test_fetch_verify_and_store(self):
        A = self.mknode(with_data=True)
        B = self.mknode()
        mb = fetch_manifest(A.url(), self.aid)
        n = fetch_and_store(A.url(), B, mb, self.aid, {0: [(0, 6)]})
        self.assertEqual(n, 6)
        store = B.artifact(self.aid)["store"]
        self.assertEqual(store.held_ranges(0), [(0, 6)])

    def test_chunk_roundtrip_encoding(self):
        leaf, proof = b"abc", [b"x" * 32]
        self.assertEqual(decode_chunk_response(encode_chunk_response(leaf, proof)),
                         (leaf, proof))

    def test_serves_verified_chunks(self):
        A = self.mknode(with_data=True)
        B = self.mknode()
        mb = fetch_manifest(A.url(), self.aid)
        n = fetch_and_store(A.url(), B, mb, self.aid, {0: [(3, 9)]})
        self.assertEqual(n, 6)
        # B can now serve those leaves onward (D pulls from B)
        D = self.mknode()
        n2 = fetch_and_store(B.url(), D, mb, self.aid, {0: [(3, 9)]})
        self.assertEqual(n2, 6)
        storeD = D.artifact(self.aid)["store"]
        self.assertEqual(storeD.leaves[0][5], self.leaves[5])
        # unheld leaf -> 404
        import urllib.error
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            fetch_and_store(B.url(), self.mknode(), mb, self.aid, {0: [(0, 3)]})
        self.assertEqual(ctx.exception.code, 404)

    def test_have_endpoint(self):
        import json as j
        import urllib.request
        A = self.mknode(with_data=True)
        out = j.loads(urllib.request.urlopen(A.url() + "/have").read())
        self.assertIn(self.aid, out)
        self.assertIn([0, 12], out[self.aid]["0"])

    def test_gossip_announce(self):
        A = self.mknode()
        B = self.mknode()
        C = self.mknode()
        A.add_peer(B.url())
        B.add_peer(C.url())
        A.announce_have({self.aid: {"0": [[0, 12]]}})
        # no crash; propagation is best-effort fire-and-forget
        # deeper assertions would need hooks; smoke only.


class TestDemoInProcess(unittest.TestCase):
    def test_demo_logic(self):
        import io
        from contextlib import redirect_stdout
        sys.path.insert(0, os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        import demo as demo_mod
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = demo_mod.run(verbose=True)
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("PASS artifact reconstructed byte-identical", out)
        self.assertIn("PASS unheld-range claim correctly fails", out)


if __name__ == "__main__":
    unittest.main()
