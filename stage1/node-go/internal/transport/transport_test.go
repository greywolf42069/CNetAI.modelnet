package transport

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"testing"

	"modelnet/node-go/internal/merkle"
)

// Codecs pinned against transport.py vectors (artifact=0xab*32).
func TestCodecVectors(t *testing.T) {
	artifact := bytes.Repeat([]byte{0xab}, 32)
	req, err := EncodeChunkRequest(ChunkRequest{artifact, 2, 5, 4, true})
	if err != nil {
		t.Fatal(err)
	}
	want := "855820abababababababababababababababababababababababababababababababab02050401"
	if hex.EncodeToString(req) != want {
		t.Fatalf("chunk request = %x, want %s", req, want)
	}
	dec, err := DecodeChunkRequest(req)
	if err != nil || dec.FileIndex != 2 || dec.LeafStart != 5 || dec.LeafCount != 4 || !dec.WantProof {
		t.Fatalf("round trip: %+v %v", dec, err)
	}
	mreq, _ := EncodeManifestRequest(artifact)
	if hex.EncodeToString(mreq) != "815820abababababababababababababababababababababababababababababababab" {
		t.Fatalf("manifest request = %x", mreq)
	}
	if _, err := EncodeChunkRequest(ChunkRequest{artifact, 0, 0, 5, true}); err == nil {
		t.Fatal("leafCount 5 accepted (cap is 4)")
	}
	if _, err := DecodeChunkRequest([]byte{0x85, 0x01}); err == nil {
		t.Fatal("malformed chunk request accepted")
	}
}

func TestManifestHashIsTruth(t *testing.T) {
	body := []byte("manifest-bytes")
	artifact := sha256.Sum256(body)
	resp, _ := EncodeManifestResponse(StatusOK, body)
	if _, got, err := DecodeManifestResponse(resp, artifact[:]); err != nil || !bytes.Equal(got, body) {
		t.Fatalf("valid manifest refused: %v", err)
	}
	other := sha256.Sum256([]byte("other"))
	if _, _, err := DecodeManifestResponse(resp, other[:]); err == nil {
		t.Fatal("manifest not hashing to artifactId accepted")
	}
}

// twoLeafTree: root over leaves "aaa","bbb"; proof for leaf 0 is
// [leafHash("bbb")], for leaf 1 is [leafHash("aaa")].
func twoLeafTree() (root []byte, leaves [][]byte, proofs [][][]byte) {
	leaves = [][]byte{[]byte("aaa"), []byte("bbb")}
	root = merkle.NodeHash(merkle.LeafHash(leaves[0]), merkle.LeafHash(leaves[1]))
	proofs = [][][]byte{{merkle.LeafHash(leaves[1])}, {merkle.LeafHash(leaves[0])}}
	return
}

type recordingStore struct{ stored int }

func (s *recordingStore) StoreVerifiedLeaf(context.Context, []byte, uint64, uint64, []byte, [][]byte) error {
	s.stored++
	return nil
}

func TestVerifyBeforeStore(t *testing.T) {
	root, leaves, proofs := twoLeafTree()
	store := &recordingStore{}
	artifact := bytes.Repeat([]byte{0xab}, 32)
	if err := AdmitChunk(context.Background(), store, nil, artifact, root, 2, 0, 0, leaves[0], proofs[0]); err != nil {
		t.Fatalf("valid leaf refused: %v", err)
	}
	if store.stored != 1 {
		t.Fatal("valid leaf not stored")
	}
	// Poisoned leaf: right proof shape, wrong bytes. Must not store.
	if err := AdmitChunk(context.Background(), store, nil, artifact, root, 2, 0, 0, []byte("evil"), proofs[0]); err == nil {
		t.Fatal("poisoned leaf admitted")
	}
	// Right bytes, wrong index.
	if err := AdmitChunk(context.Background(), store, nil, artifact, root, 2, 0, 1, leaves[0], proofs[0]); err == nil {
		t.Fatal("leaf admitted at wrong index")
	}
	if store.stored != 1 {
		t.Fatalf("store touched by unverified bytes: %d", store.stored)
	}
}

type fakeSource struct {
	root   []byte
	leaves [][]byte
	proofs [][][]byte
}

func (f fakeSource) Leaf(_ context.Context, _ []byte, _, leafIndex uint64) ([]byte, [][]byte, bool) {
	if leafIndex >= uint64(len(f.leaves)) {
		return nil, nil, false
	}
	return f.leaves[leafIndex], f.proofs[leafIndex], true
}
func (f fakeSource) Manifest(context.Context, []byte) ([]byte, bool)      { return nil, false }
func (f fakeSource) HaveStatement(context.Context, []byte) ([]byte, bool) { return nil, false }

func TestHandlers(t *testing.T) {
	root, leaves, proofs := twoLeafTree()
	_ = root
	src := fakeSource{root, leaves, proofs}
	h := &Handlers{Leaves: src, Manifests: src, Have: src}
	artifact := bytes.Repeat([]byte{0xab}, 32)

	req, _ := EncodeChunkRequest(ChunkRequest{artifact, 0, 0, 2, true})
	resp, err := DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if err != nil || resp.Status != StatusOK || len(resp.Leaves) != 2 {
		t.Fatalf("chunk serve: %+v %v", resp, err)
	}
	// Beyond held range: honest NOT_HAVE, all-or-nothing.
	req, _ = EncodeChunkRequest(ChunkRequest{artifact, 0, 1, 2, true})
	resp, _ = DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if resp.Status != StatusNotHave {
		t.Fatalf("want NOT_HAVE, got %d", resp.Status)
	}
	// Garbage on the wire: BAD_REQUEST, no panic.
	resp, _ = DecodeChunkResponse(h.HandleChunk(context.Background(), []byte{0xff, 0xff}))
	if resp.Status != StatusBadRequest {
		t.Fatalf("want BAD_REQUEST, got %d", resp.Status)
	}
	// BUSY shedding at capacity (mandatory: <=0 means default, so
	// hold the single slot explicitly).
	h.MaxInFlight = 1
	release, ok := h.acquire("")
	if !ok {
		t.Fatal("acquire failed")
	}
	defer release()
	req, _ = EncodeChunkRequest(ChunkRequest{artifact, 0, 0, 1, true})
	resp, _ = DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if resp.Status != StatusBusy {
		t.Fatalf("want BUSY, got %d", resp.Status)
	}
}
