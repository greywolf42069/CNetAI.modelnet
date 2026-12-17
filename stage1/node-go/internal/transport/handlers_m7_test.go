package transport

import (
	"bytes"
	"context"
	"crypto/sha256"
	"math"
	"sync"
	"testing"
	"time"

	"modelnet/node-go/internal/cbordet"
	"modelnet/node-go/internal/merkle"
	"modelnet/node-go/internal/statement"
)

// M7: HandleChunk overflow — LeafStart=2^64-1, LeafCount=4 must be
// BAD_REQUEST, never wrap to indices [2^64-1,0,1,2].
func TestHandleChunkOverflow(t *testing.T) {
	artifact := bytes.Repeat([]byte{0xab}, 32)
	var called []uint64
	src := &recordingSource{leafFn: func(i uint64) ([]byte, [][]byte, bool) {
		called = append(called, i)
		return []byte("x"), nil, true
	}}
	h := &Handlers{Leaves: src, Manifests: src, Have: src}
	// Craft raw CBOR bypassing EncodeChunkRequest validation.
	raw, err := cbordet.Encode([]any{artifact, uint64(0), uint64(math.MaxUint64), uint64(4), uint64(1)})
	if err != nil {
		t.Fatal(err)
	}
	resp, err := DecodeChunkResponse(h.HandleChunk(context.Background(), raw))
	if err != nil || resp.Status != StatusBadRequest {
		t.Fatalf("overflow request: status %d err %v, want BAD_REQUEST", resp.Status, err)
	}
	if len(called) != 0 {
		t.Fatalf("source called with wrapped indices %v", called)
	}
	if _, err := EncodeChunkRequest(ChunkRequest{artifact, 0, math.MaxUint64, 4, true}); err == nil {
		t.Fatal("EncodeChunkRequest accepted overflow range")
	}
	if _, err := EncodeChunkRequest(ChunkRequest{artifact, statement.MaxFilesPerArtifact, 0, 1, true}); err == nil {
		t.Fatal("EncodeChunkRequest accepted out-of-bounds fileIndex")
	}
	if _, err := EncodeChunkRequest(ChunkRequest{artifact, 0, statement.MaxLeavesPerFile - 1, 2, true}); err == nil {
		t.Fatal("EncodeChunkRequest accepted leaf range past max leaves")
	}
}

// M7: short artifactId is an error, never a panic.
func TestShortArtifactIDNoPanic(t *testing.T) {
	store := &recordingManifestStore{}
	if err := AdmitManifest(context.Background(), store, []byte{1, 2, 3}, []byte("x")); err == nil {
		t.Fatal("AdmitManifest short artifactId accepted")
	}
	resp, _ := EncodeManifestResponse(StatusOK, []byte("x"))
	if _, _, err := DecodeManifestResponse(resp, []byte{1}); err == nil {
		t.Fatal("DecodeManifestResponse short artifactId accepted")
	}
	if _, _, err := DecodeManifestResponse(resp, nil); err == nil {
		t.Fatal("DecodeManifestResponse nil artifactId accepted")
	}
}

type recordingManifestStore struct{ stored int }

func (s *recordingManifestStore) StoreVerifiedManifest(context.Context, []byte, []byte) error {
	s.stored++
	return nil
}

type recordingSource struct {
	leafFn     func(uint64) ([]byte, [][]byte, bool)
	manifest   []byte
	envelope   []byte
	blockCh    chan struct{} // if set, Leaf blocks until closed/ctx done
	enteredCh  chan struct{}
	enteredOne sync.Once
}

func (s *recordingSource) Leaf(ctx context.Context, _ []byte, _, i uint64) ([]byte, [][]byte, bool) {
	if s.enteredCh != nil {
		s.enteredOne.Do(func() { close(s.enteredCh) })
	}
	if s.blockCh != nil {
		select {
		case <-s.blockCh:
		case <-ctx.Done():
			return nil, nil, false
		}
	}
	if s.leafFn != nil {
		return s.leafFn(i)
	}
	return []byte("leaf"), nil, true
}
func (s *recordingSource) Manifest(context.Context, []byte) ([]byte, bool) {
	return s.manifest, s.manifest != nil
}
func (s *recordingSource) HaveStatement(context.Context, []byte) ([]byte, bool) {
	return s.envelope, s.envelope != nil
}

type fakeStream struct {
	peer  string
	proto string
	req   []byte
	resp  []byte
}

func (f *fakeStream) RemotePeer() string              { return f.peer }
func (f *fakeStream) Protocol() string                { return f.proto }
func (f *fakeStream) ReadRequest(int) ([]byte, error) { return f.req, nil }
func (f *fakeStream) WriteResponse(b []byte) error    { f.resp = b; return nil }

// M7: BUSY is per-peer, applies to all protocols, and defaults are
// mandatory (zero value != unlimited).
func TestBusyPerPeerAllProtocolsMandatoryDefault(t *testing.T) {
	h := &Handlers{}
	if g, p := h.limits(); g != DefaultMaxInFlight || p != DefaultMaxInFlightPerPeer {
		t.Fatalf("zero-value limits = %d/%d, want defaults %d/%d", g, p, DefaultMaxInFlight, DefaultMaxInFlightPerPeer)
	}
	h.MaxInFlight = -5
	h.MaxInFlightPerPeer = -1
	if g, p := h.limits(); g != DefaultMaxInFlight || p != DefaultMaxInFlightPerPeer {
		t.Fatal("negative limits must select defaults, not unlimited")
	}

	artifact := bytes.Repeat([]byte{0xab}, 32)
	manifest := []byte("m")
	_ = manifest
	src := &recordingSource{
		blockCh:   make(chan struct{}),
		enteredCh: make(chan struct{}),
	}
	h = &Handlers{Leaves: src, Manifests: src, Have: src, MaxInFlight: 64, MaxInFlightPerPeer: 1}
	chunkReq, _ := EncodeChunkRequest(ChunkRequest{artifact, 0, 0, 1, false})
	manReq, _ := EncodeManifestRequest(artifact)

	// Peer A occupies its single slot with a blocking chunk serve.
	done := make(chan struct{})
	go func() {
		defer close(done)
		fs := &fakeStream{peer: "peerA", proto: ProtoChunk, req: chunkReq}
		_ = h.ServeStream(context.Background(), fs)
	}()
	<-src.enteredCh

	// Same peer, chunk again: BUSY.
	fs := &fakeStream{peer: "peerA", proto: ProtoChunk, req: chunkReq}
	if err := h.ServeStream(context.Background(), fs); err != nil {
		t.Fatal(err)
	}
	resp, _ := DecodeChunkResponse(fs.resp)
	if resp.Status != StatusBusy {
		t.Fatalf("second chunk from same peer: status %d, want BUSY", resp.Status)
	}
	// Same peer, manifest: also BUSY (all protocols share the cap).
	fs = &fakeStream{peer: "peerA", proto: ProtoManifest, req: manReq}
	if err := h.ServeStream(context.Background(), fs); err != nil {
		t.Fatal(err)
	}
	status, _, err := DecodeManifestResponse(fs.resp, artifact)
	if err != nil || status != StatusBusy {
		t.Fatalf("manifest from saturated peer: status %d err %v, want BUSY", status, err)
	}
	// Same peer, have: BUSY too.
	fs = &fakeStream{peer: "peerA", proto: ProtoHave, req: manReq}
	if err := h.ServeStream(context.Background(), fs); err != nil {
		t.Fatal(err)
	}
	status, _, err = DecodeHaveResponse(fs.resp)
	if err != nil || status != StatusBusy {
		t.Fatalf("have from saturated peer: status %d err %v, want BUSY", status, err)
	}
	// Different peer is not starved by peer A.
	src2 := &recordingSource{manifest: nil}
	h.Manifests = src2
	fs = &fakeStream{peer: "peerB", proto: ProtoManifest, req: manReq}
	if err := h.ServeStream(context.Background(), fs); err != nil {
		t.Fatal(err)
	}
	status, _, _ = DecodeManifestResponse(fs.resp, artifact)
	if status == StatusBusy {
		t.Fatal("peer B shed because peer A saturated (global-only BUSY)")
	}
	close(src.blockCh)
	<-done
	if got := h.InFlight(); got != 0 {
		t.Fatalf("inFlight %d after completion, want 0 (slot leak)", got)
	}
}

// M7: handler responses are size-checked against the source.
func TestHandlerSourceSizeChecks(t *testing.T) {
	artifact := bytes.Repeat([]byte{0xab}, 32)
	ctx := context.Background()

	// Oversized leaf -> NOT_HAVE, never served.
	src := &recordingSource{leafFn: func(uint64) ([]byte, [][]byte, bool) {
		return make([]byte, merkle.LeafSize+1), nil, true
	}}
	h := &Handlers{Leaves: src, Manifests: src, Have: src}
	req, _ := EncodeChunkRequest(ChunkRequest{artifact, 0, 0, 1, false})
	resp, _ := DecodeChunkResponse(h.HandleChunk(ctx, req))
	if resp.Status != StatusNotHave {
		t.Fatalf("oversized leaf: status %d, want NOT_HAVE", resp.Status)
	}
	// Oversized proof -> NOT_HAVE.
	src.leafFn = func(uint64) ([]byte, [][]byte, bool) {
		proof := make([][]byte, MaxProofHashes+1)
		for i := range proof {
			proof[i] = make([]byte, 32)
		}
		return []byte("leaf"), proof, true
	}
	req, _ = EncodeChunkRequest(ChunkRequest{artifact, 0, 0, 1, true})
	resp, _ = DecodeChunkResponse(h.HandleChunk(ctx, req))
	if resp.Status != StatusNotHave {
		t.Fatalf("oversized proof: status %d, want NOT_HAVE", resp.Status)
	}
	// Oversized manifest from source -> NOT_HAVE.
	src.manifest = make([]byte, MaxManifestBytes+1)
	mreq, _ := EncodeManifestRequest(artifact)
	status, _, err := DecodeManifestResponse(h.HandleManifest(ctx, mreq), artifact)
	if err != nil || status != StatusNotHave {
		t.Fatalf("oversized manifest: status %d err %v, want NOT_HAVE", status, err)
	}
	// Wrong-hash manifest from source -> NOT_HAVE.
	src.manifest = []byte("not the manifest")
	status, _, _ = DecodeManifestResponse(h.HandleManifest(ctx, mreq), artifact)
	if status != StatusNotHave {
		t.Fatalf("wrong-hash manifest: status %d, want NOT_HAVE", status)
	}
	// Garbage have envelope -> NOT_HAVE.
	src.envelope = []byte("garbage-envelope")
	status, _, _ = DecodeHaveResponse(h.HandleHave(ctx, mreq))
	if status != StatusNotHave {
		t.Fatalf("garbage have: status %d, want NOT_HAVE", status)
	}
}

// M7: manifest format bound on decode (1 MiB), not 16 MiB.
func TestManifestFormatBound(t *testing.T) {
	body := make([]byte, MaxManifestBytes+1)
	artifact := sha256.Sum256(body)
	// Encode refuses oversized.
	if _, err := EncodeManifestResponse(StatusOK, body); err == nil {
		t.Fatal("EncodeManifestResponse accepted >1MiB manifest")
	}
	// Craft raw response bypassing encode; decode must refuse even
	// though the hash matches.
	raw, err := cbordet.Encode([]any{uint64(StatusOK), body})
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := DecodeManifestResponse(raw, artifact[:]); err == nil {
		t.Fatal("DecodeManifestResponse accepted >1MiB manifest")
	}
	// Exactly at bound with matching hash is fine.
	body = make([]byte, MaxManifestBytes)
	artifact = sha256.Sum256(body)
	raw, _ = EncodeManifestResponse(StatusOK, body)
	if _, got, err := DecodeManifestResponse(raw, artifact[:]); err != nil || len(got) != MaxManifestBytes {
		t.Fatalf("at-bound manifest refused: %v", err)
	}
	_ = time.Now
}
