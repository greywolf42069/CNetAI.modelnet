"""unittest suite for ModelNet protocol v0.1."""

import hashlib
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from protocol import cbor_det, merkle
from protocol.manifest import (build_manifest, encode_manifest, decode_and_validate,
                               artifact_id, ManifestError,
                               expected_leaf_length)
from protocol.slices import SliceStore, sample_indices, verify_challenge_response
from protocol import peer as peer_mod
from protocol.peer import (Node, fetch_manifest, fetch_chunk, fetch_and_store,
                           encode_chunk_response, decode_chunk_response,
                           MAX_ANNOUNCE_BYTES, MAX_CHUNK_RESPONSE_BYTES,
                           MAX_MANIFEST_RESPONSE_BYTES)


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
    # Full-size leaves: manifest size is n * LEAF_SIZE, and leaf length
    # must match the manifest position exactly (M6).
    return [bytes([i]) * merkle.LEAF_SIZE for i in range(n)]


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
        base = {"size": 0, "leafCount": 0,
                "merkleRoot": merkle.EMPTY_ROOT}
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


class TestManifestPathsAndCaps(unittest.TestCase):
    def entry(self, path):
        return {"path": path, "size": 0, "leafCount": 0,
                "merkleRoot": merkle.EMPTY_ROOT}

    def test_windows_reserved_and_trailing_dot_space_rejected(self):
        for bad in ("CON", "con.txt", "dir/AUX.tar.gz", "PRN", "nul",
                    "COM1", "com9.log", "LPT1", "lpt9.txt", "CONIN$",
                    "file.", "file ", "dir /file", "dir/file. ",
                    "dir./file", "..."):
            with self.assertRaises(ManifestError, msg=bad):
                build_manifest([self.entry(bad)])
        for good in ("console.txt", "conman", "com10", "lpt0x",
                     "file..txt", ".hidden", "a/b c.txt", "auxiliary"):
            build_manifest([self.entry(good)])  # must not raise

    def test_control_chars_rejected(self):
        for bad in ("a\x00b", "a\x01b", "a\x1fb", "a\x7fb", "a\tb",
                    "a\nb", "a\rb", "dir/\x85file"):
            with self.assertRaises(ManifestError, msg=repr(bad)):
                build_manifest([self.entry(bad)])

    def test_casefold_collisions_rejected(self):
        for paths in (("Foo.txt", "foo.txt"),
                      ("Dir/File.bin", "dir/file.bin"),
                      ("a", "A/b"),          # file vs directory alias
                      ("A/b", "a")):
            with self.assertRaises(ManifestError, msg=str(paths)):
                build_manifest([self.entry(p) for p in paths])
        # Distinct names differing by more than case are fine.
        build_manifest([self.entry("Foo.txt"), self.entry("Foo2.txt"),
                        self.entry("dir/a"), self.entry("dir/b")])

    def test_nfc_nfd_collisions_rejected(self):
        # NFC "café" vs NFD "cafe + combining acute": distinct strings,
        # same file on normalization-insensitive filesystems (macOS).
        nfc, nfd = "caf\u00e9", "cafe\u0301"
        for paths in ((nfc, nfd), (nfd, nfc),
                      ("Dir/" + nfc, "dir/" + nfd + "/x"),  # file vs dir
                      (nfc + "/x", nfd),                    # dir vs file
                      ("CAF\u00c9", nfd)):                  # case + norm
            with self.assertRaises(ManifestError, msg=str(paths)):
                build_manifest([self.entry(p) for p in paths])
        # A lone NFD (or NFC) name is legitimate; only the collision
        # is refused. Canonically distinct names stay distinct.
        build_manifest([self.entry(nfd)])
        build_manifest([self.entry(nfc), self.entry("cafe"),
                        self.entry("caf\u00e8")])

    def test_colon_ads_aliases_rejected(self):
        # ":" in a component is a Windows alternate data stream
        # ("file.txt:hidden" writes into "file.txt") or a drive-relative
        # path ("C:file") — never the file the manifest names.
        for bad in ("a:b", "file.txt:hidden", "C:file", "dir/a:b",
                    ":", "a/:b", "dir:/file"):
            with self.assertRaises(ManifestError, msg=bad):
                build_manifest([self.entry(bad)])
        build_manifest([self.entry("a-b_c.d/e f.txt")])  # must not raise

    def test_metadata_cap_counts_utf8_bytes_not_chars(self):
        base = [self.entry("f")]
        # 2048 two-byte chars = exactly 4096 bytes: admitted.
        build_manifest(base, metadata="é" * 2048)
        # 2049 chars is under the old char cap but 4098 bytes: refused.
        with self.assertRaises(ManifestError):
            build_manifest(base, metadata="é" * 2049)
        build_manifest(base, metadata="x" * 4096)
        with self.assertRaises(ManifestError):
            build_manifest(base, metadata="x" * 4097)

    def test_empty_file_root_must_be_empty_root(self):
        build_manifest([self.entry("empty")])  # EMPTY_ROOT: admitted
        for bad_root in (bytes(32), b"\x01" * 32,
                         merkle.leaf_hash(b"")):
            with self.assertRaises(ManifestError):
                build_manifest([{"path": "empty", "size": 0,
                                 "leafCount": 0, "merkleRoot": bad_root}])
        # Same rule on the wire: a crafted manifest with an arbitrary
        # empty-file root fails decode_and_validate.
        crafted = cbor_det.encode({
            "version": 1, "createdAt": 0,
            "files": [{"path": "empty", "size": 0,
                       "leafSize": merkle.LEAF_SIZE, "leafCount": 0,
                       "merkleRoot": bytes(32)}]})
        with self.assertRaises(ManifestError):
            decode_and_validate(crafted)


class TestManifestHostileInput(unittest.TestCase):
    """Every malformed manifest shape/type raises ManifestError —
    never a raw KeyError/TypeError escaping past callers that catch
    the documented error type (v0.3 final audit LOW)."""

    def entry(self, **over):
        e = {"path": "f", "size": 0, "leafCount": 0,
             "merkleRoot": merkle.EMPTY_ROOT}
        e.update(over)
        return e

    def test_build_manifest_malformed_types(self):
        for bad_files in (None, "f", 123, b"f", {"path": "f"}, object()):
            with self.assertRaises(ManifestError,
                                   msg=type(bad_files).__name__):
                build_manifest(bad_files)
        for bad_entry in (None, "f", 1, True, [], b"f"):
            with self.assertRaises(ManifestError,
                                   msg=type(bad_entry).__name__):
                build_manifest([bad_entry])
        for key in ("path", "size", "leafCount", "merkleRoot"):
            e = self.entry()
            del e[key]
            with self.assertRaises(ManifestError, msg=f"missing {key}"):
                build_manifest([e])
        bad_values = {
            "path": [None, 1, b"f", [], {}, True, "\ud800"],
            "size": [None, "0", 1.5, True, -1, [], {}, b"\x00",
                     float("nan"), 1 << 41],
            "leafCount": [None, "0", 1.5, True, -1, [], {}, 1,
                          10 ** 10000],
            "merkleRoot": [None, "x" * 32, bytearray(32), [], 123,
                           b"short"],
        }
        for field, values in bad_values.items():
            for i, bad in enumerate(values):
                with self.subTest(field=field, i=i):
                    with self.assertRaises(ManifestError):
                        build_manifest([self.entry(**{field: bad})])
        for kwargs in ({"created_at": v} for v in
                       (None, "0", 1.5, True, -1, 1 << 64, [])):
            with self.assertRaises(ManifestError, msg=str(kwargs)):
                build_manifest([self.entry()], **kwargs)
        for kwargs in ({"predecessor": v} for v in
                       ("x", 123, [], b"short", bytearray(32))):
            with self.assertRaises(ManifestError, msg=str(kwargs)):
                build_manifest([self.entry()], **kwargs)
        for kwargs in ({"metadata": v} for v in
                       (123, b"x", [], {}, "\ud800")):
            with self.assertRaises(ManifestError, msg=str(kwargs)):
                build_manifest([self.entry()], **kwargs)

    def test_decode_and_validate_malformed_types(self):
        wire_entry = {"path": "f", "size": 0,
                      "leafSize": merkle.LEAF_SIZE, "leafCount": 0,
                      "merkleRoot": merkle.EMPTY_ROOT}
        base = {"version": 1, "createdAt": 0, "files": [wire_entry]}
        decode_and_validate(cbor_det.encode(base))  # sanity: valid

        def mutated(top_over=None, entry_over=None, drop_top=(),
                    drop_entry=()):
            e = dict(wire_entry)
            e.update(entry_over or {})
            for k in drop_entry:
                del e[k]
            m = dict(base, files=[e])
            m.update(top_over or {})
            for k in drop_top:
                del m[k]
            return cbor_det.encode(m)

        cases = []
        for field, values in {
                "version": [0, 2, "1", b"\x01", [], {}],
                "createdAt": ["0", b"\x00", [], {}],
                "files": ["x", 123, b"x", {}, [], ["nope"], [1], [[]]],
                "predecessor": ["x", 123, [], b"short"],
                "metadata": [123, b"x", [], {}]}.items():
            for i, bad in enumerate(values):
                cases.append((f"{field}[{i}]",
                              mutated(top_over={field: bad})))
        for field, values in {
                "path": [1, b"f", [], {}, "a:b", "../x", ""],
                "size": ["0", b"\x00", [], {}, 1],
                "leafSize": [1, "262144", [], {}],
                "leafCount": ["0", b"\x00", [], {}, 1],
                "merkleRoot": ["x" * 32, [], 123, b"short"]}.items():
            for i, bad in enumerate(values):
                cases.append((f"entry.{field}[{i}]",
                              mutated(entry_over={field: bad})))
        for key in ("version", "createdAt", "files"):
            cases.append((f"missing {key}", mutated(drop_top=(key,))))
        for key in wire_entry:
            cases.append((f"entry missing {key}",
                          mutated(drop_entry=(key,))))
        cases.append(("extra top key", mutated(top_over={"zz": 1})))
        cases.append(("int top key", mutated(top_over={3: "x"})))
        cases.append(("entry extra key",
                      mutated(entry_over={"zz": 1})))
        for label, blob in cases:
            with self.subTest(case=label):
                with self.assertRaises(ManifestError):
                    decode_and_validate(blob)
        # Non-map top levels and non-bytes inputs.
        for blob in (cbor_det.encode([]), cbor_det.encode("x"),
                     cbor_det.encode(1)):
            with self.assertRaises(ManifestError):
                decode_and_validate(blob)
        valid = cbor_det.encode(base)
        for bad_data in (None, "x", 123, [], {}, bytearray(valid)):
            with self.assertRaises(ManifestError,
                                   msg=type(bad_data).__name__):
                decode_and_validate(bad_data)

    def test_encode_and_artifact_id_malformed(self):
        cyclic = {}
        cyclic["self"] = cyclic
        deep = cur = []
        for _ in range(5000):
            nxt = []
            cur.append(nxt)
            cur = nxt
        for bad in (None, object(), {"a": object()},
                    {"a": "\ud800"}, {"a": -1}, {"a": 1 << 64},
                    cyclic, deep):
            with self.assertRaises(ManifestError,
                                   msg=type(bad).__name__):
                encode_manifest(bad)
        for bad in (None, "x", 123, [], {}):
            with self.assertRaises(ManifestError,
                                   msg=type(bad).__name__):
                artifact_id(bad)
        self.assertEqual(artifact_id(bytearray(b"x")),
                         artifact_id(b"x"))

    def test_expected_leaf_length_malformed(self):
        self.assertEqual(
            expected_leaf_length(merkle.LEAF_SIZE + 5, 2, 1), 5)
        self.assertEqual(
            expected_leaf_length(merkle.LEAF_SIZE + 5, 2, 0),
            merkle.LEAF_SIZE)
        for i, args in enumerate(
                (("0", 0, 0), (0, "0", 0), (0, 0, "0"),
                 (True, 1, 0), (10, True, 0), (10, 1, True),
                 (-1, 0, 0), (10, 0, 0), (10, 2, 0), (0, 1, 0),
                 (0, 0, 0), (10, 1, 1), (10, 1, -1),
                 (None, None, None), (10 ** 10000, 1, 0))):
            with self.assertRaises(ManifestError, msg=f"case {i}"):
                expected_leaf_length(*args)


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


class TestPeerHardening(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.leaves = small_leaves(12)
        m, _ = mkmanifest(nleaves=12)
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

    def _raw_post(self, node, headers):
        import http.client
        conn = http.client.HTTPConnection(node.host, node.port, timeout=5)
        conn.putrequest("POST", "/announce")
        for k, v in headers.items():
            conn.putheader(k, v)
        conn.endheaders()
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        return resp.status, body

    def test_announce_content_length_bounded_and_strict(self):
        A = self.mknode()
        # Oversize declared length refused before any body is read.
        status, _ = self._raw_post(
            A, {"Content-Length": str(MAX_ANNOUNCE_BYTES + 1)})
        self.assertEqual(status, 413)
        # Negative / junk lengths refused cleanly.
        for bad in ("-5", "abc", "+5", "5.0"):
            status, _ = self._raw_post(A, {"Content-Length": bad})
            self.assertEqual(status, 400, bad)
        # Missing length: 411, not an unbounded read.
        status, _ = self._raw_post(A, {})
        self.assertEqual(status, 411)
        # Server still healthy afterwards.
        import urllib.request
        out = urllib.request.urlopen(A.url() + "/have", timeout=5).read()
        self.assertEqual(out, b"{}")

    def test_announce_non_object_json_rejected(self):
        import urllib.error
        import urllib.request
        A = self.mknode()
        req = urllib.request.Request(
            A.url() + "/announce", data=b"[1,2,3]",
            headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)

    def test_negative_announce_hop_not_forwarded(self):
        import json as j
        from unittest import mock
        n = Node()
        self.nodes.append(n)
        n.add_peer("http://peer")
        with mock.patch.object(peer_mod, "_post_json") as post:
            # Negative hops defeat the gossip TTL if forwarded
            # incremented; junk/over-TTL hops are dropped too.
            for bad in (-1, -1000000, 2, 100, "0", True, None, 1.5):
                n.receive_announce({"_hop": bad})
                post.assert_not_called()
            for hop, forwarded in ((0, 1), (1, 2)):
                post.reset_mock()
                n.receive_announce({"_hop": hop})
                post.assert_called_once()
                body = j.loads(post.call_args[0][1])
                self.assertEqual(body["_hop"], forwarded)
            post.reset_mock()
            n.receive_announce({})  # missing hop defaults to 0
            post.assert_called_once()
            self.assertEqual(j.loads(post.call_args[0][1])["_hop"], 1)

    def test_stop_without_serve_does_not_deadlock(self):
        import threading
        n = Node()  # never served: shutdown() would block forever
        t = threading.Thread(target=n.stop)
        t.start()
        t.join(timeout=5)
        self.assertFalse(t.is_alive())
        n.stop()  # idempotent
        served = self.mknode()
        served.stop()
        served.stop()  # teardown stops it a third time; also fine

    def test_make_proof_failure_is_clean_409(self):
        import urllib.error
        import urllib.request
        A = self.mknode(with_data=True)
        store = A.artifact(self.aid)["store"]
        store.leaf_hashes[0] = {}  # held leaf, no way to prove it
        self.assertTrue(store.has_leaf(0, 0))
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(
                f"{A.url()}/chunk/{self.aid}/0/0", timeout=5)
        self.assertEqual(ctx.exception.code, 409)
        self.assertEqual(ctx.exception.read(), b"proof unavailable")
        # Handler survived: /have still answers.
        out = urllib.request.urlopen(A.url() + "/have", timeout=5).read()
        self.assertIn(self.aid.encode(), out)

    def test_client_response_reads_bounded_with_timeout(self):
        calls = []

        class FakeResp:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                calls.append(("read", n))
                return b"x" * n  # always a full (oversize) buffer

        def fake_urlopen(url, timeout=None):
            calls.append(("urlopen", url, timeout))
            return FakeResp()

        orig = peer_mod.urllib.request.urlopen
        peer_mod.urllib.request.urlopen = fake_urlopen
        try:
            with self.assertRaises(ManifestError):
                fetch_manifest("http://peer", self.aid, timeout=3)
            self.assertEqual(calls[0][2], 3.0)  # timeout plumbed through
            self.assertEqual(calls[1],
                             ("read", MAX_MANIFEST_RESPONSE_BYTES + 1))
            calls.clear()
            with self.assertRaises(ValueError):
                fetch_chunk("http://peer", self.aid, 0, 0, timeout=2)
            self.assertEqual(calls[0][2], 2.0)
            self.assertEqual(calls[1],
                             ("read", MAX_CHUNK_RESPONSE_BYTES + 1))
            # Gossip POST: bounded response read, timeout, oversize body
            # never sent.
            calls.clear()
            self.assertFalse(peer_mod._post_json(
                "http://peer/announce", b"{}", timeout=4))
            self.assertEqual(calls[0][2], 4.0)
            calls.clear()
            self.assertFalse(peer_mod._post_json(
                "http://peer/announce", b"x" * (MAX_ANNOUNCE_BYTES + 1)))
            self.assertEqual(calls, [])
        finally:
            peer_mod.urllib.request.urlopen = orig

    def test_declared_oversize_response_refused_before_read(self):
        class FakeResp:
            headers = {"Content-Length": str(MAX_MANIFEST_RESPONSE_BYTES + 1)}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                raise AssertionError("must not read an oversize body")

        orig = peer_mod.urllib.request.urlopen
        peer_mod.urllib.request.urlopen = lambda url, timeout=None: FakeResp()
        try:
            with self.assertRaises(ManifestError):
                fetch_manifest("http://peer", self.aid)
        finally:
            peer_mod.urllib.request.urlopen = orig

    def test_invalid_timeouts_rejected(self):
        for bad in (0, -1, float("inf"), float("nan"), "5", True):
            with self.assertRaises(ValueError, msg=repr(bad)):
                fetch_manifest("http://peer", self.aid, timeout=bad)
            with self.assertRaises(ValueError, msg=repr(bad)):
                Node(request_timeout=bad)

    def test_decode_chunk_response_caps(self):
        with self.assertRaises(ValueError):
            decode_chunk_response(b"x" * (MAX_CHUNK_RESPONSE_BYTES + 1))
        with self.assertRaises(ValueError):  # oversize leaf
            decode_chunk_response(cbor_det.encode(
                [b"x" * (merkle.LEAF_SIZE + 1), []]))
        with self.assertRaises(ValueError):  # too many siblings
            decode_chunk_response(cbor_det.encode(
                [b"leaf", [b"x" * 32] * 65]))
        with self.assertRaises(ValueError):  # short sibling
            decode_chunk_response(cbor_det.encode([b"leaf", [b"short"]]))

    def test_server_handler_timeout_closes_slow_client(self):
        import socket
        import time
        n = Node(request_timeout=0.3)
        n.serve_background()
        self.nodes.append(n)
        start = time.monotonic()
        with socket.create_connection((n.host, n.port), timeout=5) as s:
            s.sendall(b"POST /announce HTTP/1.1\r\n")  # never completed
            s.settimeout(5)
            self.assertEqual(s.recv(4096), b"")  # server hung up
        self.assertLess(time.monotonic() - start, 4)

    def test_add_artifact_leaf_length_enforced(self):
        A = self.mknode()
        short = [b"x" * 32] * 12  # manifest claims 12 full leaves
        with self.assertRaises(ManifestError):
            A.add_artifact(self.mbytes, {0: short})
        with self.assertRaises(ManifestError):  # incomplete list
            A.add_artifact(self.mbytes, {0: self.leaves[:6]})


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

class TestMerkleNeverRaise(unittest.TestCase):
    """M5: verify_proof never raises; proof cap + iterative fold."""

    def test_hostile_inputs_return_false(self):
        leaves = small_leaves(6)
        root = merkle.root_from_leaves(leaves)
        hashes = [merkle.leaf_hash(l) for l in leaves]
        proof = merkle.generate_proof(hashes, 2)
        self.assertTrue(merkle.verify_proof(root, leaves[2], 2, proof, 6))
        hostile = [
            (root, leaves[2], 2, [b"\x00" * 32] * 5000, 1 << 63),
            (root, leaves[2], 2, proof, 1 << 100),
            (root, leaves[2], True, proof, 6),
            (root, leaves[2], 2, proof, True),
            (root, leaves[2], -1, proof, 6),
            (root, leaves[2], 2, "not-a-proof", 6),
            (root, leaves[2], 2, [b"short"], 6),
            (root, leaves[2], 2, [None] * len(proof), 6),
            ("root", leaves[2], 2, proof, 6),
            (b"short", leaves[2], 2, proof, 6),
            (root, b"x" * (merkle.LEAF_SIZE + 1), 2, proof, 6),
            (root, None, 2, proof, 6),
            (None, leaves[2], 2, proof, 6),
            (root, leaves[2], 2, proof + [b"\x00" * 32], 6),
        ]
        for args in hostile:
            self.assertFalse(merkle.verify_proof(*args), repr(args)[:80])


class TestChallengeVacuousPass(unittest.TestCase):
    """M5: count=0 is not a pass; sampling rejects negative ranges
    and never materializes the pool."""

    def test_count_zero_false(self):
        leaves = small_leaves(12)
        root = merkle.root_from_leaves(leaves)
        self.assertFalse(verify_challenge_response(
            root, 12, b"seed", 0, [(0, 12)], []))
        self.assertFalse(verify_challenge_response(
            root, 12, b"seed", -1, [(0, 12)], []))
        with self.assertRaises(ValueError):
            sample_indices(b"seed", 0, 12, [(0, 12)])
        with self.assertRaises(ValueError):
            sample_indices(b"seed", 4, 12, [(-5, 12)])
        # Huge range: arithmetic sampling, indices in range.
        idx = sample_indices(b"seed", 8, 1 << 40, [(0, 1 << 40)])
        self.assertTrue(all(0 <= i < (1 << 40) for i in idx))
        # Overlapping ranges merge (same sample as explicit merge).
        self.assertEqual(
            sample_indices(b"seed", 16, 1000, [(0, 100), (50, 150)]),
            sample_indices(b"seed", 16, 1000, [(0, 150)]))


if __name__ == "__main__":
    unittest.main()
