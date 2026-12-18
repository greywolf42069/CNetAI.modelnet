package slicestore

// Ingest: publish local files into the store — stream each file in
// LeafSize leaves, build the manifest (path = base name), persist
// manifest + every leaf with its proof through the same
// verify-before-store path a fetched leaf takes. Two passes over
// each file (hash, then store) so memory is leaf hashes, never file
// bytes; a file mutated between passes fails proof verification
// and ingest aborts with the partial artifact left honestly partial
// (held ranges say exactly what is held).

import (
	"context"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"time"

	"modelnet/node-go/internal/merkle"
)

// IngestFiles ingests paths as one artifact (one manifest file
// entry per path, path = base name; duplicate base names are a
// manifest error). createdAt zero means now. Returns artifactId.
// Ingesting identical content with identical createdAt is
// idempotent; a different createdAt is a different artifact.
func (s *Store) IngestFiles(ctx context.Context, paths []string, createdAt uint64) ([32]byte, error) {
	if len(paths) == 0 {
		return [32]byte{}, fmt.Errorf("%w: ingest needs at least one file", ErrInvalid)
	}
	if len(paths) > MaxFiles {
		return [32]byte{}, fmt.Errorf("%w: too many files: %d > %d", ErrInvalid, len(paths), MaxFiles)
	}
	type hashed struct {
		path   string
		size   uint64
		hashes [][]byte
	}
	files := make([]hashed, 0, len(paths))
	var total uint64
	for _, p := range paths {
		if err := ctx.Err(); err != nil {
			return [32]byte{}, err
		}
		st, err := os.Stat(p) // operator-supplied path: symlink is their choice
		if err != nil {
			return [32]byte{}, err
		}
		if !st.Mode().IsRegular() {
			return [32]byte{}, fmt.Errorf("%w: ingest path is not a regular file: %s", ErrInvalid, p)
		}
		if st.Size() < 0 || uint64(st.Size()) > MaxFileSize {
			return [32]byte{}, fmt.Errorf("%w: file exceeds %d-byte cap: %s", ErrInvalid, MaxFileSize, p)
		}
		total += uint64(st.Size())
		if total > MaxTotalSize {
			return [32]byte{}, fmt.Errorf("%w: total size cap exceeded", ErrInvalid)
		}
		hashes, size, err := hashFileLeaves(ctx, p)
		if err != nil {
			return [32]byte{}, err
		}
		if size != uint64(st.Size()) {
			return [32]byte{}, fmt.Errorf("slicestore: file changed size during ingest: %s", p)
		}
		files = append(files, hashed{p, size, hashes})
	}
	if createdAt == 0 {
		createdAt = uint64(time.Now().Unix())
	}
	m := &Manifest{CreatedAt: createdAt}
	for _, f := range files {
		m.Files = append(m.Files, FileEntry{
			Path:       filepath.Base(f.path),
			Size:       f.size,
			LeafCount:  uint64(len(f.hashes)),
			MerkleRoot: RootFromLeafHashes(f.hashes),
		})
	}
	manifestBytes, id, err := BuildManifest(m)
	if err != nil {
		return [32]byte{}, err
	}
	if _, err := s.AddManifest(manifestBytes); err != nil {
		return [32]byte{}, err
	}
	for fi, f := range files {
		if len(f.hashes) == 0 {
			continue
		}
		// Build the proof tree once (O(n)); per-leaf proofs are
		// O(log n). GenerateProof per leaf would be O(n^2) (M5).
		tree := BuildProofTree(f.hashes)
		err := streamLeaves(ctx, f.path, func(idx uint64, leaf []byte) error {
			return s.StoreVerifiedLeaf(ctx, id[:], uint64(fi), idx, leaf, tree.Proof(int(idx)))
		})
		if err != nil {
			return id, fmt.Errorf("slicestore: ingest %s: %w", f.path, err)
		}
	}
	return id, nil
}

func hashFileLeaves(ctx context.Context, path string) ([][]byte, uint64, error) {
	var hashes [][]byte
	var size uint64
	err := streamLeaves(ctx, path, func(_ uint64, leaf []byte) error {
		hashes = append(hashes, merkle.LeafHash(leaf))
		size += uint64(len(leaf))
		return nil
	})
	return hashes, size, err
}

// streamLeaves calls fn for each LeafSize leaf in order. The leaf
// slice is reused between calls; fn must not retain it
// (StoreVerifiedLeaf copies via disk write before returning).
func streamLeaves(ctx context.Context, path string, fn func(idx uint64, leaf []byte) error) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	buf := make([]byte, merkle.LeafSize)
	var idx uint64
	for {
		if err := ctx.Err(); err != nil {
			return err
		}
		n, err := io.ReadFull(f, buf)
		if n > 0 {
			if ferr := fn(idx, buf[:n]); ferr != nil {
				return ferr
			}
			idx++
		}
		if err == io.EOF || err == io.ErrUnexpectedEOF {
			return nil
		}
		if err != nil {
			return err
		}
	}
}
