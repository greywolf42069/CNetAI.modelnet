package slicestore

// v0.6 audit regression tests: M1 (quota/layout), M2 (symlinked
// serve/quarantine + generation), M4 (have verify-on-announce),
// M5 (proof tree), L4 (fetch resume bitmap).

import (
	"bytes"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/merkle"
	"modelnet/node-go/internal/statement"
)

func manyEmptyFilesManifest(t *testing.T, n int) ([]byte, [32]byte) {
	t.Helper()
	m := &Manifest{CreatedAt: 1700000000}
	for i := 0; i < n; i++ {
		m.Files = append(m.Files, FileEntry{
			Path: fmt.Sprintf("f%d", i), Size: 0, LeafCount: 0,
			MerkleRoot: append([]byte(nil), EmptyRoot[:]...),
		})
	}
	body, id, err := BuildManifest(m)
	if err != nil {
		t.Fatal(err)
	}
	return body, id
}

// M1: layout inodes are quota-charged before materialization. A
// 100-file manifest's bytes+meta are ~15 KiB, but its layout is
// 202 dirs + 201 files of inodes (~1.6 MiB charged); a quota that
// fits the bytes must still refuse it, leaving nothing on disk.
func TestQuotaChargesLayoutInodes(t *testing.T) {
	body, id := manyEmptyFilesManifest(t, 100)
	dir := t.TempDir()
	s := openStore(t, dir, Options{QuotaBytes: 100_000})
	if _, err := s.AddManifest(body); !errors.Is(err, ErrQuotaExceeded) {
		t.Fatalf("many-file manifest under layout-blind quota: err=%v", err)
	}
	if s.HasArtifact(id[:]) {
		t.Fatal("quota-refused manifest registered")
	}
	if lexists(filepath.Join(dir, hex.EncodeToString(id[:]))) {
		t.Fatal("quota-refused manifest materialized layout")
	}
	// With room for the charged layout it admits, and cached usage
	// matches a fresh recount after restart (accounting is exact,
	// not approximate).
	s2 := openStore(t, dir, Options{QuotaBytes: 10 << 20})
	if _, err := s2.AddManifest(body); err != nil {
		t.Fatal(err)
	}
	wantMin := int64(100) * 4 * inodeChargeBytes // 2 dirs + meta + hashes per file
	if s2.UsageBytes() < wantMin {
		t.Fatalf("usage %d < layout charge floor %d", s2.UsageBytes(), wantMin)
	}
	s3 := openStore(t, dir, Options{QuotaBytes: 10 << 20})
	if s3.UsageBytes() != s2.UsageBytes() {
		t.Fatalf("usage drift: cached %d, recount %d", s2.UsageBytes(), s3.UsageBytes())
	}
}

// M1: admission caps files per manifest even with quota unlimited.
func TestAdmissionCapFilesPerManifest(t *testing.T) {
	body5, _ := manyEmptyFilesManifest(t, 5)
	s := openStore(t, t.TempDir(), Options{MaxFilesPerManifest: 4})
	if _, err := s.AddManifest(body5); !errors.Is(err, ErrQuotaExceeded) {
		t.Fatalf("5 files over cap 4: err=%v", err)
	}
	body4, _ := manyEmptyFilesManifest(t, 4)
	if _, err := s.AddManifest(body4); err != nil {
		t.Fatal(err)
	}
	// Default cap refuses a format-legal 1025-file manifest.
	bodyBig, idBig := manyEmptyFilesManifest(t, DefaultMaxFilesPerManifest+1)
	dir := t.TempDir()
	s2 := openStore(t, dir, Options{})
	if _, err := s2.AddManifest(bodyBig); !errors.Is(err, ErrQuotaExceeded) {
		t.Fatalf("over default cap: err=%v", err)
	}
	if lexists(filepath.Join(dir, hex.EncodeToString(idBig[:]))) {
		t.Fatal("over-cap manifest materialized layout")
	}
	if _, err := Open(t.TempDir(), Options{MaxFilesPerManifest: -1}); err == nil {
		t.Fatal("negative file cap accepted")
	}
}

// M1: FetchArtifact checks MaxBytes against the parsed manifest
// before admission materializes anything.
func TestFetchMaxBytesBeforeMaterialize(t *testing.T) {
	src := openStore(t, t.TempDir(), Options{})
	id, _, _ := buildArtifact(t, src, [][]byte{pattern(300_000, 43)}, nil)
	dstDir := t.TempDir()
	dst := openStore(t, dstDir, Options{})
	f := &storeFetcher{src: src}
	if _, err := FetchArtifact(ctx, dst, f, "peer", id[:],
		FetchOptions{MaxBytes: 1000}); !errors.Is(err, ErrQuotaExceeded) {
		t.Fatalf("over-cap fetch: err=%v", err)
	}
	if dst.HasArtifact(id[:]) {
		t.Fatal("over-cap manifest admitted")
	}
	if lexists(filepath.Join(dstDir, hex.EncodeToString(id[:]))) {
		t.Fatal("over-cap fetch materialized layout")
	}
	if f.chunkCalls != 0 {
		t.Fatal("over-cap fetch requested leaves")
	}
}

// M2: serve path never follows a symlinked directory component,
// and quarantine never moves the external files behind it — even
// when the external bytes are the valid leaf.
func TestServeRefusesSymlinkedLeavesDir(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(300_000, 47)}, nil)
	leavesDir := filepath.Join(dir, hex.EncodeToString(id[:]), "files", "0", "leaves")
	outside := t.TempDir()
	for _, name := range []string{"0.leaf", "0.proof", "1.leaf", "1.proof"} {
		data, err := os.ReadFile(filepath.Join(leavesDir, name))
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(outside, name), data, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.RemoveAll(leavesDir); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, leavesDir); err != nil {
		t.Fatal(err)
	}
	if _, _, ok := s.Leaf(ctx, id[:], 0, 0); ok {
		t.Fatal("leaf served through symlinked leaves dir")
	}
	// External files untouched and unmoved; held claim dropped.
	for _, name := range []string{"0.leaf", "0.proof"} {
		if !lexists(filepath.Join(outside, name)) {
			t.Fatalf("external %s was moved/deleted by quarantine", name)
		}
	}
	q := filepath.Join(dir, hex.EncodeToString(id[:]), "quarantine", "0.leaf")
	if lexists(q) {
		t.Fatal("external leaf quarantined into store")
	}
	if s.HeldLeaf(id[:], 0, 0) {
		t.Fatal("unverifiable leaf still claimed held")
	}
}

// M2: quarantineInto refuses paths outside the root outright.
func TestQuarantineRefusesOutsideRoot(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	outside := filepath.Join(t.TempDir(), "victim.bin")
	if err := os.WriteFile(outside, []byte("victim"), 0o600); err != nil {
		t.Fatal(err)
	}
	if s.quarantineInto(outside, filepath.Join(dir, "quarantined-artifacts")) {
		t.Fatal("quarantine moved a file outside the store root")
	}
	if !lexists(outside) {
		t.Fatal("outside file gone")
	}
}

// M2: a stale-generation quarantine (serve read pre-repair bytes,
// repair committed meanwhile) must not drop/quarantine the leaf.
func TestQuarantineGenerationCheck(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(300_000, 53)}, nil)
	a := s.artifacts[id]
	staleGen := a.files[0].gen
	// Simulate a concurrent repair commit bumping the generation.
	s.mu.Lock()
	a.files[0].gen++
	s.mu.Unlock()
	s.quarantineCorruptLeaf(a, 0, 0, staleGen)
	if !s.HeldLeaf(id[:], 0, 0) {
		t.Fatal("stale-generation quarantine dropped repaired leaf")
	}
	if _, _, ok := s.Leaf(ctx, id[:], 0, 0); !ok {
		t.Fatal("repaired leaf not served after stale quarantine attempt")
	}
	// Current generation still quarantines.
	s.quarantineCorruptLeaf(a, 0, 0, a.files[0].gen)
	if s.HeldLeaf(id[:], 0, 0) {
		t.Fatal("current-generation quarantine did not drop leaf")
	}
}

// M4: have-statements never claim a leaf corrupted on disk —
// verify-on-announce drops it before signing, both on first
// announce and on re-verification after the interval.
func TestHaveStatementDropsCorruptLeaf(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(600_000, 59)}, nil)
	ident, err := identity.Generate()
	if err != nil {
		t.Fatal(err)
	}
	s.SetHaveIdentity(ident, func() []string { return []string{"/ip4/127.0.0.1/tcp/4001"} }, nil)

	corrupt := func(li int) {
		p := leafPath(dir, id, 0, li)
		data, _ := os.ReadFile(p)
		data[0] ^= 0xff
		if err := os.WriteFile(p, data, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	rangesOf := func() []statement.Range {
		env, ok := s.HaveStatement(ctx, id[:])
		if !ok {
			t.Fatal("have not served")
		}
		stmt, err := statement.Verify(env, time.Time{})
		if err != nil {
			t.Fatal(err)
		}
		return stmt.Ranges
	}

	corrupt(1)
	if got := rangesOf(); len(got) != 2 || got[0].Hi != 1 || got[1].Lo != 2 {
		t.Fatalf("statement claims corrupt leaf: %+v", got)
	}
	if s.HeldLeaf(id[:], 0, 1) {
		t.Fatal("corrupt leaf still in held index after announce")
	}
	// Corrupt another leaf after signing; force re-verification
	// (interval elapsed) and confirm it drops before re-signing.
	corrupt(2)
	s.mu.Lock()
	s.artifacts[id].haveVerifiedAt = 0
	s.mu.Unlock()
	if got := rangesOf(); len(got) != 1 || got[0].Hi != 1 {
		t.Fatalf("re-verified statement claims corrupt leaf: %+v", got)
	}
	if held, _, _ := s.HeldCounts(id[:]); held != 1 {
		t.Fatalf("held=%d want 1", held)
	}
}

// M5: BuildProofTree once, every proof verifies, root matches the
// recursive builder, single-proof helper agrees.
func TestProofTreeAllProofsVerify(t *testing.T) {
	for _, n := range []int{1, 2, 3, 4, 5, 7, 8, 9, 16, 17, 100, 257} {
		leaves := make([][]byte, n)
		hashes := make([][]byte, n)
		for i := range leaves {
			leaves[i] = pattern(1000+i, byte(i))
			hashes[i] = merkle.LeafHash(leaves[i])
		}
		tree := BuildProofTree(hashes)
		root := RootFromLeafHashes(hashes)
		if !bytes.Equal(tree.Root(), root) {
			t.Fatalf("n=%d root mismatch", n)
		}
		for i := range leaves {
			proof := tree.Proof(i)
			if !merkle.VerifyProof(root, leaves[i], uint64(i), proof, uint64(n)) {
				t.Fatalf("n=%d leaf %d proof does not verify", n, i)
			}
			single := GenerateProof(hashes, i)
			if len(single) != len(proof) {
				t.Fatalf("n=%d leaf %d proof length mismatch", n, i)
			}
			for j := range proof {
				if !bytes.Equal(single[j], proof[j]) {
					t.Fatalf("n=%d leaf %d proof[%d] mismatch", n, i, j)
				}
			}
		}
	}
}

// L4: fetch resume is a bitmap check — a held leaf corrupted on
// disk is skipped without chunk requests (serve still catches it).
func TestFetchResumeBitmapNoRead(t *testing.T) {
	src := openStore(t, t.TempDir(), Options{})
	id, _, _ := buildArtifact(t, src, [][]byte{pattern(600_000, 61)}, nil)
	dstDir := t.TempDir()
	dst := openStore(t, dstDir, Options{})
	f := &storeFetcher{src: src}
	if _, err := FetchArtifact(ctx, dst, f, "peer", id[:], FetchOptions{}); err != nil {
		t.Fatal(err)
	}
	p := leafPath(dstDir, id, 0, 1)
	data, _ := os.ReadFile(p)
	data[0] ^= 1
	if err := os.WriteFile(p, data, 0o600); err != nil {
		t.Fatal(err)
	}
	calls := f.chunkCalls
	res, err := FetchArtifact(ctx, dst, f, "peer", id[:], FetchOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if res.LeavesSkipped != 3 || res.LeavesFetched != 0 || f.chunkCalls != calls {
		t.Fatalf("resume re-read/re-fetched held leaves: %+v calls %d->%d",
			res, calls, f.chunkCalls)
	}
	// The corrupt leaf is still caught where it matters: serving.
	if _, _, ok := dst.Leaf(ctx, id[:], 0, 1); ok {
		t.Fatal("corrupt held leaf served")
	}
}
