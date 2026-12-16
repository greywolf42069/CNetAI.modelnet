"""Slice store: holds chunk ranges (fileIndex, leaf ranges).

Stores verified leaves only. Possession challenge:
  seed -> deterministic sample of c leaves within claimed slice
  -> respond leaf data + merkle proof
  -> verifier checks proof against manifest root.
Claiming unheld ranges fails: a node cannot answer challenges for leaves
it does not hold.
"""

import hashlib
import random

from . import merkle


def _norm_ranges(ranges):
    """ranges: list of (start, end) inclusive-exclusive, normalized/merged."""
    rs = sorted((s, e) for s, e in ranges if e > s)
    out = []
    for s, e in rs:
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


class SliceStore:
    """Per-artifact leaf storage. leaves: {fileIndex: {leafIndex: bytes}}."""

    def __init__(self):
        self.leaves = {}       # fileIndex -> leafIndex -> leaf bytes
        self.leaf_hashes = {}  # fileIndex -> leafIndex -> hash (full set, for proofs)
        self.roots = {}        # fileIndex -> (root, leafCount)

    def register_file(self, file_index, leaf_count, root):
        self.roots[file_index] = (root, leaf_count)
        self.leaves.setdefault(file_index, {})
        self.leaf_hashes.setdefault(file_index, {})

    def store_leaf(self, file_index, index, leaf, proof) -> bool:
        """Verify leaf+proof against the registered root before storing.
        Returns True if accepted."""
        if file_index not in self.roots:
            return False
        root, leaf_count = self.roots[file_index]
        if not merkle.verify_proof(root, leaf, index, proof, leaf_count):
            return False
        self.leaves[file_index][index] = leaf
        self.leaf_hashes[file_index][index] = merkle.leaf_hash(leaf)
        return True

    def store_leaf_hashes(self, file_index, hashes):
        """Register the full hash list (used by the origin node that has
        everything, to generate proofs)."""
        self.leaf_hashes[file_index] = dict(enumerate(hashes))

    def has_leaf(self, file_index, index) -> bool:
        return index in self.leaves.get(file_index, {})

    def held_ranges(self, file_index):
        """Coalesced (start,end) ranges of held leaves."""
        idxs = sorted(self.leaves.get(file_index, {}))
        if not idxs:
            return []
        out = []
        s = p = idxs[0]
        for i in idxs[1:]:
            if i == p + 1:
                p = i
            else:
                out.append((s, p + 1))
                s = p = i
        out.append((s, p + 1))
        return out

    def _need_hashes(self, file_index, leaf_count):
        hashes = self.leaf_hashes.get(file_index, {})
        if len(hashes) < leaf_count:
            return None
        return [hashes[i] for i in range(leaf_count)]

    def make_proof(self, file_index, index):
        root, leaf_count = self.roots[file_index]
        hs = self._need_hashes(file_index, leaf_count)
        if hs is None:
            raise ValueError("insufficient leaf hashes to generate proof")
        return merkle.generate_proof(hs, index)

    def answer_challenge(self, file_index, seed: bytes, count: int, ranges):
        """Produce responses for challenge; fails if any sampled leaf unheld."""
        leaf_count = self.roots[file_index][1]
        indices = sample_indices(seed, count, leaf_count, ranges)
        out = []
        for idx in indices:
            if not self.has_leaf(file_index, idx):
                raise KeyError(f"leaf {idx} not held — cannot answer challenge")
            out.append((idx, self.leaves[file_index][idx],
                        self.make_proof(file_index, idx)))
        return out


def sample_indices(seed: bytes, count: int, leaf_count: int, ranges) -> list:
    """Deterministically sample `count` leaf indices within ranges."""
    pool = []
    for s, e in _norm_ranges(ranges):
        pool.extend(range(s, min(e, leaf_count)))
    if not pool:
        return []
    rng = random.Random(hashlib.sha256(seed).digest())
    return [pool[rng.randrange(len(pool))] for _ in range(count)]


def verify_challenge_response(root: bytes, leaf_count: int, seed: bytes,
                              count: int, ranges, responses) -> bool:
    """Verifier side: check that responses match the deterministic sample and
    every proof validates against root."""
    expected = sample_indices(seed, count, leaf_count, ranges)
    if [r[0] for r in responses] != expected:
        return False
    return all(
        merkle.verify_proof(root, leaf, idx, proof, leaf_count)
        for idx, leaf, proof in responses
    )
