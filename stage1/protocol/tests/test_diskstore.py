"""unittest suite for DiskSliceStore persistence."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from protocol import merkle
from protocol.manifest import (build_manifest, encode_manifest,
                               decode_and_validate, artifact_id)
from protocol.slices import sample_indices, verify_challenge_response
from protocol.diskstore import DiskSliceStore, validate_artifact_id


def small_leaves(n):
    return [bytes([i]) * 32 for i in range(n)]


def mkartifact(nleaves=12):
    leaves = small_leaves(nleaves)
    hashes = [merkle.leaf_hash(l) for l in leaves]
    files = [{
        "path": "f0.bin",
        "size": nleaves * merkle.LEAF_SIZE,
        "leafCount": nleaves,
        "merkleRoot": merkle.root_from_leaf_hashes(hashes),
    }]
    m = build_manifest(files, created_at=1000)
    mbytes = encode_manifest(m)
    return mbytes, artifact_id(mbytes).hex(), leaves, hashes


def populate(dstore, aid, hashes, leaves, indices):
    st = dstore.store(aid)
    st.store_leaf_hashes(0, hashes)
    for i in indices:
        proof = merkle.generate_proof(hashes, i)
        assert st.store_leaf(0, i, leaves[i], proof)
    return st


class DiskStoreBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        self.mbytes, self.aid, self.leaves, self.hashes = mkartifact()

    def populate_no_hashes(self, dstore, indices):
        """Store leaves WITHOUT store_leaf_hashes (proof-verified only).

        On disk the hash list is then PARTIAL (per-leaf entries written by
        store_leaf itself) and thus self-asserted/unverifiable — leaves can
        only survive restart via their persisted proofs."""
        st = dstore.store(self.aid)
        for i in indices:
            proof = merkle.generate_proof(self.hashes, i)
            assert st.store_leaf(0, i, self.leaves[i], proof)
        return st


class TestRestartSurvival(DiskStoreBase):
    def test_store_kill_restart(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        populate(d1, self.aid, self.hashes, self.leaves, range(3, 9))
        # kill: drop references, fresh instance on same dir
        del d1
        d2 = DiskSliceStore(self.dir)
        st = d2.store(self.aid)
        self.assertIsNotNone(st)
        self.assertEqual(st.held_ranges(0), [(3, 9)])
        # manifest recovered by artifactId
        self.assertEqual(d2.manifest_bytes(self.aid), self.mbytes)
        self.assertEqual(d2.manifest(self.aid),
                         decode_and_validate(self.mbytes))
        # challenge passes after restart
        seed = b"restart-seed"
        resp = st.answer_challenge(0, seed, 3, [(3, 9)])
        root = merkle.root_from_leaf_hashes(self.hashes)
        self.assertTrue(verify_challenge_response(
            root, 12, seed, 3, [(3, 9)], resp))
        self.assertEqual(d2.load_report["leaves_loaded"], 6)

    def test_partial_slice_noncontiguous(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        populate(d1, self.aid, self.hashes, self.leaves, [1, 2, 5, 9, 10, 11])
        del d1
        d2 = DiskSliceStore(self.dir)
        st = d2.store(self.aid)
        self.assertEqual(st.held_ranges(0), [(1, 3), (5, 6), (9, 12)])
        # challenge over the tail range works
        seed = b"partial"
        resp = st.answer_challenge(0, seed, 2, [(9, 12)])
        root = merkle.root_from_leaf_hashes(self.hashes)
        self.assertTrue(verify_challenge_response(
            root, 12, seed, 2, [(9, 12)], resp))

    def test_corrupt_leaf_quarantined(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        populate(d1, self.aid, self.hashes, self.leaves, range(3, 9))
        del d1
        # corrupt leaf 5 on disk
        lf = Path(self.dir) / self.aid / "files" / "0" / "leaves" / "5.leaf"
        data = bytearray(lf.read_bytes())
        data[0] ^= 0xFF
        lf.write_bytes(bytes(data))
        d2 = DiskSliceStore(self.dir)
        st = d2.store(self.aid)
        self.assertFalse(st.has_leaf(0, 5))
        self.assertEqual(st.held_ranges(0), [(3, 5), (6, 9)])
        self.assertEqual(d2.load_report["leaves_quarantined"], 1)
        self.assertEqual(d2.load_report["leaves_loaded"], 5)
        # corrupt file moved aside, not deleted
        qdir = Path(self.dir) / self.aid / "quarantine"
        self.assertTrue(any(qdir.iterdir()))
        # challenge sampling only held leaves still passes
        seed = b"post-corrupt"
        resp = st.answer_challenge(0, seed, 3, st.held_ranges(0))
        root = merkle.root_from_leaf_hashes(self.hashes)
        self.assertTrue(verify_challenge_response(
            root, 12, seed, 3, st.held_ranges(0), resp))
        # claiming the lost leaf in ranges: if sampled, answer fails KeyError
        idxs = sample_indices(b"s", 10, 12, [(5, 6)])
        self.assertEqual(idxs, [5] * 10)
        with self.assertRaises(KeyError):
            st.answer_challenge(0, b"s", 10, [(5, 6)])
        # other leaves byte-identical
        self.assertEqual(st.leaves[0][4], self.leaves[4])

    def test_hash_list_tamper_fail_closed(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        populate(d1, self.aid, self.hashes, self.leaves, range(0, 4))
        del d1
        # tamper one entry in the persisted full hash list
        hp = Path(self.dir) / self.aid / "files" / "0" / "hashes.bin"
        raw = bytearray(hp.read_bytes())
        raw[4] ^= 0xFF  # first byte of entry 0's hash
        hp.write_bytes(bytes(raw))
        d2 = DiskSliceStore(self.dir)
        st = d2.store(self.aid)
        # complete list no longer matches root -> dropped as untrusted...
        self.assertEqual(d2.load_report["hashes_dropped"], 1)
        # ...but the untampered leaves still verify via their persisted
        # proofs, so they survive and are served
        self.assertEqual(d2.load_report["leaves_loaded"], 4)
        self.assertEqual(st.held_ranges(0), [(0, 4)])

    def test_tampered_leaf_and_hash_entry_quarantined(self):
        # The original vulnerability: leaf + hash entry flipped consistently
        # in the (complete) hash list.
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        populate(d1, self.aid, self.hashes, self.leaves, range(0, 4))
        del d1
        evil = bytes([0xAA]) * 32
        evil_hash = merkle.leaf_hash(evil)
        lf = Path(self.dir) / self.aid / "files" / "0" / "leaves" / "1.leaf"
        lf.write_bytes(evil)
        hp = Path(self.dir) / self.aid / "files" / "0" / "hashes.bin"
        raw = bytearray(hp.read_bytes())
        # entries sorted by index: entry for index 1 at offset 36
        raw[36 + 4:36 + 36] = evil_hash
        hp.write_bytes(bytes(raw))
        d2 = DiskSliceStore(self.dir)
        st = d2.store(self.aid)
        # complete list no longer root-verifies (evil leaf is not part of
        # the tree) -> hash path dead; the proof for index 1 only verifies
        # the genuine leaf, so the evil leaf is quarantined
        self.assertFalse(st.has_leaf(0, 1))
        self.assertEqual(st.held_ranges(0), [(0, 1), (2, 4)])
        self.assertEqual(d2.load_report["leaves_quarantined"], 1)
        # honest neighbors byte-identical
        self.assertEqual(st.leaves[0][0], self.leaves[0])

    def test_manifest_tamper_fail_closed(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        populate(d1, self.aid, self.hashes, self.leaves, range(0, 3))
        del d1
        mp = Path(self.dir) / self.aid / "manifest.cbor"
        raw = bytearray(mp.read_bytes())
        raw[-1] ^= 0xFF
        mp.write_bytes(bytes(raw))
        d2 = DiskSliceStore(self.dir)
        self.assertIsNone(d2.store(self.aid))
        self.assertEqual(d2.load_report["manifests_dropped"], 1)
        self.assertTrue(
            (Path(self.dir) / "quarantined-artifacts" / self.aid).is_dir())

    def test_atomicity_no_tmp_leftovers(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        populate(d1, self.aid, self.hashes, self.leaves, range(0, 3))
        for p in Path(self.dir).rglob("*.tmp"):
            self.fail(f"tmp leftover: {p}")
        # stray tmp is ignored/cleaned on load
        stray = Path(self.dir) / self.aid / "stray.tmp"
        stray.write_bytes(b"junk")
        d2 = DiskSliceStore(self.dir)
        self.assertFalse(stray.exists())
        self.assertGreaterEqual(d2.load_report["tmp_cleaned"], 1)

    def test_verify_before_store_and_hash_root_enforced(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        st = d1.store(self.aid)
        # forged leaf rejected and not persisted
        proof = merkle.generate_proof(self.hashes, 4)
        self.assertFalse(st.store_leaf(0, 4, b"\x00" * 32, proof))
        lf = Path(self.dir) / self.aid / "files" / "0" / "leaves" / "4.leaf"
        self.assertFalse(lf.exists())
        # oversize leaf refused
        self.assertFalse(st.store_leaf(0, 4, b"x" * (merkle.LEAF_SIZE + 1),
                                       proof))
        # full hash list with wrong root refused
        bad = list(self.hashes)
        bad[0] = bytes(32)
        self.assertFalse(st.store_leaf_hashes(0, bad))
        # correct list accepted
        self.assertTrue(st.store_leaf_hashes(0, self.hashes))

    def test_artifact_id_validation(self):
        d1 = DiskSliceStore(self.dir)
        for bad in ("../etc", "A" * 64, "zz" * 32, "abc", 42, self.aid.upper()):
            with self.assertRaises((ValueError, AttributeError)):
                d1.store(bad)
        self.assertEqual(validate_artifact_id(self.aid), self.aid)
        # traversal names never resolve
        self.assertIsNone(d1.store("0" * 64))


class TestProofPersistence(DiskStoreBase):
    def test_leaves_without_hash_list_survive_via_proofs(self):
        # (a) store_leaf WITHOUT store_leaf_hashes: the on-disk hash list
        # is partial and self-asserted — leaves must survive restart via
        # their persisted proofs alone
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        self.populate_no_hashes(d1, range(3, 9))
        del d1
        d2 = DiskSliceStore(self.dir)
        st = d2.store(self.aid)
        self.assertEqual(st.held_ranges(0), [(3, 9)])
        self.assertTrue(st.has_leaf(0, 5))
        self.assertEqual(d2.load_report["leaves_loaded"], 6)
        self.assertEqual(d2.load_report["leaves_quarantined"], 0)
        self.assertEqual(st.leaves[0][4], self.leaves[4])
        # documented limitation: possession challenges need the FULL hash
        # list to generate proofs; without store_leaf_hashes it is
        # incomplete, so answering fails even though the leaves are held
        with self.assertRaises((KeyError, ValueError)):
            st.answer_challenge(0, b"seed", 3, [(3, 9)])

    def test_proof_files_written_at_store_time(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        self.populate_no_hashes(d1, [2])
        pf = Path(self.dir) / self.aid / "files" / "0" / "leaves" / "2.proof"
        self.assertTrue(pf.exists())
        # proof file decodes as CBOR list of 32-byte siblings and verifies
        from protocol.cbor_det import decode as cbor_decode
        proof = cbor_decode(pf.read_bytes())
        root = merkle.root_from_leaf_hashes(self.hashes)
        self.assertTrue(merkle.verify_proof(
            root, self.leaves[2], 2, proof, 12))

    def test_tampered_leaf_and_entry_partial_list_quarantined(self):
        # (b) leaf AND its hash entry flipped consistently, partial hash
        # list: a partial list is self-asserted and verifies nothing ->
        # proof mismatch quarantines the leaf fail-closed
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        self.populate_no_hashes(d1, range(3, 9))
        del d1
        evil = bytes([0xAA]) * 32
        evil_hash = merkle.leaf_hash(evil)
        lf = Path(self.dir) / self.aid / "files" / "0" / "leaves" / "4.leaf"
        lf.write_bytes(evil)
        hp = Path(self.dir) / self.aid / "files" / "0" / "hashes.bin"
        raw = bytearray(hp.read_bytes())
        # entries sorted by index: leaf 4 is the 2nd entry (indices 3..8)
        off = 1 * 36
        self.assertEqual(int.from_bytes(raw[off:off + 4], "big"), 4)
        raw[off + 4:off + 36] = evil_hash
        hp.write_bytes(bytes(raw))
        d2 = DiskSliceStore(self.dir)
        st = d2.store(self.aid)
        self.assertFalse(st.has_leaf(0, 4))
        self.assertEqual(st.held_ranges(0), [(3, 4), (5, 9)])
        self.assertEqual(d2.load_report["leaves_quarantined"], 1)
        self.assertEqual(d2.load_report["leaves_loaded"], 5)

    def test_corrupt_proof_quarantines_leaf_without_complete_hashes(self):
        # (c) corrupt proof file, no complete hash list -> quarantined
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        self.populate_no_hashes(d1, range(3, 9))
        del d1
        pf = Path(self.dir) / self.aid / "files" / "0" / "leaves" / "6.proof"
        raw = bytearray(pf.read_bytes())
        raw[-2] ^= 0xFF  # flip inside a sibling hash
        pf.write_bytes(bytes(raw))
        d2 = DiskSliceStore(self.dir)
        st = d2.store(self.aid)
        self.assertFalse(st.has_leaf(0, 6))
        self.assertEqual(st.held_ranges(0), [(3, 6), (7, 9)])
        self.assertEqual(d2.load_report["leaves_quarantined"], 1)
        # corrupt proof file removed alongside the quarantined leaf
        self.assertFalse(pf.exists())

    def test_corrupt_proof_complete_hash_list_still_verifies(self):
        # corrupt proof but the complete root-verified hash path attests
        # the exact leaf bytes -> leaf survives via fallback
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        populate(d1, self.aid, self.hashes, self.leaves, range(0, 3))
        del d1
        pf = Path(self.dir) / self.aid / "files" / "0" / "leaves" / "1.proof"
        pf.write_bytes(b"\xff\xff\xff garbage")
        d2 = DiskSliceStore(self.dir)
        st = d2.store(self.aid)
        self.assertTrue(st.has_leaf(0, 1))
        self.assertEqual(st.held_ranges(0), [(0, 3)])
        self.assertEqual(d2.load_report["leaves_quarantined"], 0)


if __name__ == "__main__":
    unittest.main()
