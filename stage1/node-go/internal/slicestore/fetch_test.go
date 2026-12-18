package slicestore

import (
	"context"
	"testing"

	"modelnet/node-go/internal/transport"
)

// storeFetcher serves FetchArtifact from a source Store, optionally
// lying (corrupt leaf / wrong manifest / NOT_HAVE).
type storeFetcher struct {
	src           *Store
	corruptLeaf   bool
	wrongManifest bool
	notHave       bool
	chunkCalls    int
}

func (f *storeFetcher) FetchManifest(_ context.Context, _ string, id []byte) (transport.Status, []byte, error) {
	if f.notHave {
		return transport.StatusNotHave, nil, nil
	}
	body, ok := f.src.Manifest(ctx, id)
	if !ok {
		return transport.StatusNotHave, nil, nil
	}
	if f.wrongManifest {
		body = append([]byte(nil), body...)
		body[0] ^= 1
	}
	return transport.StatusOK, body, nil
}

func (f *storeFetcher) FetchChunk(_ context.Context, _ string, req transport.ChunkRequest) (transport.ChunkResponse, error) {
	f.chunkCalls++
	resp := transport.ChunkResponse{Status: transport.StatusOK}
	for i := uint64(0); i < req.LeafCount; i++ {
		leaf, proof, ok := f.src.Leaf(ctx, req.ArtifactID, req.FileIndex, req.LeafStart+i)
		if !ok {
			return transport.ChunkResponse{Status: transport.StatusNotHave}, nil
		}
		if f.corruptLeaf {
			leaf = append([]byte(nil), leaf...)
			leaf[0] ^= 1
		}
		resp.Leaves = append(resp.Leaves, leaf)
		resp.Proofs = append(resp.Proofs, proof)
	}
	return resp, nil
}

func TestFetchArtifactAndResume(t *testing.T) {
	src := openStore(t, t.TempDir(), Options{})
	id, _, _ := buildArtifact(t, src, [][]byte{pattern(900_000, 37), []byte("tiny")}, nil)

	dstDir := t.TempDir()
	dst := openStore(t, dstDir, Options{})
	f := &storeFetcher{src: src}
	res, err := FetchArtifact(ctx, dst, f, "peer", id[:], FetchOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if res.LeavesFetched != 5 || res.Files != 2 || !dst.IsComplete(id[:]) {
		t.Fatalf("result %+v complete=%v", res, dst.IsComplete(id[:]))
	}
	// Resume: everything held, no chunk requests.
	calls := f.chunkCalls
	res, err = FetchArtifact(ctx, dst, f, "peer", id[:], FetchOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if res.LeavesFetched != 0 || res.LeavesSkipped != 5 || f.chunkCalls != calls {
		t.Fatalf("resume result %+v calls %d->%d", res, calls, f.chunkCalls)
	}
	// Restart dst: fetched artifact survives.
	dst2 := openStore(t, dstDir, Options{})
	if !dst2.IsComplete(id[:]) {
		t.Fatal("fetched artifact incomplete after restart")
	}
}

func TestFetchRejectsLyingPeer(t *testing.T) {
	src := openStore(t, t.TempDir(), Options{})
	id, _, _ := buildArtifact(t, src, [][]byte{pattern(300_000, 41)}, nil)

	dst := openStore(t, t.TempDir(), Options{})
	if _, err := FetchArtifact(ctx, dst, &storeFetcher{src: src, corruptLeaf: true},
		"peer", id[:], FetchOptions{}); err == nil {
		t.Fatal("corrupt leaf fetch succeeded")
	}
	if held, _, _ := dst.HeldCounts(id[:]); held != 0 {
		t.Fatal("corrupt leaf stored")
	}
	dst2 := openStore(t, t.TempDir(), Options{})
	if _, err := FetchArtifact(ctx, dst2, &storeFetcher{src: src, wrongManifest: true},
		"peer", id[:], FetchOptions{}); err == nil {
		t.Fatal("wrong-hash manifest fetch succeeded")
	}
	if dst2.HasArtifact(id[:]) {
		t.Fatal("wrong-hash manifest admitted")
	}
	dst3 := openStore(t, t.TempDir(), Options{})
	if _, err := FetchArtifact(ctx, dst3, &storeFetcher{src: src, notHave: true},
		"peer", id[:], FetchOptions{}); err == nil {
		t.Fatal("NOT_HAVE fetch succeeded")
	}
	// Size cap refused before admission materializes anything.
	dst4 := openStore(t, t.TempDir(), Options{})
	if _, err := FetchArtifact(ctx, dst4, &storeFetcher{src: src},
		"peer", id[:], FetchOptions{MaxBytes: 1000}); err == nil {
		t.Fatal("over-cap fetch succeeded")
	}
	if held, _, _ := dst4.HeldCounts(id[:]); held != 0 {
		t.Fatal("over-cap fetch stored leaves")
	}
}
