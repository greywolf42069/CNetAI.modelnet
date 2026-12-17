"""unittest suite for DiskSliceStore persistence."""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from protocol import cbor_det, merkle
from protocol.manifest import (build_manifest, encode_manifest,
                               decode_and_validate, artifact_id,
                               ManifestError)
from protocol.slices import sample_indices, verify_challenge_response
from protocol.diskstore import (DiskSliceStore, DiskQuotaExceeded,
                               atomic_write, validate_artifact_id)


def small_leaves(n):
    # Full-size leaves: manifest size is n * LEAF_SIZE, and leaf length
    # must match the manifest position exactly (M6).
    return [bytes([i]) * merkle.LEAF_SIZE for i in range(n)]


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
        evil = bytes([0xAA]) * merkle.LEAF_SIZE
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
        self.assertFalse(st.store_leaf(0, 4, b"\x00" * merkle.LEAF_SIZE, proof))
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

    def test_add_manifest_hostile_input_raises_manifest_error(self):
        # Malformed entries (missing path, non-map entry, string size)
        # must surface as ManifestError from add_manifest, never a raw
        # KeyError/TypeError, and nothing may be persisted.
        d1 = DiskSliceStore(self.dir)
        wire = {"size": 0, "leafSize": merkle.LEAF_SIZE,
                "leafCount": 0, "merkleRoot": merkle.EMPTY_ROOT}
        hostile = [
            cbor_det.encode({"version": 1, "createdAt": 0,
                             "files": [wire]}),               # no path
            cbor_det.encode({"version": 1, "createdAt": 0,
                             "files": ["nope"]}),             # non-map
            cbor_det.encode({"version": 1, "createdAt": 0,
                             "files": [dict(wire, path="f",
                                            size="0")]}),     # str size
            cbor_det.encode({"version": 1, "createdAt": 0,
                             "files": [dict(wire, path="a:b")]}),
            None, "not bytes", 123,
        ]
        for blob in hostile:
            with self.assertRaises(ManifestError,
                                   msg=type(blob).__name__):
                d1.add_manifest(blob)
        self.assertEqual(d1.artifact_ids(), [])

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
        # M6: persisted proofs are read back into the serving path — a
        # partial holder that restarts answers possession challenges for
        # provably held leaves with no complete hash list.
        root = merkle.root_from_leaf_hashes(self.hashes)
        self.assertEqual(st.make_proof(0, 5),
                         merkle.generate_proof(self.hashes, 5))
        resp = st.answer_challenge(0, b"seed", 3, [(3, 9)])
        self.assertTrue(verify_challenge_response(
            root, 12, b"seed", 3, [(3, 9)], resp))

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
        evil = bytes([0xAA]) * merkle.LEAF_SIZE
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


class TestM6MetaRecovery(DiskStoreBase):
    def test_corrupt_missing_mismatched_meta_recovers_from_manifest(self):
        for mode in ("corrupt", "missing", "mismatch", "symlink"):
            with self.subTest(mode=mode), \
                    tempfile.TemporaryDirectory() as d:
                d1 = DiskSliceStore(d)
                d1.add_manifest(self.mbytes)
                self.populate_no_hashes(d1, range(3, 9))
                del d1
                meta = Path(d) / self.aid / "files" / "0" / "meta.json"
                victim = Path(d) / "victim.txt"
                victim.write_bytes(b"victim")
                if mode == "corrupt":
                    meta.write_bytes(b"{not json")
                elif mode == "missing":
                    meta.unlink()
                elif mode == "mismatch":
                    meta.write_bytes(
                        b'{"leafCount": 99, "merkleRoot": "00"}')
                else:
                    meta.unlink()
                    meta.symlink_to(victim)
                d2 = DiskSliceStore(d)
                st = d2.store(self.aid)
                # Verified leaves are NOT dropped over redundant meta.
                self.assertEqual(st.held_ranges(0), [(3, 9)], mode)
                self.assertEqual(d2.load_report["leaves_loaded"], 6, mode)
                self.assertEqual(d2.load_report["files_dropped"], 0, mode)
                self.assertGreaterEqual(
                    d2.load_report["meta_recovered"], 1, mode)
                # Meta rewritten from the manifest; symlink target intact.
                self.assertFalse(meta.is_symlink(), mode)
                self.assertIn(b'"leafCount": 12', meta.read_bytes(), mode)
                self.assertEqual(victim.read_bytes(), b"victim", mode)
                # Serving path intact after recovery.
                root = merkle.root_from_leaf_hashes(self.hashes)
                resp = st.answer_challenge(0, b"s", 2, [(3, 9)])
                self.assertTrue(verify_challenge_response(
                    root, 12, b"s", 2, [(3, 9)], resp), mode)


class TestM6RepeatQuarantine(DiskStoreBase):
    def test_repeat_leaf_quarantine_preserves_both_evidence(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        populate(d1, self.aid, self.hashes, self.leaves, [5])
        lf = Path(self.dir) / self.aid / "files" / "0" / "leaves" / "5.leaf"
        for marker in (0xE1, 0xE2):
            evil = bytes([marker]) * merkle.LEAF_SIZE
            lf.write_bytes(evil)
            d = DiskSliceStore(self.dir)
            self.assertFalse(d.store(self.aid).has_leaf(0, 5))
            # Re-store the genuine leaf for the next corruption round.
            st = d.store(self.aid)
            self.assertTrue(st.store_leaf(
                0, 5, self.leaves[5],
                merkle.generate_proof(self.hashes, 5)))
            del d
        qdir = Path(self.dir) / self.aid / "quarantine"
        quarantined = [p.read_bytes() for p in qdir.iterdir()
                       if p.name.startswith("5.leaf")]
        # Both corrupt copies survive under unique names; none rmtree'd.
        self.assertIn(bytes([0xE1]) * merkle.LEAF_SIZE, quarantined)
        self.assertIn(bytes([0xE2]) * merkle.LEAF_SIZE, quarantined)
        self.assertEqual(len(quarantined), 2)

    def test_repeat_artifact_quarantine_preserves_both_evidence(self):
        for marker in (0xE1, 0xE2):
            d = DiskSliceStore(self.dir)
            d.add_manifest(self.mbytes)
            populate(d, self.aid, self.hashes, self.leaves, [marker % 12])
            del d
            mp = Path(self.dir) / self.aid / "manifest.cbor"
            raw = bytearray(mp.read_bytes())
            raw[-1] ^= marker
            mp.write_bytes(bytes(raw))
            d = DiskSliceStore(self.dir)
            self.assertIsNone(d.store(self.aid))
            del d
        qparent = Path(self.dir) / "quarantined-artifacts"
        names = sorted(p.name for p in qparent.iterdir())
        self.assertEqual(names, [self.aid, self.aid + ".1"])
        for name in names:  # evidence intact in both
            self.assertTrue((qparent / name / "manifest.cbor").exists())


class TestM6LeafLength(DiskStoreBase):
    def _short_tree_artifact(self, size, leaves):
        hashes = [merkle.leaf_hash(l) for l in leaves]
        m = build_manifest([{
            "path": "s.bin", "size": size, "leafCount": len(leaves),
            "merkleRoot": merkle.root_from_leaf_hashes(hashes),
        }], created_at=1000)
        mb = encode_manifest(m)
        return mb, artifact_id(mb).hex(), hashes

    def test_short_full_leaf_rejected_at_store_and_load(self):
        # Tree built over 32-byte leaves, manifest claims 2 full leaves:
        # proofs verify, lengths disagree with manifest positions.
        short = [b"a" * 32, b"b" * 32]
        mb, aid, hashes = self._short_tree_artifact(
            2 * merkle.LEAF_SIZE, short)
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(mb)
        st = d1.store(aid)
        proof = merkle.generate_proof(hashes, 0)
        self.assertTrue(merkle.verify_proof(
            merkle.root_from_leaf_hashes(hashes), short[0], 0, proof, 2))
        self.assertFalse(st.store_leaf(0, 0, short[0], proof))
        self.assertFalse(st.has_leaf(0, 0))
        # Planted on disk directly: quarantined on load, never served.
        leaves_dir = Path(self.dir) / aid / "files" / "0" / "leaves"
        from protocol.cbor_det import encode as cbor_encode
        (leaves_dir / "0.leaf").write_bytes(short[0])
        (leaves_dir / "0.proof").write_bytes(cbor_encode(proof))
        d2 = DiskSliceStore(self.dir)
        self.assertFalse(d2.store(aid).has_leaf(0, 0))
        self.assertEqual(d2.load_report["leaves_quarantined"], 1)

    def test_last_leaf_exact_remainder_only(self):
        leaves = [b"a" * merkle.LEAF_SIZE, b"b" * 10]
        mb, aid, hashes = self._short_tree_artifact(
            merkle.LEAF_SIZE + 10, leaves)
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(mb)
        st = d1.store(aid)
        self.assertTrue(st.store_leaf(
            0, 0, leaves[0], merkle.generate_proof(hashes, 0)))
        self.assertTrue(st.store_leaf(
            0, 1, leaves[1], merkle.generate_proof(hashes, 1)))
        # Wrong-length last leaf with a self-consistent proof: refused.
        wrong = [leaves[0], b"b" * 9]
        whashes = [merkle.leaf_hash(l) for l in wrong]
        self.assertFalse(st.store_leaf(
            0, 1, wrong[1], merkle.generate_proof(whashes, 1)))
        d2 = DiskSliceStore(self.dir)
        self.assertEqual(d2.store(aid).held_ranges(0), [(0, 2)])


class TestM6SymlinksPermsTmp(DiskStoreBase):
    def test_atomic_write_o_excl_tmp_never_follows_planted_symlink(self):
        victim = Path(self.dir) / "victim.txt"
        victim.write_bytes(b"victim")
        target = Path(self.dir) / "out.bin"
        # Predictable legacy tmp name planted as a symlink to the victim.
        (Path(self.dir) / "out.bin.tmp").symlink_to(victim)
        atomic_write(target, b"payload")
        self.assertEqual(target.read_bytes(), b"payload")
        self.assertEqual(victim.read_bytes(), b"victim")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        # Symlinked target / parent refused outright.
        link = Path(self.dir) / "link.bin"
        link.symlink_to(victim)
        with self.assertRaises(OSError):
            atomic_write(link, b"x")
        self.assertEqual(victim.read_bytes(), b"victim")

    def test_store_leaf_refuses_symlinked_leaf_path(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        victim = Path(self.dir) / "victim.bin"
        victim.write_bytes(b"victim")
        lf = Path(self.dir) / self.aid / "files" / "0" / "leaves" / "0.leaf"
        lf.symlink_to(victim)
        st = d1.store(self.aid)
        self.assertFalse(st.store_leaf(
            0, 0, self.leaves[0], merkle.generate_proof(self.hashes, 0)))
        self.assertFalse(st.has_leaf(0, 0))
        self.assertEqual(victim.read_bytes(), b"victim")

    def test_symlinked_leaves_dir_and_manifest_never_served(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        populate(d1, self.aid, self.hashes, self.leaves, [0, 1])
        del d1
        leaves_dir = Path(self.dir) / self.aid / "files" / "0" / "leaves"
        outside = Path(self.dir) / "outside"
        leaves_dir.rename(outside)
        leaves_dir.symlink_to(outside, target_is_directory=True)
        d2 = DiskSliceStore(self.dir)
        self.assertEqual(d2.store(self.aid).held_ranges(0), [])
        self.assertGreaterEqual(d2.load_report["symlinks_refused"], 1)
        # Evidence behind the link untouched.
        self.assertTrue((outside / "0.leaf").exists())

    def test_quarantine_refuses_symlinked_quarantine_dir(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        populate(d1, self.aid, self.hashes, self.leaves, [5])
        del d1
        lf = Path(self.dir) / self.aid / "files" / "0" / "leaves" / "5.leaf"
        lf.write_bytes(bytes([0xEE]) * merkle.LEAF_SIZE)
        victim_dir = Path(self.dir) / "victim-dir"
        victim_dir.mkdir()
        (Path(self.dir) / self.aid / "quarantine").symlink_to(
            victim_dir, target_is_directory=True)
        d2 = DiskSliceStore(self.dir)
        # Not served, not moved through the link, evidence left in place.
        self.assertFalse(d2.store(self.aid).has_leaf(0, 5))
        self.assertEqual(list(victim_dir.iterdir()), [])
        self.assertTrue(lf.exists())

    def test_corrupt_meta_evidence_preserved_if_quarantine_blocked(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        populate(d1, self.aid, self.hashes, self.leaves, [0])
        del d1
        meta = Path(self.dir) / self.aid / "files" / "0" / "meta.json"
        meta.write_bytes(b"corrupt-meta-evidence")
        victim_dir = Path(self.dir) / "victim-dir"
        victim_dir.mkdir()
        (Path(self.dir) / self.aid / "quarantine").symlink_to(
            victim_dir, target_is_directory=True)
        d2 = DiskSliceStore(self.dir)
        # Leaves still serve from the manifest; bad meta not overwritten.
        self.assertTrue(d2.store(self.aid).has_leaf(0, 0))
        self.assertEqual(meta.read_bytes(), b"corrupt-meta-evidence")
        self.assertEqual(list(victim_dir.iterdir()), [])

    def test_permissions_0700_dirs_0600_files_and_tightened_on_load(self):
        old_umask = os.umask(0o022)
        try:
            d1 = DiskSliceStore(self.dir)
            d1.add_manifest(self.mbytes)
            populate(d1, self.aid, self.hashes, self.leaves, [0])
        finally:
            os.umask(old_umask)
        adir = Path(self.dir) / self.aid
        for d in (Path(self.dir), adir, adir / "files",
                  adir / "files" / "0", adir / "files" / "0" / "leaves"):
            self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700, str(d))
        for f in (adir / "manifest.cbor",
                  adir / "files" / "0" / "meta.json",
                  adir / "files" / "0" / "hashes.bin",
                  adir / "files" / "0" / "leaves" / "0.leaf",
                  adir / "files" / "0" / "leaves" / "0.proof"):
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600, str(f))
        # Pre-existing loose perms are tightened on load.
        lf = adir / "files" / "0" / "leaves" / "0.leaf"
        os.chmod(lf, 0o644)
        os.chmod(adir, 0o755)
        DiskSliceStore(self.dir)
        self.assertEqual(stat.S_IMODE(lf.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(adir.stat().st_mode), 0o700)


class TestM6DiskQuota(DiskStoreBase):
    def test_invalid_quota_rejected(self):
        for bad in (0, -1, 1.5, True, "1024"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                DiskSliceStore(self.dir, disk_quota_bytes=bad)

    def test_add_manifest_over_quota_writes_nothing(self):
        d = DiskSliceStore(self.dir, disk_quota_bytes=64)
        with self.assertRaises(DiskQuotaExceeded):
            d.add_manifest(self.mbytes)
        self.assertIsNone(d.store(self.aid))
        self.assertFalse((Path(self.dir) / self.aid).exists())
        self.assertEqual(d.disk_usage_bytes, 0)

    def test_store_leaf_and_hashes_fail_closed_at_quota(self):
        from protocol.cbor_det import encode as cbor_encode
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        st = d1.store(self.aid)
        self.assertTrue(st.store_leaf_hashes(0, self.hashes))
        usage = d1.disk_usage_bytes
        proof = merkle.generate_proof(self.hashes, 0)
        exact = usage + len(self.leaves[0]) + len(cbor_encode(proof))
        # One byte short: refused, no memory or disk mutation.
        d2 = DiskSliceStore(self.dir, disk_quota_bytes=exact - 1)
        st2 = d2.store(self.aid)
        self.assertFalse(st2.store_leaf(0, 0, self.leaves[0], proof))
        self.assertFalse(st2.has_leaf(0, 0))
        lf = Path(self.dir) / self.aid / "files" / "0" / "leaves" / "0.leaf"
        self.assertFalse(lf.exists())
        self.assertEqual(d2.disk_usage_bytes, usage)
        # Exact fit: admitted, usage lands exactly on the quota.
        d3 = DiskSliceStore(self.dir, disk_quota_bytes=exact)
        st3 = d3.store(self.aid)
        self.assertTrue(st3.store_leaf(0, 0, self.leaves[0], proof))
        self.assertEqual(d3.disk_usage_bytes, exact)
        # Further growth refused; already-held data still serves.
        self.assertFalse(st3.store_leaf(
            0, 1, self.leaves[1], merkle.generate_proof(self.hashes, 1)))
        self.assertTrue(st3.has_leaf(0, 0))

    def test_hash_list_over_quota_refused_without_mutation(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        usage = d1.disk_usage_bytes
        d2 = DiskSliceStore(self.dir, disk_quota_bytes=usage + 8)
        st = d2.store(self.aid)
        self.assertFalse(st.store_leaf_hashes(0, self.hashes))
        self.assertEqual(st.leaf_hashes[0], {})
        self.assertEqual(d2.disk_usage_bytes, usage)

    def test_existing_data_over_quota_loads_but_cannot_grow(self):
        d1 = DiskSliceStore(self.dir)
        d1.add_manifest(self.mbytes)
        populate(d1, self.aid, self.hashes, self.leaves, [0, 1])
        del d1
        d2 = DiskSliceStore(self.dir, disk_quota_bytes=1024)
        st = d2.store(self.aid)
        self.assertEqual(st.held_ranges(0), [(0, 2)])  # serves as held
        self.assertFalse(st.store_leaf(
            0, 2, self.leaves[2], merkle.generate_proof(self.hashes, 2)))


if __name__ == "__main__":
    unittest.main()
