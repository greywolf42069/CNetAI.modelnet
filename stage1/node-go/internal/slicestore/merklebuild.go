package slicestore

// Tree building (publisher side), mirroring protocol/merkle.py
// root_from_leaf_hashes / generate_proof: RFC 6962 split at the
// largest power of two strictly less than n. Iterative/recursive
// depth is tree depth (<=22 for manifest-capped files), never
// attacker-controlled beyond the leaf-hash slice actually held.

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

// GenerateProof returns the inclusion proof (sibling hashes,
// leaf-to-root) for index. Caller guarantees 0 <= index < len(hashes)
// and every hash is 32 bytes.
func GenerateProof(hashes [][]byte, index int) [][]byte {
	n := len(hashes)
	if n == 1 {
		return nil
	}
	k := splitPoint(n)
	if index < k {
		return append(GenerateProof(hashes[:k], index), RootFromLeafHashes(hashes[k:]))
	}
	return append(GenerateProof(hashes[k:], index-k), RootFromLeafHashes(hashes[:k]))
}
