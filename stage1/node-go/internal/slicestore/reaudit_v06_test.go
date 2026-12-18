package slicestore

// v0.6 re-audit regression tests: F2 (have singleflight + completion
// stamp), F3 (chunk response size estimate), F6 (FIFO non-blocking
// opens + quarantine quota gate).

import (
	"bytes"
	"context"
	"encoding/hex"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/merkle"
	"modelnet/node-go/internal/transport"
)

func setHaveTestGlobals(t *testing.T, interval time.Duration, hook func()) {
	t.Helper()
	oldInterval, oldHook := haveVerifyInterval, haveVerifyPassHook
	t.Cleanup(func() {
		haveVerifyInterval = oldInterval
		haveVerifyPassHook = oldHook
	})
	haveVerifyInterval = interval
	haveVerifyPassHook = hook
}

func haveStoreForTest(t *testing.T) (*Store, [32]byte) {
	t.Helper()
	s := openStore(t, t.TempDir(), Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(600_000, 71)}, nil)
	ident, err := identity.Generate()
	if err != nil {
		t.Fatal(err)
	}
	s.SetHaveIdentity(ident, func() []string { return []string{"/ip4/127.0.0.1/tcp/4001"} }, nil)
	return s, id
}

// F2: concurrent stale callers coalesce into one leader verify pass
// and all receive byte-identical envelopes.
func TestHaveConcurrentCoalesce(t *testing.T) {
	entered := make(chan struct{})
	releaseCh := make(chan struct{})
	var releaseOnce sync.Once
	release := func() { releaseOnce.Do(func() { close(releaseCh) }) }
	var enteredOnce sync.Once
	var passes atomic.Int32
	setHaveTestGlobals(t, time.Minute, func() {
		passes.Add(1)
		enteredOnce.Do(func() { close(entered) })
		<-releaseCh
	})
	t.Cleanup(release)

	s, id := haveStoreForTest(t)
	type result struct {
		env []byte
		ok  bool
	}
	const callers = 8
	results := make(chan result, callers)
	var wg sync.WaitGroup
	wg.Add(1)
	go func() {
		defer wg.Done()
		env, ok := s.HaveStatement(ctx, id[:])
		results <- result{env, ok}
	}()
	select {
	case <-entered:
	case <-time.After(2 * time.Second):
		t.Fatal("leader never reached verify hook")
	}
	started := make(chan struct{}, callers-1)
	for i := 1; i < callers; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			started <- struct{}{}
			env, ok := s.HaveStatement(ctx, id[:])
			results <- result{env, ok}
		}()
	}
	for i := 1; i < callers; i++ {
		<-started
	}
	time.Sleep(25 * time.Millisecond) // let followers reach the flight
	release()
	wg.Wait()
	close(results)

	if got := passes.Load(); got != 1 {
		t.Fatalf("verify passes = %d, want 1", got)
	}
	var first []byte
	n := 0
	for r := range results {
		n++
		if !r.ok || len(r.env) == 0 {
			t.Fatalf("caller %d failed: ok=%v len=%d", n, r.ok, len(r.env))
		}
		if first == nil {
			first = r.env
		} else if !bytes.Equal(first, r.env) {
			t.Fatalf("caller %d envelope differs from leader", n)
		}
	}
	if n != callers {
		t.Fatalf("got %d results, want %d", n, callers)
	}
}

// F2: completion time (not request start) is stamped, so a verify
// pass slower than haveVerifyInterval is not immediately stale.
func TestHaveCompletionStamp(t *testing.T) {
	var passes atomic.Int32
	setHaveTestGlobals(t, 200*time.Millisecond, func() {
		passes.Add(1)
		time.Sleep(450 * time.Millisecond)
	})
	s, id := haveStoreForTest(t)

	env1, ok := s.HaveStatement(ctx, id[:])
	if !ok || len(env1) == 0 {
		t.Fatal("first have statement not served")
	}
	if got := passes.Load(); got != 1 {
		t.Fatalf("first call verify passes = %d, want 1", got)
	}
	// The verify pass slept longer than haveVerifyInterval; with a
	// completion stamp the immediate next call must hit cache.
	env2, ok := s.HaveStatement(ctx, id[:])
	if !ok || len(env2) == 0 {
		t.Fatal("second have statement not served")
	}
	if got := passes.Load(); got != 1 {
		t.Fatalf("second call triggered %d verify passes, want cache hit (1)", got)
	}
	if !bytes.Equal(env1, env2) {
		t.Fatal("cached envelope differs from first")
	}
}

// F2: a follower cancelled while waiting returns promptly without
// disturbing the leader.
func TestHaveFollowerCancel(t *testing.T) {
	entered := make(chan struct{})
	releaseCh := make(chan struct{})
	var releaseOnce sync.Once
	release := func() { releaseOnce.Do(func() { close(releaseCh) }) }
	var enteredOnce sync.Once
	var passes atomic.Int32
	setHaveTestGlobals(t, time.Minute, func() {
		passes.Add(1)
		enteredOnce.Do(func() { close(entered) })
		<-releaseCh
	})
	t.Cleanup(release)

	s, id := haveStoreForTest(t)
	type result struct {
		env []byte
		ok  bool
	}
	leaderCh := make(chan result, 1)
	go func() {
		env, ok := s.HaveStatement(ctx, id[:])
		leaderCh <- result{env, ok}
	}()
	select {
	case <-entered:
	case <-time.After(2 * time.Second):
		t.Fatal("leader never reached verify hook")
	}

	fctx, cancel := context.WithCancel(ctx)
	defer cancel()
	started := make(chan struct{})
	followerCh := make(chan result, 1)
	go func() {
		close(started)
		env, ok := s.HaveStatement(fctx, id[:])
		followerCh <- result{env, ok}
	}()
	<-started
	time.Sleep(25 * time.Millisecond)
	cancel()
	select {
	case r := <-followerCh:
		if r.ok || r.env != nil {
			t.Fatalf("cancelled follower returned ok=%v len=%d", r.ok, len(r.env))
		}
	case <-time.After(2 * time.Second):
		t.Fatal("cancelled follower did not return while leader blocked")
	}

	release()
	select {
	case r := <-leaderCh:
		if !r.ok || len(r.env) == 0 {
			t.Fatal("leader disturbed by follower cancellation")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("leader did not finish after release")
	}
	if got := passes.Load(); got != 1 {
		t.Fatalf("verify passes = %d, want 1", got)
	}
}

// F3: ChunkResponseSize must upper-bound the real encoded response.
func TestChunkResponseSizeUpperBound(t *testing.T) {
	s := openStore(t, t.TempDir(), Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(5*merkle.LeafSize+1234, 73)}, nil)
	cases := []struct {
		start, count uint64
	}{
		{0, 1}, {0, 4}, {1, 4}, {2, 3}, {5, 1},
	}
	for _, tc := range cases {
		for _, wantProof := range []bool{false, true} {
			est, ok := s.ChunkResponseSize(id[:], 0, tc.start, tc.count, wantProof)
			if !ok {
				t.Fatalf("ChunkResponseSize refused valid chunk %+v proof=%v", tc, wantProof)
			}
			var leaves [][]byte
			var proofs [][][]byte
			for i := uint64(0); i < tc.count; i++ {
				leaf, proof, ok := s.Leaf(ctx, id[:], 0, tc.start+i)
				if !ok {
					t.Fatalf("Leaf(%d) not served", tc.start+i)
				}
				leaves = append(leaves, leaf)
				if wantProof {
					proofs = append(proofs, proof)
				} else {
					proofs = append(proofs, nil)
				}
			}
			encoded, err := transport.EncodeChunkResponse(transport.ChunkResponse{
				Status: transport.StatusOK, Leaves: leaves, Proofs: proofs,
			})
			if err != nil {
				t.Fatal(err)
			}
			if est < int64(len(encoded)) {
				t.Fatalf("estimate %d < encoded %d for start=%d count=%d proof=%v",
					est, len(encoded), tc.start, tc.count, wantProof)
			}
		}
	}
	// One-leaf file exercises depth-0 proofs.
	id1, _, _ := buildArtifact(t, s, [][]byte{[]byte("x")}, nil)
	est, ok := s.ChunkResponseSize(id1[:], 0, 0, 1, true)
	if !ok {
		t.Fatal("ChunkResponseSize refused one-leaf chunk")
	}
	leaf, proof, ok := s.Leaf(ctx, id1[:], 0, 0)
	if !ok {
		t.Fatal("one-leaf Leaf not served")
	}
	encoded, err := transport.EncodeChunkResponse(transport.ChunkResponse{
		Status: transport.StatusOK, Leaves: [][]byte{leaf}, Proofs: [][][]byte{proof},
	})
	if err != nil {
		t.Fatal(err)
	}
	if est < int64(len(encoded)) {
		t.Fatalf("one-leaf estimate %d < encoded %d", est, len(encoded))
	}
	// Unknown/invalid requests are unsized (must not reserve).
	unknown := bytes.Repeat([]byte{0xee}, 32)
	if _, ok := s.ChunkResponseSize(unknown, 0, 0, 1, true); ok {
		t.Fatal("unknown artifact sized")
	}
	for _, tc := range []struct{ fi, start, count uint64 }{
		{0, 6, 1}, {0, 5, 2}, {0, 0, 0}, {0, 0, 5}, {1, 0, 1},
	} {
		if _, ok := s.ChunkResponseSize(id[:], tc.fi, tc.start, tc.count, true); ok {
			t.Fatalf("invalid chunk %+v sized", tc)
		}
	}
}

// F3 (final): ChunkResponseSize returns ok=false unless every
// requested leaf is held in the bitmap, so an unheld range is
// answered NOT_HAVE before any bandwidth reservation or leaf read,
// even when the manifest range itself is valid and a held prefix
// precedes the gap.
func TestChunkResponseSizeRequiresEveryLeafHeld(t *testing.T) {
	s := openStore(t, t.TempDir(), Options{})
	// 6 leaves, leaf 2 never stored: a gap inside a valid range.
	id, _, _ := buildArtifact(t, s,
		[][]byte{pattern(5*merkle.LeafSize+1234, 87)},
		func(_, li int) bool { return li != 2 })
	if s.HeldLeaf(id[:], 0, 2) {
		t.Fatal("leaf 2 unexpectedly held")
	}
	for _, tc := range []struct {
		start, count uint64
		wantOK       bool
	}{
		{0, 2, true},  // fully held prefix
		{0, 3, false}, // held prefix, unheld last leaf
		{1, 2, false}, // unheld inside the range
		{2, 1, false}, // the gap alone
		{2, 4, false}, // gap first, held rest
		{3, 3, true},  // fully held suffix
		{5, 1, true},  // short final leaf, held
	} {
		for _, wantProof := range []bool{false, true} {
			size, ok := s.ChunkResponseSize(id[:], 0, tc.start, tc.count, wantProof)
			if ok != tc.wantOK {
				t.Fatalf("range start=%d count=%d proof=%v: ok=%v, want %v",
					tc.start, tc.count, wantProof, ok, tc.wantOK)
			}
			if ok && size <= 0 {
				t.Fatalf("range start=%d count=%d: size %d, want positive",
					tc.start, tc.count, size)
			}
			if !ok && size != 0 {
				t.Fatalf("range start=%d count=%d: size %d with ok=false, want 0",
					tc.start, tc.count, size)
			}
		}
	}
	// End to end through the handler with a cap so tight a held
	// chunk would shed BUSY on reservation: the unheld range still
	// answers NOT_HAVE (no reservation attempted, nothing charged),
	// while a held range sheds BUSY honestly.
	h := &transport.Handlers{Leaves: s, MaxServeBytesPerSec: 1}
	mkReq := func(start, count uint64) []byte {
		req, err := transport.EncodeChunkRequest(transport.ChunkRequest{
			ArtifactID: id[:], FileIndex: 0,
			LeafStart: start, LeafCount: count, WantProof: true,
		})
		if err != nil {
			t.Fatal(err)
		}
		return req
	}
	resp, err := transport.DecodeChunkResponse(h.HandleChunk(ctx, mkReq(0, 3)))
	if err != nil || resp.Status != transport.StatusNotHave {
		t.Fatalf("unheld range via handler: status %d err %v, want NOT_HAVE", resp.Status, err)
	}
	resp, err = transport.DecodeChunkResponse(h.HandleChunk(ctx, mkReq(3, 3)))
	if err != nil || resp.Status != transport.StatusBusy {
		t.Fatalf("held range via handler: status %d err %v, want BUSY (cap shed)", resp.Status, err)
	}
	// The NOT_HAVE above charged nothing: with the cap lifted the
	// held range serves, and the unheld range still refuses.
	h.MaxServeBytesPerSec = 0
	resp, err = transport.DecodeChunkResponse(h.HandleChunk(ctx, mkReq(0, 3)))
	if err != nil || resp.Status != transport.StatusNotHave {
		t.Fatalf("unheld range uncapped: status %d err %v, want NOT_HAVE", resp.Status, err)
	}
	resp, err = transport.DecodeChunkResponse(h.HandleChunk(ctx, mkReq(3, 3)))
	if err != nil || resp.Status != transport.StatusOK || len(resp.Leaves) != 3 {
		t.Fatalf("held range uncapped: status %d leaves %d err %v, want OK/3",
			resp.Status, len(resp.Leaves), err)
	}
}

func leafResultWithin(t *testing.T, s *Store, id [32]byte, timeout time.Duration) (ok bool) {
	t.Helper()
	type result struct {
		leaf  []byte
		proof [][]byte
		ok    bool
	}
	ch := make(chan result, 1)
	go func() {
		leaf, proof, ok := s.Leaf(ctx, id[:], 0, 0)
		ch <- result{leaf, proof, ok}
	}()
	select {
	case r := <-ch:
		if r.ok || r.leaf != nil || r.proof != nil {
			t.Fatalf("FIFO-backed leaf served: ok=%v leaf=%d", r.ok, len(r.leaf))
		}
		return r.ok
	case <-time.After(timeout):
		t.Fatal("Leaf blocked on FIFO")
		return false
	}
}

// F6: a planted FIFO at a held leaf path must not block Leaf.
func TestFIFOLeafDoesNotBlockServe(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(300_000, 79)}, nil)
	p := leafPath(dir, id, 0, 0)
	if err := os.Remove(p); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(p, 0o600); err != nil {
		t.Fatal(err)
	}
	leafResultWithin(t, s, id, 2*time.Second)
	if s.HeldLeaf(id[:], 0, 0) {
		t.Fatal("FIFO leaf still claimed held")
	}
}

// F6: a planted FIFO at a proof path must not block Leaf.
func TestFIFOProofDoesNotBlockServe(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(300_000, 81)}, nil)
	leavesDir := filepath.Dir(leafPath(dir, id, 0, 0))
	pp := filepath.Join(leavesDir, "0.proof")
	if err := os.Remove(pp); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(pp, 0o600); err != nil {
		t.Fatal(err)
	}
	leafResultWithin(t, s, id, 2*time.Second)
}

// F6: a planted FIFO at hashes.bin must not block appendHash.
func TestFIFOHashesDoesNotBlockAppendHash(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(300_000, 83)}, nil)
	hashesPath := filepath.Join(filepath.Dir(filepath.Dir(leafPath(dir, id, 0, 0))), "hashes.bin")
	if err := os.Remove(hashesPath); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(hashesPath, 0o600); err != nil {
		t.Fatal(err)
	}
	ch := make(chan error, 1)
	go func() {
		ch <- s.appendHash(hashesPath, 1, bytes.Repeat([]byte{1}, 32))
	}()
	select {
	case err := <-ch:
		if err == nil {
			t.Fatal("appendHash wrote to FIFO hashes.bin")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("appendHash blocked on FIFO hashes.bin")
	}
}

// F6: readRegular's O_NONBLOCK guard rejects a FIFO promptly.
func TestFIFOReadRegularDoesNotBlock(t *testing.T) {
	p := filepath.Join(t.TempDir(), "fifo")
	if err := syscall.Mkfifo(p, 0o600); err != nil {
		t.Fatal(err)
	}
	ch := make(chan error, 1)
	go func() {
		_, err := readRegular(p, 1024)
		ch <- err
	}()
	select {
	case err := <-ch:
		if err == nil {
			t.Fatal("readRegular read a FIFO")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("readRegular blocked on FIFO")
	}
}

// F6: quarantine must not create directories over quota; the corrupt
// item stays in place unserved with usage unchanged.
func TestQuarantineRespectsQuota(t *testing.T) {
	dir := t.TempDir()
	s := openStore(t, dir, Options{})
	id, _, _ := buildArtifact(t, s, [][]byte{pattern(300_000, 85)}, nil)
	p := leafPath(dir, id, 0, 0)
	data, err := os.ReadFile(p)
	if err != nil {
		t.Fatal(err)
	}
	data[0] ^= 0xff
	if err := os.WriteFile(p, data, 0o600); err != nil {
		t.Fatal(err)
	}

	before := s.UsageBytes()
	s.mu.Lock()
	s.quota = s.usage
	s.mu.Unlock()
	qdir := filepath.Join(dir, hex.EncodeToString(id[:]), "quarantine")
	if lexists(qdir) {
		t.Fatal("quarantine dir exists before trigger")
	}
	if _, _, ok := s.Leaf(ctx, id[:], 0, 0); ok {
		t.Fatal("corrupt leaf served")
	}
	if lexists(qdir) {
		t.Fatal("quarantine dir created over quota")
	}
	if got := s.UsageBytes(); got != before {
		t.Fatalf("usage changed on over-quota quarantine: %d -> %d", before, got)
	}
	if s.HeldLeaf(id[:], 0, 0) {
		t.Fatal("corrupt leaf still claimed held")
	}
	if !lexists(p) {
		t.Fatal("quarantine moved evidence despite quota refusal")
	}
}
