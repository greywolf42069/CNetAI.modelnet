"""RFC 6962-style Merkle tree over fixed-size leaves.

leafHash = SHA256(0x00 || leaf)
nodeHash = SHA256(0x01 || left || right)
Split: largest power of two strictly less than n (RFC 6962).
Empty input root = SHA256("") (per brief: empty file root).

Verifier contract (v0.3 gate M5): verify_proof NEVER raises. Any
malformed input — non-bytes root/leaf/proof entries, bool or
out-of-range index/leaf_count, oversized leaf, proof longer than
MAX_PROOF_LENGTH or not exactly the tree depth — returns False.
Proof folding is iterative, so a hostile 5,000-hash proof cannot
exhaust the stack (it is refused by the length cap before folding).
"""

import hashlib

LEAF_SIZE = 262144  # 256 KiB

# Depth cap for verifiers: a 2^22-leaf file (manifest cap) has depth
# 22; 64 leaves room for payout trees while refusing hostile proofs
# arithmetically, before any hashing.
MAX_PROOF_LENGTH = 64
MAX_LEAF_COUNT = 1 << 64

EMPTY_ROOT = hashlib.sha256(b"").digest()


def sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def leaf_hash(leaf: bytes) -> bytes:
    return sha256(b"\x00" + leaf)


def node_hash(left: bytes, right: bytes) -> bytes:
    return sha256(b"\x01" + left + right)


def _split(n: int) -> int:
    """Largest power of two < n."""
    k = 1
    while k * 2 < n:
        k *= 2
    return k


def root_from_leaf_hashes(hashes) -> bytes:
    n = len(hashes)
    if n == 0:
        return EMPTY_ROOT
    if n == 1:
        return hashes[0]
    k = _split(n)
    return node_hash(root_from_leaf_hashes(hashes[:k]),
                     root_from_leaf_hashes(hashes[k:]))


def root_from_leaves(leaves) -> bytes:
    if not leaves:
        return EMPTY_ROOT
    return root_from_leaf_hashes([leaf_hash(l) for l in leaves])


def generate_proof(leaf_hashes, index: int) -> list:
    """Inclusion proof for leaf index: list of sibling hashes, leaf-to-root order.

    Each entry is the sibling subtree hash at that level.
    """
    n = len(leaf_hashes)
    if not (0 <= index < n):
        raise ValueError("index out of range")
    if n == 1:
        return []
    k = _split(n)
    if index < k:
        sub = generate_proof(leaf_hashes[:k], index)
        sub.append(root_from_leaf_hashes(leaf_hashes[k:]))
        return sub
    sub = generate_proof(leaf_hashes[k:], index - k)
    sub.append(root_from_leaf_hashes(leaf_hashes[:k]))
    return sub


def _proof_path(index: int, leaf_count: int):
    """[(index_in_segment, segment_size, split)] from root segment down
    to the leaf segment. Length is the exact proof depth. Iterative."""
    path = []
    idx, n = index, leaf_count
    while n > 1:
        k = _split(n)
        path.append((idx, n, k))
        if idx < k:
            n = k
        else:
            idx, n = idx - k, n - k
    return path


def compute_root_from_proof(leaf: bytes, index: int, proof,
                            leaf_count: int) -> bytes:
    """Recompute root given leaf data, its index, proof siblings, total
    leaf count. Iterative fold (no recursion on proof length). Raises
    ValueError on malformed input; verify_proof is the never-raise
    wrapper for untrusted input."""
    if not isinstance(index, int) or isinstance(index, bool) \
            or not isinstance(leaf_count, int) \
            or isinstance(leaf_count, bool) \
            or not (0 <= index < leaf_count) \
            or leaf_count > MAX_LEAF_COUNT:
        raise ValueError("index/leaf_count out of range")
    if not isinstance(proof, (list, tuple)) \
            or len(proof) > MAX_PROOF_LENGTH:
        raise ValueError("proof length out of bounds")
    path = _proof_path(index, leaf_count)
    if len(proof) != len(path):
        raise ValueError("proof length does not match tree depth")
    if not all(isinstance(h, (bytes, bytearray)) and len(h) == 32
               for h in proof):
        raise ValueError("proof entries must be 32-byte hashes")
    h = leaf_hash(bytes(leaf))
    # proof[0] is the deepest sibling; fold deepest segment first.
    for depth, (idx, _n, k) in enumerate(reversed(path)):
        sibling = bytes(proof[depth])
        h = node_hash(h, sibling) if idx < k else node_hash(sibling, h)
    return h


def verify_proof(root: bytes, leaf: bytes, index: int, proof,
                 leaf_count: int) -> bool:
    """True iff leaf at index is included under root. NEVER raises
    (M5): hostile types, huge leaf_count, oversized leaf, and
    overlong/truncated proofs all return False."""
    try:
        if not isinstance(root, (bytes, bytearray)) or len(root) != 32:
            return False
        if not isinstance(leaf, (bytes, bytearray)) \
                or len(leaf) > LEAF_SIZE:
            return False
        computed = compute_root_from_proof(leaf, index, proof, leaf_count)
    except (ValueError, TypeError, OverflowError, RecursionError):
        return False
    return computed == bytes(root)
