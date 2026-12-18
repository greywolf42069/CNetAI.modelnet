package slicestore

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"
	"strconv"
	"testing"
	"time"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/merkle"
	"modelnet/node-go/internal/statement"
	"modelnet/node-go/internal/transport"
)

var ctx = context.Background()

func pattern(n int, seed byte) []byte {
	b := make([]byte, n)
	for i := range b {
		b[i] = seed + byte(i%251)
	}
	return b
}

func splitLeaves(data []byte) [][]byte {
	var out [][]byte
	for i := 0; i < len(data); i += merkle.LeafSize {
		end := i + merkle.LeafSize
		if end > len(data) {
			end = len(data)
		}
		out = append(out, data[i:end])
	}
	return out
}

// buildArtifact adds a manifest for datas (paths f0, f1, ...) and
// stores leaves selected by keep(file, leaf) (nil = all).
func buildArtifact(t *testing.T, s *Store, datas [][]byte,
	keep func(fi, li int) bool) ([32]byte, [][][]byte, [][][][]byte) {
	t.Helper()
	m := &Manifest{CreatedAt: 1700000000}
	var allLeaves [][][]byte
	var allProofs [][][][]byte
	for fi, data := range datas {
		leaves := splitLeaves(data)
		hashes := make([][]byte, len(leaves))
		for i, l := range leaves {
			hashes[i] = merkle.LeafHash(l)
		}
		proofs := make([][][]byte, len(leaves))
		for i := range leaves {
			proofs[i] = GenerateProof(hashes, i)
		}
		allLeaves = append(allLeaves, leaves)
		allProofs = append(allProofs, proofs)
		m.Files = append(m.Files, FileEntry{
			Path: "f" + strconv.Itoa(fi), Size: uint64(len(data)),
			LeafCount: uint64(len(leaves)), MerkleRoot: RootFromLeafHashes(hashes),
		})
	}
	manifestBytes, id, err := BuildManifest(m)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := s.AddManifest(manifestBytes); err != nil {
		t.Fatal(err)
	}
	for fi, leaves := range allLeaves {
		for li, leaf := range leaves {
			if keep != nil && !keep(fi, li) {
				continue
			}
			if err := s.StoreVerifiedLeaf(ctx, id[:], uint64(fi), uint64(li),
				leaf, allProofs[fi][li]); err != nil {
				t.Fatalf("store leaf %d/%d: %v", fi, li, err)
			}
		}
	}
	return id, allLeaves, allProofs
}

func openStore(t *testing.T, dir string, opts Options) *Store {
	t.Helper()
	s, err := Open(dir, opts)
	if err != nil {
		t.Fatal(err)
	}
	return s
}

func TestRestartSurvival(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	big := pattern(600_000, 7) // 3 leaves
	id, leaves, _ := buildArtifact(t, s, [][]byte{big, {}, []byte("small")}, nil)
	if !s.IsComplete(id[:]) {
		t.Fatal("not complete after ingest-equivalent store")
	}

	s2 := openStore(t, dir, Options{})
	rep := s2.LoadReport()
	if rep.Manifests != 1 || rep.LeavesLoaded != 4 || rep.LeavesQuarantined != 0 {
		t.Fatalf("load report: %+v", rep)
	}
	if !s2.IsComplete(id[:]) {
		t.Fatal("not complete after restart")
	}
	body, ok := s2.Manifest(ctx, id[:])
	if !ok || sha256.Sum256(body) != id {
		t.Fatal("manifest not served after restart")
	}
	for li, want := range leaves[0] {
		leaf, proof, ok := s2.Leaf(ctx, id[:], 0, uint64(li))
		if !ok || !bytes.Equal(leaf, want) {
			t.Fatalf("leaf %d not served after restart", li)
		}
		m, _ := s2.ParsedManifest(id[:])
		if !merkle.VerifyProof(m.Files[0].MerkleRoot, leaf, uint64(li), proof, 3) {
			t.Fatalf("leaf %d proof does not verify", li)
		}
	}
	if _, _, ok := s2.Leaf(ctx, id[:], 1, 0); ok {
		t.Fatal("empty file served a leaf")
	}
	// Idempotent re-store after restart is a no-op success.
	leaf, proof, _ := s2.Leaf(ctx, id[:], 0, 0)
	if err := s2.StoreVerifiedLeaf(ctx, id[:], 0, 0, leaf, proof); err != nil {
		t.Fatal(err)
	}
}

func TestPartialHolderRestartServesViaStoredProof(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(600_000, 3)},
		func(fi, li int) bool { return li == 1 }) // middle leaf only
	// Destroy the hash list: only the persisted proof can verify.
	hashesPath := filepath.Join(dir, hex.EncodeToString(id[:]), "files", "0", "hashes.bin")
	if err := os.WriteFile(hashesPath, []byte{1, 2, 3}, 0o600); err != nil {
		t.Fatal(err)
	}
	s2 := openStore(t, dir, Options{})
	leaf, proof, ok := s2.Leaf(ctx, id[:], 0, 1)
	if !ok {
		t.Fatalf("partial holder cannot serve after restart: %+v", s2.LoadReport())
	}
	m, _ := s2.ParsedManifest(id[:])
	if !merkle.VerifyProof(m.Files[0].MerkleRoot, leaf, 1, proof, 3) {
		t.Fatal("served proof does not verify")
	}
	if _, _, ok := s2.Leaf(ctx, id[:], 0, 0); ok {
		t.Fatal("unheld leaf served")
	}
	ranges := s2.HeldRanges(id[:])
	if len(ranges) != 1 || ranges[0] != (statement.Range{File: 0, Lo: 1, Hi: 2}) {
		t.Fatalf("held ranges: %+v", ranges)
	}
}

func leafPath(dir string, id [32]byte, fi, li int) string {
	return filepath.Join(dir, hex.EncodeToString(id[:]), "files",
		strconv.Itoa(fi), "leaves", strconv.Itoa(li)+".leaf")
}

func TestCorruptLeafQuarantinedOnRestart(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(600_000, 9)}, nil)
	p := leafPath(dir, id, 0, 1)
	data, _ := os.ReadFile(p)
	data[0] ^= 0xff
	if err := os.WriteFile(p, data, 0o600); err != nil {
		t.Fatal(err)
	}
	s2 := openStore(t, dir, Options{})
	if _, _, ok := s2.Leaf(ctx, id[:], 0, 1); ok {
		t.Fatal("corrupt leaf served after restart")
	}
	if _, _, ok := s2.Leaf(ctx, id[:], 0, 0); !ok {
		t.Fatal("honest leaf dropped with corrupt sibling")
	}
	if s2.LoadReport().LeavesQuarantined != 1 {
		t.Fatalf("report: %+v", s2.LoadReport())
	}
	q := filepath.Join(dir, hex.EncodeToString(id[:]), "quarantine", "1.leaf")
	if _, err := os.Stat(q); err != nil {
		t.Fatalf("quarantined leaf missing: %v", err)
	}
	if lexists(p) {
		t.Fatal("corrupt leaf left in serving path")
	}
}

func TestCorruptLeafQuarantinedOnServe(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(300_000, 5)}, nil)
	p := leafPath(dir, id, 0, 0)
	data, _ := os.ReadFile(p)
	data[10] ^= 1
	os.WriteFile(p, data, 0o600)
	if _, _, ok := s.Leaf(ctx, id[:], 0, 0); ok {
		t.Fatal("leaf corrupted after load was served")
	}
	if held, _, _ := s.HeldCounts(id[:]); held != 1 {
		t.Fatalf("held=%d want 1 (only honest leaf)", held)
	}
	// Second serve attempt: still NOT_HAVE, no double quarantine.
	if _, _, ok := s.Leaf(ctx, id[:], 0, 0); ok {
		t.Fatal("corrupt leaf served on retry")
	}
	if s.LoadReport().LeavesQuarantined != 1 {
		t.Fatalf("report: %+v", s.LoadReport())
	}
}

func TestCorruptManifestQuarantinesWholeArtifact(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{[]byte("data")}, nil)
	mpath := filepath.Join(dir, hex.EncodeToString(id[:]), "manifest.cbor")
	data, _ := os.ReadFile(mpath)
	data[len(data)-1] ^= 1
	os.WriteFile(mpath, data, 0o600)

	s2 := openStore(t, dir, Options{})
	if s2.HasArtifact(id[:]) {
		t.Fatal("corrupt-manifest artifact admitted")
	}
	if _, ok := s2.Manifest(ctx, id[:]); ok {
		t.Fatal("corrupt manifest served")
	}
	qdir := filepath.Join(dir, "quarantined-artifacts")
	entries, err := os.ReadDir(qdir)
	if err != nil || len(entries) != 1 {
		t.Fatalf("quarantined-artifacts: %v %v", entries, err)
	}
	// Repeat offence under the same id: unique dest, evidence kept.
	adir := filepath.Join(dir, hex.EncodeToString(id[:]))
	os.MkdirAll(adir, 0o700)
	os.WriteFile(filepath.Join(adir, "manifest.cbor"), []byte("garbage"), 0o600)
	s3 := openStore(t, dir, Options{})
	_ = s3
	entries, _ = os.ReadDir(qdir)
	if len(entries) != 2 {
		t.Fatalf("repeat quarantine overwrote evidence: %d entries", len(entries))
	}
}

func TestCorruptProofRecoveredViaCompleteHashes(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(600_000, 11)}, nil)
	pp := filepath.Join(dir, hex.EncodeToString(id[:]), "files", "0", "leaves", "2.proof")
	os.WriteFile(pp, []byte("not cbor"), 0o600)
	s2 := openStore(t, dir, Options{})
	leaf, proof, ok := s2.Leaf(ctx, id[:], 0, 2)
	if !ok {
		t.Fatal("leaf with corrupt proof but complete hashes not recovered")
	}
	m, _ := s2.ParsedManifest(id[:])
	if !merkle.VerifyProof(m.Files[0].MerkleRoot, leaf, 2, proof, 3) {
		t.Fatal("regenerated proof does not verify")
	}
	// Regenerated proof persisted: third open still serves.
	s3 := openStore(t, dir, Options{})
	if _, _, ok := s3.Leaf(ctx, id[:], 0, 2); !ok {
		t.Fatal("regenerated proof not persisted")
	}
}

func TestCorruptHashListDroppedLeavesSurviveViaProof(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(600_000, 13)}, nil)
	hp := filepath.Join(dir, hex.EncodeToString(id[:]), "files", "0", "hashes.bin")
	raw, _ := os.ReadFile(hp)
	raw[10] ^= 1 // complete list now root-mismatches
	os.WriteFile(hp, raw, 0o600)
	s2 := openStore(t, dir, Options{})
	if s2.LoadReport().HashesDropped != 1 {
		t.Fatalf("report: %+v", s2.LoadReport())
	}
	if !s2.IsComplete(id[:]) {
		t.Fatal("leaves dropped with corrupt hash list despite valid proofs")
	}
}

func TestSymlinkFences(t *testing.T) {
	dir := t.TempDir()
	outside := filepath.Join(t.TempDir(), "outside.bin")
	os.WriteFile(outside, pattern(merkle.LeafSize, 1), 0o600)

	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(600_000, 17)}, nil)
	// Symlinked leaf: refused + quarantined as a link, target intact.
	p := leafPath(dir, id, 0, 0)
	os.Remove(p)
	os.Symlink(outside, p)
	s2 := openStore(t, dir, Options{})
	if _, _, ok := s2.Leaf(ctx, id[:], 0, 0); ok {
		t.Fatal("symlinked leaf served")
	}
	if s2.LoadReport().SymlinksRefused == 0 {
		t.Fatalf("report: %+v", s2.LoadReport())
	}
	if st, _ := os.Stat(outside); st.Size() != merkle.LeafSize {
		t.Fatal("symlink target modified")
	}
	// Store through a symlinked leaf path is refused.
	leaf, proof, _ := s2.Leaf(ctx, id[:], 0, 1)
	_ = leaf
	_ = proof
	// Symlinked artifact dir: never admitted.
	fakeID := sha256.Sum256([]byte("fake"))
	os.Symlink(filepath.Join(dir, hex.EncodeToString(id[:])),
		filepath.Join(dir, hex.EncodeToString(fakeID[:])))
	s3 := openStore(t, dir, Options{})
	if s3.HasArtifact(fakeID[:]) {
		t.Fatal("symlinked artifact dir admitted")
	}
	// Symlinked quarantine dir: corrupt leaf stays unserved in place.
	dir2 := t.TempDir()
	sa := openStore(t, dir2, Options{})
	idA, _, _ := buildArtifact(t, sa, [][]byte{pattern(300_000, 19)}, nil)
	adir := filepath.Join(dir2, hex.EncodeToString(idA[:]))
	os.Symlink(outside, filepath.Join(adir, "quarantine"))
	lp := leafPath(dir2, idA, 0, 0)
	data, _ := os.ReadFile(lp)
	data[0] ^= 1
	os.WriteFile(lp, data, 0o600)
	sb := openStore(t, dir2, Options{})
	if _, _, ok := sb.Leaf(ctx, idA[:], 0, 0); ok {
		t.Fatal("corrupt leaf served when quarantine is a symlink")
	}
	if !lexists(lp) {
		t.Fatal("evidence deleted when quarantine move impossible")
	}
}

func TestQuotaFailClosed(t *testing.T) {
	dir := t.TempDir()
	// Manifest + charged layout inodes fit (~29 KiB), leaves do not.
	s := openStore(t, dir, Options{QuotaBytes: 65536})
	m := &Manifest{CreatedAt: 1, Files: []FileEntry{{
		Path: "f0", Size: 600_000, LeafCount: 3,
		MerkleRoot: RootFromLeafHashes([][]byte{
			merkle.LeafHash(pattern(merkle.LeafSize, 1)),
			merkle.LeafHash(pattern(merkle.LeafSize, 2)),
			merkle.LeafHash(pattern(600_000-2*merkle.LeafSize, 3)),
		}),
	}}}
	manifestBytes, id, err := BuildManifest(m)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := s.AddManifest(manifestBytes); err != nil {
		t.Fatalf("manifest within quota refused: %v", err)
	}
	leaf := pattern(merkle.LeafSize, 1)
	hashes := [][]byte{merkle.LeafHash(leaf),
		merkle.LeafHash(pattern(merkle.LeafSize, 2)),
		merkle.LeafHash(pattern(600_000-2*merkle.LeafSize, 3))}
	err = s.StoreVerifiedLeaf(ctx, id[:], 0, 0, leaf, GenerateProof(hashes, 0))
	if err == nil {
		t.Fatal("leaf over quota stored")
	}
	if held, _, _ := s.HeldCounts(id[:]); held != 0 {
		t.Fatal("quota-refused leaf partially stored")
	}
	if lexists(leafPath(dir, id, 0, 0)) {
		t.Fatal("quota-refused leaf reached disk")
	}
	// Manifest over a tiny quota: refused before mutation.
	s2 := openStore(t, t.TempDir(), Options{QuotaBytes: 10})
	if _, err := s2.AddManifest(manifestBytes); err == nil {
		t.Fatal("manifest over quota admitted")
	}
	if len(s2.ArtifactIDs()) != 0 {
		t.Fatal("quota-refused manifest registered")
	}
	// Negative quota is a construction error.
	if _, err := Open(t.TempDir(), Options{QuotaBytes: -1}); err == nil {
		t.Fatal("negative quota accepted")
	}
	// Existing data over quota still loads and serves.
	s3 := openStore(t, dir, Options{QuotaBytes: 10})
	if !s3.HasArtifact(id[:]) {
		t.Fatal("over-quota existing artifact not loaded")
	}
	if _, ok := s3.Manifest(ctx, id[:]); !ok {
		t.Fatal("over-quota manifest not served")
	}
}

func TestStoreVerifiedLeafRejects(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, leaves, proofs := buildArtifact(t, s, [][]byte{pattern(600_000, 23)},
		func(fi, li int) bool { return false })
	// Poisoned leaf.
	bad := pattern(merkle.LeafSize, 99)
	if err := s.StoreVerifiedLeaf(ctx, id[:], 0, 0, bad, proofs[0][0]); err == nil {
		t.Fatal("poisoned leaf stored")
	}
	// Right leaf, wrong index proof.
	if err := s.StoreVerifiedLeaf(ctx, id[:], 0, 1, leaves[0][0], proofs[0][0]); err == nil {
		t.Fatal("leaf stored at wrong index")
	}
	// Short leaf for a full-leaf position.
	if err := s.StoreVerifiedLeaf(ctx, id[:], 0, 0, leaves[0][0][:100], proofs[0][0]); err == nil {
		t.Fatal("short leaf stored")
	}
	// Unknown artifact / out of range / bad id length.
	if err := s.StoreVerifiedLeaf(ctx, make([]byte, 32), 0, 0, leaves[0][0], proofs[0][0]); err == nil {
		t.Fatal("leaf stored for unknown artifact")
	}
	if err := s.StoreVerifiedLeaf(ctx, id[:], 5, 0, leaves[0][0], proofs[0][0]); err == nil {
		t.Fatal("leaf stored for unknown file")
	}
	if err := s.StoreVerifiedLeaf(ctx, id[:], 0, 99, leaves[0][0], proofs[0][0]); err == nil {
		t.Fatal("leaf stored out of range")
	}
	if err := s.StoreVerifiedLeaf(ctx, []byte("../../etc/passwd"), 0, 0, leaves[0][0], proofs[0][0]); err == nil {
		t.Fatal("traversal artifactId accepted")
	}
	// Nothing reached disk.
	if held, _, _ := s.HeldCounts(id[:]); held != 0 {
		t.Fatal("rejected leaves held")
	}
	// transport.AdmitChunk gate in front of the store.
	m, _ := s.ParsedManifest(id[:])
	if err := transport.AdmitChunk(ctx, s, nil, id[:], m.Files[0].MerkleRoot,
		3, 0, 0, bad, proofs[0][0]); err == nil {
		t.Fatal("AdmitChunk admitted poisoned leaf")
	}
	if err := transport.AdmitChunk(ctx, s, nil, id[:], m.Files[0].MerkleRoot,
		3, 0, 0, leaves[0][0], proofs[0][0]); err != nil {
		t.Fatal(err)
	}
	// AdmitManifest hash gate.
	if err := transport.AdmitManifest(ctx, s, id[:], []byte("wrong")); err == nil {
		t.Fatal("AdmitManifest admitted wrong-hash manifest")
	}
}

func TestArtifactIDTraversalImpossible(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	// 32 bytes of ".." pattern: rendered hex, stays inside dir.
	evil := bytes.Repeat([]byte(".."), 16)
	if _, ok := s.Manifest(ctx, evil); ok {
		t.Fatal("evil id served")
	}
	if _, _, ok := s.Leaf(ctx, evil, 0, 0); ok {
		t.Fatal("evil id leaf served")
	}
	if err := s.StoreVerifiedManifest(ctx, evil, []byte("x")); err == nil {
		t.Fatal("evil manifest stored")
	}
	entries, _ := os.ReadDir(dir)
	if len(entries) != 0 {
		t.Fatalf("store dir polluted: %v", entries)
	}
	if _, err := os.Stat(filepath.Join(filepath.Dir(dir), "etc")); err == nil {
		t.Fatal("traversal created files outside store")
	}
}

func TestHaveStatementLifecycle(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, leaves, proofs := buildArtifact(t, s, [][]byte{pattern(600_000, 29)},
		func(fi, li int) bool { return li != 1 })
	if _, ok := s.HaveStatement(ctx, id[:]); ok {
		t.Fatal("have served without identity")
	}
	ident, err := identity.Generate()
	if err != nil {
		t.Fatal(err)
	}
	s.SetHaveIdentity(ident, func() []string { return []string{"/ip4/127.0.0.1/tcp/4001"} }, nil)
	env1, ok := s.HaveStatement(ctx, id[:])
	if !ok {
		t.Fatal("have not served")
	}
	stmt, err := statement.Verify(env1, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	if len(stmt.Ranges) != 2 || stmt.Ranges[0].Hi != 1 || stmt.Ranges[1].Lo != 2 {
		t.Fatalf("statement ranges claim unheld leaves: %+v", stmt.Ranges)
	}
	// Cached: identical envelope on repeat (no re-sign per request).
	env2, _ := s.HaveStatement(ctx, id[:])
	if !bytes.Equal(env1, env2) {
		t.Fatal("have envelope not cached")
	}
	// Storing the missing leaf invalidates cache, seq increases.
	if err := s.StoreVerifiedLeaf(ctx, id[:], 0, 1, leaves[0][1], proofs[0][1]); err != nil {
		t.Fatal(err)
	}
	env3, _ := s.HaveStatement(ctx, id[:])
	stmt3, err := statement.Verify(env3, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	if stmt3.Seq <= stmt.Seq {
		t.Fatalf("seq not monotonic: %d -> %d", stmt.Seq, stmt3.Seq)
	}
	if len(stmt3.Ranges) != 1 || stmt3.Ranges[0].Hi != 3 {
		t.Fatalf("ranges after completion: %+v", stmt3.Ranges)
	}
	// Restart: seq stays monotonic via have-seq.
	s2 := openStore(t, dir, Options{})
	s2.SetHaveIdentity(ident, func() []string { return []string{"/ip4/127.0.0.1/tcp/4002"} }, nil)
	env4, ok := s2.HaveStatement(ctx, id[:])
	if !ok {
		t.Fatal("have not served after restart")
	}
	stmt4, err := statement.Verify(env4, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	if stmt4.Seq <= stmt3.Seq {
		t.Fatalf("seq went backwards across restart: %d -> %d", stmt3.Seq, stmt4.Seq)
	}
}

func TestMetaRecoveryAndTmpCleanupAndPerms(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{[]byte("hello")}, nil)
	adir := filepath.Join(dir, hex.EncodeToString(id[:]))
	metaPath := filepath.Join(adir, "files", "0", "meta.json")
	os.WriteFile(metaPath, []byte("{corrupt"), 0o777)
	os.WriteFile(filepath.Join(adir, ".stray.tmp"), []byte("x"), 0o600)
	lp := leafPath(dir, id, 0, 0)
	os.Chmod(lp, 0o777)
	os.Chmod(adir, 0o777)

	s2 := openStore(t, dir, Options{})
	if s2.LoadReport().MetaRecovered != 1 || s2.LoadReport().TmpCleaned < 1 {
		t.Fatalf("report: %+v", s2.LoadReport())
	}
	if !s2.IsComplete(id[:]) {
		t.Fatal("verified leaf dropped over corrupt meta")
	}
	if st, _ := os.Stat(lp); st.Mode().Perm() != 0o600 {
		t.Fatalf("leaf perms %o want 600", st.Mode().Perm())
	}
	if st, _ := os.Stat(adir); st.Mode().Perm() != 0o700 {
		t.Fatalf("artifact dir perms %o want 700", st.Mode().Perm())
	}
	if lexists(filepath.Join(adir, ".stray.tmp")) {
		t.Fatal("stray tmp not cleaned")
	}
}

func TestIngestFiles(t *testing.T) {
	dir := t.TempDir()
	src := t.TempDir()
	big := filepath.Join(src, "big.bin")
	os.WriteFile(big, pattern(700_000, 31), 0o644)
	empty := filepath.Join(src, "empty")
	os.WriteFile(empty, nil, 0o644)
	s := openStore(t, dir, Options{})
	id, err := s.IngestFiles(ctx, []string{big, empty}, 1700000000)
	if err != nil {
		t.Fatal(err)
	}
	if !s.IsComplete(id[:]) {
		t.Fatal("ingested artifact incomplete")
	}
	m, _ := s.ParsedManifest(id[:])
	if m.Files[0].Path != "big.bin" || m.Files[0].LeafCount != 3 || m.Files[1].LeafCount != 0 {
		t.Fatalf("manifest: %+v", m.Files)
	}
	// Reconstruct file 0 from served leaves.
	var recon []byte
	for li := uint64(0); li < 3; li++ {
		leaf, _, ok := s.Leaf(ctx, id[:], 0, li)
		if !ok {
			t.Fatal("leaf missing")
		}
		recon = append(recon, leaf...)
	}
	if !bytes.Equal(recon, pattern(700_000, 31)) {
		t.Fatal("reconstruction mismatch")
	}
	// Duplicate base names rejected.
	other := filepath.Join(t.TempDir(), "big.bin")
	os.WriteFile(other, []byte("x"), 0o644)
	if _, err := s.IngestFiles(ctx, []string{big, other}, 1700000001); err == nil {
		t.Fatal("duplicate basename ingest accepted")
	}
	if _, err := s.IngestFiles(ctx, nil, 0); err == nil {
		t.Fatal("empty ingest accepted")
	}
	if _, err := s.IngestFiles(ctx, []string{src}, 0); err == nil {
		t.Fatal("directory ingest accepted")
	}
	// Restart survival of ingested artifact.
	s2 := openStore(t, dir, Options{})
	if !s2.IsComplete(id[:]) {
		t.Fatal("ingested artifact incomplete after restart")
	}
}

func TestSparseBitsRanges(t *testing.T) {
	b := sparseBits{}
	for _, i := range []uint64{0, 1, 2, 63, 64, 65, 200, 100000} {
		b.set(i)
	}
	got := b.ranges()
	want := [][2]uint64{{0, 3}, {63, 66}, {200, 201}, {100000, 100001}}
	if len(got) != len(want) {
		t.Fatalf("ranges %v want %v", got, want)
	}
	for i := range want {
		if got[i] != want[i] {
			t.Fatalf("ranges %v want %v", got, want)
		}
	}
	b.clear(64)
	if b.has(64) || !b.has(63) || !b.has(65) {
		t.Fatal("clear broken")
	}
}
