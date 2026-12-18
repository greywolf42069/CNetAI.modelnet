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

// Handlers is the request/response logic for the three application
// protocols. Each Handle* takes raw request payload bytes (already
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

	MaxInFlight        int64 // <=0 = DefaultMaxInFlight (mandatory shedding)
	MaxInFlightPerPeer int64 // <=0 = DefaultMaxInFlightPerPeer

	// MaxServeBytesPerSec caps chunk-serving egress with a token
	// bucket (binary: -max-serve-bytes-per-sec; PROVIDER_RISK.md
	// operator hygiene). 0 = unlimited — the documented default:
	// serving is upload-heavy and continuous, so an operator on a
	// capped connection sets this explicitly. Negative is treated
	// as 0. The bucket charges encoded chunk-response bytes;
	// burst is one second of rate, and a response larger than the
	// burst goes into token debt (delayed, never deadlocked).
	// Manifest/have responses are small and uncharged.
	MaxServeBytesPerSec int64

	mu       sync.Mutex
	inFlight int64
	perPeer  map[string]int64
	bucket   tokenBucket
	// Test hooks (nil = real clock/sleep).
	nowFn   func() time.Time
	sleepFn func(ctx context.Context, d time.Duration) error
}

// tokenBucket is a debt-allowing token bucket: reserve(n) returns
// how long the caller must wait before sending n bytes at the
// configured rate. Tokens refill at rate/sec up to a one-second
// burst; reserving past empty drives tokens negative, so the
// sustained rate holds even for responses larger than the burst.
type tokenBucket struct {
	tokens float64
	last   time.Time
	init   bool
}

func (b *tokenBucket) reserve(now time.Time, rate, n int64) time.Duration {
	if rate <= 0 {
		return 0
	}
	if !b.init {
		b.tokens = float64(rate) // start with a full one-second burst
		b.last = now
		b.init = true
	}
	if elapsed := now.Sub(b.last).Seconds(); elapsed > 0 {
		b.tokens += elapsed * float64(rate)
		if b.tokens > float64(rate) {
			b.tokens = float64(rate)
		}
		b.last = now
	}
	b.tokens -= float64(n)
	if b.tokens >= 0 {
		return 0
	}
	return time.Duration(-b.tokens / float64(rate) * float64(time.Second))
}

// throttleChunk charges one encoded chunk response against the
// serve bandwidth cap and waits out the token debt. It reports
// false if ctx ended while waiting (caller sheds as BUSY rather
// than sending late bytes nobody is waiting for).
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
	wait := h.bucket.reserve(nowFn(), rate, int64(n))
	h.mu.Unlock()
	if wait <= 0 {
		return true
	}
	if h.sleepFn != nil {
		return h.sleepFn(ctx, wait) == nil
	}
	timer := time.NewTimer(wait)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-timer.C:
		return true
	}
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
	release, ok := h.acquire(peer)
	if !ok {
		return busyChunk()
	}
	defer release()
	resp := ChunkResponse{Status: StatusOK}
	for i := uint64(0); i < req.LeafCount; i++ {
		// LeafStart+i cannot wrap: DecodeChunkRequest bounds the sum.
		leaf, proof, ok := h.Leaves.Leaf(ctx, req.ArtifactID, req.FileIndex, req.LeafStart+i)
		if !ok || len(leaf) == 0 || len(leaf) > merkle.LeafSize {
			// All-or-nothing: a partial answer would make the fetcher
			// guess which leaves are real. NOT_HAVE, honestly. An
			// oversized/empty leaf from the source is not served.
			return notHaveChunk()
		}
		if req.WantProof {
			if len(proof) > MaxProofHashes {
				return notHaveChunk()
			}
			for _, hash := range proof {
				if len(hash) != sha256.Size {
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
		return badRequestChunk()
	}
	if !h.throttleChunk(ctx, len(b)) {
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
