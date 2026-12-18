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

type sizingSource struct {
	*recordingSource
	sizeFn func(artifactID []byte, fileIndex, leafStart, leafCount uint64, wantProof bool) (int64, bool)
}

func (s *sizingSource) ChunkResponseSize(artifactID []byte, fileIndex, leafStart, leafCount uint64, wantProof bool) (int64, bool) {
	if s.sizeFn == nil {
		return 0, false
	}
	return s.sizeFn(artifactID, fileIndex, leafStart, leafCount, wantProof)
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

// F3: a reservation whose wait fails is refunded, so the next
// request's wait is as if the cancelled reservation never happened.
func TestServeBandwidthCancelRefundsReservation(t *testing.T) {
	leaf := bytes.Repeat([]byte{7}, 600)
	src := &recordingSource{leafFn: func(uint64) ([]byte, [][]byte, bool) {
		return leaf, nil, true
	}}
	now := time.Unix(1700000000, 0)
	var waits []time.Duration
	failNext := false
	h := &Handlers{
		Leaves: src, Manifests: src, Have: src,
		MaxServeBytesPerSec: 1000,
		nowFn:               func() time.Time { return now },
		sleepFn: func(_ context.Context, d time.Duration) error {
			waits = append(waits, d)
			if failNext {
				failNext = false
				return context.Canceled
			}
			now = now.Add(d)
			return nil
		},
	}
	req := chunkReq(t)
	resp, err := DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if err != nil || resp.Status != StatusOK {
		t.Fatalf("drain chunk: status %d err %v", resp.Status, err)
	}
	failNext = true
	resp, err = DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if err != nil || resp.Status != StatusBusy {
		t.Fatalf("cancelled reservation: status %d err %v, want BUSY", resp.Status, err)
	}
	if len(waits) != 1 {
		t.Fatalf("cancelled reservation waits = %v, want one wait", waits)
	}
	cancelledWait := waits[0]
	resp, err = DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if err != nil || resp.Status != StatusOK {
		t.Fatalf("next chunk: status %d err %v", resp.Status, err)
	}
	if len(waits) != 2 {
		t.Fatalf("next chunk waits = %v, want throttled as if cancel never happened", waits)
	}
	if diff := waits[1] - cancelledWait; diff < -20*time.Millisecond || diff > 20*time.Millisecond {
		t.Fatalf("post-cancel wait %v != pre-cancel wait %v (reservation not refunded)", waits[1], cancelledWait)
	}
}

// F3: a wait beyond maxServeWait sheds BUSY immediately without
// sleeping or reading leaves, and refunds the reservation.
func TestServeBandwidthMaxWaitShedsImmediately(t *testing.T) {
	leaf := []byte{7}
	leafCalls := 0
	src := &recordingSource{leafFn: func(uint64) ([]byte, [][]byte, bool) {
		leafCalls++
		return leaf, nil, true
	}}
	sized := &sizingSource{recordingSource: src}
	sized.sizeFn = func([]byte, uint64, uint64, uint64, bool) (int64, bool) {
		return 1 << 30, true
	}
	slept := 0
	h := &Handlers{
		Leaves: sized, Manifests: src, Have: src,
		MaxServeBytesPerSec: 100,
		nowFn:               func() time.Time { return time.Unix(1700000000, 0) },
		sleepFn: func(context.Context, time.Duration) error {
			slept++
			return nil
		},
	}
	req := chunkReq(t)
	resp, err := DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if err != nil || resp.Status != StatusBusy {
		t.Fatalf("over-cap wait: status %d err %v, want BUSY", resp.Status, err)
	}
	if slept != 0 {
		t.Fatalf("over-cap wait slept %d times, want immediate shed", slept)
	}
	if leafCalls != 0 {
		t.Fatalf("leaf source called %d times for a shed request", leafCalls)
	}
	// Refund restored the burst: a small response now fits without wait.
	sized.sizeFn = func([]byte, uint64, uint64, uint64, bool) (int64, bool) {
		return 16, true
	}
	resp, err = DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if err != nil || resp.Status != StatusOK {
		t.Fatalf("small chunk after shed: status %d err %v", resp.Status, err)
	}
	if slept != 0 {
		t.Fatalf("small chunk after shed slept %d times", slept)
	}
	if leafCalls != 1 {
		t.Fatalf("leaf calls = %d, want 1", leafCalls)
	}
}

// F3: a ChunkSizer source is throttled before Leaf is called, and a
// NOT_HAVE result (leaf held at sizing time, unreadable at read
// time) refunds the whole reservation.
func TestServeBandwidthReserveBeforeReadNotHaveRefunds(t *testing.T) {
	now := time.Unix(1700000000, 0)
	var events []string
	var leafOK bool
	leaf := bytes.Repeat([]byte{7}, 600)
	src := &recordingSource{leafFn: func(uint64) ([]byte, [][]byte, bool) {
		events = append(events, "leaf")
		if !leafOK {
			return nil, nil, false
		}
		return leaf, nil, true
	}}
	sized := &sizingSource{
		recordingSource: src,
		sizeFn: func([]byte, uint64, uint64, uint64, bool) (int64, bool) {
			return 1500, true
		},
	}
	var waits []time.Duration
	h := &Handlers{
		Leaves: sized, Manifests: src, Have: src,
		MaxServeBytesPerSec: 1000,
		nowFn:               func() time.Time { return now },
		sleepFn: func(_ context.Context, d time.Duration) error {
			events = append(events, "sleep")
			waits = append(waits, d)
			now = now.Add(d)
			return nil
		},
	}
	req := chunkReq(t)
	resp, err := DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if err != nil || resp.Status != StatusNotHave {
		t.Fatalf("not-have chunk: status %d err %v, want NOT_HAVE", resp.Status, err)
	}
	if len(waits) != 1 {
		t.Fatalf("pre-read reserve waits = %v, want one wait", waits)
	}
	if len(events) < 2 || events[0] != "sleep" || events[1] != "leaf" {
		t.Fatalf("reservation not before leaf read: events=%v", events)
	}
	// NOT_HAVE refunded the whole reservation: the next ~610-byte
	// response fits the restored burst with no wait.
	leafOK = true
	sized.sizeFn = func([]byte, uint64, uint64, uint64, bool) (int64, bool) {
		return 700, true
	}
	resp, err = DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if err != nil || resp.Status != StatusOK {
		t.Fatalf("chunk after NOT_HAVE: status %d err %v", resp.Status, err)
	}
	if len(waits) != 1 {
		t.Fatalf("bucket not restored after NOT_HAVE: waits=%v", waits)
	}
}

// F3: an overestimate is refunded after encoding.
func TestServeBandwidthSurplusRefund(t *testing.T) {
	leaf := bytes.Repeat([]byte{7}, 600)
	src := &recordingSource{leafFn: func(uint64) ([]byte, [][]byte, bool) {
		return leaf, nil, true
	}}
	actualBytes, err := EncodeChunkResponse(ChunkResponse{
		Status: StatusOK, Leaves: [][]byte{leaf}, Proofs: [][][]byte{nil},
	})
	if err != nil {
		t.Fatal(err)
	}
	estimate := int64(900)
	sized := &sizingSource{
		recordingSource: src,
		sizeFn: func([]byte, uint64, uint64, uint64, bool) (int64, bool) {
			return estimate, true
		},
	}
	now := time.Unix(1700000000, 0)
	var waits []time.Duration
	h := &Handlers{
		Leaves: sized, Manifests: src, Have: src,
		MaxServeBytesPerSec: 1000,
		nowFn:               func() time.Time { return now },
		sleepFn: func(_ context.Context, d time.Duration) error {
			waits = append(waits, d)
			now = now.Add(d)
			return nil
		},
	}
	req := chunkReq(t)
	resp, err := DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if err != nil || resp.Status != StatusOK {
		t.Fatalf("first chunk: status %d err %v", resp.Status, err)
	}
	if len(waits) != 0 {
		t.Fatalf("first chunk throttled: %v", waits)
	}
	// After first: burst 1000 - 900 reserved + (900-actual) refunded
	// = 1000 - actual. Reserving actual next leaves ~actual/rate wait.
	estimate = int64(len(actualBytes))
	resp, err = DecodeChunkResponse(h.HandleChunk(context.Background(), req))
	if err != nil || resp.Status != StatusOK {
		t.Fatalf("second chunk: status %d err %v", resp.Status, err)
	}
	if len(waits) != 1 {
		t.Fatalf("second chunk waits = %v, want one", waits)
	}
	want := time.Duration(float64(2*len(actualBytes)-1000) / 1000 * float64(time.Second))
	if diff := waits[0] - want; diff < -20*time.Millisecond || diff > 20*time.Millisecond {
		t.Fatalf("second wait %v, want ~%v (surplus refund missing?)", waits[0], want)
	}
}

// F3 (final): a range the sizer cannot serve in full (any leaf
// unheld) answers NOT_HAVE immediately: no throttle wait, no leaf
// reads, and no charge against the bucket, so the next held chunk
// still fits the untouched burst. Holds with the cap on and off.
func TestServeBandwidthUnheldRangeNotHaveUncharged(t *testing.T) {
	for _, rate := range []int64{1000, 0} {
		leaf := bytes.Repeat([]byte{7}, 600)
		leafCalls := 0
		src := &recordingSource{leafFn: func(uint64) ([]byte, [][]byte, bool) {
			leafCalls++
			return leaf, nil, true
		}}
		held := false
		sized := &sizingSource{
			recordingSource: src,
			sizeFn: func([]byte, uint64, uint64, uint64, bool) (int64, bool) {
				if !held {
					return 0, false // unheld range
				}
				return 700, true
			},
		}
		now := time.Unix(1700000000, 0)
		var waits []time.Duration
		h := &Handlers{
			Leaves: sized, Manifests: src, Have: src,
			MaxServeBytesPerSec: rate,
			nowFn:               func() time.Time { return now },
			sleepFn: func(_ context.Context, d time.Duration) error {
				waits = append(waits, d)
				now = now.Add(d)
				return nil
			},
		}
		req := chunkReq(t)
		resp, err := DecodeChunkResponse(h.HandleChunk(context.Background(), req))
		if err != nil || resp.Status != StatusNotHave {
			t.Fatalf("rate %d: unheld chunk status %d err %v, want NOT_HAVE", rate, resp.Status, err)
		}
		if len(waits) != 0 {
			t.Fatalf("rate %d: unheld chunk waited %v, want no throttle wait", rate, waits)
		}
		if leafCalls != 0 {
			t.Fatalf("rate %d: unheld chunk read %d leaves, want none", rate, leafCalls)
		}
		// Uncharged: the burst is intact, so a held chunk whose
		// reservation fits it serves with no wait.
		held = true
		resp, err = DecodeChunkResponse(h.HandleChunk(context.Background(), req))
		if err != nil || resp.Status != StatusOK {
			t.Fatalf("rate %d: held chunk after NOT_HAVE status %d err %v", rate, resp.Status, err)
		}
		if len(waits) != 0 {
			t.Fatalf("rate %d: held chunk waited %v, bucket was charged for NOT_HAVE", rate, waits)
		}
		if leafCalls != 1 {
			t.Fatalf("rate %d: leaf calls = %d, want 1", rate, leafCalls)
		}
	}
}
