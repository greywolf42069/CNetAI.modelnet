"""Slice store: holds chunk ranges (fileIndex, leaf ranges).

Stores verified leaves only. Possession challenge:
  seed -> deterministic sample of c leaves within claimed slice
  -> respond leaf data + merkle proof
  -> verifier checks proof against manifest root.
Claiming unheld ranges fails: a node cannot answer challenges for leaves
it does not hold.

Verifier contract (v0.3 gate M5): a zero-count challenge is NOT a pass.
verify_challenge_response(count=0) returns False — possession factors
must never be derived from a vacuous challenge. Sampling is arithmetic
(merged ranges + rank mapping); the leaf pool is never materialized,
and negative range starts are rejected, never sampled.
"""

import bisect
import hashlib
import random

from . import merkle

MAX_CHALLENGE_COUNT = 10_000
MAX_RANGES = 1024


def _check_range(start, end):
    if not isinstance(start, int) or isinstance(start, bool) \
            or not isinstance(end, int) or isinstance(end, bool):
        raise ValueError("range bounds must be ints")
    if start < 0 or end < 0:
        raise ValueError("range bounds must be non-negative")
    return start, end


def _norm_ranges(ranges):
    """ranges: list of (start, end) inclusive-exclusive, normalized/merged.
    Negative or non-int bounds raise ValueError (fail-closed: a negative
    start must never produce negative sampled indices). Empty ranges
    (end <= start, both non-negative) are dropped."""
    ranges = list(ranges)
    if len(ranges) > MAX_RANGES:
        raise ValueError("too many ranges")
    rs = []
    for r in ranges:
        s, e = _check_range(r[0], r[1])
        if e > s:
            rs.append((s, e))
    rs.sort()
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
        """Produce responses for challenge; fails if any sampled leaf unheld.
        count must be >= 1: a zero-count challenge proves nothing and is
        refused here too, not answered vacuously."""
        if not isinstance(count, int) or isinstance(count, bool) \
                or not 1 <= count <= MAX_CHALLENGE_COUNT:
            raise ValueError("challenge count must be in "
                             f"[1, {MAX_CHALLENGE_COUNT}]")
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
    """Deterministically sample `count` leaf indices within ranges.

    Arithmetic rank mapping over merged ranges — the pool is never
    materialized, so a range spanning 2^40 leaves costs O(ranges), not
    O(leaves). The rank sequence is the same one the old pool version
    produced (merged-range order), so samples are unchanged for
    in-bounds inputs. Negative range starts raise; count <= 0 or over
    the cap raises (callers wanting a predicate use
    verify_challenge_response, which returns False)."""
    if not isinstance(count, int) or isinstance(count, bool) \
            or not 1 <= count <= MAX_CHALLENGE_COUNT:
        raise ValueError("challenge count must be in "
                         f"[1, {MAX_CHALLENGE_COUNT}]")
    if not isinstance(leaf_count, int) or isinstance(leaf_count, bool) \
            or leaf_count < 0:
        raise ValueError("leaf_count must be a non-negative int")
    if not isinstance(seed, (bytes, bytearray)):
        raise ValueError("seed must be bytes")
    merged = [(s, min(e, leaf_count)) for s, e in _norm_ranges(ranges)]
    merged = [(s, e) for s, e in merged if e > s]
    total = sum(e - s for s, e in merged)
    if total == 0:
        return []
    cumulative = []
    acc = 0
    for s, e in merged:
        acc += e - s
        cumulative.append(acc)
    rng = random.Random(hashlib.sha256(bytes(seed)).digest())
    out = []
    for _ in range(count):
        rank = rng.randrange(total)
        i = bisect.bisect_right(cumulative, rank)
        prev = cumulative[i - 1] if i else 0
        out.append(merged[i][0] + (rank - prev))
    return out


def verify_challenge_response(root: bytes, leaf_count: int, seed: bytes,
                              count: int, ranges, responses) -> bool:
    """Verifier side: check that responses match the deterministic sample
    and every proof validates against root. NEVER a vacuous pass:
    count < 1 (or over cap, or malformed anything) returns False."""
    try:
        if not isinstance(count, int) or isinstance(count, bool) \
                or not 1 <= count <= MAX_CHALLENGE_COUNT:
            return False
        if not isinstance(responses, (list, tuple)) \
                or len(responses) != count:
            return False
        expected = sample_indices(seed, count, leaf_count, ranges)
        if len(expected) != count:
            return False
        if [r[0] for r in responses] != expected:
            return False
        return all(
            merkle.verify_proof(root, leaf, idx, proof, leaf_count)
            for idx, leaf, proof in responses
        )
    except (ValueError, TypeError, IndexError, KeyError):
        return False
