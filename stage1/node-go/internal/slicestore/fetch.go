package slicestore

// Fetch: pull one artifact from one peer into the store through the
// verify-before-store gate. The peer is untrusted: manifest bytes
// must hash to the requested artifactId (enforced by the fetcher's
// decode and again by AdmitManifest), every leaf must carry a proof
// verifying against the manifest root (AdmitChunk), and the store
// re-checks both. A lying peer wastes bandwidth, never disk trust.
//
// Scope limit (honest): single-peer fetch. Provider discovery
// (DHT/gossip/solicitation) and multi-peer piece selection are the
// fetcher lane's; this is the bootstrap-peer path the binary's
// -fetch flag uses.

import (
	"context"
	"crypto/sha256"
	"fmt"

	"modelnet/node-go/internal/transport"
)

// Fetcher is the client side of the chunk/manifest protocols.
// internal/node.Node satisfies it.
type Fetcher interface {
	FetchManifest(ctx context.Context, peerID string, artifactID []byte) (transport.Status, []byte, error)
	FetchChunk(ctx context.Context, peerID string, req transport.ChunkRequest) (transport.ChunkResponse, error)
}

type FetchOptions struct {
	// MaxBytes caps total artifact size fetched (manifest total).
	// 0 = no cap beyond the store quota. Checked against the
	// parsed manifest BEFORE admission materializes any layout
	// on disk (M1), and before any leaf is requested.
	MaxBytes uint64
}

type FetchResult struct {
	ArtifactID    [32]byte
	ManifestBytes int
	Files         int
	LeavesFetched uint64
	LeavesSkipped uint64 // already held
	BytesFetched  uint64
}

// FetchArtifact fetches artifactID from peerID into s. Already-held
// leaves are skipped, so re-running resumes a partial fetch.
func FetchArtifact(ctx context.Context, s *Store, f Fetcher,
	peerID string, artifactID []byte, opts FetchOptions) (*FetchResult, error) {
	if len(artifactID) != 32 {
		return nil, fmt.Errorf("%w: artifactId must be 32 bytes", ErrInvalid)
	}
	status, manifestBytes, err := f.FetchManifest(ctx, peerID, artifactID)
	if err != nil {
		return nil, fmt.Errorf("slicestore: fetch manifest: %w", err)
	}
	if status != transport.StatusOK {
		return nil, fmt.Errorf("slicestore: peer answered manifest status %d", status)
	}
	// Parse + hash-check + size-cap BEFORE admission (M1):
	// AdmitManifest materializes per-file layout inodes on disk,
	// so an over-cap artifact must be refused before that, not
	// after. The store repeats every check on admission anyway.
	if sha256.Sum256(manifestBytes) != [32]byte(artifactID) {
		return nil, fmt.Errorf("%w: manifest bytes do not hash to artifactId", ErrInvalid)
	}
	parsed, err := ParseManifest(manifestBytes)
	if err != nil {
		return nil, fmt.Errorf("slicestore: parse manifest: %w", err)
	}
	if opts.MaxBytes > 0 && parsed.TotalSize() > opts.MaxBytes {
		return nil, fmt.Errorf("%w: artifact total %d bytes exceeds fetch cap %d",
			ErrQuotaExceeded, parsed.TotalSize(), opts.MaxBytes)
	}
	if err := transport.AdmitManifest(ctx, s, artifactID, manifestBytes); err != nil {
		return nil, fmt.Errorf("slicestore: admit manifest: %w", err)
	}
	m, ok := s.ParsedManifest(artifactID)
	if !ok {
		return nil, fmt.Errorf("%w: manifest admitted but not readable", ErrUnknown)
	}
	res := &FetchResult{
		ArtifactID: [32]byte(artifactID), ManifestBytes: len(manifestBytes),
		Files: len(m.Files),
	}
	for fi, file := range m.Files {
		for start := uint64(0); start < file.LeafCount; {
			// Skip already-held leaves by bitmap check only (L4):
			// resuming must not re-read + re-verify every held
			// leaf from disk. Corruption of a held leaf is caught
			// by serve/have verification, not by resume.
			if s.HeldLeaf(artifactID, uint64(fi), start) {
				res.LeavesSkipped++
				start++
				continue
			}
			count := uint64(transport.MaxChunkLeaves)
			if rem := file.LeafCount - start; count > rem {
				count = rem
			}
			resp, err := f.FetchChunk(ctx, peerID, transport.ChunkRequest{
				ArtifactID: artifactID, FileIndex: uint64(fi),
				LeafStart: start, LeafCount: count, WantProof: true,
			})
			if err != nil {
				return res, fmt.Errorf("slicestore: fetch chunk file %d leaf %d: %w", fi, start, err)
			}
			if resp.Status != transport.StatusOK {
				return res, fmt.Errorf("slicestore: peer answered chunk status %d (file %d leaf %d)",
					resp.Status, fi, start)
			}
			if uint64(len(resp.Leaves)) != count || uint64(len(resp.Proofs)) != count {
				return res, fmt.Errorf("slicestore: peer returned %d leaves/%d proofs, want %d",
					len(resp.Leaves), len(resp.Proofs), count)
			}
			for i := range resp.Leaves {
				idx := start + uint64(i)
				if err := transport.AdmitChunk(ctx, s, nil, artifactID,
					file.MerkleRoot, file.LeafCount, uint64(fi), idx,
					resp.Leaves[i], resp.Proofs[i]); err != nil {
					return res, fmt.Errorf("slicestore: admit leaf file %d leaf %d: %w", fi, idx, err)
				}
				res.LeavesFetched++
				res.BytesFetched += uint64(len(resp.Leaves[i]))
			}
			start += count
		}
	}
	if !s.IsComplete(artifactID) {
		held, total, _ := s.HeldCounts(artifactID)
		return res, fmt.Errorf("slicestore: fetch incomplete: held %d/%d leaves", held, total)
	}
	return res, nil
}
