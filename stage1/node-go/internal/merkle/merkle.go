// Package merkle is the RFC 6962-style tree from
// stage1/protocol/merkle.py: leafHash = SHA256(0x00||leaf),
// nodeHash = SHA256(0x01||left||right), split at the largest power of
// two strictly less than n. Only proof verification lives here — the
// node verifies other people's bytes; tree building stays with the
// publisher/slice-store lanes.
package merkle

import "crypto/sha256"

const LeafSize = 262144 // 256 KiB (SPEC §2.3)

func LeafHash(leaf []byte) []byte {
	h := sha256.New()
	h.Write([]byte{0x00})
	h.Write(leaf)
	return h.Sum(nil)
}

func NodeHash(left, right []byte) []byte {
	h := sha256.New()
	h.Write([]byte{0x01})
	h.Write(left)
	h.Write(right)
	return h.Sum(nil)
}

func split(n uint64) uint64 {
	k := uint64(1)
	for k*2 < n {
		k *= 2
	}
	return k
}

// VerifyProof reports whether leaf at index is included under root in
// a tree of leafCount leaves, given sibling hashes leaf-to-root.
// Any malformed input (bad index, wrong proof length, non-32-byte
// hashes/root) is false — fail-closed, never an error to argue with.
func VerifyProof(root, leaf []byte, index uint64, proof [][]byte, leafCount uint64) bool {
	// Bounds first: leafCount cap keeps split() arithmetic from
	// overflowing, proof-length cap bounds recursion depth, leaf cap
	// is the SPEC transfer unit. Real trees: <=2^22 leaves/file.
	if len(root) != sha256.Size || index >= leafCount ||
		leafCount > 1<<32 || len(proof) > 64 || len(leaf) > LeafSize {
		return false
	}
	for _, p := range proof {
		if len(p) != sha256.Size {
			return false
		}
	}
	computed, ok := rootFromProof(leaf, index, proof, leafCount)
	if !ok {
		return false
	}
	eq := true
	for i := range root {
		if root[i] != computed[i] {
			eq = false
		}
	}
	return eq
}

func rootFromProof(leaf []byte, index uint64, proof [][]byte, leafCount uint64) ([]byte, bool) {
	if leafCount == 1 {
		if len(proof) != 0 {
			return nil, false
		}
		return LeafHash(leaf), true
	}
	if len(proof) == 0 {
		return nil, false
	}
	k := split(leafCount)
	last := proof[len(proof)-1]
	if index < k {
		sub, ok := rootFromProof(leaf, index, proof[:len(proof)-1], k)
		if !ok {
			return nil, false
		}
		return NodeHash(sub, last), true
	}
	sub, ok := rootFromProof(leaf, index-k, proof[:len(proof)-1], leafCount-k)
	if !ok {
		return nil, false
	}
	return NodeHash(last, sub), true
}
