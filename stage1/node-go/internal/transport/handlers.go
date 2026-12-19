package transport

import (
	"bytes"
	"context"
	"crypto/sha256"
	"sync"
	"time"

	"modelnet/node-go/internal/merkle"
	"modelnet/node-go/internal/statement"
)

// Load-shedding defaults (M7). Shedding is mandatory: a zero or
// negative MaxInFlight/MaxInFlightPerPeer selects the default, never
// "unlimited" — an operator who wants different limits sets positive
// values. One peer can occupy at most MaxInFlightPerPeer slots across
// ALL application protocols, so a single peer cannot starve the node
// by flooding chunk, manifest, or have streams.
const (
	DefaultMaxInFlight        = 64
	DefaultMaxInFlightPerPeer = 8
)

// maxServeWait caps how long one chunk reservation may wait for
// token debt (re-audit F3). It equals DefaultStreamWriteTimeout in
// internal/node/config.go and sits well inside the 60s
// DefaultRequestTimeout: holding an in-flight slot longer than one
// response write budget queues bytes nobody is waiting for. Below
// ~34 KiB/s a max-size 1 MiB chunk computes a longer wait and sheds
// BUSY honestly instead of queueing unbounded debt.
const maxServeWait = 30 * time.Second

// Handlers is the request/response logic for the application
// protocols (chunk, manifest, have, challenge). Each Handle* takes raw request payload bytes (already
// de-framed by the stream adapter) and returns raw response payload
// bytes. Malformed requests get BAD_REQUEST, missing data NOT_HAVE,
// overload BUSY — the handler never panics on wire input and never
// leaks internal errors onto the wire.
//
// Source responses are size-checked against the format bounds before
// serving (M7): an oversized leaf/proof/manifest/envelope, a manifest
// that does not hash to the requested artifactId, or a have envelope
// that does not verify for the requested artifact is served as
// NOT_HAVE, never relayed as-is. The store is trusted to hold bytes;
// the wire is not trusted to carry unbounded ones.
type Handlers struct {
	Leaves    LeafSource
	Manifests ManifestSource
	Have      HaveSource

	// ChallengeSigner is the holder identity for
	// /modelnet/challenge/1.0.0 (challenge.go). Nil = possession
	// challenges answer NOT_HAVE; the node never signs for an
	// identity it does not hold.
	ChallengeSigner ChallengeSigner

	MaxInFlight        int64 // <=0 = DefaultMaxInFlight (mandatory shedding)
	MaxInFlightPerPeer int64 // <=0 = DefaultMaxInFlightPerPeer

	// MaxServeBytesPerSec caps chunk-serving egress with a token
	// bucket (binary: -max-serve-bytes-per-sec; PROVIDER_RISK.md
	// operator hygiene). 0 = unlimited — the documented default:
	// serving is upload-heavy and continuous, so an operator on a
	// capped connection sets this explicitly. Negative is treated
	// as 0. The bucket charges encoded chunk-response bytes;
	// burst is one second of rate, and a response larger than the
	// burst goes into token debt (delayed, capped at maxServeWait).
	// Reservations are refunded on cancel/shed and when a
	// ChunkSizer source overestimates (F3). Manifest/have responses
	// are small and uncharged.
	MaxServeBytesPerSec int64

	mu       sync.Mutex
	inFlight int64
	perPeer  map[string]int64
	bucket   tokenBucket
	// Possession-challenge replay registry (challenge.go), guarded
	// by mu. Lazily initialized; entries expire with the challenge
	// window (<=60s).
	seenChallenges       map[[32]byte]seenChallenge
	seenChallengesByPeer map[string]int
	// Test hooks (nil = real clock/sleep).
	nowFn   func() time.Time
	sleepFn func(ctx context.Context, d time.Duration) error
}

// tokenBucket is a debt-allowing token bucket: reserve(n) returns
// how long the caller must wait before sending n bytes at the
// configured rate. Tokens refill at rate/sec up to a one-second
// burst; reserving past empty drives tokens negative, so the
// sustained rate holds even for responses larger than the burst.
// refund returns an aborted reservation without letting tokens
// exceed the burst (re-audit F3).
type tokenBucket struct {
	tokens float64
	last   time.Time
	init   bool
}

func (b *tokenBucket) refill(now time.Time, rate int64) {
	if !b.init {
		b.tokens = float64(rate) // start with a full one-second burst
		b.last = now
		b.init = true
		return
	}
	if elapsed := now.Sub(b.last).Seconds(); elapsed > 0 {
		b.tokens += elapsed * float64(rate)
		if b.tokens > float64(rate) {
			b.tokens = float64(rate)
		}
		b.last = now
	}
}

func (b *tokenBucket) reserve(now time.Time, rate, n int64) time.Duration {
	if rate <= 0 {
		return 0
	}
	b.refill(now, rate)
	b.tokens -= float64(n)
	if b.tokens >= 0 {
		return 0
	}
	// Saturate absurd waits (huge reservations / tiny rates) instead
	// of overflowing time.Duration; maxServeWait sheds them anyway.
	const maxWait = float64(1 << 62)
	wait := -b.tokens / float64(rate) * float64(time.Second)
	if wait >= maxWait {
		return time.Duration(1 << 62)
	}
	return time.Duration(wait)
}

// refund applies elapsed refill first, then returns n reserved
// bytes, capped at the one-second burst (re-audit F3).
func (b *tokenBucket) refund(now time.Time, rate, n int64) {
	if rate <= 0 || n <= 0 {
		return
	}
	b.refill(now, rate)
	b.tokens += float64(n)
	if b.tokens > float64(rate) {
		b.tokens = float64(rate)
	}
}

// refundChunk returns n bytes reserved by throttleChunk to the
// serve bucket. No-op when the cap is unlimited or n <= 0 (F3).
func (h *Handlers) refundChunk(n int) {
	rate := h.MaxServeBytesPerSec
	if rate <= 0 || n <= 0 {
		return
	}
	nowFn := h.nowFn
	if nowFn == nil {
		nowFn = time.Now
	}
	h.mu.Lock()
	h.bucket.refund(nowFn(), rate, int64(n))
	h.mu.Unlock()
}

// throttleChunk charges one encoded chunk response against the
// serve bandwidth cap and waits out the token debt. It reports
// false if the wait would exceed maxServeWait or ctx ended while
// waiting; in either failure the reservation is refunded (F3) so
// the caller can shed as BUSY without leaving debt behind.
func (h *Handlers) throttleChunk(ctx context.Context, n int) bool {
	rate := h.MaxServeBytesPerSec
	if rate <= 0 {
		return true
	}
	nowFn := h.nowFn
	if nowFn == nil {
		nowFn = time.Now
	}
	h.mu.Lock()
	now := nowFn()
	wait := h.bucket.reserve(now, rate, int64(n))
	if wait > maxServeWait {
		h.bucket.refund(now, rate, int64(n))
		h.mu.Unlock()
		return false
	}
	h.mu.Unlock()
	if wait <= 0 {
		return true
	}
	var err error
	if h.sleepFn != nil {
		err = h.sleepFn(ctx, wait)
	} else {
		timer := time.NewTimer(wait)
		defer timer.Stop()
		select {
		case <-ctx.Done():
			err = ctx.Err()
		case <-timer.C:
		}
	}
	if err != nil {
		h.refundChunk(n)
		return false
	}
	return true
}

func (h *Handlers) limits() (global, perPeer int64) {
	global = h.MaxInFlight
	if global <= 0 {
		global = DefaultMaxInFlight
	}
	perPeer = h.MaxInFlightPerPeer
	if perPeer <= 0 {
		perPeer = DefaultMaxInFlightPerPeer
	}
	return
}

// acquire takes a global + per-peer slot; release returns it. The
// per-peer map only holds peers with in-flight work, so it is
// bounded by concurrency, not by peers ever seen.
func (h *Handlers) acquire(peer string) (release func(), ok bool) {
	global, perPeer := h.limits()
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.inFlight >= global {
		return nil, false
	}
	if h.perPeer == nil {
		h.perPeer = map[string]int64{}
	}
	if h.perPeer[peer] >= perPeer {
		return nil, false
	}
	h.inFlight++
	h.perPeer[peer]++
	return func() {
		h.mu.Lock()
		defer h.mu.Unlock()
		h.inFlight--
		if h.perPeer[peer] <= 1 {
			delete(h.perPeer, peer)
		} else {
			h.perPeer[peer]--
		}
	}, true
}

// InFlight reports current global in-flight serves (tests/monitoring).
func (h *Handlers) InFlight() int64 {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.inFlight
}

func badRequestChunk() []byte {
	b, _ := EncodeChunkResponse(ChunkResponse{Status: StatusBadRequest})
	return b
}
func busyChunk() []byte {
	b, _ := EncodeChunkResponse(ChunkResponse{Status: StatusBusy})
	return b
}
func notHaveChunk() []byte {
	b, _ := EncodeChunkResponse(ChunkResponse{Status: StatusNotHave})
	return b
}

// HandleChunk serves one chunk request. The peer-less form shares
// the anonymous per-peer bucket; ServeStream passes the authenticated
// remote peer for real per-peer shedding.
func (h *Handlers) HandleChunk(ctx context.Context, reqBytes []byte) []byte {
	return h.handleChunk(ctx, "", reqBytes)
}

func (h *Handlers) handleChunk(ctx context.Context, peer string, reqBytes []byte) []byte {
	req, err := DecodeChunkRequest(reqBytes) // checked arithmetic + bounds (M7)
	if err != nil || h.Leaves == nil {
		return badRequestChunk()
	}

	// F3: a ChunkSizer source sizes the response only when it holds
	// every requested leaf. ok=false (unknown artifact/range, any
	// leaf unheld) is an immediate NOT_HAVE: uncharged, no throttle
	// wait, no leaf reads, and no in-flight slot spent queueing
	// behind held work. An insane size from the source fails
	// closed the same way rather than bypassing the cap.
	sizer, isSizer := h.Leaves.(ChunkSizer)
	var size int64
	if isSizer {
		var sizeOK bool
		size, sizeOK = sizer.ChunkResponseSize(req.ArtifactID,
			req.FileIndex, req.LeafStart, req.LeafCount, req.WantProof)
		if !sizeOK || size < 0 || size > int64(^uint(0)>>1) {
			return notHaveChunk()
		}
	}

	release, ok := h.acquire(peer)
	if !ok {
		return busyChunk()
	}
	defer release()

	// F3: reserve the estimated response bytes before reading
	// leaves, so shed/cancelled work does not burn disk/CPU first.
	// Sources without ChunkSizer stay on the post-encode throttle
	// path below.
	sized := false
	var reserved int64
	if isSizer && h.MaxServeBytesPerSec > 0 {
		if !h.throttleChunk(ctx, int(size)) {
			// throttleChunk refunded its own reservation.
			return busyChunk()
		}
		reserved = size
		sized = true
	}
	// Refund the full pre-read reservation on every non-send exit.
	// (Do not call this after throttleChunk returns false: it has
	// already refunded its own amount.)
	refundReserved := func() {
		if reserved > 0 {
			h.refundChunk(int(reserved))
			reserved = 0
		}
	}

	resp := ChunkResponse{Status: StatusOK}
	for i := uint64(0); i < req.LeafCount; i++ {
		// LeafStart+i cannot wrap: DecodeChunkRequest bounds the sum.
		leaf, proof, ok := h.Leaves.Leaf(ctx, req.ArtifactID, req.FileIndex, req.LeafStart+i)
		if !ok || len(leaf) == 0 || len(leaf) > merkle.LeafSize {
			// All-or-nothing: a partial answer would make the fetcher
			// guess which leaves are real. NOT_HAVE, honestly. An
			// oversized/empty leaf from the source is not served.
			refundReserved()
			return notHaveChunk()
		}
		if req.WantProof {
			if len(proof) > MaxProofHashes {
				refundReserved()
				return notHaveChunk()
			}
			for _, hash := range proof {
				if len(hash) != sha256.Size {
					refundReserved()
					return notHaveChunk()
				}
			}
			resp.Proofs = append(resp.Proofs, proof)
		} else {
			resp.Proofs = append(resp.Proofs, nil)
		}
		resp.Leaves = append(resp.Leaves, leaf)
	}
	b, err := EncodeChunkResponse(resp)
	if err != nil {
		refundReserved()
		return badRequestChunk()
	}
	if sized {
		actual := int64(len(b))
		switch {
		case reserved > actual:
			h.refundChunk(int(reserved - actual))
		case reserved < actual:
			if !h.throttleChunk(ctx, int(actual-reserved)) {
				// throttleChunk refunded the shortfall; also return
				// the original estimate before shedding.
				refundReserved()
				return busyChunk()
			}
		}
		reserved = 0
	} else if !h.throttleChunk(ctx, len(b)) {
		// throttleChunk already refunded its own amount on failure.
		return busyChunk()
	}
	return b
}

func (h *Handlers) HandleManifest(ctx context.Context, reqBytes []byte) []byte {
	return h.handleManifest(ctx, "", reqBytes)
}

func (h *Handlers) handleManifest(ctx context.Context, peer string, reqBytes []byte) []byte {
	artifactID, err := DecodeArtifactRequest(reqBytes)
	if err != nil || h.Manifests == nil {
		b, _ := EncodeManifestResponse(StatusBadRequest, nil)
		return b
	}
	release, ok := h.acquire(peer)
	if !ok {
		b, _ := EncodeManifestResponse(StatusBusy, nil)
		return b
	}
	defer release()
	body, ok := h.Manifests.Manifest(ctx, artifactID)
	if !ok || len(body) > MaxManifestBytes ||
		sha256.Sum256(body) != [32]byte(artifactID) {
		// Oversized or wrong-hash source bytes are never served.
		b, _ := EncodeManifestResponse(StatusNotHave, nil)
		return b
	}
	b, err := EncodeManifestResponse(StatusOK, body)
	if err != nil {
		b, _ = EncodeManifestResponse(StatusNotHave, nil)
	}
	return b
}

func (h *Handlers) HandleHave(ctx context.Context, reqBytes []byte) []byte {
	return h.handleHave(ctx, "", reqBytes)
}

func (h *Handlers) handleHave(ctx context.Context, peer string, reqBytes []byte) []byte {
	artifactID, err := DecodeArtifactRequest(reqBytes)
	if err != nil || h.Have == nil {
		b, _ := EncodeHaveResponse(StatusBadRequest, nil)
		return b
	}
	release, ok := h.acquire(peer)
	if !ok {
		b, _ := EncodeHaveResponse(StatusBusy, nil)
		return b
	}
	defer release()
	envelope, ok := h.Have.HaveStatement(ctx, artifactID)
	if !ok || len(envelope) > statement.MaxStatementBytes {
		b, _ := EncodeHaveResponse(StatusNotHave, nil)
		return b
	}
	// Serve only a statement that verifies and is for this artifact.
	stmt, err := statement.Verify(envelope, time.Time{})
	if err != nil || !bytes.Equal(stmt.Artifact, artifactID) {
		b, _ := EncodeHaveResponse(StatusNotHave, nil)
		return b
	}
	b, err := EncodeHaveResponse(StatusOK, envelope)
	if err != nil {
		b, _ = EncodeHaveResponse(StatusNotHave, nil)
	}
	return b
}

// Stream is one de-framed request/response exchange with a peer, as
// the libp2p adapter presents it: read one length-prefixed request,
// write one length-prefixed response. RemotePeer is the authenticated
// PeerId string (Noise) — for scoring/rate limits, never for trust
// in the bytes themselves.
type Stream interface {
	RemotePeer() string
	Protocol() string
	ReadRequest(maxBytes int) ([]byte, error)
	WriteResponse([]byte) error
}

// Max request sizes per protocol: chunk/manifest/have requests are
// tiny ([artifactId] or a 5-tuple); anything bigger is abuse.
const MaxRequestBytes = 4096

// ServeStream dispatches one stream to the right handler by protocol
// ID, passing ctx and the authenticated remote peer through for
// cancellation and per-peer BUSY shedding. Unknown protocols are
// refused by returning an error to the adapter, which resets the stream.
func (h *Handlers) ServeStream(ctx context.Context, s Stream) error {
	var handle func(context.Context, string, []byte) []byte
	switch s.Protocol() {
	case ProtoChunk:
		handle = h.handleChunk
	case ProtoManifest:
		handle = h.handleManifest
	case ProtoHave:
		handle = h.handleHave
	case ProtoChallenge:
		handle = h.handleChallenge
	default:
		return ErrBadRequest
	}
	req, err := s.ReadRequest(MaxRequestBytes)
	if err != nil {
		return err
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	return s.WriteResponse(handle(ctx, s.RemotePeer(), req))
}
