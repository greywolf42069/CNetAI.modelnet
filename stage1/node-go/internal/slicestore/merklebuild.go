package slicestore

// Tree building (publisher side), mirroring protocol/merkle.py
// root_from_leaf_hashes / generate_proof: RFC 6962 split at the
// largest power of two strictly less than n. Iterative/recursive
// depth is tree depth (<=22 for manifest-capped files), never
// attacker-controlled beyond the leaf-hash slice actually held.
//
// Cost discipline (v0.6 audit M5): generating a proof must not
// recompute sibling subtree roots from scratch — that made each
// proof O(n) and ingest of an n-leaf file O(n^2). BuildProofTree
// memoizes every subtree root once (O(n) hashes total), after
// which each Proof is O(log n). Callers generating proofs for
// many leaves of one file (ingest, load-time proof regeneration)
// build the tree once and reuse it.

import (
	"modelnet/node-go/internal/merkle"
)

func splitPoint(n int) int {
	k := 1
	for k*2 < n {
		k *= 2
	}
	return k
}

// RootFromLeafHashes computes the merkle root over leaf hashes.
// Empty input is EmptyRoot; a single hash is itself the root.
// O(n): each internal node is hashed once.
func RootFromLeafHashes(hashes [][]byte) []byte {
	switch len(hashes) {
	case 0:
		return append([]byte(nil), EmptyRoot[:]...)
	case 1:
		return append([]byte(nil), hashes[0]...)
	}
	k := splitPoint(len(hashes))
	return merkle.NodeHash(RootFromLeafHashes(hashes[:k]), RootFromLeafHashes(hashes[k:]))
}

// ProofTree is a leaf-hash tree with every subtree root memoized:
// build once O(n), then Root O(1) and Proof O(log n) each, so
// proofs for all n leaves cost O(n log n) total, not O(n^2).
type ProofTree struct {
	hashes [][]byte
	roots  map[[2]int][]byte // [lo,hi) -> subtree root
}

// BuildProofTree memoizes subtree roots for hashes. The slice is
// retained, not copied; callers must not mutate it while in use.
func BuildProofTree(hashes [][]byte) *ProofTree {
	t := &ProofTree{hashes: hashes, roots: map[[2]int][]byte{}}
	if len(hashes) > 0 {
		t.subtreeRoot(0, len(hashes))
	}
	return t
}

func (t *ProofTree) subtreeRoot(lo, hi int) []byte {
	if hi-lo == 1 {
		return t.hashes[lo]
	}
	key := [2]int{lo, hi}
	if root, ok := t.roots[key]; ok {
		return root
	}
	k := lo + splitPoint(hi-lo)
	root := merkle.NodeHash(t.subtreeRoot(lo, k), t.subtreeRoot(k, hi))
	t.roots[key] = root
	return root
}

// Root returns the tree root (EmptyRoot for no leaves).
func (t *ProofTree) Root() []byte {
	if len(t.hashes) == 0 {
		return append([]byte(nil), EmptyRoot[:]...)
	}
	return append([]byte(nil), t.subtreeRoot(0, len(t.hashes))...)
}

// Proof returns the inclusion proof (sibling hashes, leaf-to-root)
// for index in O(log n). Caller guarantees
// 0 <= index < len(hashes) and every hash is 32 bytes.
func (t *ProofTree) Proof(index int) [][]byte {
	var proof [][]byte
	lo, hi := 0, len(t.hashes)
	for hi-lo > 1 {
		k := lo + splitPoint(hi-lo)
		if index < k {
			proof = append(proof, append([]byte(nil), t.subtreeRoot(k, hi)...))
			hi = k
		} else {
			proof = append(proof, append([]byte(nil), t.subtreeRoot(lo, k)...))
			lo = k
		}
	}
	// Collected root-to-leaf; proofs are leaf-to-root.
	for i, j := 0, len(proof)-1; i < j; i, j = i+1, j-1 {
		proof[i], proof[j] = proof[j], proof[i]
	}
	return proof
}

// GenerateProof returns the inclusion proof for a single index.
// It builds the memoized tree, so one call is O(n); generating
// proofs for many leaves must use BuildProofTree once instead
// (per-leaf GenerateProof calls are the O(n^2) ingest trap M5
// removed). Caller guarantees 0 <= index < len(hashes).
func GenerateProof(hashes [][]byte, index int) [][]byte {
	if len(hashes) == 1 {
		return nil
	}
	return BuildProofTree(hashes).Proof(index)
}
