package transport

import (
	"context"
	"sync/atomic"
)

// Handlers is the request/response logic for the three application
// protocols. Each Handle* takes raw request payload bytes (already
// de-framed by the stream adapter) and returns raw response payload
// bytes. Malformed requests get BAD_REQUEST, missing data NOT_HAVE,
// overload BUSY — the handler never panics on wire input and never
// leaks internal errors onto the wire.
//
// Load shedding: MaxInFlight bounds concurrent chunk serves
// (chunk-serving DoS fence, TRANSPORT.md §6); excess requests shed
// with BUSY instead of queueing. No provider owes bandwidth.
type Handlers struct {
	Leaves    LeafSource
	Manifests ManifestSource
	Have      HaveSource

	MaxInFlight int64 // <=0 means no shedding (dev only)
	inFlight    atomic.Int64
}

func badRequestChunk() []byte {
	b, _ := EncodeChunkResponse(ChunkResponse{Status: StatusBadRequest})
	return b
}

func (h *Handlers) HandleChunk(ctx context.Context, reqBytes []byte) []byte {
	req, err := DecodeChunkRequest(reqBytes)
	if err != nil || h.Leaves == nil {
		return badRequestChunk()
	}
	if h.MaxInFlight > 0 {
		if h.inFlight.Add(1) > h.MaxInFlight {
			h.inFlight.Add(-1)
			b, _ := EncodeChunkResponse(ChunkResponse{Status: StatusBusy})
			return b
		}
		defer h.inFlight.Add(-1)
	}
	resp := ChunkResponse{Status: StatusOK}
	for i := uint64(0); i < req.LeafCount; i++ {
		leaf, proof, ok := h.Leaves.Leaf(ctx, req.ArtifactID, req.FileIndex, req.LeafStart+i)
		if !ok {
			// All-or-nothing: a partial answer would make the fetcher
			// guess which leaves are real. NOT_HAVE, honestly.
			b, _ := EncodeChunkResponse(ChunkResponse{Status: StatusNotHave})
			return b
		}
		resp.Leaves = append(resp.Leaves, leaf)
		if req.WantProof {
			resp.Proofs = append(resp.Proofs, proof)
		} else {
			resp.Proofs = append(resp.Proofs, nil)
		}
	}
	b, err := EncodeChunkResponse(resp)
	if err != nil {
		return badRequestChunk()
	}
	return b
}

func (h *Handlers) HandleManifest(ctx context.Context, reqBytes []byte) []byte {
	artifactID, err := DecodeArtifactRequest(reqBytes)
	if err != nil || h.Manifests == nil {
		b, _ := EncodeManifestResponse(StatusBadRequest, nil)
		return b
	}
	body, ok := h.Manifests.Manifest(ctx, artifactID)
	if !ok {
		b, _ := EncodeManifestResponse(StatusNotHave, nil)
		return b
	}
	b, _ := EncodeManifestResponse(StatusOK, body)
	return b
}

func (h *Handlers) HandleHave(ctx context.Context, reqBytes []byte) []byte {
	artifactID, err := DecodeArtifactRequest(reqBytes)
	if err != nil || h.Have == nil {
		b, _ := EncodeHaveResponse(StatusBadRequest, nil)
		return b
	}
	envelope, ok := h.Have.HaveStatement(ctx, artifactID)
	if !ok {
		b, _ := EncodeHaveResponse(StatusNotHave, nil)
		return b
	}
	b, _ := EncodeHaveResponse(StatusOK, envelope)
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
// ID. Unknown protocols are refused by returning an error to the
// adapter, which resets the stream.
func (h *Handlers) ServeStream(ctx context.Context, s Stream) error {
	var handle func(context.Context, []byte) []byte
	switch s.Protocol() {
	case ProtoChunk:
		handle = h.HandleChunk
	case ProtoManifest:
		handle = h.HandleManifest
	case ProtoHave:
		handle = h.HandleHave
	default:
		return ErrBadRequest
	}
	req, err := s.ReadRequest(MaxRequestBytes)
	if err != nil {
		return err
	}
	return s.WriteResponse(handle(ctx, req))
}
