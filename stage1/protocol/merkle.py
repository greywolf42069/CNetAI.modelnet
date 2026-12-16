"""RFC 6962-style Merkle tree over fixed-size leaves.

leafHash = SHA256(0x00 || leaf)
nodeHash = SHA256(0x01 || left || right)
Split: largest power of two strictly less than n (RFC 6962).
Empty input root = SHA256("") (per brief: empty file root).
"""

import hashlib

LEAF_SIZE = 262144  # 256 KiB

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


def compute_root_from_proof(leaf: bytes, index: int, proof, leaf_count: int) -> bytes:
    """Recompute root given leaf data, its index, proof siblings, total leaf count."""
    if not (0 <= index < leaf_count):
        raise ValueError("index out of range")
    if leaf_count == 1:
        if proof:
            raise ValueError("unexpected proof for single leaf")
        return leaf_hash(leaf)
    k = _split(leaf_count)
    if index < k:
        if not proof:
            raise ValueError("truncated proof")
        sub = compute_root_from_proof(leaf, index, proof[:-1], k)
        return node_hash(sub, proof[-1])
    if not proof:
        raise ValueError("truncated proof")
    sub = compute_root_from_proof(leaf, index - k, proof[:-1], leaf_count - k)
    return node_hash(proof[-1], sub)


def verify_proof(root: bytes, leaf: bytes, index: int, proof, leaf_count: int) -> bool:
    try:
        computed = compute_root_from_proof(leaf, index, proof, leaf_count)
    except ValueError:
        return False
    return computed == root
