package transport

// Bandwidth cap: -max-serve-bytes-per-sec token bucket on chunk
// serving (PROVIDER_RISK.md operator hygiene). 0 = unlimited.

import (
	"bytes"
	"context"
	"testing"
	"time"
)

func chunkReq(t *testing.T) []byte {
	t.Helper()
	req, err := EncodeChunkRequest(ChunkRequest{
		ArtifactID: bytes.Repeat([]byte{0xab}, 32),
		FileIndex:  0, LeafStart: 0, LeafCount: 1, WantProof: false,
	})
	if err != nil {
		t.Fatal(err)
	}
	return req
}

// With a fake clock, the first response spends the one-second
// burst, the second waits out its token debt, and refills over
// time restore the burst. Sustained rate holds.
func TestServeBandwidthTokenBucket(t *testing.T) {
	leaf := bytes.Repeat([]byte{7}, 600)
	src := &recordingSource{leafFn: func(uint64) ([]byte, [][]byte, bool) {
		return leaf, nil, true
	}}
	now := time.Unix(1700000000, 0)
	var waits []time.Duration
	h := &Handlers{
		Leaves: src, Manifests: src, Have: src,
		MaxServeBytesPerSec: 1000,
		nowFn:               func() time.Time { return now },
		sleepFn: func(_ context.Context, d time.Duration) error {
			waits = append(waits, d)
			now = now.Add(d) // sleeping advances the fake clock
			return nil
		},
	}
	req := chunkReq(t)
	// Response is ~610 bytes: first fits the 1000-byte burst.
	resp, err := DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if err != nil || resp.Status != StatusOK {
		t.Fatalf("first chunk: status %d err %v", resp.Status, err)
	}
	if len(waits) != 0 {
		t.Fatalf("first chunk throttled inside burst: %v", waits)
	}
	// Second exceeds remaining ~390 tokens: must wait ~0.22s.
	resp, err = DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if err != nil || resp.Status != StatusOK {
		t.Fatalf("second chunk: status %d err %v", resp.Status, err)
	}
	if len(waits) != 1 || waits[0] < 150*time.Millisecond || waits[0] > 350*time.Millisecond {
		t.Fatalf("second chunk wait %v, want ~0.22s token debt", waits)
	}
	// After 10 idle seconds the burst has refilled (capped at 1s).
	now = now.Add(10 * time.Second)
	waits = nil
	if _, err := DecodeChunkResponse(h.HandleChunk(context.Background(), req)); err != nil {
		t.Fatal(err)
	}
	if len(waits) != 0 {
		t.Fatalf("chunk throttled after refill: %v", waits)
	}
}

// 0 = unlimited (documented default): no waiting, ever.
func TestServeBandwidthUnlimitedByDefault(t *testing.T) {
	leaf := bytes.Repeat([]byte{7}, 600)
	src := &recordingSource{leafFn: func(uint64) ([]byte, [][]byte, bool) {
		return leaf, nil, true
	}}
	h := &Handlers{Leaves: src, Manifests: src, Have: src} // cap 0
	h.sleepFn = func(context.Context, time.Duration) error {
		t.Fatal("unlimited serving slept")
		return nil
	}
	for i := 0; i < 20; i++ {
		resp, err := DecodeChunkResponse(h.HandleChunk(context.Background(), chunkReq(t)))
		if err != nil || resp.Status != StatusOK {
			t.Fatalf("chunk %d: status %d err %v", i, resp.Status, err)
		}
	}
}

// A wait interrupted by ctx sheds as BUSY instead of sending late.
func TestServeBandwidthContextCancelShedsBusy(t *testing.T) {
	leaf := bytes.Repeat([]byte{7}, 600)
	src := &recordingSource{leafFn: func(uint64) ([]byte, [][]byte, bool) {
		return leaf, nil, true
	}}
	h := &Handlers{
		Leaves: src, Manifests: src, Have: src,
		MaxServeBytesPerSec: 100, // response >> burst: deep debt
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	start := time.Now()
	resp, err := DecodeChunkResponse(h.HandleChunk(ctx, chunkReq(t)))
	if err != nil || resp.Status != StatusBusy {
		t.Fatalf("cancelled throttle: status %d err %v, want BUSY", resp.Status, err)
	}
	if time.Since(start) > 2*time.Second {
		t.Fatal("throttle ignored ctx cancellation")
	}
}
